"""영속 장부를 사용하는 계좌 주문 흐름. 자동 실행 진입점이나 정정 주문은 없다.

기존 StockOrderManager가 수량/평균단가를 계산하고 이 모듈이 계좌 전체의 현금 예약,
요청 전 저장, 통신 결과, 대조와 재시작을 담당한다. 모든 변경은 계좌 잠금 안에서
직렬 처리하지만 REST/TR 대기 중 잠금은 풀어 조기 체결 이벤트를 받을 수 있게 한다.
"""
from __future__ import annotations

import asyncio
import logging
import math
import time
from dataclasses import asdict, replace
from datetime import datetime
from decimal import Decimal
from uuid import uuid4

from ..time_utils import KST

from mybrokers.brokers.kiwoom.realtimeevents import OrderEvent
from mybrokers.brokers.kiwoom.trs_order import KT10000, KT10001, KT10003
from mybrokers.trbase import TRRequestError as KiwoomTRRequestError

from ..broker import OrderNotSentError
from .stock_management import (Order, OrderSnapshot, Stock, StockOrderManager, _money, _quantity,
                               same_position)


# 매매 로그에 남길 주문일지 사건과 표시 이름. 실시간 체결통보(order_event)는 TradingDay.drain이 남긴다.
# external_*은 15시 청산 때 이 프로그램이 내지 않은 미체결 주문을 취소한 기록이다(--cancel-external-orders).
SHOWN_KINDS = {'order_requested': '주문요청', 'order_response': '주문결과',
               'cancel_requested': '취소요청', 'cancel_response': '취소결과', 'execution': '체결',
               'external_cancel_requested': '외부취소요청', 'external_order_resolved': '외부취소결과'}

# 매매 로그(주문·체결·계좌 줄) 전용 logger. mytrader는 --no-log가 아니면 trading.app.log_to_file이 파일 핸들러를 붙인다.
# 핸들러가 없으면(--no-log·테스트·다른 명령) INFO 기록은 어디에도 남지 않고 화면 출력만 한다.
trade_logger = logging.getLogger('mytrader.trade')


def trade_log(line, *, shown=True):
    """매매 기록 한 줄을 로그 파일(--no-log가 아닐 때)에 남기고, shown이면 화면에도 찍는다.

    파일 기록은 --show와 관계없이 남긴다. shown에는 호출부가 --show 선택 여부를 넘긴다.
    틱마다 찍는 [시세]는 양이 많아 이 함수를 쓰지 않고 화면에만 찍는다.
    """
    trade_logger.info(line)
    if shown:
        print(line, flush=True)


def _reasons(kind, meta):
    """주문·취소 요청 로그에 붙일 근거 문장 목록.

    주문 요청은 판단 사유(decision.reason)와 basis 요약(종목 선정·매수 판단·매도 판단 문장),
    취소 요청은 취소 사유다. 관측값 원문(지표·분봉 신호)은 길어서 DB 주문일지에서 본다.
    """
    if kind == 'cancel_requested':
        return [meta['cancel_reason']] if 'cancel_reason' in meta else []
    if kind != 'order_requested':
        return []
    decision = meta.get('decision') or {}
    basis = decision.get('basis') or {}
    return [*([decision['reason']] if decision.get('reason') else []), *basis.get('summary', ())]


def stock_label(code, name):
    """매매 줄에 쓰는 '종목코드 종목명'. 이름을 모르면(후보가 아닌 예전 장부 종목 등) 코드만 쓴다."""
    return f"{code} {name}".strip()


STATUS_TEXT = {'accepted': '접수', 'rejected': '거절', 'unknown': '결과 불명(대조 예정)'}


def _readable(kind, request_id, label, side, d):
    """화면·로그 파일·텔레그램에 남길 주문 사건 한 줄(머리말 제외)을 사람이 읽는 문장으로 만든다.

    원문 값(signal_id·요청ID·return_code 등)은 DB 주문일지 저장내용에 그대로 남으므로 여기서는 뺀다.
    """
    if kind.startswith('external'):
        # 외부 취소는 장부에 없는 주문이라 request_id가 'external-<주문번호>'이고 종목은 기록(d)에 있다.
        head = f"{stock_label(d['code'], d.get('name', ''))} 주문번호 {request_id.removeprefix('external-')}"
        if kind == 'external_cancel_requested':
            return f"{head} {d['quantity']}주 취소 요청 ({d['attempts']}회째)"
        return f"{head} 체결 {d['filled']}주, 취소 {d['cancelled']}주로 확정"
    head = f"{label} {'매수' if side == 'buy' else '매도'}"
    if kind == 'order_requested':
        return f"{head} {d['수량']}주"
    if kind == 'cancel_requested':
        return f"{head} 주문번호 {d['원주문번호']} 취소"
    if kind == 'execution':
        return f"{head} {d['quantity']}주@{d['price']} (누적 {d['cumulative_quantity']}주)"
    if kind == 'cancel_response':
        # 취소 응답의 status는 원주문 상태라 취소 성패를 알려 주지 않는다. 오류 유무로 구분한다.
        outcome = '취소 실패 또는 결과 불명' if d['error'] else '취소 접수'
    else:
        outcome = STATUS_TEXT.get(d['status'], d['status'])
    failure = ' '.join(str(d[k]) for k in ('error', 'return_code', 'return_msg') if d[k] is not None)
    return f"{head} {outcome} 주문번호 {d['order_id'] or '없음'}" + (f" ({failure})" if failure else '')


def _encode(value):
    """금액은 JSON 실수로 바꾸지 않고 문자열로 보존한다."""
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {key: _encode(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_encode(item) for item in value]
    return value


def _order(data, meta=None):
    data = dict(data)
    # 기존 format=1 장부도 읽는다. 과거 취소 시각은 알 수 없으므로 추정하지 않는다.
    data.setdefault('requested_at', (meta or {}).get('created', 0.0))
    data['filled_amount'] = Decimal(data['filled_amount'])
    data['executions'] = tuple((key, qty, Decimal(price), cumulative)
                               for key, qty, price, cumulative in data['executions'])
    return Order(**data)

# 끝나지 않은 주문의 첫 재대조 간격(초). 대조할 때마다 두 배로 늘려 retry_after에서 멈춘다(reconcile_order).
QUICK_RETRY_SECONDS = 5


class OrderManager:
    """계좌당 하나만 사용한다. store는 OrderStore, trs는 기존 KiwoomTRs다.

    fetch(code, order)는 계좌/거래일/거래소/전체 페이지를 확인한 OrderSnapshot을
    반환한다. 증거 부족 시 None을 반환해야 한다. 주문번호 없는 요청도 조회할 수
    있으나 종목/수량이 같다는 이유만으로 임의 주문을 연결하면 안 된다.
    retry_after=None이면 주기적 재대조를 하지 않는다. tick을 호출자가 실행한다.
    fetch_timeout은 fetch 한 번(주문체결내역·체결현황 전체 페이지)의 제한시간(초)이다.
    모의서버는 페이지마다 1초씩 기다리므로 여러 페이지면 5초를 넘을 수 있다.
    """
    def __init__(self, *, account, store, trs, fetch, cash: Decimal,
                 stocks: tuple[Stock, ...], max_order_quantity: int,
                 retry_after: float | None = None,
                 fetch_timeout: float = 5, show: bool = True, max_trading_stocks: int = 5,
                 fee_ratio: float = 0, tax_ratio: float = 0):
        # max_trading_stocks: 동시 매매 종목 한도. mytrader는 settings.toml trading.max_stocks 값을 넘긴다.
        # 기본값 5는 trading.budget.MAX_TRADING_STOCKS와 같다(이 모듈이 trading.budget을 import하지 않으려고 숫자로 둔다).
        _money(cash)
        _quantity(max_order_quantity, positive=True)
        _quantity(max_trading_stocks, positive=True)
        if not isinstance(account, str) or not account or not account.isascii() or len(account) > 64:
            raise ValueError('계좌 식별자는 ASCII 1~64자리여야 합니다')
        for delay in (retry_after, fetch_timeout):
            if delay is not None and (isinstance(delay, bool) or not math.isfinite(delay) or delay <= 0):
                raise ValueError('시간 정책은 양수 또는 None이어야 합니다')
        if fetch_timeout is None:
            raise ValueError('대조 제한시간은 양수여야 합니다')
        if store.account != account or len({s.stock_code for s in stocks}) != len(stocks):
            raise ValueError('저장소 계좌 또는 중복 종목을 확인하세요')
        self.account, self.store, self.trs, self.fetch = account, store, trs, fetch
        self.cash, self.max_order_quantity = cash, max_order_quantity
        self.max_trading_stocks = max_trading_stocks
        # 종료 주문의 추정 비용(closed 사건의 costs) 계산용 수수료율·매도 세율. mytrader는 settings.toml 값을 넘긴다(trading.app.cost_ratios).
        # 장부 현금 계산에는 쓰지 않는다(현금은 sync_cash가 계좌 값으로 맞춘다).
        self.fee_ratio, self.tax_ratio = Decimal(str(fee_ratio)), Decimal(str(tax_ratio))
        self.retry_after = retry_after
        self.fetch_timeout = fetch_timeout
        self.show = show  # 주문요청·결과·취소·체결·보유 줄의 화면 출력 여부(mytrader --show order). 로그 파일에는 --show와 관계없이 남긴다
        self.stocks = {s.stock_code: StockOrderManager(s, account=account) for s in stocks}
        self.meta: dict[str, dict] = {}
        self.signals: dict[str, str] = {}
        self.entries_closed = False
        self.halted = True
        self._lock = asyncio.Lock()
        self._inflight: set[str] = set()
        self._storage_failed = False
        self._opened = False

    def _state(self):
        return _encode({'format': 1, 'cash': self.cash, 'halted': self.halted,
                        'meta': self.meta, 'signals': self.signals,
                        'stocks': {code: {'stock': asdict(m.stock),
                                         'active': asdict(m.active) if m.active else None,
                                         'history': [asdict(o) for o in m.history],
                                         'early': [e.model_dump(mode='json') for e in m.early_events],
                                         'suspended': m.suspended}
                                   for code, m in self.stocks.items()}})

    def _ready(self):
        if not self._opened or self._storage_failed:
            raise RuntimeError('장부를 열거나 DB 장애 후 새 연결로 복구해야 합니다')

    @property
    def storage_failed(self):
        return self._storage_failed

    async def recover_storage(self) -> bool:
        """DB 저장 실패 뒤 새 연결로 장부 기록을 이어 간다. 실제로 복구했으면 True.

        저장 실패 직후에는 모든 주문(매도 포함)이 막힌다. 복구하지 않으면 그날 청산도
        못 하므로 호출자가 매 주기 시도한다. 처리 순서:
        1. store.reconnect로 새 연결과 계좌 잠금(GET_LOCK)을 다시 얻는다.
        2. 실패한 저장의 커밋 반영 여부는 알 수 없다. DB 장부버전이 마지막 성공 버전(v)
           또는 실패한 저장이 실제로 커밋된 경우(v+1)일 때만 이어 쓴다. 그 밖의 값은
           다른 프로세스가 장부를 바꾼 것이므로 덮어쓰지 않고 실패시킨다.
        3. 메모리 상태가 가장 최신 사실(전송·체결 반영 포함)이므로 그대로 새 버전으로 저장한다.
        4. 정지 상태로 남긴다. 호출자는 기존 recover/resume 절차로 계좌를 다시 대조한다.
        재연결이나 잠금 획득이 실패하면 예외를 그대로 전달하고 다음 주기에 다시 시도한다.
        """
        async with self._lock:
            if not self._opened or not self._storage_failed:
                return False
            version = await self.store.reconnect() or 0
            if version not in (self.store.version, self.store.version + 1):
                raise RuntimeError('다른 주문 관리자가 계좌 장부를 변경했습니다')
            self.store.version = version
            self._storage_failed = False
            self.halted = True
            await self._save('storage_recovered')
            return True

    async def ping_storage(self) -> None:
        """장부 연결이 유휴로 끊기지 않게 질의를 한 번 보낸다. 실패하면 저장 실패와 같은 상태로 표시한다.

        잠금(_lock) 안에서 보내므로 저장 중인 트랜잭션과 섞이지 않는다. 연결이 이미 실패 상태면
        아무 것도 하지 않는다(recover_storage가 새 연결을 연다). 실패를 표시해 두면 주문할 때가
        아니라 미리 재연결할 수 있다.
        """
        async with self._lock:
            if not self._opened or self._storage_failed:
                return
            try:
                await self.store.ping()
            except BaseException:
                self.halted = self._storage_failed = True
                raise

    async def _save(self, kind, request_id='', details=None, executions=()):
        for manager in self.stocks.values():
            order = manager.active
            if order:
                # 미해결 대조 작업도 같은 트랜잭션에 남겨 재시작 때 찾는다.
                self.meta[order.request_id]['pending'] = order.unresolved
        # 요청 시점의 판단 근거는 복구 장부에도 남겨 지연 체결·취소 확인에 이어 붙인다.
        meta = self.meta.get(request_id, {})
        # 대시보드가 다른 사건과 조인하지 않고 종목·매매구분으로 거를 수 있게 주문 사건마다 붙인다.
        # 주문체결 행도 이 값(code·side·recorded_at)을 OrderStore에서 함께 저장한다.
        linked = {'code': meta['code']} if 'code' in meta else {}
        order = self.get_order(request_id) if linked else None
        if order:
            linked['side'] = order.side
        given = details or {}
        details = {**{k: meta[k] for k in ('decision', 'cancel_reason') if k in meta},
                   **linked, **given, 'recorded_at': time.time()}
        label = stock_label(meta['code'], self.stocks[meta['code']].stock.stock_name) if linked else ''
        if kind in SHOWN_KINDS:
            # 판단 근거 원문(decision)은 길어서 빼고, 사람이 읽는 근거 문장만 [주문근거]·[취소근거] 줄로 남긴다.
            trade_log(f"[{SHOWN_KINDS[kind]}] {_readable(kind, request_id, label, linked.get('side'), given)}", shown=self.show)
            tag = '취소근거' if kind == 'cancel_requested' else '주문근거'
            for reason in _reasons(kind, meta):
                trade_log(f"[{tag}] {request_id} {reason}", shown=self.show)
        if executions and order:
            # 새 체결이 반영된 모든 경로(실시간 통보·TR 대조·주문 응답)에서 그 종목의 현재 보유 상태를 남긴다.
            stock = self.stocks[meta['code']].stock
            fills = ', '.join(f"{quantity}주@{price}" for _, quantity, price, _ in executions)
            trade_log(f"[보유] {label} {'매수' if order.side == 'buy' else '매도'} 체결 {fills} → "
                      f"보유 {stock.quantity}주 평균 {stock.average_price:.0f} "  # 원 단위로 반올림(표시만, 장부 값은 그대로)
                      f"(주문 {order.filled_quantity}/{order.quantity}주)", shown=self.show)
        try:
            await self.store.save(self._state(), kind=kind, request_id=request_id,
                                  details=details, executions=executions)
        except BaseException:
            # 커밋 응답 유실 여부를 알 수 없다. 메모리로 계속 거래하지 않는다.
            self.halted = self._storage_failed = True
            raise

    async def open(self):
        """DB 복구 후에도 항상 정지 상태다. resume 전에 계좌/TR 대조가 필요하다."""
        async with self._lock:
            if self._opened:
                raise RuntimeError('이미 연 장부입니다')
            state = await self.store.load()
            if state is not None:
                if state.get('format') != 1:
                    raise ValueError('지원하지 않는 주문 장부 버전입니다')
                self.cash = Decimal(state['cash'])
                self.meta, self.signals = state['meta'], state['signals']
                self.stocks = {}
                # 전날 이전 종료 주문은 마감 검증을 거쳤으므로 버린다. 주문번호가 매일 다시
                # 시작해도 옛 번호와 겹치지 않는다(R3). 아래에서 빈 종목도 함께 버리므로
                # 장부 크기가 운영 일수에 따라 커지지 않는다.
                today = datetime.now(KST).date()
                dropped = set()
                for code, data in state['stocks'].items():
                    stock = dict(data['stock'])
                    for key in ('average_price', 'highest_price'):
                        stock[key] = Decimal(stock[key])
                    restored = Stock(**stock)
                    manager = StockOrderManager(Stock(code), account=self.account)
                    manager.stock = replace(restored, subscribed=False)
                    manager.active = (_order(data['active'], self.meta.get(data['active']['request_id']))
                                      if data['active'] else None)
                    history = [_order(row) for row in data['history']]
                    dropped |= {o.request_id for o in history
                                if datetime.fromtimestamp(o.requested_at, KST).date() < today}
                    manager.restore_records(
                        history=[o for o in history if o.request_id not in dropped],
                        early_events=[OrderEvent.model_validate(e) for e in data['early']])
                    manager.suspended = data['suspended']
                    # 보유·활성 주문·오늘 이력·조기 통보·정지가 모두 없는 종목은 되살리지 않는다.
                    # 지난 후보가 장부에 계속 쌓여 저장·대조 대상이 늘어나는 것을 막는다.
                    # 오늘 후보와 계좌 보유 종목은 include_stocks가 다시 등록한다.
                    if not (restored.is_holding or manager.active or manager.history
                            or manager.early_events or manager.suspended):
                        continue
                    self.stocks[code] = manager
                    if manager.active and manager.active.status != 'rejected':
                        manager.mark_unknown(manager.active.request_id,
                                             cancel=manager.active.cancel_pending)
                self.meta = {k: v for k, v in self.meta.items() if k not in dropped}
                self.signals = {k: v for k, v in self.signals.items() if v not in dropped}
            self.halted = True
            self._opened = True
            await self._save('startup')

    @property
    def available_cash(self):
        reserved = sum((Decimal(self.meta[m.active.request_id]['reserve_price']) * m.active.remaining_quantity
                        for m in self.stocks.values() if m.active and m.active.side == 'buy'
                        and m.active.status != 'rejected'), Decimal(0))
        return self.cash - reserved

    @property
    def buy_blocked(self):
        return (self.entries_closed or self.halted or self._storage_failed or any(
            m.suspended or (m.active and (m.active.needs_check or m.active.status == 'requested'))
            for m in self.stocks.values()))

    async def include_stocks(self, stocks, *, confirmed_external=()):
        """복구된 장부에 없는 계좌 보유·후보만 등록한다. 기존 보유는 resume에서 대조한다."""
        async with self._lock:
            self._ready()
            if not self.halted:
                raise ValueError('정지 중 계좌 대조 단계에서만 종목을 추가할 수 있습니다')
            for stock in stocks:
                manager = self.stocks.get(stock.stock_code)
                if manager is None:
                    self.stocks[stock.stock_code] = StockOrderManager(stock, account=self.account)
                elif stock.stock_code in confirmed_external and manager.active is None:
                    # 장 종료 시 외부 주문의 결과가 확정되고 계좌를 두 번 대조한 경우다.
                    manager.stock = replace(manager.stock, quantity=stock.quantity,
                        average_price=stock.average_price, highest_price=stock.highest_price)
            await self._save('stocks_registered')

    async def resume(self, *, cash: Decimal, positions: dict[str, tuple[int, Decimal]]) -> list[str]:
        """보유/미체결 대조 후 명시 재개한다. cash는 예약 차감 전 현금이다. 아직 정지된 종목을 돌려준다.

        positions에 관리 대상 전체의 보유수량과 매입 평균단가를 전달한다.
        외부 주문은 먼저 해소하고 계좌 대조 완료를 확인해야 한다.

        한 종목의 대조 실패가 다른 종목의 손절·15시 청산 매도까지 막지 않도록(리뷰 R5)
        미해결 주문·조기 통보·잔고 불일치가 있는 종목만 suspended로 남기고 나머지는 재개한다.
        suspended 종목이 하나라도 있으면 buy_blocked가 계좌 전체 신규 매수를 막는다.
        - 계좌 정지(halted) 상태: 전 종목을 검사하고 현금을 cash로 맞춘다.
        - 정지가 아니면(일부 종목만 정지): 정지된 종목만 다시 검사한다. 다른 종목의 주문이
          진행 중일 수 있어 현금은 바꾸지 않는다(체결 반영은 _settle이 이미 했다).
        """
        _money(cash)
        async with self._lock:
            self._ready()
            if self._inflight or set(positions) != set(self.stocks):
                raise ValueError('관리 대상 전체의 잔고 대조와 전송 완료가 필요합니다')
            full = self.halted
            blocked = []
            for code, manager in self.stocks.items():
                if not full and not manager.suspended:
                    continue
                manager.suspended = bool(
                    manager.early_events
                    or (manager.active and (manager.active.needs_check or not manager.active.reconciled))
                    or not same_position(manager.stock.quantity, manager.stock.average_price, *positions[code]))
                if manager.suspended:
                    blocked.append(code)
            if full:
                self.cash = cash
                if self.available_cash < 0:
                    await self._save('cash_shortage')
                    raise ValueError('예약에 필요한 현금이 부족합니다')
            self.halted = False
            await self._save('resume', details={'suspended': blocked})
            return blocked

    async def sync_cash(self, cash: Decimal, *, expected: Decimal) -> bool:
        """진행 중인 주문이 없을 때 장부 현금을 계좌 주문가능금액(수수료·세금 반영)으로 맞춘다(B28).

        체결 장부는 체결대금만 더하고 빼므로 비용만큼 계좌와 어긋난다. 주문별 비용 TR의 누적 의미를
        확인하지 못해 비용을 직접 빼지 않고, 계좌가 이미 계산한 값으로 덮어쓴다.
        expected는 계좌 조회 직전의 장부 현금이다. 조회 중에 체결이 반영되었으면(현금이 바뀜)
        조회값이 그 체결 전일 수 있어 이번에는 맞추지 않는다. 바꿨으면 True.
        """
        _money(cash)
        async with self._lock:
            self._ready()
            if (self.halted or self._inflight or self.cash != expected or cash == self.cash
                    or any(m.active for m in self.stocks.values())):
                return False
            previous, self.cash = self.cash, cash
            await self._save('cash_sync', details={'cash': str(cash), 'previous': str(previous)})
            return True

    async def request_order(self, code, side, quantity, *, signal_id: str, reserve_price: Decimal,
                            decision: dict | None = None):
        """reserve_price는 수수료 여유를 포함한 1주당 예약액이다. 시장가로 1회 전송한다."""
        _money(reserve_price)
        _quantity(quantity, positive=True)
        if not isinstance(signal_id, str) or not signal_id.strip() or reserve_price == 0:
            raise ValueError('신호 ID와 양수 예약단가가 필요합니다')
        async with self._lock:
            self._ready()
            if signal_id in self.signals:
                raise ValueError('이미 기록한 신호입니다. 재전송하지 않습니다')
            if self.halted or (side == 'buy' and self.buy_blocked):
                raise ValueError('계좌 대조/불명확 주문 해소가 필요합니다')
            # 1회 수량 상한은 매수에만 둔다. 매도는 StockOrderManager가 보유수량 이하인지 검사하며,
            # 상한을 두면 대량 보유의 손절·15시 청산이 여러 번 나뉘어 늦어진다(B27).
            if side == 'buy' and (quantity > self.max_order_quantity or quantity * reserve_price > self.available_cash):
                raise ValueError('주문 한도 초과 또는 현금 부족입니다')
            manager = self.stocks[code]
            if side == 'buy':
                # 미체결 매수도 자리를 선점한다. 주문 등록과 같은 잠금에서 검사한다.
                occupied = {symbol for symbol, state in self.stocks.items()
                            if state.stock.is_holding or (state.active and not state.active.is_finished)}
                if code not in occupied and len(occupied) >= self.max_trading_stocks:
                    raise ValueError(f'동시 매매 한도 {self.max_trading_stocks}종목을 초과합니다')
            tr = KT10000() if side == 'buy' else KT10001()
            params = {'종목코드': code, '수량': quantity}
            tr.build_payload(**params)  # 로컬 입력 오류는 DB 기록/전송 전에 검출한다.
            order = manager.request_order(side, quantity)
            self.signals[signal_id] = order.request_id
            # average_price: 주문 직전 보유 평균단가. 전량 매도 뒤에는 Stock 평균단가가 0이 되므로
            # 매도 실현손익(대시보드 주문결과_보기)은 이 값으로 계산한다.
            self.meta[order.request_id] = {'code': code, 'reserve_price': str(reserve_price),
                'created': order.requested_at, 'next_query': None, 'charges': '0', 'cancel_id': None,
                'average_price': str(manager.stock.average_price)}
            if decision is not None:
                self.meta[order.request_id]['decision'] = _encode(decision)
            self._inflight.add(order.request_id)
            try:
                await self._save('order_requested', order.request_id, {'signal_id': signal_id, **params, 'side': side})
            except BaseException:
                # 저장 실패 시 전송하지 않는다. 증권사에 도달하지 않은 요청이므로 거절로 닫아
                # DB 복구 뒤 이 주문이 '응답 대기'로 남아 재개를 영구히 막지 않게 한다.
                self._inflight.discard(order.request_id)
                try:
                    manager.reject_order(order.request_id)
                except ValueError:
                    pass  # 조기 체결 통보가 있으면 unknown으로 남겨 복구 후 TR 대조에 맡긴다.
                raise
        return await self._send(code, order.request_id, tr, params, cancel=False)

    async def record_day_close(self, record):
        """마감 대조 결과(계좌 현금·평가·보유)를 주문일지 day_closed 사건으로 남긴다.

        주문계좌상태는 덮어쓰기라 날짜별 자산 추이가 남지 않는다. 대시보드(일별계좌_보기)가
        이 사건을 읽는다. 같은 날 여러 번 기록되면 보기에서 마지막 행만 쓴다.
        """
        async with self._lock:
            self._ready()
            await self._save('day_closed', '', _encode(record))

    async def record_external_cancel(self, number, kind, record):
        """타 주문의 취소는 내부 원주문 ID가 없어 증권사 번호로 연결한다."""
        async with self._lock:
            self._ready()
            await self._save(kind, f'external-{number}', record)

    async def request_cancel(self, code, *, reason='호출자 취소 요청'):
        async with self._lock:
            self._ready()
            manager = self.stocks[code]
            if self.halted or manager.active is None:
                raise ValueError('정지 계좌이거나 취소 대상이 없습니다')
            order = manager.active
            if order.request_id in self._inflight:
                raise ValueError('응답 대기 중입니다')
            params = {'종목코드': code, '원주문번호': order.order_id}
            tr = KT10003()
            tr.build_payload(**params)
            previous_meta = dict(self.meta[order.request_id])
            manager.request_cancel(order.request_id)
            cancel_id = uuid4().hex
            self.meta[order.request_id]['cancel_id'] = cancel_id
            self.meta[order.request_id]['cancel_reason'] = reason
            self._inflight.add(order.request_id)
            try:
                await self._save('cancel_requested', order.request_id, {'cancel_request_id': cancel_id, **params})
            except BaseException:
                # 취소도 전송 전이다. 원주문을 취소 요청 전 상태로 되돌려 복구 뒤 다시 취소할 수 있게 한다.
                self._inflight.discard(order.request_id)
                manager.restore_active(order)
                self.meta[order.request_id] = previous_meta
                raise
        return await self._send(code, order.request_id, tr, params, cancel=True)

    async def _send(self, code, key, tr, params, *, cancel):
        error = None
        pages = None
        try:
            # 기존 KiwoomTRs는 주문을 재전송하지 않는다. HTTP와 업무 코드를 검증한다.
            pages = await self.trs.run(tr, **params)
        except BaseException as exc:
            error = exc
        async with self._lock:
            manager = self.stocks[code]
            previous = manager.active.executions
            try:
                # 응답 페이지의 return_code는 값 비교라 0.0·False도 성공으로 본다. trbase.is_success_code와
                # 결과가 달라 바꾸지 않는다(tests/test_return_code.py 결과표).
                if error is None and (len(pages) != 1 or not pages[0].주문번호.strip()
                                      or getattr(pages[0], 'return_code', None) not in (0, '0')):
                    raise ValueError('주문 응답 번호/페이지가 불명확합니다')
                if error is None:
                    if cancel:
                        manager.cancel_response(key, accepted=True, cancel_order_id=pages[0].주문번호)
                    else:
                        manager.accept_order(key, pages[0].주문번호)
                else:
                    # HTTP 실패/빈 코드는 거부 증거가 아니다. 명시적 업무 오류만 거부다.
                    # 성공 판정의 반대가 아니므로("", True는 거부 아님) is_success_code로 바꾸지 않는다.
                    response = error.response if isinstance(error, KiwoomTRRequestError) else None
                    body = response.data if response and response.is_success else None
                    rejected = (isinstance(body, dict) and type(body.get('return_code')) in (str, int)
                                and body['return_code'] not in (0, '0', ''))
                    if rejected or isinstance(error, OrderNotSentError):
                        if cancel:
                            manager.cancel_response(key, accepted=False)
                        else:
                            manager.reject_order(key)
                    else:
                        manager.mark_unknown(key, cancel=cancel)
            except Exception:
                manager.mark_unknown(key, cancel=cancel)
            finally:
                self._inflight.discard(key)
            self._settle(code)
            if cancel and manager.active.remaining_quantity:
                self.meta[key]['next_query'] = time.time() + self.retry_after if self.retry_after else None
            executions = tuple(e for e in manager.active.executions if e not in previous)
            response = error.response if isinstance(error, KiwoomTRRequestError) else None
            body = response.data if response and isinstance(response.data, dict) else {}
            await self._save('cancel_response' if cancel else 'order_response', key,
                             {'error': type(error).__name__ if error else None,
                              # 성공 응답은 본문을 남기지 않으므로 주문번호·처리 상태로 결과를 보여 준다.
                              'order_id': manager.active.order_id, 'status': manager.active.status,
                              'return_code': body.get('return_code'),
                              'return_msg': body.get('return_msg')}, executions)
            uncertain = manager.active.needs_reconcile or manager.active.status == 'unknown' or (cancel and manager.active.cancel_status == 'rejected')
        if isinstance(error, BaseException) and not isinstance(error, Exception):
            raise error
        if uncertain:
            await self.reconcile_order(code)
        return manager.active

    def _settle(self, code):
        """체결/대조로 증가한 체결대금만 현금에 반영한다. 예약액은 미체결량으로 계산한다."""
        manager = self.stocks[code]
        order = manager.active
        meta = self.meta[order.request_id]
        previous = Decimal(meta.get('settled', '0'))
        delta = order.filled_amount - previous
        self.cash += delta if order.side == 'sell' else -delta
        meta['settled'] = str(order.filled_amount)
        if self.available_cash < 0:
            self.halted = True

    async def on_execution(self, code, *, execution_id, quantity, price, cumulative_quantity):
        """검증된 단위 체결/누적수량을 전달한다. 수수료/세금은 대조 시 누적액으로 받는다."""
        async with self._lock:
            self._ready()
            manager = self.stocks[code]
            order = manager.active
            if order is None:
                self.halted = True
                await self._save('unmatched_execution')
                raise ValueError('원주문 없는 체결은 계좌 대조가 필요합니다')
            previous = order.executions
            error = None
            try:
                result = manager.fill(order.request_id, execution_id=execution_id, quantity=quantity,
                                      price=price, cumulative_quantity=cumulative_quantity)
                if result.trade_status == 'filled' and not result.needs_reconcile:
                    manager.mark_reconciled(result.request_id)
            except ValueError as exc:
                error = exc
            finally:
                self._settle(code)
                executions = tuple(e for e in manager.active.executions if e not in previous)
                await self._save('execution', order.request_id,
                                 _encode({'execution_id': execution_id, 'quantity': quantity,
                                          'price': price, 'cumulative_quantity': cumulative_quantity}),
                                 executions=executions)
        if error:
            if manager.active.needs_reconcile or manager.active.status == 'unknown':
                await self.reconcile_order(code)
            raise error

    async def on_order_event(self, event):
        async with self._lock:
            self._ready()
            if event.account != self.account:
                return False
            manager = self.stocks.get(event.code)
            if manager is None:
                self.halted = True
                await self._save('external_order')
                return False
            order = manager.active
            previous = order.executions if order else ()
            was_suspended = manager.suspended
            error = None
            handled = False
            try:
                handled = manager.on_order_event(event)
                if (manager.active and manager.active.trade_status == 'filled'
                        and not manager.active.needs_reconcile and manager.active.status != 'unknown'):
                    manager.mark_reconciled(manager.active.request_id)
            except ValueError as exc:
                error = exc
            finally:
                if manager.suspended and not was_suspended:
                    # 새로 정지된 종목만 계좌를 정지한다. 이미 정지된 종목은 resume이 따로 다시 대조한다(R5).
                    self.halted = True
                if manager.active:
                    self._settle(event.code)
                executions = tuple(e for e in manager.active.executions if e not in previous) if manager.active else ()
                await self._save('order_event', order.request_id if order else '',
                                 {'event': event.model_dump(mode='json')}, executions)
        if (manager.active and (manager.active.needs_reconcile or manager.active.status == 'unknown' or manager.active.cancel_status == 'rejected')
                and manager.active.request_id not in self._inflight):
            await self.reconcile_order(event.code)
        if error:
            raise error
        return handled

    async def reconcile_order(self, code, *, snapshot: OrderSnapshot | None = None,
                              charges: Decimal | None = None):
        """조회 성공만으로 종료하지 않는다. 누적 수량·대금·취소 근거를 검증한다.

        charges는 해당 원주문의 누적 수수료+세금 확정액이며 증가분만 차감한다.
        원시 실시간 fee/tax가 누적인지 단위인지 추정해 합산하지 않는다.
        """
        async with self._lock:
            self._ready()
            manager = self.stocks[code]
            order = manager.active
            if order is None or order.request_id in self._inflight:
                raise ValueError('대조 대상이 없거나 응답 대기 중입니다')
            key = order.request_id
        if snapshot is None:
            try:
                snapshot = await asyncio.wait_for(self.fetch(code, order), timeout=self.fetch_timeout)
            except (OSError, TimeoutError, ValueError, ArithmeticError, KiwoomTRRequestError):
                # 조회 실패(TR 오류 응답)와 금액 해석 실패(Decimal('')의 InvalidOperation)도 "근거 없음"이다.
                # 주문은 이미 기록됐으므로 호출부를 예외로 끝내지 않고 unknown으로 두고 다시 대조한다(리뷰 L2).
                snapshot = None
            except BaseException:
                # 조회 취소/예상 밖 파서 오류도 미해결 사실을 영속화하고 전달한다.
                async with self._lock:
                    if manager.active and manager.active.request_id == key:
                        manager.mark_unknown(key, cancel=order.cancel_pending)
                        await self._save('reconciliation_interrupted', key)
                raise
        async with self._lock:
            self._ready()
            if manager.active is None or manager.active.request_id != key:
                raise ValueError('대조 도중 활성 주문이 변경되었습니다')
            meta = self.meta[key]
            previous = manager.active.executions
            old_charges = Decimal(meta['charges'])
            if charges is not None:
                _money(charges)
                if charges < old_charges:
                    raise ValueError('누적 비용은 역행할 수 없습니다')
            rest = ()
            try:
                if snapshot is None:
                    manager.mark_unknown(key, cancel=order.cancel_pending)
                else:
                    if manager.active.order_id is None:
                        manager.accept_order(key, snapshot.order_id)
                    manager.reconcile(key, snapshot)
                    rest = self._rest_executions(key, manager.active, snapshot)
                    # 잔량이 남고 취소 결과 증거가 없으면 취소의 불명 상태는 유지한다.
                    if (manager.active.remaining_quantity > 0
                            and manager.active.cancel_pending):
                        manager.mark_unknown(key, cancel=True)
                    if charges is not None:
                        self.cash -= charges - old_charges
                        meta['charges'] = str(charges)
            except ValueError:
                manager.mark_unknown(key, cancel=order.cancel_pending)
            self._settle(code)
            unresolved = manager.active.unresolved
            # 끝나지 않은 주문은 해소 여부와 관계없이 다음 대조 시각을 남긴다. pulse가 계좌 미체결에 없는
            # 주문을 매 주기 대조해 주문일지가 쌓이지 않게 한다(리뷰 2026-12-05 P3, reconcile_due).
            pending = unresolved or not manager.active.is_finished
            # 리뷰 2026-12-06 Q3: 체결 통보를 놓친 주문이 첫 대조에서 안 풀리면 그 종목은 다음 대조까지 청산 판단을
            # 못 한다. 처음에는 짧게(5 → 10 → 20초) 다시 보고, 그래도 안 풀리면 retry_after 간격을 지킨다.
            retries = meta.get('retries', 0)
            wait = min(self.retry_after, QUICK_RETRY_SECONDS * 2 ** min(retries, 4)) if self.retry_after else None
            meta['next_query'] = time.time() + wait if pending and wait else None
            meta['retries'] = retries + 1
            executions = tuple(e for e in manager.active.executions if e not in previous) + rest
            await self._save('reconciliation', key,
                             _encode({'pending': unresolved,
                                      'snapshot': asdict(snapshot) if snapshot else None,
                                      'charges': charges}), executions)
            return not unresolved

    def reconcile_due(self, code) -> bool:
        """이 종목의 진행 주문을 지금 다시 대조해도 되는가. 직전 대조가 남긴 next_query(5 → 10 → 20초 → retry_after)가 지나야 True."""
        order = self.stocks[code].active
        next_query = self.meta.get(order.request_id, {}).get('next_query') if order else None
        return next_query is None or time.time() >= next_query

    def _rest_executions(self, key, order, snapshot):
        """TR 대조로만 확인한 체결을 주문체결 행으로 만든다(체결식별자 'rest-<번호>', 누적수량 None).

        reconcile은 누적 수량·금액만 반영하므로, 실시간 통보가 없으면 체결 행이 남지 않았다.
        실시간 체결번호와 TR 체결번호가 같은 체계인지 확인하지 못해 접두사로 기본키 충돌을 막는다.
        실시간으로 이미 받은 번호는 건너뛰지만, 번호 체계가 다르면 같은 체결이 rest-행과 실시간 행으로
        두 번 남을 수 있다. 조회 때는 source로 구분한다(docs/modules/08-orders.md).
        이미 저장한 번호는 meta['rest_executions']에 남겨 다음 대조에서 다시 넣지 않는다.
        저장이 실패해도 되돌리지 않는다: 커밋 여부를 알 수 없어 재삽입 충돌보다 행 누락을 택한다.
        """
        stored = self.meta[key].get('rest_executions', [])
        known = {execution[0] for execution in order.executions}
        new = [(number, quantity, price) for number, quantity, price in snapshot.executions
               if number not in known and number not in stored]
        if new:
            self.meta[key]['rest_executions'] = stored + [number for number, _, _ in new]
        return tuple((f'rest-{number}', quantity, price, None) for number, quantity, price in new)

    def get_order(self, request_id: str | None) -> Order | None:
        """계좌의 현재 주문과 종료 이력을 내부 ID로 찾는다. 반환값은 불변 스냅샷이다."""
        for manager in self.stocks.values():
            order = manager.get_order(request_id)
            if order is not None:
                return order
        return None

    def pending_reconciliations(self) -> list[Order]:
        return [m.active for m in self.stocks.values() if m.active and m.active.needs_check]

    async def check_pending_orders(self, *, max_wait: float | None = None, now: float | None = None):
        """불명확 주문만 대조한다. max_wait 지정 시 접수/취소 확정 지연도 검사한다.

        전송 중인 요청은 전송 계층의 타임아웃에 맡긴다. 잠금 밖에서 조회하므로
        정상 체결 이벤트를 막지 않는다. 재전송·자동 재개는 하지 않는다.
        """
        if max_wait is not None and (isinstance(max_wait, bool) or not math.isfinite(max_wait) or max_wait <= 0):
            raise ValueError('미확정 대기시간은 양수 또는 None이어야 합니다')
        now = time.time() if now is None else now
        async with self._lock:
            self._ready()
            targets = []
            pending_ids = {order.request_id for order in self.pending_reconciliations()}
            for code, manager in self.stocks.items():
                order = manager.active
                if order is None or order.is_finished or order.request_id in self._inflight:
                    continue
                waiting_cancel = order.cancel_pending
                started = order.cancel_requested_at if waiting_cancel else order.requested_at
                expired = (max_wait is not None and (waiting_cancel or order.status == 'requested')
                           and (started is None or now >= started + max_wait))
                next_query = self.meta[order.request_id].get('next_query')
                due = max_wait is None or next_query is None or now >= next_query
                if (order.request_id in pending_ids or expired) and due:
                    manager.mark_unknown(order.request_id, cancel=waiting_cancel)
                    targets.append((code, order.request_id))
            if targets:
                # 조회가 시작되기 전에 신규 매수 차단 사실부터 영속화한다.
                await self._save('pending_check')
        for code, key in targets:
            current = self.stocks[code].active
            if current and current.request_id == key:
                await self.reconcile_order(code)
        return self.pending_reconciliations()

    async def tick(self, *, now: float | None = None):
        """호출자가 주기적으로 실행한다. retry_after가 있을 때만 결과 불명 주문을 다시 대조한다."""
        if self.retry_after is not None:
            await self.check_pending_orders(max_wait=self.retry_after, now=now)

    def _costs(self, order, average):
        """추정 비용(주문결과_보기·[계좌] 줄의 실현손익에서 뺀다). 매수: 체결금액 × 수수료.

        매도: 체결금액 × (수수료 + 세금) + 그 수량을 살 때 낸 수수료(직전 평균단가 × 수량 × 수수료).
        비율로 계산한 값이라 증권사가 실제로 뗀 금액(원 단위 절사 등)과 조금 다를 수 있다.
        """
        costs = order.filled_amount * self.fee_ratio
        if order.side == 'sell':
            costs += (order.filled_amount * self.tax_ratio
                      + Decimal(average or 0) * order.filled_quantity * self.fee_ratio)
        return costs

    def realized_today(self):
        """오늘 매도 체결의 추정 실현손익과 익절·손절 주문 수를 (손익, 익절, 손절)로 돌려준다.

        장부의 종료 이력과 진행 중 주문(부분 체결 포함)으로 계산해 TR 조회를 더 하지 않는다. open()이 전날
        이력을 버리므로 남은 매도는 모두 오늘 것이다. 손익 = 체결금액 − 주문 직전 평균단가 × 체결수량 − 추정 비용.
        이 프로그램이 내지 않은 매도(HTS 수동 주문)는 장부에 없어 빠진다. 손익이 0 이하면 손절로 센다.
        """
        total, wins, losses = Decimal(0), 0, 0
        for manager in self.stocks.values():
            for order in (*manager.history, *([manager.active] if manager.active else [])):
                if order.side != 'sell' or not order.filled_quantity:
                    continue
                average = Decimal(self.meta.get(order.request_id, {}).get('average_price') or 0)
                profit = order.filled_amount - average * order.filled_quantity - self._costs(order, average)
                total += profit
                wins += profit > 0
                losses += profit <= 0
        return total, wins, losses

    async def clear_order(self, code):
        async with self._lock:
            self._ready()
            manager = self.stocks[code]
            if manager.active is None or manager.active.request_id in self._inflight:
                raise ValueError('종료 대상이 없거나 응답 대기 중입니다')
            result = manager.clear_order(manager.active.request_id)
            # 종료 주문은 다음 날 장부 스냅샷에서 사라지므로 최종 결과를 주문일지에 남긴다(주문결과_보기).
            average = self.meta.get(result.request_id, {}).get('average_price')
            costs = self._costs(result, average)
            await self._save('closed', result.request_id,
                             {'order': _encode(asdict(result)), 'average_price': average, 'costs': str(costs)})
            return result

    async def disconnect(self):
        async with self._lock:
            self._ready()
            self.halted = True
            for manager in self.stocks.values():
                manager.disconnect()
            await self._save('disconnected')
