"""6단계 동작 고정: OrderManager 장부 스냅샷(_state)과 주문·취소·재시작 흐름.

리팩토링(Order.cancel_pending 도입, StockOrderManager 내부 멤버를 공개 메서드로 감싸기,
함수 안 import 정리) 전후로 장부 JSON·주문일지 사건 순서·주문 상태가 같아야 한다.
모든 단언은 2026-11-30 리팩토링 전 코드의 실제 결과다.

이미 다른 곳에서 고정한 동작은 다시 단언하지 않는다.
- 취소 요청 저장 실패 시 원주문 복원: test_critical_fixes.StorageRecoveryTests
- 저장 실패 뒤 recover_storage: test_critical_fixes.StorageRecoveryTests
- resume의 평균단가 허용 오차: test_critical_fixes.ResumeAverageTests
- Order.unresolved 진리표: test_medium_fixes.UnresolvedPropertyTests

장부·DB는 test_critical_fixes의 SQLite 대역(LedgerTestCase)을 그대로 쓴다.
요청 ID(uuid4)는 순서대로 req1, req2 ...와 cancel1 ...로 바꾼다. Order.requested_at은
dataclass 기본값 생성 함수가 정의 시점의 time.time을 쥐고 있어 바꿀 수 없으므로,
시각 값(requested_at, created, cancel_requested_at)은 비교 전에 'T'로 바꾼다.
"""
import itertools
import json
import time
import unittest
from dataclasses import replace
from decimal import Decimal as D
from types import SimpleNamespace
from unittest.mock import patch

from mydaytrader.trading.order_management import OrderManager
from mydaytrader.trading.order_store import OrderStore
from mybrokers.brokers.kiwoom.realtimeevents import OrderEvent
from mydaytrader.trading.stock_management import OrderSnapshot, Stock

from test_critical_fixes import LedgerTestCase

CODE = '005930'
TIME_KEYS = ('requested_at', 'created', 'cancel_requested_at')


def normalize(value):
    """시각 값은 'T'로 바꾸고 나머지는 그대로 둔다(None은 None으로 남긴다)."""
    if isinstance(value, dict):
        return {key: ('T' if key in TIME_KEYS and isinstance(item, float) else normalize(item))
                for key, item in value.items()}
    if isinstance(value, list):
        return [normalize(item) for item in value]
    return value


def ids(prefix):
    counter = itertools.count(1)
    return lambda: SimpleNamespace(hex=f'{prefix}{next(counter)}')


def event(status, *, order_id='0000001', original=None, execution_id=None, unit_quantity=None,
          unit_price=None, cumulative_quantity=None, side=None, kind=''):
    """키움 00(주문체결) 실시간 이벤트. 905는 주문구분(예: '+매수', '매수취소')이다."""
    return OrderEvent(session_id='s', generation=1, account='test', code=CODE, raw=(('905', kind),),
                      order_id=order_id,
                      original_order_id=original, status=status, side=side,
                      execution_id=execution_id, unit_quantity=unit_quantity,
                      unit_price=unit_price, cumulative_quantity=cumulative_quantity)


class OrderLedgerTestCase(LedgerTestCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        for module, prefix in (('mydaytrader.trading.stock_management', 'req'),
                               ('mydaytrader.trading.order_management', 'cancel')):
            patcher = patch(f'{module}.uuid4', side_effect=ids(prefix))
            patcher.start()
            self.addCleanup(patcher.stop)
        self.snapshots = {}

    async def fetch(self, code, order):
        return self.snapshots.get(order.order_id)

    async def open_ready(self, stock=None, cash=D(1_000_000), **options):
        stock = stock or Stock(CODE)
        manager = OrderManager(account='test', store=self.store, trs=self.trs, fetch=self.fetch,
                               cash=cash, stocks=(stock,), max_order_quantity=100, **options)
        await manager.open()
        await manager.resume(cash=cash, positions={CODE: (stock.quantity, stock.average_price)})
        return manager

    async def buy(self, manager, quantity=3, signal='s1'):
        return await manager.request_order(CODE, 'buy', quantity, signal_id=signal,
                                           reserve_price=D(71000), decision={'why': 'test'})

    def state(self, manager):
        return normalize(manager._state())

    def stored_state(self):
        row = self.db.execute('SELECT 장부버전, 저장내용 FROM mytrader_주문계좌상태').fetchone()
        return row[0], normalize(json.loads(row[1]))


def stock_json(**changes):
    base = {'stock_code': CODE, 'stock_name': '', 'market_regime': None, 'buy_strategy': None,
            'sell_strategy': None, 'quantity': 0, 'average_price': '0', 'highest_price': '0',
            'subscribed': False, 'order_id': None, 'order_side': None, 'order_status': 'none',
            'trade_status': 'none', 'cancel_status': 'none', 'current_order_id': None}
    return {**base, **changes}


def order_json(**changes):
    base = {'request_id': 'req1', 'side': 'buy', 'quantity': 3, 'order_id': '0000001',
            'status': 'accepted', 'trade_status': 'none', 'cancel_status': 'none',
            'cancel_order_id': None, 'filled_quantity': 0, 'filled_amount': '0',
            'cancelled_quantity': 0, 'executions': [], 'reconciled': False,
            'needs_reconcile': False, 'requested_at': 'T', 'cancel_requested_at': None}
    return {**base, **changes}


def meta_json(**changes):
    base = {'code': CODE, 'reserve_price': '71000', 'created': 'T', 'next_query': None,
            'charges': '0', 'cancel_id': None, 'decision': {'why': 'test'}, 'pending': False,
            'average_price': '0'}
    return {**base, **changes}


class OrderFlowSnapshotTests(OrderLedgerTestCase):
    """주문 → 접수 → 체결 → 정리. 체결 완료 뒤 reconciled=True로 바꾸는 경로 두 가지를 본다."""

    async def test_buy_fill_by_execution_and_clear(self):
        manager = await self.open_ready()
        order = await self.buy(manager)
        self.assertEqual((order.status, order.order_id), ('accepted', '0000001'))
        self.assertEqual(self.trs.calls, [('kt10000', {'종목코드': CODE, '수량': 3})])
        self.assertEqual(self.state(manager), {
            'format': 1, 'cash': '1000000', 'halted': False, 'signals': {'s1': 'req1'},
            'meta': {'req1': meta_json(settled='0')},
            'stocks': {CODE: {'stock': stock_json(order_id='0000001', order_side='buy',
                                                  order_status='accepted', current_order_id='req1'),
                              'active': order_json(), 'history': [], 'early': [],
                              'suspended': False}}})

        await manager.on_execution(CODE, execution_id='e1', quantity=1, price=D(70000),
                                   cumulative_quantity=1)
        await manager.on_execution(CODE, execution_id='e2', quantity=2, price=D(70100),
                                   cumulative_quantity=3)
        executions = [['e1', 1, '70000', 1], ['e2', 2, '70100', 3]]
        filled_stock = stock_json(quantity=3, average_price=str((D(70000) + D(140200)) / 3),
                                  highest_price='70100', order_id='0000001', order_side='buy',
                                  order_status='accepted', trade_status='filled',
                                  current_order_id='req1')
        self.assertEqual(self.state(manager)['stocks'][CODE], {
            'stock': filled_stock,
            'active': order_json(trade_status='filled', filled_quantity=3, filled_amount='210200',
                                 executions=executions, reconciled=True),
            'history': [], 'early': [], 'suspended': False})
        self.assertEqual(self.state(manager)['cash'], '789800')

        await manager.clear_order(CODE)
        self.assertEqual(self.state(manager), {
            'format': 1, 'cash': '789800', 'halted': False, 'signals': {'s1': 'req1'},
            'meta': {'req1': meta_json(settled='210200')},
            'stocks': {CODE: {'stock': stock_json(quantity=3, average_price=filled_stock['average_price'],
                                                  highest_price='70100'),
                              'active': None,
                              'history': [order_json(trade_status='filled', filled_quantity=3,
                                                     filled_amount='210200', executions=executions,
                                                     reconciled=True)],
                              'early': [], 'suspended': False}}})
        self.assertEqual(self.journal_kinds(), ['startup', 'resume', 'order_requested', 'order_response',
                                                'execution', 'execution', 'closed'])
        self.assertEqual(self.db.execute('SELECT 체결식별자 FROM mytrader_주문체결 ORDER BY 체결식별자').fetchall(),
                         [('e1',), ('e2',)])
        # 체결 행에도 주문 요청 때의 판단 근거(decision)가 함께 저장된다.
        stored = json.loads(self.db.execute(
            "SELECT 저장내용 FROM mytrader_주문체결 WHERE 체결식별자='e1'").fetchone()[0])
        self.assertEqual((stored['execution'][0], stored['decision']), ('e1', {'why': 'test'}))
        self.assertEqual(self.stored_state(), (7, self.state(manager)))  # 저장 7번 = 장부버전 7

    async def test_closed_event_keeps_final_order_and_prior_average_for_sell(self):
        """대시보드용: closed 사건에 최종 주문과 주문 직전 보유 평균단가가 남고, 사건마다 code·side가 붙는다."""
        manager = await self.open_ready(stock=Stock(CODE, quantity=3, average_price=D(70000),
                                                    highest_price=D(70000)), fee_ratio=0.00015, tax_ratio=0.002)
        await manager.request_order(CODE, 'sell', 3, signal_id='s1', reserve_price=D(1))
        await manager.on_execution(CODE, execution_id='e1', quantity=3, price=D(71000),
                                   cumulative_quantity=3)
        # [계좌] 줄의 오늘 실현손익: 213,000 − 210,000 − 추정 비용 489.45, 익절 1건. 진행 중 주문도 센다.
        self.assertEqual(manager.realized_today(), (D('2510.55'), 1, 0))
        await manager.clear_order(CODE)
        self.assertEqual(manager.realized_today(), (D('2510.55'), 1, 0))  # 종료 이력으로 옮겨도 한 번만 센다
        journal = {kind: json.loads(body) for kind, body in self.db.execute(
            "SELECT 사건종류, 저장내용 FROM mytrader_주문일지 WHERE 주문요청식별자='req1'").fetchall()}
        closed = journal['closed']
        # 전량 매도 뒤 Stock 평균단가는 0이지만 meta에 남긴 주문 직전 값(70000)으로 손익을 계산할 수 있다.
        self.assertEqual(manager.stocks[CODE].stock.average_price, 0)
        self.assertEqual((closed['code'], closed['side'], closed['average_price']), (CODE, 'sell', '70000'))
        self.assertEqual((closed['order']['filled_quantity'], closed['order']['filled_amount'],
                          closed['order']['trade_status']), (3, '213000', 'filled'))
        self.assertEqual({(body['code'], body['side']) for body in journal.values()}, {(CODE, 'sell')})
        # 추정 비용: 매도 213,000 × (0.015% + 0.20%) + 매수 원가 210,000 × 0.015% = 457.95 + 31.5
        self.assertEqual(D(closed['costs']), D('489.45'))
        execution = json.loads(self.db.execute("SELECT 저장내용 FROM mytrader_주문체결").fetchone()[0])
        self.assertEqual((execution['code'], execution['side']), (CODE, 'sell'))
        self.assertIsInstance(execution['recorded_at'], float)

    async def test_realized_today_counts_loss_and_ignores_buys(self):
        manager = await self.open_ready(stock=Stock(CODE, quantity=3, average_price=D(70000), highest_price=D(70000)))
        self.assertEqual(manager.realized_today(), (D(0), 0, 0))
        await manager.request_order(CODE, 'sell', 3, signal_id='s1', reserve_price=D(1))
        await manager.on_execution(CODE, execution_id='e1', quantity=2, price=D(69000), cumulative_quantity=2)
        # 부분 체결 2주만 반영: (69,000 − 70,000) × 2 = −2,000, 손절 1건
        self.assertEqual(manager.realized_today(), (D(-2000), 0, 1))

    async def test_reconcile_charges_are_saved_as_text_and_deducted_once(self):
        # charges(Decimal)는 _encode로 문자열이 되어 주문일지에 저장되고, 증가분만 현금에서 뺀다.
        manager = await self.open_ready()
        await self.buy(manager)
        snapshot = OrderSnapshot('0000001', 3, D(210200), 0, executions=(('x0', 3, D(70066.67)),))
        await manager.reconcile_order(CODE, snapshot=snapshot, charges=D('31.5'))
        await manager.reconcile_order(CODE, snapshot=snapshot, charges=D('31.5'))  # 같은 누적값: 추가 차감 없음
        self.assertEqual(self.state(manager)['cash'], str(D(1_000_000) - D(210200) - D('31.5')))
        body = json.loads(self.db.execute(
            "SELECT 저장내용 FROM mytrader_주문일지 WHERE 사건종류='reconciliation' ORDER BY rowid DESC").fetchone()[0])
        self.assertEqual(body['charges'], '31.5')
        self.assertFalse(manager.halted)

    async def test_fill_found_only_by_reconcile_is_stored_once(self):
        """실시간 통보 없이 TR 대조로만 확인한 체결도 주문체결에 남긴다(rest- 접두사, 재대조 시 중복 없음)."""
        manager = await self.open_ready()
        await self.buy(manager)
        await manager.on_execution(CODE, execution_id='x0', quantity=1, price=D(70000),
                                   cumulative_quantity=1)
        snapshot = OrderSnapshot('0000001', 3, D(210200), 0,
                                 executions=(('x0', 1, D(70000)), ('x1', 2, D(70100))))
        self.assertTrue(await manager.reconcile_order(CODE, snapshot=snapshot))
        # 실시간으로 받은 x0은 건너뛰고 x1만 rest-x1로 추가된다.
        self.assertEqual(self.state(manager)['meta']['req1']['rest_executions'], ['x1'])
        await manager.reconcile_order(CODE, snapshot=snapshot)  # 같은 스냅샷 재대조: 기본키 충돌 없이 추가 행 없음
        # 대조 뒤 늦게 온 같은 번호의 실시간 체결은 rest-x1과 다른 키라 저장이 실패하지 않는다.
        await manager.on_execution(CODE, execution_id='x1', quantity=2, price=D(70100),
                                   cumulative_quantity=3)
        rows = {key: json.loads(body) for key, body in self.db.execute(
            'SELECT 체결식별자, 저장내용 FROM mytrader_주문체결').fetchall()}
        self.assertEqual(sorted(rows), ['rest-x1', 'x0', 'x1'])
        self.assertIsInstance(rows['rest-x1'].pop('recorded_at'), float)
        self.assertEqual(rows['rest-x1'], {'execution': ['rest-x1', 2, '70100', None],
                                           'decision': {'why': 'test'}, 'source': 'rest',
                                           'code': CODE, 'side': 'buy'})
        self.assertEqual((rows['x0']['source'], rows['x1']['source']), ('realtime', 'realtime'))
        self.assertFalse(manager.halted)

    async def test_fill_by_realtime_event_marks_reconciled(self):
        manager = await self.open_ready()
        await self.buy(manager, quantity=2)
        handled = await manager.on_order_event(event('체결', execution_id='e1', unit_quantity=2,
                                                     unit_price=50000, cumulative_quantity=2, side='2'))
        self.assertTrue(handled)
        active = manager.stocks[CODE].active
        self.assertEqual((active.trade_status, active.reconciled, active.is_finished),
                         ('filled', True, True))
        self.assertEqual(self.state(manager)['stocks'][CODE]['active'],
                         order_json(quantity=2, trade_status='filled', filled_quantity=2,
                                    filled_amount='100000', executions=[['e1', 2, '50000', 2]],
                                    reconciled=True))
        self.assertEqual(self.journal_kinds()[-1], 'order_event')

    async def test_event_before_order_response_is_buffered_then_replayed(self):
        """REST 응답 전에 도착한 체결 통보는 early에 쌓였다가 접수 뒤 반영된다."""
        test = self

        class EarlyEventTRs:
            calls = []

            async def run(self, tr, **params):
                self.calls.append(tr.tr_id)
                await test.manager.on_order_event(event('체결', execution_id='e1', unit_quantity=1,
                                                        unit_price=60000, cumulative_quantity=1))
                test.early_seen = test.state(test.manager)['stocks'][CODE]['early']
                return [SimpleNamespace(주문번호='0000001', return_code=0)]

        self.trs = EarlyEventTRs()
        self.manager = await self.open_ready()
        order = await self.buy(self.manager, quantity=1)
        self.assertEqual(len(self.early_seen), 1)
        self.assertEqual({key: self.early_seen[0][key] for key in ('order_id', 'status', 'execution_id')},
                         {'order_id': '0000001', 'status': '체결', 'execution_id': 'e1'})
        self.assertEqual((order.trade_status, order.filled_quantity, order.reconciled),
                         ('filled', 1, True))
        self.assertEqual(self.state(self.manager)['stocks'][CODE]['early'], [])
        self.assertEqual(self.journal_kinds()[-2:], ['order_event', 'order_response'])


class CancelFlowSnapshotTests(OrderLedgerTestCase):
    """취소 요청 → 접수 → 대조. 잔량이 남으면 취소 상태를 unknown으로 유지하는 분기도 본다."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.manager = await self.open_ready()
        await self.buy(self.manager)

    async def test_full_cancel_then_clear(self):
        order = await self.manager.request_cancel(CODE, reason='테스트 취소')
        self.assertEqual((order.cancel_status, order.cancel_order_id), ('accepted', '0000002'))
        self.assertEqual(self.trs.calls[-1], ('kt10003', {'종목코드': CODE, '원주문번호': '0000001'}))
        self.assertEqual(self.state(self.manager)['meta']['req1'],
                         meta_json(settled='0', cancel_id='cancel1', cancel_reason='테스트 취소',
                                   pending=True))
        self.assertEqual(self.state(self.manager)['stocks'][CODE]['active'],
                         order_json(cancel_status='accepted', cancel_order_id='0000002',
                                    cancel_requested_at='T'))

        snapshot = OrderSnapshot('0000001', 0, D(0), 0, cancelled_quantity=3)
        self.assertTrue(await self.manager.reconcile_order(CODE, snapshot=snapshot))
        self.assertEqual(self.state(self.manager)['stocks'][CODE]['active'],
                         order_json(cancel_status='accepted', cancel_order_id='0000002',
                                    cancel_requested_at='T', trade_status='cancelled',
                                    cancelled_quantity=3, reconciled=True))
        await self.manager.clear_order(CODE)
        self.assertEqual(self.state(self.manager)['stocks'][CODE]['stock'], stock_json())
        self.assertEqual(self.journal_kinds(), ['startup', 'resume', 'order_requested', 'order_response',
                                                'cancel_requested', 'cancel_response', 'reconciliation',
                                                'closed'])
        self.assertEqual(self.state(self.manager)['cash'], '1000000')

    async def test_cancel_with_remaining_quantity_stays_unknown(self):
        await self.manager.request_cancel(CODE)
        snapshot = OrderSnapshot('0000001', 1, D(70000), 2)
        self.assertFalse(await self.manager.reconcile_order(CODE, snapshot=snapshot))
        active = self.manager.stocks[CODE].active
        self.assertEqual((active.status, active.cancel_status, active.needs_reconcile,
                          active.filled_quantity, active.trade_status),
                         ('unknown', 'unknown', True, 1, 'partial'))
        self.assertEqual(self.state(self.manager)['meta']['req1']['pending'], True)
        self.assertEqual(self.state(self.manager)['meta']['req1']['cancel_reason'], '호출자 취소 요청')
        self.assertTrue(self.manager.buy_blocked)

    async def test_failed_reconcile_keeps_cancel_unknown(self):
        """조회 실패(None)와 대조 오류(ValueError) 모두 취소 진행 중이면 cancel=True로 표시한다."""
        await self.manager.request_cancel(CODE)
        self.assertFalse(await self.manager.reconcile_order(CODE))  # fetch가 None
        self.assertEqual(self.manager.stocks[CODE].active.cancel_status, 'unknown')
        bad = OrderSnapshot('0000001', 0, D(0), 5)  # 수량 합이 주문수량을 넘는다
        self.assertFalse(await self.manager.reconcile_order(CODE, snapshot=bad))
        active = self.manager.stocks[CODE].active
        self.assertEqual((active.status, active.cancel_status), ('unknown', 'unknown'))

    async def test_reconcile_without_cancel_keeps_cancel_none(self):
        self.assertFalse(await self.manager.reconcile_order(CODE))
        active = self.manager.stocks[CODE].active
        self.assertEqual((active.status, active.cancel_status), ('unknown', 'none'))

    async def test_interrupted_reconcile_marks_cancel_unknown(self):
        await self.manager.request_cancel(CODE)

        async def cancelled(code, order):
            raise RuntimeError('파서 오류')

        self.manager.fetch = cancelled
        with self.assertRaises(RuntimeError):
            await self.manager.reconcile_order(CODE)
        self.assertEqual(self.manager.stocks[CODE].active.cancel_status, 'unknown')
        self.assertEqual(self.journal_kinds()[-1], 'reconciliation_interrupted')

    async def test_check_pending_uses_cancel_start_time(self):
        """취소 대기 중이면 cancel_requested_at부터, 아니면 requested_at부터 max_wait를 잰다."""
        await self.manager.request_cancel(CODE)
        active = self.manager.stocks[CODE].active
        started = active.cancel_requested_at
        self.assertEqual(await self.manager.check_pending_orders(max_wait=10, now=started + 9), [])
        self.assertEqual(self.manager.stocks[CODE].active.cancel_status, 'accepted')
        pending = await self.manager.check_pending_orders(max_wait=10, now=started + 10)
        self.assertEqual([(o.status, o.cancel_status) for o in pending], [('unknown', 'unknown')])
        self.assertEqual(self.journal_kinds()[-2:], ['pending_check', 'reconciliation'])

    async def test_second_cancel_is_rejected_before_sending(self):
        await self.manager.request_cancel(CODE)
        self.assertTrue(self.manager.stocks[CODE].is_cancelling)
        sent = list(self.trs.calls)
        with self.assertRaisesRegex(ValueError, r'^취소 가능한 접수 주문이 아닙니다$'):
            await self.manager.request_cancel(CODE)
        self.assertEqual(self.trs.calls, sent)
        self.assertEqual(self.journal_kinds()[-1], 'cancel_response')

    async def test_disconnect_marks_cancel_unknown_only_when_cancelling(self):
        self.assertFalse(self.manager.stocks[CODE].is_cancelling)
        await self.manager.disconnect()
        active = self.manager.stocks[CODE].active
        self.assertEqual((active.status, active.cancel_status, self.manager.stocks[CODE].suspended),
                         ('unknown', 'none', True))

    async def test_disconnect_during_cancel(self):
        await self.manager.request_cancel(CODE)
        await self.manager.disconnect()
        self.assertEqual(self.manager.stocks[CODE].active.cancel_status, 'unknown')
        self.assertTrue(self.manager.stocks[CODE].is_cancelling)


class RestartRecoveryTests(OrderLedgerTestCase):
    """같은 DB 장부를 새 OrderManager로 다시 열 때의 복원 결과."""

    async def reopen(self):
        store = OrderStore(self.new_connection(), 'test')
        manager = OrderManager(account='test', store=store, trs=self.trs, fetch=self.fetch,
                               cash=D(0), stocks=(), max_order_quantity=100)
        await manager.open()
        return manager

    async def test_reopen_restores_and_marks_active_unknown(self):
        first = await self.open_ready()
        await self.buy(first)
        before = self.state(first)
        manager = await self.reopen()
        after = self.state(manager)
        self.assertTrue(after['halted'])
        self.assertEqual(after['cash'], before['cash'])
        self.assertEqual(after['signals'], before['signals'])
        # 다시 열면 활성 주문을 unknown으로 바꾸므로 pending만 True가 된다.
        self.assertEqual(after['meta'], {'req1': {**before['meta']['req1'], 'pending': True}})
        self.assertEqual(after['stocks'][CODE]['active'],
                         order_json(status='unknown', needs_reconcile=True))
        self.assertEqual(after['stocks'][CODE]['stock'],
                         stock_json(order_id='0000001', order_side='buy', order_status='unknown',
                                    current_order_id='req1'))
        self.assertEqual(self.journal_kinds()[-1], 'startup')
        # R5: 미해결 종목만 정지(suspended)로 남고 계좌 전체 신규 매수는 막힌다.
        self.assertEqual(await manager.resume(cash=D(1_000_000), positions={CODE: (0, D(0))}), [CODE])
        self.assertTrue(manager.stocks[CODE].suspended and manager.buy_blocked)

    async def test_reopen_during_cancel_marks_cancel_unknown(self):
        first = await self.open_ready()
        await self.buy(first)
        await first.request_cancel(CODE)
        manager = await self.reopen()
        active = manager.stocks[CODE].active
        self.assertEqual((active.status, active.cancel_status, active.cancel_order_id),
                         ('unknown', 'unknown', '0000002'))
        self.assertEqual(manager.meta['req1']['cancel_id'], 'cancel1')

    async def test_quantity_cap_applies_to_buy_only(self):
        # B27: 상한(100주)은 매수에만. 매도는 보유수량 검사만 받는다.
        manager = await self.open_ready(Stock(CODE, quantity=150, average_price=D(100), highest_price=D(100)))
        with self.assertRaisesRegex(ValueError, '주문 한도 초과'):
            await manager.request_order(CODE, 'buy', 101, signal_id='b1', reserve_price=D(1))
        await manager.request_order(CODE, 'sell', 150, signal_id='s1', reserve_price=D(1))
        self.assertEqual(manager.stocks[CODE].active.quantity, 150)

    async def test_reopen_keeps_rejected_order_and_history(self):
        first = await self.open_ready(Stock(CODE, quantity=10, average_price=D(100), highest_price=D(100)))
        await first.request_order(CODE, 'sell', 10, signal_id='s1', reserve_price=D(1))
        await first.on_execution(CODE, execution_id='e1', quantity=10, price=D(110),
                                 cumulative_quantity=10)
        await first.clear_order(CODE)
        self.connections[-1].fail_kind = 'order_requested'
        with self.assertRaises(OSError):
            await first.request_order(CODE, 'buy', 1, signal_id='s2', reserve_price=D(200))
        self.assertEqual(first.stocks[CODE].active.status, 'rejected')
        self.assertTrue(await first.recover_storage())

        manager = await self.reopen()
        restored = manager.stocks[CODE]
        self.assertEqual(restored.active.status, 'rejected')  # 거절 주문은 unknown으로 바꾸지 않는다.
        self.assertEqual([(o.request_id, o.trade_status) for o in restored.history], [('req1', 'filled')])
        self.assertEqual(restored.get_order('req1').executions, (('e1', 10, D(110), 10),))
        self.assertFalse(restored.stock.subscribed)
        self.assertEqual(self.state(manager)['stocks'][CODE]['history'], self.state(first)['stocks'][CODE]['history'])

    async def test_resume_suspends_only_unresolved_stock(self):
        """리뷰 2026-12-04 R5. 한 종목의 미해결이 다른 종목의 매도를 막지 않는다."""
        other = '000660'
        manager = OrderManager(account='test', store=self.store, trs=self.trs, fetch=self.fetch,
                               cash=D(1_000_000), max_order_quantity=100,
                               stocks=(Stock(CODE, quantity=10, average_price=D(100), highest_price=D(100)),
                                       Stock(other, quantity=5, average_price=D(200), highest_price=D(200))))
        await manager.open()
        positions = {CODE: (10, D(100)), other: (5, D(200))}
        manager.stocks[other]._early_events.append(event('접수', order_id='0000009'))
        self.assertEqual(await manager.resume(cash=D(1_000_000), positions=positions), [other])
        self.assertFalse(manager.halted)
        self.assertTrue(manager.buy_blocked)
        with self.assertRaises(ValueError):
            await manager.request_order(other, 'sell', 5, signal_id='s0', reserve_price=D(1))
        order = await manager.request_order(CODE, 'sell', 10, signal_id='s1', reserve_price=D(1))
        self.assertEqual(order.status, 'accepted')

        # 정지 종목이 해소되면 그 종목만 다시 검사해 풀고, 진행 중인 다른 종목 주문과 현금은 건드리지 않는다.
        manager.stocks[other]._early_events.clear()
        self.assertEqual(await manager.resume(cash=D(1), positions=positions), [])
        self.assertFalse(manager.stocks[other].suspended)
        self.assertEqual(manager.cash, D(1_000_000))
        self.assertEqual(manager.stocks[CODE].active.request_id, order.request_id)

    async def test_reopen_drops_finished_orders_of_previous_days(self):
        """리뷰 2026-12-04 R3. 전날 이전 종료 주문은 재시작 때 이력·meta·signals에서 지운다.

        그 결과 보유·주문·이력이 모두 없어진 종목은 장부에서 빠지고, 보유 종목은 남는다.
        """
        held = '000660'
        first = OrderManager(account='test', store=self.store, trs=self.trs, fetch=self.fetch,
                             cash=D(1_000_000), max_order_quantity=100,
                             stocks=(Stock(CODE, quantity=10, average_price=D(100), highest_price=D(100)),
                                     Stock(held, quantity=5, average_price=D(200), highest_price=D(200))))
        await first.open()
        await first.resume(cash=D(1_000_000), positions={CODE: (10, D(100)), held: (5, D(200))})
        await first.request_order(CODE, 'sell', 10, signal_id='s1', reserve_price=D(1))
        await first.on_execution(CODE, execution_id='e1', quantity=10, price=D(110),
                                 cumulative_quantity=10)
        await first.clear_order(CODE)
        history = first.stocks[CODE]._history
        history[0] = replace(history[0], requested_at=time.time() - 2 * 86400)
        await first._save('test')

        manager = await self.reopen()
        self.assertEqual(list(manager.stocks), [held])
        self.assertEqual(manager.stocks[held].stock.quantity, 5)
        self.assertEqual((manager.meta, manager.signals), ({}, {}))
        self.assertEqual(list(self.state(manager)['stocks']), [held])

    async def test_reopen_restores_early_events_and_suspension(self):
        """응답 전 통보가 남은 채 전송이 실패하면 early가 장부에 남고 재시작 뒤에도 재개를 막는다."""
        test = self

        class LostResponseTRs:
            calls = []

            async def run(self, tr, **params):
                self.calls.append(tr.tr_id)
                await test.first.on_order_event(event('접수', order_id='0000009'))
                raise OSError('응답 유실')

        self.trs = LostResponseTRs()
        self.first = await self.open_ready()
        order = await self.buy(self.first, quantity=1)
        self.assertEqual((order.status, order.order_id), ('unknown', None))
        saved = self.state(self.first)['stocks'][CODE]
        self.assertEqual([e['order_id'] for e in saved['early']], ['0000009'])

        manager = await self.reopen()
        restored = manager.stocks[CODE]
        self.assertEqual(self.state(manager)['stocks'][CODE]['early'], saved['early'])
        self.assertEqual(restored.suspended, saved['suspended'])
        # R5: 미해결 종목만 정지(suspended)로 남고 계좌 전체 신규 매수는 막힌다.
        self.assertEqual(await manager.resume(cash=D(1_000_000), positions={CODE: (0, D(0))}), [CODE])
        self.assertTrue(manager.stocks[CODE].suspended and manager.buy_blocked)

    async def test_sync_cash_only_when_idle_and_unchanged(self):
        # B28: 주문이 없고 조회 중 장부 현금이 바뀌지 않았을 때만 계좌 현금(비용 반영)으로 맞춘다.
        manager = await self.open_ready()
        self.assertFalse(await manager.sync_cash(D(999_000), expected=D(1_000_001)))  # 조회 중 체결 반영
        self.assertEqual(manager.cash, D(1_000_000))
        self.assertTrue(await manager.sync_cash(D(999_000), expected=D(1_000_000)))
        self.assertEqual((manager.cash, self.journal_kinds()[-1]), (D(999_000), 'cash_sync'))
        self.assertFalse(await manager.sync_cash(D(999_000), expected=D(999_000)))  # 같은 값은 저장 안 함
        await self.buy(manager)
        self.assertFalse(await manager.sync_cash(D(500_000), expected=D(999_000)))  # 진행 중 주문
        self.assertEqual(manager.cash, D(999_000))

    async def test_resume_rejects_leftover_early_events_without_active(self):
        manager = await self.open_ready()
        await manager.disconnect()
        manager.stocks[CODE]._early_events.append(event('접수'))
        # R5: 미해결 종목만 정지(suspended)로 남고 계좌 전체 신규 매수는 막힌다.
        self.assertEqual(await manager.resume(cash=D(1_000_000), positions={CODE: (0, D(0))}), [CODE])
        self.assertTrue(manager.stocks[CODE].suspended and manager.buy_blocked)


if __name__ == '__main__':
    unittest.main()
