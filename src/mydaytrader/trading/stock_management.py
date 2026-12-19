"""종목 요약과 주문 장부를 분리한 단일 종목 상태 관리.

통신·DB·자동 주문은 실행하지 않는다. 호출자는 기존 TR 전송 전 request_order /
request_cancel을 호출하고, 검증된 응답·실시간 이벤트·대조 결과를 전달한다.
단일 이벤트 루프에서 사용하며, 반환하는 불변 스냅샷은 외부에서 수정할 수 없다.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Literal
from uuid import uuid4

from mybrokers.brokers.kiwoom.realtimeevents import OrderEvent

OrderStatus = Literal['none', 'requested', 'accepted', 'rejected', 'unknown']
TradeStatus = Literal['none', 'partial', 'filled', 'cancelled']
CancelStatus = Literal['none', 'requested', 'accepted', 'rejected', 'unknown']


def _quantity(value: int, *, positive: bool = False) -> None:
    if type(value) is not int or value < int(positive):
        raise ValueError('수량은 양의 정수여야 합니다' if positive else '수량은 0 이상의 정수여야 합니다')


def _money(value: Decimal) -> None:
    # float를 허용하지 않아 평균단가 계산에 이진 부동소수점 오차가 섞이지 않게 한다.
    if not isinstance(value, Decimal) or not value.is_finite() or value < 0:
        raise ValueError('금액은 유한한 0 이상의 Decimal이어야 합니다')


def same_position(quantity: int, average_price: Decimal,
                  broker_quantity: int, broker_average_price) -> bool:
    """장부 보유와 증권사 잔고(kt00018)가 같은 포지션인지 판단한다.

    수량은 정확히 같아야 한다. 평균단가는 장부가 반올림 없는 Decimal(예: 70066.666…)이고
    증권사는 원 단위 정수(평균매입가)를 주므로, 차이가 1원 미만이면 같은 값으로 본다.
    증권사가 버림·반올림 중 무엇을 쓰는지 확인되지 않아 두 경우를 모두 허용하는 기준이다.
    """
    return (quantity == broker_quantity
            and abs(average_price - Decimal(broker_average_price)) < 1)


@dataclass(frozen=True)
class Stock:
    stock_code: str
    stock_name: str = ''
    market_regime: str | None = None
    buy_strategy: str | None = None
    sell_strategy: str | None = None
    quantity: int = 0
    average_price: Decimal = Decimal(0)
    highest_price: Decimal = Decimal(0)
    # 실제 REG/REMOVE 응답을 확인한 뒤 호출자가 갱신한다. 요청 의도와 구분한다.
    subscribed: bool = False
    order_id: str | None = None
    order_side: Literal['buy', 'sell'] | None = None
    order_status: OrderStatus = 'none'
    trade_status: TradeStatus = 'none'
    cancel_status: CancelStatus = 'none'
    # 응답 전에도 Order를 찾는 내부 ID. 기존 order_id(증권사 번호)는 호환용으로 유지한다.
    current_order_id: str | None = None

    @property
    def is_holding(self) -> bool:
        return self.quantity > 0

    def __post_init__(self):
        if (not isinstance(self.stock_code, str) or len(self.stock_code) != 6
                or not self.stock_code.isascii() or not self.stock_code.isalnum()):
            raise ValueError('종목코드는 선행 0을 보존한 영숫자 6자리여야 합니다')
        _quantity(self.quantity)
        _money(self.average_price)
        _money(self.highest_price)
        if (self.quantity == 0) != (self.average_price == 0):
            raise ValueError('보유수량과 평균단가가 일치하지 않습니다')


@dataclass(frozen=True)
class Order:
    """요청 식별자는 응답 전부터 존재한다. 종료 후에도 원주문·취소번호를 보존한다."""
    request_id: str
    side: Literal['buy', 'sell']
    quantity: int
    order_id: str | None = None
    status: OrderStatus = 'requested'
    trade_status: TradeStatus = 'none'
    cancel_status: CancelStatus = 'none'
    cancel_order_id: str | None = None
    filled_quantity: int = 0
    filled_amount: Decimal = Decimal(0)
    cancelled_quantity: int = 0
    executions: tuple[tuple[str, int, Decimal, int], ...] = ()
    reconciled: bool = False
    # 접수/체결 통보와 별도로 유지한다. 늦은 정상 응답이 불일치 증거를 지우면 안 된다.
    needs_reconcile: bool = False
    requested_at: float = field(default_factory=time.time)
    cancel_requested_at: float | None = None

    @property
    def remaining_quantity(self) -> int:
        return self.quantity - self.filled_quantity - self.cancelled_quantity

    @property
    def needs_check(self) -> bool:
        """TR 대조가 필요한 상태. 이 상태의 주문은 신규 매수·재개를 막는다."""
        return (self.needs_reconcile or self.status == 'unknown'
                or (self.cancel_status == 'unknown' and self.remaining_quantity > 0))

    @property
    def cancel_pending(self) -> bool:
        """취소 요청을 보냈고 아직 결과를 확정하지 못했다(요청·접수·불명).

        잔량은 보지 않는다. 잔량까지 따지는 판정은 needs_check와 unresolved다.
        unresolved는 일부러 'unknown'을 빼고 잔량을 함께 보므로 이 속성으로 바꾸지 않는다.
        """
        return self.cancel_status in ('requested', 'accepted', 'unknown')

    @property
    def unresolved(self) -> bool:
        """needs_check에 더해 잔량이 남은 취소 대기도 포함한다. 재시작 대조 대상(pending)이다."""
        return self.needs_check or (self.cancel_status in ('requested', 'accepted')
                                    and self.remaining_quantity > 0)

    @property
    def is_finished(self) -> bool:
        if self.needs_reconcile or not self.reconciled:
            return False
        return self.status == 'rejected' or (self.status == 'accepted' and self.remaining_quantity == 0)


@dataclass(frozen=True)
class OrderSnapshot:
    """동일 원주문의 완전한 누적값을 호출자가 확인해 전달한다(증가분이 아님).

    cancelled_quantity=None은 취소 확정 증거 없음이다. 미체결 목록에서 사라졌다는
    사실만으로 0이나 잔량을 넣지 않는다. filled_amount는 수수료·세금 제외 체결대금이다.
    """
    order_id: str
    filled_quantity: int
    filled_amount: Decimal
    remaining_quantity: int
    cancelled_quantity: int | None = None
    # REST 대조로만 발견한 체결도 사건 JSON에 원래 번호·수량·단가를 보존한다.
    executions: tuple[tuple[str, int, Decimal], ...] = ()
    # 취소 응답을 잃은 주문은 REST에서 찾은 취소 주문번호로 장부를 채운다(늦은 취소 통보 식별용).
    cancel_order_id: str | None = None

    def __post_init__(self):
        if not isinstance(self.order_id, str) or not self.order_id.strip():
            raise ValueError('원주문번호가 필요합니다')
        _quantity(self.filled_quantity)
        _quantity(self.remaining_quantity)
        _money(self.filled_amount)
        if (self.filled_quantity == 0) != (self.filled_amount == 0):
            raise ValueError('누적 체결수량과 금액이 일치하지 않습니다')
        if self.cancelled_quantity is not None:
            _quantity(self.cancelled_quantity)


class StockOrderManager:
    """종목당 활성 주문 1개. 종료 기록·대조 후 명시적으로 정리해야 다음 주문 가능."""

    def __init__(self, stock: Stock, *, account: str):
        if not account.strip():
            raise ValueError('계좌 식별자가 필요합니다')
        if any((stock.current_order_id, stock.order_id, stock.order_side, stock.order_status != 'none',
                stock.cancel_status != 'none', stock.trade_status != 'none')):
            raise ValueError('초기 종목은 계좌 대조가 끝난 주문 없는 상태여야 합니다')
        self.stock = stock
        self._account = account
        self.active: Order | None = None
        self._history: list[Order] = []
        # REST 응답 전 도착한 이벤트를 주문번호별로 보관한다. 종목만으로 연결하지 않는다.
        self._early_events: list[OrderEvent] = []
        self.suspended = False

    @property
    def history(self) -> tuple[Order, ...]:
        return tuple(self._history)

    @property
    def early_events(self) -> tuple[OrderEvent, ...]:
        """주문번호를 받기 전에 도착해 보관 중인 통보. 장부 저장과 재개 검사에 쓴다."""
        return tuple(self._early_events)

    def restore_records(self, *, history: list[Order], early_events: list[OrderEvent]) -> None:
        """재시작 때 장부 JSON에서 읽은 종료 이력과 응답 전 통보를 그대로 되살린다.

        저장할 때 이미 검증한 값이므로 다시 검증하지 않는다. 활성 주문·종목·정지 여부는
        호출자가 공개 속성(active, stock, suspended)으로 직접 넣는다.
        """
        self._history = list(history)
        self._early_events = list(early_events)

    @property
    def is_cancelling(self) -> bool:
        return self.active is not None and not self.active.is_finished and self.active.cancel_pending

    def get_order(self, request_id: str | None) -> Order | None:
        """현재 주문과 종료 이력을 내부 요청 ID로 조회한다. 과거 주문을 활성화하지 않는다."""
        if self.active and self.active.request_id == request_id:
            return self.active
        return next((order for order in self._history if order.request_id == request_id), None)

    def _order(self, request_id: str) -> Order:
        if self.active is None or self.active.request_id != request_id:
            raise ValueError('현재 활성 요청과 일치하지 않습니다')
        return self.active

    def _save(self, order: Order) -> Order:
        self.active = order
        self.stock = replace(self.stock, order_id=order.order_id, order_side=order.side,
                             order_status=order.status, trade_status=order.trade_status,
                             cancel_status=order.cancel_status, current_order_id=order.request_id)
        return order

    def request_order(self, side: Literal['buy', 'sell'], quantity: int) -> Order:
        """기존 KT10000/KT10001 전송 직전에 호출한다. 자동 재전송하지 않는다."""
        _quantity(quantity, positive=True)
        if side not in ('buy', 'sell'):
            raise ValueError('매수·매도만 지원합니다')
        if self.suspended or self.active is not None:
            raise ValueError('계좌 대조 또는 기존 주문 정리가 필요합니다')
        if side == 'sell' and quantity > self.stock.quantity:
            raise ValueError('보유수량보다 많이 매도할 수 없습니다')
        return self._save(Order(uuid4().hex, side, quantity))

    def accept_order(self, request_id: str, order_id: str) -> Order:
        order = self._order(request_id)
        if not isinstance(order_id, str) or not order_id.strip():
            raise ValueError('주문번호가 필요합니다')
        if order.order_id not in (None, order_id) or order.status == 'rejected':
            self.mark_unknown(request_id)
            raise ValueError('주문번호 또는 접수 결과가 충돌합니다')
        if any(item.order_id == order_id for item in self._history):
            raise ValueError('같은 세션의 종료 주문번호를 재사용할 수 없습니다')
        self._save(replace(order, order_id=order_id, status='accepted'))
        buffered, self._early_events = self._early_events, []
        # 한 건이 실패해도 나머지 통보는 계속 반영하고 첫 오류만 다시 올린다(리뷰 L5).
        # 실패한 통보는 on_order_event가 주문을 unknown으로 바꿔 REST 대조로 이어진다.
        error = None
        for event in buffered:
            try:
                self.on_order_event(event)
            except ValueError as exc:
                error = error or exc
        if error:
            raise error
        return self.active

    def reject_order(self, request_id: str) -> Order:
        order = self._order(request_id)
        if order.order_id or order.filled_quantity or self._early_events:
            self.mark_unknown(request_id)
            raise ValueError('접수·체결 증거가 있어 거절로 종료할 수 없습니다')
        return self._save(replace(order, status='rejected', reconciled=True, needs_reconcile=False))

    def mark_reconciled(self, request_id: str) -> Order:
        """전량 체결이 확인된 주문을 대조 완료로 표시한다. 조건 검사는 호출자가 한다."""
        return self._save(replace(self._order(request_id), reconciled=True))

    def restore_active(self, order: Order) -> Order:
        """취소 요청 저장이 실패해 전송하지 않았을 때 요청 전 주문 스냅샷으로 되돌린다.

        검사 없이 그대로 덮어쓴다. 같은 잠금 안에서 직전에 꺼낸 스냅샷만 넘겨야 한다.
        """
        return self._save(order)

    def mark_unknown(self, request_id: str, *, cancel: bool = False) -> Order:
        order = self._order(request_id)
        return self._save(replace(order, status='unknown', reconciled=False, needs_reconcile=True,
                                  cancel_status='unknown' if cancel else order.cancel_status))

    def request_cancel(self, request_id: str) -> Order:
        order = self._order(request_id)
        if (self.suspended or order.needs_reconcile or order.status != 'accepted' or not order.order_id
                or order.remaining_quantity == 0
                or order.cancel_pending):
            raise ValueError('취소 가능한 접수 주문이 아닙니다')
        return self._save(replace(order, cancel_status='requested', reconciled=False,
                                  cancel_order_id=None, cancel_requested_at=time.time()))

    def cancel_response(self, request_id: str, *, accepted: bool,
                        cancel_order_id: str | None = None) -> Order:
        """KT10003 응답은 요청 결과만 반영한다. 원주문번호와 체결 결과는 유지한다."""
        order = self._order(request_id)
        if order.cancel_status == 'none':
            self.mark_unknown(request_id, cancel=True)
            raise ValueError('취소 요청이 없습니다')
        if accepted and (not isinstance(cancel_order_id, str) or not cancel_order_id.strip()):
            raise ValueError('취소 요청의 새 주문번호가 필요합니다')
        if accepted and order.cancel_order_id and order.cancel_order_id != cancel_order_id:
            self.mark_unknown(request_id, cancel=True)
            raise ValueError('취소 주문번호가 충돌합니다')
        if order.is_finished and order.cancelled_quantity:
            return order  # 종료 대조 후 도착한 응답으로 완료 상태를 되돌리지 않는다.
        if order.cancel_status == 'accepted' and not accepted:
            self.mark_unknown(request_id, cancel=True)
            raise ValueError('취소 접수와 거부 결과가 충돌합니다')
        return self._save(replace(order, cancel_status='accepted' if accepted else 'rejected',
                                  cancel_order_id=cancel_order_id))

    def _totals(self, order: Order, quantity: int, amount: Decimal) -> None:
        """누적량의 증가분만 보유 장부에 반영한다. 검증이 끝나기 전 상태를 쓰지 않는다."""
        _quantity(quantity)
        _money(amount)
        delta, cost = quantity - order.filled_quantity, amount - order.filled_amount
        if quantity > order.quantity - order.cancelled_quantity or delta < 0 or cost < 0:
            raise ValueError('누적 체결이 역행하거나 주문수량을 초과합니다')
        if (delta == 0) != (cost == 0):
            raise ValueError('체결 증가수량과 증가금액이 일치하지 않습니다')
        if not delta:
            return
        stock = self.stock
        if order.side == 'buy':
            total = stock.quantity + delta
            average = (stock.average_price * stock.quantity + cost) / total
            highest = max(stock.highest_price, cost / delta)
        else:
            total = stock.quantity - delta
            if total < 0:
                raise ValueError('체결 매도수량이 보유수량을 초과합니다')
            average = stock.average_price if total else Decimal(0)
            highest = stock.highest_price if total else Decimal(0)
        self.stock = replace(stock, quantity=total, average_price=average, highest_price=highest)

    def fill(self, request_id: str, *, execution_id: str, quantity: int,
             price: Decimal, cumulative_quantity: int) -> Order:
        """동일 체결번호 재수신과 REST 대조 뒤 늦게 도착한 누적 체결을 중복 반영하지 않는다."""
        order = self._order(request_id)
        _quantity(quantity, positive=True)
        _quantity(cumulative_quantity, positive=True)
        _money(price)
        if (not execution_id or price == 0 or cumulative_quantity < quantity
                or cumulative_quantity > order.quantity or order.status == 'rejected'):
            self.mark_unknown(request_id)
            raise ValueError('잘못된 체결 정보입니다')
        execution = (execution_id, quantity, price, cumulative_quantity)
        previous = next((item for item in order.executions if item[0] == execution_id), None)
        if previous:
            if previous != execution:
                self.mark_unknown(request_id)
                raise ValueError('같은 체결번호의 내용이 충돌합니다')
            return order
        if cumulative_quantity <= order.filled_quantity:
            return self._save(replace(order, executions=order.executions + (execution,)))
        if (not order.order_id or cumulative_quantity != order.filled_quantity + quantity
                or order.cancelled_quantity):
            self.mark_unknown(request_id)
            raise ValueError('누락·역전 체결은 주문 내역 대조가 필요합니다')
        amount = order.filled_amount + quantity * price
        try:
            self._totals(order, cumulative_quantity, amount)
        except ValueError:
            self.mark_unknown(request_id)
            raise
        return self._save(replace(order, status='accepted', filled_quantity=cumulative_quantity,
                                  filled_amount=amount,
                                  reconciled=cumulative_quantity == order.quantity and not order.needs_reconcile,
                                  trade_status='filled' if cumulative_quantity == order.quantity else 'partial',
                                  executions=order.executions + (execution,)))

    def reconcile(self, request_id: str, snapshot: OrderSnapshot) -> Order:
        """계좌·종목·원주문·조회일·전체 페이지를 확인한 누적 스냅샷만 전달한다."""
        order = self._order(request_id)
        if not order.order_id or snapshot.order_id != order.order_id or order.status == 'rejected':
            raise ValueError('원주문번호가 일치하지 않습니다')
        cancelled = snapshot.cancelled_quantity
        known_cancelled = order.cancelled_quantity if cancelled is None else cancelled
        if known_cancelled < order.cancelled_quantity:
            # 취소 통보 뒤 누락 체결이 확인되면 최종 취소수량도 재대조할 수 있다.
            # 잔량 소멸만으로 취소수량을 줄이지 않고 완전한 종료 스냅샷만 허용한다.
            if (snapshot.filled_quantity <= order.filled_quantity
                    or snapshot.remaining_quantity != 0
                    or snapshot.filled_quantity + known_cancelled != order.quantity):
                raise ValueError('취소수량 정정에는 추가 체결과 완전한 종료 대조가 필요합니다')
        total = snapshot.filled_quantity + snapshot.remaining_quantity + known_cancelled
        # 취소 증거가 없고 수량 합이 부족하면 체결 증거만 반영하고 unknown으로 둔다.
        if total > order.quantity or (cancelled is not None and total != order.quantity):
            raise ValueError('체결·미체결·취소 수량 합이 주문수량과 다릅니다')
        self._totals(replace(order, cancelled_quantity=known_cancelled),
                     snapshot.filled_quantity, snapshot.filled_amount)
        complete = total == order.quantity
        terminal = complete and snapshot.remaining_quantity == 0
        trade: TradeStatus = ('filled' if snapshot.filled_quantity == order.quantity else
                              'cancelled' if terminal and known_cancelled else
                              'partial' if snapshot.filled_quantity else 'none')
        return self._save(replace(order, filled_quantity=snapshot.filled_quantity,
                                  filled_amount=snapshot.filled_amount,
                                  cancelled_quantity=known_cancelled, trade_status=trade,
                                  cancel_order_id=order.cancel_order_id or snapshot.cancel_order_id,
                                  status='accepted' if complete else 'unknown', reconciled=complete,
                                  needs_reconcile=not complete))

    def on_order_event(self, event: OrderEvent) -> bool:
        """RealtimeSession 계좌 콜백용. 반환 False는 다른 주문 또는 확인되지 않은 외부 주문."""
        if event.account != self._account or event.code != self.stock.stock_code:
            return False
        order = self.active
        if order is None:
            # 외부/과거 주문 통지는 자동 장부에 섞지 않고 계좌 대조를 요구한다.
            if not self._historical_duplicate(event):
                self.suspended = True
            return False
        if order.order_id is None:
            if len(self._early_events) >= 100:
                self.mark_unknown(order.request_id)
                raise ValueError('응답 전 주문 이벤트 보관 한도 초과: 계좌 대조 필요')
            self._early_events.append(event)
            return True
        if event.original_order_id == order.order_id and '취소' in event.values.get('905', ''):
            # 공식 문서는 '확인'을 잔량취소 완료로 정의하지 않는다. 수량을 추정하지 않는다.
            self.cancel_response(order.request_id, accepted=event.status != '거부',
                                 cancel_order_id=event.order_id)
            return True
        if event.order_id != order.order_id:
            if not self._historical_duplicate(event):
                self.suspended = True
            return False
        if event.side not in (None, '2' if order.side == 'buy' else '1'):
            self.mark_unknown(order.request_id)
            raise ValueError('주문과 체결 매매방향이 다릅니다')
        if event.status == '체결':
            if not all((event.execution_id, event.unit_quantity, event.unit_price,
                        event.cumulative_quantity)):
                self.mark_unknown(order.request_id)
                raise ValueError('체결번호·단위 체결량/가격·누적량 대조가 필요합니다')
            self.fill(order.request_id, execution_id=event.execution_id,
                      quantity=event.unit_quantity, price=Decimal(event.unit_price),
                      cumulative_quantity=event.cumulative_quantity)
        elif event.status != '접수':
            # 거부를 포함해 접수·체결이 아닌 통보는 결과를 추정하지 않고 REST 대조로 넘긴다.
            self.mark_unknown(order.request_id)
        return True

    def _historical_duplicate(self, event: OrderEvent) -> bool:
        """종료 주문의 새 체결은 장부 불일치이므로 이미 처리한 통지만 무시한다."""
        for order in self._history:
            if (order.is_finished and order.cancelled_quantity
                    and event.original_order_id == order.order_id
                    and event.order_id == order.cancel_order_id
                    and '취소' in event.values.get('905', '') and event.status in ('접수', '확인')):
                return True
            if order.order_id == event.order_id:
                if event.status == '접수':
                    return True
                return any(item == (event.execution_id, event.unit_quantity,
                                    Decimal(event.unit_price or 0), event.cumulative_quantity)
                           for item in order.executions)
        return False

    def disconnect(self) -> None:
        """연결 복구만으로 주문을 재개하지 않는다. 재시작 전 계좌/미체결 대조가 필요하다."""
        self.suspended = True
        if self.active:
            self.mark_unknown(self.active.request_id, cancel=self.active.cancel_pending)

    def clear_order(self, request_id: str) -> Order:
        order = self._order(request_id)
        if not order.is_finished:
            raise ValueError('주문 종료와 장부 대조가 끝나지 않았습니다')
        self._history.append(order)
        self.active = None
        self.stock = replace(self.stock, order_id=None, order_side=None, order_status='none',
                             trade_status='none', cancel_status='none', current_order_id=None)
        return order
