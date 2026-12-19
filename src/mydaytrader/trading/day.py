"""하루 자동매매의 장중 판단과 주문(TradingDay).

mytrader 명령(trading.app)이 계좌 잠금·주문 장부를 연 뒤 이 객체를 만들고,
하루 일정(trading.schedule.run_day)이 prepare → observe → pulse(반복) → liquidate → verify 순으로 부른다."""

import asyncio
from collections import defaultdict
from dataclasses import asdict, replace
import json
from datetime import datetime, timedelta
from decimal import Decimal
import logging
from time import monotonic
from uuid import uuid4

from ..time_utils import CLOSING_AUCTION_START, ENTRY_END, ENTRY_START, KST, MARKET_CLOSE, MARKET_OPEN
from .intraday import FLAG_RULES, IntradayBars
from .order_management import stock_label, trade_log
from mybrokers.brokerrealtimeevents import SessionState
from mybrokers.brokers.kiwoom.realtime import RealtimeSession
from mybrokers.brokers.kiwoom.realtimeevents import BalanceEvent, MarketTimeEvent, OrderEvent, TradeEvent
from mybrokers.brokers.kiwoom.trs_account_orders import KT00007
from mybrokers.brokers.kiwoom.trs_info import KA10001
from mybrokers.brokers.kiwoom.trs_order import KT10003
from .stock_management import Stock, same_position
from ..strategy.regime_cross_strategy import (ENTRY_CONDITIONS, ENTRY_STRATEGY_INFO, EXIT_FLAGS, EXIT_STRATEGY_INFO,
                                              STOP_LOSS_RATIO, TRAILING_STOP_RATIO, EntryStrategy, ExitSignalEvaluator,
                                              ExitStrategy, Position,
                                              break_even_price,
                                              protective_exit_reasons, strategy_exit_signal)
from ..strategy.regime_cross_strategy import entry_signal as entry_conditions_met  # 같은 이름의 메서드와 구분
from ..strategy.settings import STRATEGY_SETTINGS
from ..strategy.stock_selection import ENTRY_BY_SELECTION, SELECTION_CRITERIA, RiskManager, write_json
from .account import rows
from .budget import COST_MARGIN, buy_quantity, watch_list
from .preparation import SELECT_DIR, load_stage_stocks, save_stage_stocks

# 루트 logging.* 대신 모듈 logger를 쓴다(11단계). 문구·수준은 그대로이고 logger 이름만 모듈 경로가 된다.
# 출력 형식은 실행하는 쪽의 로그 설정을 따른다(mytrader는 trading.app.main의 basicConfig, WARNING 이상).
logger = logging.getLogger(__name__)


# VI(변동성완화장치) 통지를 받은 뒤 신규 매수를 쉬는 시간(초). VI는 보통 2분 단일가로 진행된다.
# 키움 VI 상태값(9068)의 의미는 명세로 확인하지 못해 해석하지 않고, 통지 수신 자체를 위험 신호로 본다.
# 장중 화면 출력 종류: market=[시세](주문 요청이 들어간 종목만), order=[주문요청]·[주문근거]·[주문결과]·[취소요청]·[취소근거]·[취소결과]·[체결]·[보유],
# account=[체결통보]·[잔고]·[계좌]. mytrader --show로 고르며 기본은 전부 출력한다.
# --no-log를 주지 않으면 [시세]를 뺀 줄이 --show와 관계없이 로그 파일(runtime/mytrader/)에 남는다(order_management.trade_log).
SHOW_CHOICES = ("market", "order", "account")
VI_COOLDOWN_SECONDS = 180
# 받은 지 이 시간(초)을 넘은 시세로는 판단하지 않는다. 모의서버는 REST 요청 간격이 1초라 계좌 조회(TR 3개)만
# 3초가 걸려, 3초 한도에서는 주기 초반 틱이 판단 때 이미 낡아 버려졌다(리뷰 2026-12-05 P2). 실전은 그대로 3초다.
STALE_SECONDS = {"real": 3, "mock": 6}
EXTERNAL_CHECK_INTERVAL = 30  # 외부 취소 결과 KT00007 조회 간격(초)(리뷰 R7)
EXTERNAL_CHECK_WARN = 10  # 이 횟수만큼 조회해도 확정되지 않으면 수동 처리를 안내한다
# 당일 기준가가 후보 기준 종가와 이 비율 이상 다르면 당일 권리락 등으로 보고 진입하지 않는다.
BASE_PRICE_TOLERANCE = Decimal("0.01")


def order_codes(view):
    """계좌 미체결 주문의 종목코드 집합. 키움 응답의 'A' 접두사는 뗀다."""
    return {r.종목코드.removeprefix("A") for r in view.orders.values()}


def stop_levels(entry_price, peak):
    """매도 기록에 남기는 손절가와 트레일링 가격(비율은 strategy.toml [exit], 현재 -3%·고점 -2%).

    트레일링은 고점이 진입가보다 오른 뒤에만 적용하므로(protective_exit_reasons) 그 전에는 None이다.
    판단은 protective_exit_reasons가 하고, 이 값은 주문일지에 남기는 참고 기록이다.
    """
    return {"stop_price": entry_price * STOP_LOSS_RATIO,
            "trailing_price": peak * TRAILING_STOP_RATIO if peak > entry_price else None}


def basis(candidate=None, entries=(), exits=()):
    """주문일지 decision["basis"]에 남기는 판단 기준(기법 이름·조건·파라미터) 설명.

    실제로 관측한 값(지표 값·분봉 신호·가격)은 decision의 candidate·signals 등 다른 키에 있다.
    이 사전은 "어떤 규칙으로" 판단했는지만 담는다. 분봉 계산기가 만들지 않는 신호는 항상 미충족이다.
    """
    result = {}
    if candidate is not None:
        result["selection"] = {key: SELECTION_CRITERIA[key]
                               for key in ("regime", "common", *candidate.strategies)}
    if entries:
        result["entry"] = {name: {"name": name, "conditions": {
            flag: FLAG_RULES.get(flag, "분봉 계산기에서 계산하지 않음(항상 미충족)")
            for flag in ENTRY_CONDITIONS[name]}} for name in entries}
    if exits:
        result["exit"] = {name: {"name": name, "rule": EXIT_STRATEGY_INFO[name],
                                 **({"signal": FLAG_RULES[EXIT_FLAGS[name]]} if name in EXIT_FLAGS else {})}
                          for name in exits}
    # 위 사전은 전략 이름만 한글이고 나머지 키·분봉 신호 이름은 영문이라 DB를 직접 보는 사람이 읽기 어렵다.
    # 같은 내용을 한글 문장으로도 남긴다.
    summary = []
    if candidate is not None:
        periods = STRATEGY_SETTINGS["selection"]  # 이름의 숫자(MA20·20일)는 선정에 쓴 일봉 기간이다
        values = {"종가": candidate.close, f"MA{periods['ma_short']}": candidate.ma_short,
                  f"{periods['range_window']}일 고가": candidate.range_high,
                  f"{periods['range_window']}일 저가": candidate.range_low, **candidate.selection_values}
        summary.append(f"[종목 선정] {candidate.regime} 장세, 우선순위 {candidate.priority}위. "
                       + " / ".join(f"{s}: {SELECTION_CRITERIA[s]}" for s in candidate.strategies)
                       + " 조건 통과. 선정 시 지표값: "
                       + ", ".join(f"{k}={v:,.2f}" if isinstance(v, float) else f"{k}={v}"
                                   for k, v in values.items()))
    for name in entries:
        summary.append(f"[매수 판단] {name}({ENTRY_STRATEGY_INFO[name]}). "
                       "충족한 분봉 조건: " + " 그리고 ".join(
                           f"{flag}({result['entry'][name]['conditions'][flag]})"
                           for flag in ENTRY_CONDITIONS[name]))
    for name in exits:
        info = result["exit"][name]
        summary.append(f"[매도 판단] {info['name']}: {info['rule']}"
                       + (f" (신호 계산식: {info['signal']})" if "signal" in info else ""))
    result["summary"] = summary
    return result


class TradingDay:
    # [계좌] 전체 내역을 남기는 간격(분). mytrader는 settings.toml trading.account_report_minutes 값으로 바꾼다(trading.app.execute).
    account_report_minutes = 1
    # (매수·매도 수수료율, 매도 세율). 손절·트레일링·익절의 본전가 계산에 쓴다. mytrader는 settings.toml 값으로 바꾼다
    # (trading.app.cost_ratios). (0, 0)이면 본전가가 매입 평균가와 같다.
    cost_ratios = (0.0, 0.0)

    def __init__(self, args, oauth, broker, manager, uri, directory, *, now=lambda: datetime.now(KST),
                 show=SHOW_CHOICES):
        self.now = now
        self.show = set(show)  # 화면에 출력할 장중 사건 종류(SHOW_CHOICES 중 일부)
        self.args, self.oauth, self.broker, self.manager = args, oauth, broker, manager
        self.uri, self.directory = uri, directory
        self.path = directory / "day.json"
        self.state = (json.loads(self.path.read_text(encoding="utf8")) if self.path.exists()
                      else {"positions": {}, "external_cancels": {}})
        self.candidates, self.updated, self.ceilings = {}, {}, {}
        # 후보 종목코드 → 종목명·시장상태·매수/매도 전략을 채운 Stock. prepare가 단계 결과(5·6단계)에서 받는다.
        self.stock_info = {}
        self.bars = defaultdict(IntradayBars)
        self.skip_reported = set()  # report_skip이 이미 출력한 (종목, 이유, 분)
        self.session = self.task = self.risk = None
        self.events = asyncio.Queue(maxsize=2000)
        self.warned_external = set()
        self.warned_over_limit = False  # 보유·주문 종목 한도 초과 경고를 하루 한 번만 남긴다
        self.generation = None
        self.synced = False
        self.suspended_report = []  # 마지막으로 알린 정지 종목 목록(R5)
        self.external_checks = {}  # 외부 취소 주문번호 → (다음 조회 시각, 조회 횟수)(R7)
        self.account_errors = 0  # 마지막으로 확인한 계좌 통지 해석 실패 수(R13)
        self.account_reported = None  # 마지막으로 [계좌] 내역을 남긴 시각(분 단위로 자른 값)
        self.last_view = None  # 마지막 계좌 조회 결과. 텔레그램 '계좌'·'현황' 응답이 추가 조회 없이 쓴다

    def save(self):
        write_json(self.path, self.state)

    async def prepare(self):
        path = self.directory / "candidates.json"
        if self.now().time() >= MARKET_OPEN:
            # 장중 수동 시작에서는 후보 수집보다 먼저 중단 중 체결과 계좌를 확인한다.
            # 09:05 직전에 시작한 경우에도 실제 계좌 조회가 끝난 시각으로 예산을 판단한다.
            await self.reconcile_active_orders()
            view = await self.broker.view()
            self.record_opening_budget(view)
        if self.args.only:
            # --only: 앞 단계를 실행하지 않고 uv run account(6단계)가 저장한 파일로 매매한다.
            staged = SELECT_DIR / self.args.day.isoformat() / "account.json"
            print(f"6단계(account)가 저장한 후보를 읽습니다: {staged}", flush=True)
            self.batch, stocks = load_stage_stocks(staged)
        elif path.exists():
            # 같은 날 재실행(장애 복구)은 장중에 2~6단계를 다시 돌리지 않고 아래에서 저장한 결과로 이어 간다.
            print("당일 저장 후보를 복구합니다.", flush=True)
            self.batch, stocks = load_stage_stocks(path)
        else:
            # stages가 trading.app → 이 모듈을 import하므로 맨 위에서 가져오면 순환 import가 된다.
            from ..stages import run_until
            print("2~6단계(지표 계산 → 시장동향 → 종목선정 → 종목정보 → 계좌)를 실행해 오늘의 후보를 준비합니다.", flush=True)
            # 이미 인증한 접속(broker)을 넘겨 토큰을 새로 받지 않는다. 결과는 파일을 거치지 않고 그대로 받는다.
            self.batch, stocks = await run_until("account", self.args.day, broker=self.broker)
            save_stage_stocks(path, self.batch, stocks)
        if (self.batch.as_of, self.batch.trading_date) != (self.args.as_of, self.args.day):
            raise ValueError("저장 후보의 거래일·기준일 불일치")
        self.candidates = {c.stock_code: c for c in sorted(self.batch.candidates, key=lambda c: c.priority)}
        # 6단계가 채운 보유 수량·평균단가는 저장 시점 값이라 쓰지 않는다. 그대로 장부에 넣으면 그 뒤에 판 종목이
        # 보유 중으로 등록된다. 수량은 recover가 방금 조회한 계좌 값으로 다시 채운다.
        self.stock_info = {s.stock_code: replace(s, quantity=0, average_price=Decimal(0), highest_price=Decimal(0))
                           for s in stocks}
        # 개장 전부터 계좌 통지와 0s 장상태 기록을 받도록 종목 없이 세션을 먼저 연다.
        if self.now().time() < MARKET_OPEN:
            self.start_session(())

    def start_session(self, codes):
        self.bars.clear()
        self.updated.clear()
        self.session = RealtimeSession(oauth=self.oauth,
            stock_codes=codes, on_market=self.market, on_order=self.enqueue, on_balance=self.enqueue,
            stale_after=STALE_SECONDS[self.args.environment])
        self.task = asyncio.create_task(self.session.run())

    def record_opening_budget(self, view):
        """당일 시작 예산을 한 번만 기록한다(day.json). 이미 있으면(같은 날 재실행) 그대로 쓴다.

        09:00~09:05 첫 조회는 주문가능금액을 쓴다. 09:05 이후 첫 조회(늦은 시작, 기록 전 중단 뒤 재시작)는
        이미 매수한 금액이 주문가능금액에서 빠져 있을 수 있어 추정예탁자산(현금 + 보유 평가액)을 쓴다.
        전에는 이 경우 기록하지 않아 그날 매수가 전부 막혔다(2026-12-07 사용자 결정으로 변경).
        shortcut: 평가손익·전일 이월 보유만큼 실제 장 시작 금액과 다르고, 일일 손실 차단(-5%)도 이 시각
        평가액부터 다시 센다. 정확한 값이 필요하면 장 시작 금액을 DB 장부에 남겨 복구한다.
        """
        if "opening_cash" in self.state or self.now().time() < MARKET_OPEN:
            return
        late = self.now().time() >= ENTRY_START
        self.state.update(opening_cash=str(view.equity if late else view.cash), opening_equity=str(view.equity))
        self.save()
        if late:
            logger.warning("09:00~09:05 시작 예산 기록이 없어 현재 추정예탁자산 %s원을 시작 예산으로 씁니다.",
                           f"{view.equity:,}")

    async def reconcile_active_orders(self, codes=None):
        """중단 중 체결·취소는 조회로 확인하고, 종료 근거가 있는 주문만 정리한다. codes가 있으면 그 종목만."""
        for code, m in list(self.manager.stocks.items()):
            if m.active and (codes is None or code in codes):
                if not m.active.is_finished:
                    await self.manager.reconcile_order(code)
                if m.active.is_finished:
                    await self.manager.clear_order(code)

    def ledger_differs(self, view):
        """장부에 없는 계좌 보유가 있거나, 주문 없는 종목의 장부 수량이 계좌와 다르면 True.

        주문이 진행 중인 종목은 체결 통보가 늦을 수 있어 수량을 비교하지 않는다.
        pulse에서는 신규 매수를 막고, liquidate에서는 장부를 정지해 다시 대조하게 한다.
        """
        return (any(c not in self.manager.stocks for c in view.holdings)
                or any(not m.active and m.stock.quantity !=
                       (view.holdings[c].보유수량 if c in view.holdings else 0)
                       for c, m in self.manager.stocks.items()))

    async def recover(self, view):
        # REST 대조 뒤 장부가 일치할 때만 주문을 다시 허용한다.
        await self.reconcile_active_orders()
        # 후보는 prepare가 채운 Stock(종목명·시장상태·전략)을 쓰고, 보유 중이면 계좌 수량·평균단가를 덧붙인다
        # (account 단계와 같은 방식). 후보가 아닌 보유 종목과 준비를 못 한 날은 종목코드와 계좌 응답의 종목명만 있는 Stock이다.
        incoming = [replace(self.stock_info.get(code) or Stock(code, stock_name=r.종목명), quantity=r.보유수량,
                            average_price=Decimal(r.평균매입가), highest_price=Decimal(r.평균매입가))
                    for code, r in view.holdings.items()]
        incoming.extend(self.stock_info.get(code) or Stock(code)
                        for code in self.candidates if code not in view.holdings)
        confirmed = set()
        if self.manager.entries_closed:
            # 외부 주문이 바꾼 잔고는 미체결·취소 근거를 확인하고 동일 잔고를 재조회한다.
            blocked = order_codes(view) | {r["code"] for r in self.state["external_cancels"].values()}
            changed = {code for code, m in self.manager.stocks.items() if not m.active
                       and code not in blocked and not same_position(
                           m.stock.quantity, m.stock.average_price,
                           *((view.holdings[code].보유수량, view.holdings[code].평균매입가)
                             if code in view.holdings else (0, 0)))}
            if changed:
                second = await self.broker.view()
                if second.holdings != view.holdings or second.orders != view.orders:
                    raise ValueError("외부 체결 후 계좌 재조회 필요")
                incoming.extend(Stock(code) for code in changed if code not in view.holdings)
                confirmed = changed
        await self.manager.include_stocks(incoming, confirmed_external=confirmed)
        reserved = self.manager.cash - self.manager.available_cash
        await self.report_suspended(await self.manager.resume(cash=view.cash + reserved,
                                                              positions=self.positions(view)))
        self.synced = True

    def positions(self, view):
        return {code: ((view.holdings[code].보유수량, Decimal(view.holdings[code].평균매입가))
                       if code in view.holdings else (0, Decimal(0)))
                for code in self.manager.stocks}

    async def retry_suspended(self, view):
        """대조에 실패해 정지된 종목만 다시 대조한다. 다른 종목은 계속 매매한다(리뷰 R5)."""
        codes = [code for code, m in self.manager.stocks.items() if m.suspended]
        if not codes:
            return
        await self.reconcile_active_orders(codes)
        await self.report_suspended(await self.manager.resume(cash=view.cash, positions=self.positions(view)))

    async def report_suspended(self, codes):
        # 같은 목록은 한 번만 알린다. 매 주기 다시 대조하므로 바뀔 때만 출력한다.
        if codes and codes != self.suspended_report:
            logger.error("대조 미해결로 정지한 종목: %s. 이 종목은 주문하지 않고 계좌 전체 신규 매수를 막습니다. "
                         "다른 종목의 매도는 계속합니다.", ", ".join(codes))
        self.suspended_report = codes

    def subscription_plan(self, view):
        """확인된 당일 매도 체결 후 잔고가 비면 같은 후보를 다시 채우지 않는다."""
        required = [*view.holdings, *(r.종목코드.removeprefix("A") for r in view.orders.values())]
        completed = set()
        for code, ledger in self.manager.stocks.items():
            if ledger.active or ledger.stock.quantity:
                required.append(code)
            elif any(order.side == "sell" and order.filled_quantity
                     and datetime.fromtimestamp(order.requested_at, KST).date() == self.args.day
                     for order in reversed(ledger.history)):
                completed.add(code)
        limit = self.manager.max_trading_stocks
        if len(set(required)) > limit and not self.warned_over_limit:
            self.warned_over_limit = True
            logger.warning("보유·주문 종목이 %d개로 %d종목을 넘습니다. 모두 구독해 청산 판단은 계속하고 신규 매수는 막습니다.",
                           len(set(required)), limit)
        return watch_list(required, (code for code in self.candidates if code not in completed), limit)

    async def observe(self):
        view = await self.broker.view()
        codes = self.subscription_plan(view)
        self.record_opening_budget(view)
        if "opening_cash" in self.state:
            self.risk = RiskManager(self.args.day, float(self.state["opening_equity"]),
                                    state_path=self.directory / "risk.json")
        if self.task is None or self.task.done():
            await self.stop_session()
            self.start_session(codes)
        else:
            if self.session.status().state != SessionState.RUNNING:
                raise RuntimeError("개장 전 세션의 등록 확인 대기")
            await self.sync_watch(codes)

    async def sync_watch(self, codes):
        # 기존 종목 해지 ACK가 성공한 뒤에만 새 종목을 등록한다.
        for code in self.session.subscribed_codes:
            if code not in codes:
                await self.session.unsubscribe_stock(code)
                self.bars.pop(code, None)
                self.updated.pop(code, None)
        registered = set(self.session.subscribed_codes)
        for code in codes:
            if code not in registered:
                await self.session.subscribe_stock(code)

    async def enqueue(self, event):
        self.events.put_nowait(event)

    def market_is_open(self, now):
        """정규장 매매를 해도 되는지 설정 시각(MARKET_OPEN~CLOSING_AUCTION_START)만으로 판단한다.

        영업일 여부는 시작할 때 app.validate가 XKRX 달력으로 이미 확인했다.
        0s 장운영 통지는 판단에 쓰지 않는다. 2026-12-08에 09:00 이후 NXT 통지(R)가 KRX 개장(3)을
        덮어써 종일 닫힘으로 판단했고, 그 동안 진입뿐 아니라 손절·청산 판단도 멈췄기 때문이다.
        주의: 개장 지연일(수능일·연초 첫 거래일)은 알지 못한다. 그날은 settings.toml 시각을 바꾼다.
        """
        return MARKET_OPEN <= now.time() < CLOSING_AUCTION_START

    async def market(self, event):
        if isinstance(event, MarketTimeEvent):
            # 진단용 기록만 한다. 장 열림 판단(market_is_open)에는 쓰지 않는다.
            trade_log(f"[장상태] 0s {event.market_state} {event.exchange_time or ''}")
        if isinstance(event, TradeEvent):
            ledger = self.manager.stocks.get(event.code)
            # 구독 종목(최대 수십 개) 틱을 모두 찍으면 주문 줄이 묻혀, 오늘 주문 요청이 들어간 종목만 찍는다
            # (진행 중 주문 또는 오늘 주문 이력). 나머지 구독 종목은 [계좌]의 "시세 구독" 줄로 확인한다.
            if "market" in self.show and ledger and (ledger.active or ledger.history):
                print(f"[시세] {event.code} {event.price:,}원 {event.volume:+,}주 {event.exchange_time or ''}", flush=True)
            if event.code in self.candidates:
                bars = self.bars[event.code]
                if bars.update(event, self.candidates[event.code]):
                    self.updated[event.code] = event
            elif event.code in self.manager.stocks:
                # 후보 밖 보유(전일 이월 등)는 분봉 없이 보호성 청산만 평가한다.
                self.updated[event.code] = event

    async def drain(self):
        # 현재 대기량만 비워 장중 통지가 이어져도 시각 제어에 실행권을 돌려준다.
        for _ in range(self.events.qsize()):
            event = self.events.get_nowait()
            if event.account != self.broker.account:
                # 큐에서 꺼낸 뒤 예외로 끝나면 이 통보도, 남은 처리 순서도 사라졌다(리뷰 L6).
                # 계좌번호 표기가 다를 수 있어 버리지 않고 장부를 정지해 REST로 다시 대조한다.
                logger.error("%s 계좌 번호가 다른 계좌 통보를 받았습니다. 장부를 정지하고 REST로 다시 대조합니다",
                             event.code)
                if self.synced:
                    await self.manager.disconnect()
                    self.synced = False
                continue
            if isinstance(event, OrderEvent):
                trade_log(f"[체결통보] {event.code} 주문 {event.order_id} {event.status} {event.side or ''} "
                          f"단위 {event.unit_quantity}주@{event.unit_price} 누적 {event.cumulative_quantity}주",
                          shown="account" in self.show)
                await self.manager.on_order_event(event)
            elif isinstance(event, BalanceEvent):
                trade_log(f"[잔고] {event.code} 보유 {event.quantity}주(주문가능 {event.available_quantity}) "
                          f"평균 {event.average_price} 현재가 {event.price}", shown="account" in self.show)

    def watch_line(self):
        """[계좌] 줄과 텔레그램 '계좌' 응답 끝에 붙는 한 줄: 응답이 확인된 실시간 시세 구독 종목."""
        codes = self.session.subscribed_codes if self.session else ()
        labels = (stock_label(code, m.stock.stock_name if (m := self.manager.stocks.get(code)) else "") for code in codes)
        return f"시세 구독 {len(codes)}종목: {', '.join(labels)}".rstrip(": ")

    def report_account(self, view):
        """계좌 전체 내역(주문가능금액·추정예탁자산·보유 종목·미체결 주문·시세 구독 종목)을 account_report_minutes분(기본 1)에 한 번 로그로 남긴다.

        pulse·liquidate가 매 주기(1초) 이미 조회한 계좌 결과를 쓰므로 조회를 더 하지 않는다.
        그래서 계좌를 조회하지 않는 09:00 전과 실시간 세션이 끊긴 동안에는 남지 않는다.
        화면 출력은 --show account일 때만 한다.
        """
        self.last_view = view  # 간격과 관계없이 매 주기 최신 값으로 바꾼다
        # 초를 버리고 비교해 간격이 1분이면 전처럼 시:분이 바뀔 때마다 남는다.
        now = self.now().replace(second=0, microsecond=0)
        if self.account_reported and now - self.account_reported < timedelta(minutes=self.account_report_minutes):
            return
        self.account_reported = now
        minute = now.strftime("%H:%M")
        shown = "account" in self.show
        lines = [f"[계좌] {minute} 주문가능 {view.cash:,}원 추정예탁자산 {view.equity:,}원 "
                 f"보유 {len(view.holdings)}종목 미체결 {len(view.orders)}건"]
        # 장부로 계산한 추정값이다(OrderManager.realized_today). 첫 줄에만 [계좌]를 붙여 한 메시지로 읽는다.
        profit, wins, losses = self.manager.realized_today()
        lines.append(f"오늘 실현손익(추정) {profit:+,.0f}원 매도 {wins + losses}건(익절 {wins}/손절 {losses})")
        for code, row in view.holdings.items():
            lines.append(f"보유 {stock_label(code, row.종목명)} {row.보유수량}주(매매가능 {row.매매가능수량}) 평균 {row.평균매입가} "
                         f"현재가 {row.현재가} 평가손익 {row.평가손익} 수익률 {row.수익률}%")
        for number, row in view.orders.items():
            lines.append(f"미체결 {number} {stock_label(row.종목코드.removeprefix('A'), row.종목명)} {row.주문구분} "
                         f"주문 {row.주문수량}주 잔량 {row.미체결수량}주")
        lines.append(self.watch_line())
        # 줄마다 따로 남기면 텔레그램 전송 스레드가 첫 줄만 먼저 보내 메시지가 갈린다. 기록 1건으로 남긴다.
        trade_log("\n".join(lines), shown=shown)

    def account_reply(self):
        """텔레그램 '계좌' 응답: 보유 종목(수량·평단가·평가액)과 총 평가금, 시세 구독 종목.

        마지막 계좌 조회 결과(last_view, 장중 약 1초마다 갱신)를 쓰고 TR 조회를 더 하지 않는다.
        평가액은 현재가 × 보유수량, 총 평가금은 예수금을 포함한 키움 추정예탁자산이다([계좌] 줄·손실 한도와 같은 값).
        """
        view = self.last_view
        if view is None:
            return "[계좌] 아직 계좌를 조회하지 않았습니다(09:00 이후 조회)."
        lines = [f"[계좌] 보유 {len(view.holdings)}종목"]
        for code, row in view.holdings.items():
            value = row.현재가 * row.보유수량
            lines.append(f"{stock_label(code, row.종목명)} {row.보유수량:,}주 평단 {row.평균매입가:,}원 평가액 {value:,}원")
        lines.append(f"총 평가금 {view.equity:,}원")
        lines.append(self.watch_line())
        return "\n".join(lines)

    def status_reply(self):
        """텔레그램 '현황' 응답: 거래건수·익절·손절·보유, 오늘 실현손익, 오늘 손실 한도(현재/총).

        거래건수는 장부에서 오늘 체결이 있는 주문 수(매수+매도), 익절·손절·실현손익은 [계좌] 줄과 같은 추정값이다
        (OrderManager.realized_today). 손실 한도의 '현재'는 추정예탁자산 − 시작 평가액, '총'은 매수가 차단되는
        금액(시작 평가액 × (daily_loss_ratio − 1))이다. RiskManager.allow_buy와 같은 기준이다.
        """
        view = self.last_view
        if view is None:
            return "[현황] 아직 계좌를 조회하지 않았습니다(09:00 이후 조회)."
        trades = sum(bool(order.filled_quantity) for m in self.manager.stocks.values()
                     for order in (*m.history, *([m.active] if m.active else [])))
        profit, wins, losses = self.manager.realized_today()
        lines = [f"[현황] 거래 {trades}건 익절 {wins}건 손절 {losses}건 보유 {len(view.holdings)}종목",
                 f"오늘 실현손익(추정) {profit:+,.0f}원"]
        if "opening_equity" in self.state:
            opening = Decimal(self.state["opening_equity"])
            limit = opening * (Decimal(str(STRATEGY_SETTINGS["entry"]["daily_loss_ratio"])) - 1)
            lines.append(f"오늘 손실 한도 {view.equity - opening:+,.0f}원 / {limit:,.0f}원"
                         + (" (매수 차단 중)" if self.risk and self.risk.latched else ""))
        else:
            lines.append("오늘 손실 한도 시작 평가액 기록 전")
        return "\n".join(lines)

    async def sync_account(self):
        """실시간 세션 상태에 맞춰 장부를 정지하거나 계좌와 다시 대조한다. 계좌 조회 결과를 돌려준다.

        - 세션이 RUNNING이 아니면 체결 통보를 놓칠 수 있어 장부를 정지하고 None을 돌려준다(이번 주기 중단).
        - 세션 세대(generation)가 바뀌면 끊긴 동안의 통보를 믿을 수 없어 장부를 정지한다.
        - 정지 상태(첫 동기화 전, 세대 변경, 저장 복구 직후)면 계좌 조회 결과로 recover해 주문을 다시 허용한다.
        """
        status = self.session.status()
        if status.state != SessionState.RUNNING:
            if self.synced:
                await self.manager.disconnect()
                self.synced = False
            return None
        if self.synced and status.generation != self.generation:
            await self.manager.disconnect()
            self.synced = False
        if status.account_errors != self.account_errors:
            # 해석하지 못한 계좌 통지가 있으면 그 체결·취소를 장부가 놓쳤을 수 있다.
            # 세션은 유지하고 장부만 정지해 REST로 다시 대조한다(리뷰 R13).
            self.account_errors = status.account_errors
            if self.synced and status.account_errors:
                await self.manager.disconnect()
                self.synced = False
        before = self.manager.cash
        view = await self.broker.view()
        if not self.synced or self.manager.halted:
            await self.recover(view)
            self.generation = status.generation
        elif any(m.suspended for m in self.manager.stocks.values()):
            await self.retry_suspended(view)
        elif not view.orders:
            # 계좌 미체결이 없으면 장부 현금을 계좌 주문가능금액(수수료·세금 반영)으로 맞춘다(B28).
            await self.manager.sync_cash(view.cash, expected=before)
        return view

    async def pulse(self, *, allow_buy):
        # DB 저장 실패 뒤에는 장부가 모든 주문을 막는다. 매 주기 먼저 새 연결로 복구를 시도한다.
        # 복구되면 장부는 정지 상태이므로 아래 sync_account가 계좌를 다시 대조한 뒤 재개한다.
        await self.manager.recover_storage()
        if self.task.done():
            await self.stop_session()
            await self.manager.disconnect()
            self.synced = False
            await self.observe()
            return
        await self.drain()
        view = await self.sync_account()
        if view is None:
            return
        self.report_account(view)
        await self.manager.tick()
        # 호가가 끊긴 종목도 마지막 주문이 끝나면 자리를 반환해야 한다.
        for code, ledger in self.manager.stocks.items():
            if (ledger.active and not ledger.active.is_finished and self.events.empty()
                    and ledger.active.order_id not in view.orders and self.manager.reconcile_due(code)):
                await self.manager.reconcile_order(code)
            if ledger.active and ledger.active.is_finished:
                await self.manager.clear_order(code)
        codes = self.subscription_plan(view)
        await self.sync_watch(codes)
        known = {m.active.order_id for m in self.manager.stocks.values() if m.active}
        external = set(view.orders) - known
        balance_mismatch = self.ledger_differs(view)
        if self.risk:
            # 신호가 없어도 평가액 -5% 차단(latch)은 매 주기 갱신한다. 반환값은 쓰지 않는다.
            self.risk.allow_buy(self.now(), float(view.equity), market_safe=False,
                                funds_ok=False, data_fresh=False)
        # 계좌 단위 신규 매수 차단 조건. 종목별 조건은 entry_signal에서 본다.
        # 사유 이름 목록이다. 비어 있으면 차단 없음. 진단 출력에 그대로 쓴다.
        entry_blocked = [name for name, on in (
            ("매수 시간 전", not allow_buy), ("위험관리 미준비", not self.risk), ("외부 미체결", bool(external)),
            ("잔고 불일치", balance_mismatch), ("장부 매수 차단", self.manager.buy_blocked),
            (f"보유·주문 {self.manager.max_trading_stocks}종목",
             len(set(view.holdings) | order_codes(view)) >= self.manager.max_trading_stocks)) if on]
        for code, event in list(self.updated.items()):
            if self.updated.get(code) is not event:
                continue
            del self.updated[code]
            m = self.manager.stocks.get(code)
            if code not in codes or m is None:
                continue
            if not self.session.is_current(event):
                self.report_skip(code, f"시세가 {STALE_SECONDS[self.args.environment]}초보다 오래됨(판단 주기 지연)")
                continue
            if m.active:
                continue
            snap = self.session.snapshot(code)
            if not snap or not snap.trade_valid or snap.trade != event:
                continue
            now = self.now()
            # 청산은 장이 열린 09:00부터 평가한다(이전에는 09:05부터라 개장 직후 5분간 손절이 없었다).
            # 신규 매수는 entry_signal에서 09:05부터 허용한다. 15시 이후는 liquidate가 전량 청산한다.
            if not MARKET_OPEN <= now.time() < ENTRY_END or not self.market_is_open(now):
                self.report_skip(code, "정규장 시각 밖")
                return
            if m.stock.quantity and code in view.holdings:
                if await self.exit_signal(code, m, event, view, now):
                    return
                continue
            if await self.entry_signal(code, m, event, view, snap, now, blocked=entry_blocked):
                return

    def track_peak(self, record, average_price, price):
        """보유 기록의 고점을 매입 평균가·현재가로 올리고, 바뀌었을 때만 저장한다. 새 고점을 돌려준다."""
        peak = max(record["peak"], average_price, price)
        if peak != record["peak"]:
            record["peak"] = peak
            self.save()
        return peak

    async def exit_signal(self, code, m, event, view, now):
        """보유 종목의 청산 신호를 평가한다. 매도 주문을 보냈으면 True.

        진입 기법 기록이 있는 후보 보유는 분봉 신호와 전략 청산을, 그 밖의 보유(전일 이월 등)는
        분봉 없이 손절·트레일링만 적용한다.
        """
        strategy = self.state["positions"].get(code)
        if code not in self.candidates or not (strategy and strategy.get("name")):
            return await self.protective_exit(code, m, event, view, strategy)
        flags = self.bars[code].latest
        if not flags or flags["price"] != event.price:
            return False
        candidate = self.candidates[code]
        peak = self.track_peak(strategy, float(m.stock.average_price), event.price)
        # 박스권 기준은 후보 선정 때의 전일 20일 고가(상단)·저가(하단)다. 상단을 빠뜨리면 박스권 상단 익절이 항상 거짓이었다(B22).
        # 돌파 기준선은 매수할 때 기록한 값이다. 이 기록이 없는 예전 day.json만 전일 20일 고가를 쓴다.
        # 진입가는 수수료·세금을 넣은 본전가다. 손절·익절·트레일링이 순손익 기준이 된다.
        # 고점이 아직 본전가 아래면 Position 검사(고점 ≥ 진입가)에 맞춰 본전가로 올린다(트레일링은 고점 > 본전가일 때만 작동).
        entry = break_even_price(float(m.stock.average_price), *self.cost_ratios)
        # day.json의 진입 기법 이름은 문자열이다. 2026-12-08 이전에 저장한 영문 이름도 같은 전략으로 읽는다.
        pos = Position(EntryStrategy(strategy["name"]), entry, max(peak, entry),
                       breakout_level=strategy.get("breakout_level", candidate.range_high),
                       support_level=candidate.range_low,
                       range_upper=candidate.range_high)
        sellable = min(m.stock.quantity, view.holdings[code].매매가능수량)
        exit_signal = ExitSignalEvaluator().evaluate(pos, flags, now.time())
        if not (sellable and exit_signal.sell):
            return False
        await self.manager.request_order(code, "sell", sellable, signal_id=uuid4().hex,
            reserve_price=Decimal(event.price), decision={
                "candidate": asdict(candidate), "position": asdict(pos),
                "entry_request_id": self.manager.signals.get(strategy.get("signal_id")),
                "signals": flags, "reasons": exit_signal.reasons,
                **stop_levels(pos.entry_price, peak),
                "basis": basis(candidate, (pos.entry_strategy,), exit_signal.reasons)})
        return True

    def report_skip(self, code, reason):
        """진단용: 후보의 분봉 진입 조건은 참인데 주문하지 않았으면 이유를 (종목, 이유, 분)마다 한 번 출력한다.

        2026-12-04 모의투자에서 재계산상 진입 조건이 수십 초 참이었는데도 주문이 없었고,
        이유가 어디에도 남지 않아 원인을 확인하지 못했다. 그 원인을 찾기 위한 출력이다.
        """
        flags = self.bars[code].latest if code in self.candidates else None
        if not flags:
            return
        entries = [entry for strategy in self.candidates[code].strategies
                   for entry in ENTRY_BY_SELECTION[strategy] if entry_conditions_met(entry, flags)]
        key = (code, reason, self.now().strftime("%H%M"))
        if entries and key not in self.skip_reported:
            self.skip_reported.add(key)
            trade_log(f"[진입보류] {code} {'/'.join(entries)} 조건 참, 주문 안 함: {reason}")

    async def entry_signal(self, code, m, event, view, snap, now, *, blocked):
        """보유하지 않은 후보의 신규 매수 신호를 평가한다. 매수 주문을 보냈으면 True."""
        flags = self.bars[code].latest
        if code not in self.candidates or not flags or flags["price"] != event.price:
            return False
        if blocked or now.time() < ENTRY_START or code in view.holdings or m.stock.quantity:
            self.report_skip(code, f"계좌 차단: {', '.join(blocked) if isinstance(blocked, list) else blocked}"
                             if blocked else "09:05 전 또는 보유 중")
            return False
        candidate = self.candidates[code]
        # 시장 안전: 장이 열려 있고 최근 VI 통지가 없을 때만 신규 매수한다.
        # 시세 신선도: 현재 세션·세대·구독 종목의 오래되지 않은 체결인지(is_current) 다시 확인한다.
        vi = snap.vi
        market_safe = self.market_is_open(now) and not (
            vi is not None and monotonic() - vi.received_monotonic < VI_COOLDOWN_SECONDS)
        decision = self.batch.evaluate_entry(candidate.market, code, flags, now,
            risk=self.risk, equity=float(view.equity), market_safe=market_safe,
            funds_ok=view.cash > 0, data_fresh=self.session.is_current(event) and snap.trade_valid)
        if not decision.buy:
            self.report_skip(code, f"{decision.reason} (장안전 {market_safe}, 현금 {view.cash > 0}, "
                                   f"시세최신 {self.session.is_current(event) and snap.trade_valid})")
            return False
        # 돌파 실패 청산의 기준선은 매수할 때 넘어선 가격이다. 고점 돌파 매수·변동성 수축 돌파 매수는
        # 최근 20분봉 고가를 넘어 사므로 그 값을, 돌파 후 재진입 매수는 전일 20일 고가를 넘어 사므로 그 값을 남긴다.
        # 전에는 항상 전일 20일 고가와 비교해, 그 아래에서 산 종목이 다음 틱에 바로 팔렸다(리뷰 2026-12-05 P1).
        level = (candidate.range_high if decision.strategy == EntryStrategy.BREAKOUT_RETEST
                 else flags.get("minute_high20"))
        # 이 기법의 청산 조건이 지금 이미 참이면 사지 않는다. 매수와 청산이 다른 기준선을 보는 기법은
        # (예: 상대강도 = 현재가>VWAP에 매수, 현재가<20분봉 평균에 청산) 두 조건이 동시에 참일 수 있어,
        # 사자마자 다음 틱에 팔고 수수료·세금만 냈다(2026-12-07 모의 018260, 매수 9초 뒤 전량 매도).
        # 지금 가격에 샀다고 가정한 포지션으로 exit_signal과 같은 식을 미리 평가한다.
        entry = break_even_price(float(event.price), *self.cost_ratios)
        early_exits = strategy_exit_signal(decision.strategy, flags, Position(
            decision.strategy, entry, entry, breakout_level=level,
            support_level=candidate.range_low, range_upper=candidate.range_high))
        if early_exits:
            self.report_skip(code, f"{decision.strategy} 청산 조건이 이미 참({', '.join(early_exits)})")
            return False
        if code not in self.ceilings:
            pages = await self.broker.trs.run(KA10001(), 종목코드=code)
            try:
                ceiling = abs(Decimal(pages[0].상한가))
                base = abs(Decimal(pages[0].기준가 or "0"))
            except (IndexError, ArithmeticError):  # 빈 응답·빈 문자열(InvalidOperation)
                ceiling = base = None
            close = Decimal(str(candidate.close))
            if ceiling is None or ceiling < event.price:
                # 예외로 끝내면 캐시가 남지 않아 틱마다 KA10001을 다시 조회했다(리뷰 L1).
                # 상한가를 믿을 수 없으면 예약단가도 정할 수 없으므로 이 종목은 오늘 진입하지 않는다.
                logger.warning("%s 당일 상한가 확인 실패(상한가 %s, 현재가 %s), 오늘 진입하지 않습니다",
                               code, ceiling, event.price)
                self.ceilings[code] = None
            elif not base or abs(base / close - 1) >= BASE_PRICE_TOLERANCE:
                # 당일 권리락·분할 등으로 가격 척도가 바뀌면 전일 기준 돌파·지지선(range_high/range_low)이
                # 실시간 가격과 맞지 않는다. 이 종목은 오늘 신규 진입하지 않는다(None으로 기억).
                logger.warning("%s 당일 기준가 %s가 후보 기준 종가 %s와 달라 오늘 진입하지 않습니다",
                               code, base, close)
                self.ceilings[code] = None
            else:
                self.ceilings[code] = ceiling * COST_MARGIN
        reserve = self.ceilings[code]
        if reserve is None:
            self.report_skip(code, "당일 상한가 확인 실패 또는 기준가가 후보 종가와 달라 오늘 진입 안 함")
            return False
        qty = min(self.manager.max_order_quantity, buy_quantity(Decimal(self.state["opening_cash"]),
                  max(Decimal(0), min(view.cash, self.manager.available_cash)), reserve,
                  max_stocks=self.manager.max_trading_stocks))
        if not (qty and self.now().time() < ENTRY_END and self.session.is_current(event)):
            self.report_skip(code, f"수량 {qty} 또는 시간·시세 최신 조건 미충족")
            return False
        signal_id = uuid4().hex
        self.state["positions"][code] = {"name": decision.strategy, "peak": event.price,
                                         "signal_id": signal_id, "breakout_level": level}
        self.save()
        await self.manager.request_order(code, "buy", qty, signal_id=signal_id,
            reserve_price=reserve, decision={"as_of": self.batch.as_of.isoformat(),
            "observed_at": now.isoformat(), "candidate": asdict(candidate),
            "entry": asdict(decision), "signals": flags, "reserve_price": reserve,
            "opening_cash": self.state["opening_cash"], "available_cash": view.cash,
            "basis": basis(candidate, decision.matched)})
        return True

    async def protective_exit(self, code, m, event, view, record):
        """후보 밖 보유 종목의 손절·트레일링 매도. 매도 주문을 보냈으면 True."""
        if record is None:
            # 전일 이월 보유는 당일 기록이 없다. 고점은 매입 평균가와 이후 체결가로 추적한다.
            record = self.state["positions"][code] = {"name": None, "peak": float(m.stock.average_price)}
            self.save()
        peak = self.track_peak(record, float(m.stock.average_price), event.price)
        entry = break_even_price(float(m.stock.average_price), *self.cost_ratios)  # 수수료·세금 포함 본전가
        reasons = protective_exit_reasons(entry, peak, event.price)
        sellable = min(m.stock.quantity, view.holdings[code].매매가능수량)
        if not (sellable and reasons):
            return False
        await self.manager.request_order(code, "sell", sellable, signal_id=uuid4().hex,
            reserve_price=Decimal(event.price), decision={
                "reason": "후보 밖 보유 보호성 청산", "reasons": reasons,
                "average_price": str(m.stock.average_price), "break_even_price": entry, "peak": peak,
                "price": event.price, **stop_levels(entry, peak), "basis": basis(exits=reasons)})
        return True

    async def external_cancels(self, view, *, verify_only=False):
        """외부 주문 취소 의도도 전송 전에 보존한다. 응답 유실 시 중복 취소하지 않는다."""
        tracked = self.state["external_cancels"]
        own = {m.active.order_id for m in self.manager.stocks.values() if m.active}
        # 응답을 받기 전에 중단됐으면 계좌 주문번호가 아직 없을 수 있다.
        # 같은 종목 주문을 외부 주문으로 추정해 중복 취소하지 않는다.
        ambiguous = {code for code, m in self.manager.stocks.items() if m.active and not m.active.order_id}
        for number, row in view.orders.items():
            previous = tracked.get(number)
            if number in own or (previous is not None and not previous.get("retry")):
                continue
            if verify_only or self.now().time() >= MARKET_CLOSE:
                continue
            if not self.args.cancel_external_orders:
                # 사용자가 HTS/MTS로 직접 낸 주문일 수 있다. 기본값은 건드리지 않는다.
                # 이 종목은 미체결이 남아 있어 liquidate_one이 자동 청산에서 제외한다.
                if number not in self.warned_external:
                    self.warned_external.add(number)
                    logger.warning("%s 외부 미체결 주문 %s은 취소하지 않습니다. 해당 종목은 자동 청산에서 "
                                   "제외됩니다 (--cancel-external-orders로 변경)", row.종목코드, number)
                continue
            if row.거래소구분텍스트 not in ("KRX", "NXT"):
                logger.error("미체결 주문의 거래소 확인 필요: %s", number)
                continue
            code = row.종목코드.removeprefix("A")
            if code in ambiguous:
                continue
            if not row.주문수량.isdigit() or int(row.주문수량) < int(row.미체결수량):
                logger.error("%s 외부 주문 수량 대조 필요", number)
                continue
            attempts = (previous or {}).get("attempts", 0) + 1
            record = {"code": code, "name": row.종목명, "exchange": row.거래소구분텍스트, "quantity": int(row.주문수량),
                      "reason": "15시 당일 청산 전 외부 미체결 취소", "day": self.args.day.isoformat(),
                      "attempts": attempts}
            await self.manager.record_external_cancel(number, "external_cancel_requested", record)
            tracked[number] = record
            self.save()
            try:
                await self.broker.trs.run(KT10003(), 종목코드=code, 원주문번호=number,
                                              거래소=row.거래소구분텍스트)
            except Exception as error:
                logger.error("%s 외부 주문 취소 응답 대조 필요 (%s, %s회째)", code, type(error).__name__, attempts)
                # 다음 청산 주기에 최대 3회까지 다시 보낸다. 이미 취소·체결된 주문의 재취소는
                # 증권사가 거절할 뿐 수량이 바뀌지 않는다. 결과 불명이면 아래 조회 대조가 계속 확인한다.
                if attempts < 3:
                    record["retry"] = True
                    self.save()
        for number, record in list(tracked.items()):
            if number in view.orders:
                continue
            # 해소 조건이 맞지 않으면 매 청산 주기(1초)마다 조회하던 것을 30초 간격으로 줄인다(리뷰 R7).
            # 마감 검증(verify_only)은 간격과 상관없이 마지막으로 한 번 확인한다.
            now = self.now().timestamp()
            next_check, checks = self.external_checks.get(number, (0.0, 0))
            if not verify_only and now < next_check:
                continue
            self.external_checks[number] = (now + EXTERNAL_CHECK_INTERVAL, checks + 1)
            if checks + 1 == EXTERNAL_CHECK_WARN:
                logger.error("%s 외부 주문 %s의 취소·체결 결과를 %d회 조회해도 확정하지 못했습니다. "
                             "HTS/MTS에서 직접 확인하세요. 이 종목은 자동 청산에서 제외됩니다.",
                             record["code"], number, checks + 1)
            detail = rows(await self.broker.trs.run(KT00007(), 조회구분="1",
                          주문일자=self.args.day.strftime("%Y%m%d"), 종목코드=record["code"],
                          거래소=record["exchange"]), "주문체결내역")
            matching = [r for r in detail if r.종목코드 == record["code"]
                        and r.국내거래소구분 == record["exchange"]]
            originals = [r for r in matching if r.주문번호 == number]
            confirmed = {r.주문번호: int(r.확인수량) for r in matching
                         if r.원주문 == number and "취소" in r.정정취소 and r.확인시간.strip()
                         and r.확인수량.isdigit()}
            if (len(originals) == 1 and {"주문잔량", "체결수량", "주문수량"} <= originals[0].model_fields_set
                    and originals[0].주문잔량 == 0 and originals[0].주문수량 == record["quantity"]
                    and originals[0].체결수량 + sum(confirmed.values()) == record["quantity"]):
                await self.manager.record_external_cancel(number, "external_order_resolved",
                    {**record, "filled": originals[0].체결수량, "cancelled": sum(confirmed.values())})
                del tracked[number]
                self.save()

    async def liquidate(self):
        self.manager.entries_closed = True
        # 장중 DB 장애가 있었어도 15시 청산 매도를 보낼 수 있도록 먼저 장부 저장을 복구한다.
        await self.manager.recover_storage()
        await self.drain()
        view = await self.broker.view()
        self.report_account(view)
        await self.external_cancels(view)
        if self.ledger_differs(view) and not self.manager.halted:
            await self.manager.disconnect()
        if not self.synced or self.manager.halted:
            await self.recover(view)
        else:
            await self.retry_suspended(view)
        for code, ledger in list(self.manager.stocks.items()):
            if self.now().time() >= MARKET_CLOSE:
                return
            try:
                await self.liquidate_one(code, ledger, view)
            except Exception as error:
                # 한 종목의 체결 증거가 늦어져도 다른 종목의 청산 시간을 확보한다.
                logger.error("%s 청산 대조 실패 (%s)", code, type(error).__name__)

    async def liquidate_one(self, code, m, view):
        order = m.active
        if order:
            # 청산용 매도를 반복 취소하지 않도록 신호 ID를 장부와 함께 복구한다.
            if (order.order_id in view.orders and order.cancel_status == "none"
                    and self.manager.signals.get(self.state.get("close_signal", {}).get(code)) != order.request_id):
                await self.manager.request_cancel(code, reason="15시 당일 청산 전 잔량 취소")
            elif not order.is_finished:
                await self.manager.reconcile_order(code)
            if m.active.is_finished:
                await self.manager.clear_order(code)
            return
        holding = view.holdings.get(code)
        unresolved = {r["code"] for r in self.state["external_cancels"].values()}
        if (not holding or code in unresolved or holding.보유수량 != m.stock.quantity
                or code in order_codes(view)):
            return
        quantity = holding.매매가능수량  # 매도는 1회 수량 상한 없이 전량(B27)
        if quantity:
            key = uuid4().hex
            self.state.setdefault("close_signal", {})[code] = key
            self.save()
            position = self.state["positions"].get(code, {})
            await self.manager.request_order(code, "sell", quantity, signal_id=key,
                reserve_price=Decimal(1), decision={"reason": "15시 당일 시장가 청산",
                "position": position, "sellable": holding.매매가능수량,
                "entry_request_id": self.manager.signals.get(position.get("signal_id")),
                "basis": basis(exits=(ExitStrategy.TIME_EXIT,))})

    async def verify(self):
        report_path = self.directory / "close-report.json"
        # 조회 중 중단·실패해도 과거 실행의 빈 보고서를 이번 성공으로 오인하지 않는다.
        write_json(report_path, {"verified": False, "reason": "최종 계좌 대조 중"})
        try:
            await self.final_account_check(report_path)
        except Exception as error:
            if json.loads(report_path.read_text(encoding="utf8")).get("reason") == "최종 계좌 대조 중":
                write_json(report_path, {"verified": False, "reason": type(error).__name__})
            raise

    async def final_account_check(self, report_path):
        self.manager.entries_closed = True
        await self.manager.recover_storage()
        await self.stop_session()
        await self.drain()
        view = await self.broker.view()
        await self.external_cancels(view, verify_only=True)
        await self.reconcile_active_orders()
        unresolved = [code for code, m in self.manager.stocks.items() if m.active or m.stock.quantity]
        report = {"holdings": {c: r.보유수량 for c, r in view.holdings.items()},
                  "open_orders": list(view.orders), "ledger": unresolved,
                  "external_cancels": list(self.state["external_cancels"])}
        complete = not any(report.values())
        write_json(report_path, {"verified": complete, "checked_at": self.now().isoformat(), **report})
        # 하루 1행 자산 기록(대시보드 일별계좌_보기). 미청산이어도 그날 값이므로 먼저 남긴다.
        await self.manager.record_day_close({
            "trade_date": self.args.day.isoformat(), "verified": complete,
            "cash": view.cash, "equity": view.equity, "ledger_cash": self.manager.cash,
            "holdings": {c: {"quantity": r.보유수량, "average_price": r.평균매입가}
                         for c, r in view.holdings.items()}})
        if not complete:
            raise RuntimeError(f"미청산 내역 확인: {self.directory / 'close-report.json'}")
        print(f"마감 대조 완료: {report_path}", flush=True)

    async def stop_session(self):
        if self.task is not None:
            await self.session.stop()
            task, self.task = self.task, None
            try:
                await task
            except Exception:
                # 소켓이 먼저 실패해도 최종 REST 잔고/주문 조회를 수행한다.
                logger.exception("실시간 세션 종료 중 오류")
                self.state["session_failed"] = True
                self.save()

    async def close(self):
        await self.stop_session()
