"""코드 리뷰(docs/code-review-2026-11-30.md)의 Critical 3건 회귀 테스트.

C1: KT00009 체결 조회가 실제 TR 요청 검증(build_payload)을 통과하는지
C2: 반올림 없는 장부 평균단가와 증권사 정수 평균매입가를 같은 포지션으로 보는지
C3: DB 저장 실패 뒤 새 연결로 장부를 복구해 다시 주문할 수 있는지

실서버·MariaDB 없이 실행한다. 장부 테이블은 SQLite로 같은 SQL을 실행하며,
MariaDB 방언(ENGINE, COLLATE 등)과 GET_LOCK은 검증 범위가 아니다.
"""
import sqlite3
import unittest
from datetime import datetime
from decimal import Decimal as D
from types import SimpleNamespace
from unittest.mock import AsyncMock

from mydaytrader.time_utils import KST
from mydaytrader.trading.order_management import OrderManager
from mydaytrader.trading.order_store import OrderStore
from mydaytrader.trading.stock_management import Order, Stock, same_position
from mydaytrader.trading.account import TradingAccount

# MyTrader 의 sql/mytrader.sql의 주문 장부 3개 테이블에서 SQLite가 이해하는 부분만 옮겼다.
LEDGER_DDL = """
CREATE TABLE mytrader_주문계좌상태 (계좌식별자 TEXT PRIMARY KEY, 장부버전 INTEGER NOT NULL, 저장내용 TEXT NOT NULL);
CREATE TABLE mytrader_주문일지 (사건식별자 TEXT PRIMARY KEY, 계좌식별자 TEXT NOT NULL, 주문요청식별자 TEXT NOT NULL,
                     사건종류 TEXT NOT NULL, 저장내용 TEXT NOT NULL);
CREATE TABLE mytrader_주문체결 (계좌식별자 TEXT NOT NULL, 주문요청식별자 TEXT NOT NULL, 체결식별자 TEXT NOT NULL,
                     저장내용 TEXT NOT NULL, PRIMARY KEY (계좌식별자, 주문요청식별자, 체결식별자));
"""


class SqliteConnection:
    """MyDB 전용 연결(Connection) 중 OrderStore가 쓰는 메서드만 흉내 낸다. 같은 DB를 여러 연결이 공유한다.

    SQL 의 값 자리(:이름)는 sqlite3 도 그대로 받는다.
    """

    def __init__(self, db):
        self.db = db
        self.fail_kind = None      # 이 사건종류의 주문일지 INSERT에서 실패시킨다.
        self.fail_after_commit = False  # 커밋은 반영하고 응답만 유실된 상황을 만든다.
        self.closed = False

    def _run(self, sql, params=None):
        if self.closed:
            raise OSError('connection closed')
        return self.db.execute(sql, params or {})

    async def begin(self):
        self.db.execute('BEGIN')

    async def commit(self):
        self.db.commit()
        if self.fail_after_commit:
            raise OSError('commit response lost')

    async def rollback(self):
        self.db.rollback()

    async def close(self):
        self.closed = True

    async def ping(self):
        self._run('SELECT 1')

    async def execute(self, sql, params=None):
        return self._run(sql, params).rowcount

    async def fetch_one(self, sql, params=None):
        return self._run(sql, params).fetchone()

    async def fetch_value(self, sql, params=None):
        row = self._run(sql, params).fetchone()
        return None if row is None else row[0]

    async def insert(self, table, rows):
        for row in rows:
            if table == 'mytrader_주문일지' and self.fail_kind == row['사건종류']:
                raise OSError('injected journal failure')
            self._run(f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join(':' + k for k in row)})", row)


class FakeTRs:
    """주문 전송 대역. 주문번호를 순서대로 발급한다."""

    def __init__(self):
        self.calls = []

    async def run(self, tr, **params):
        self.calls.append((tr.tr_id, params))
        return [SimpleNamespace(주문번호=f'{len(self.calls):07}', return_code=0)]


class ValidatingTRs:
    """AsyncMock과 달리 실제 TR 객체의 build_payload를 실행해 필수 항목 누락을 잡는다."""

    def __init__(self, responses):
        self.responses = responses
        self.payloads = {}

    async def run(self, tr, **params):
        self.payloads[tr.tr_id] = tr.build_payload(**params)
        return [tr.response_model.model_validate(self.responses[tr.tr_id])]


class KT00009SnapshotTests(unittest.IsolatedAsyncioTestCase):
    """C1: 이전 코드는 `거래소`만 넘겨 KT00009 build_payload에서 ValueError가 났다."""

    def order(self):
        requested = datetime(2026, 11, 30, 10, 0, tzinfo=KST).timestamp()
        return Order('r1', 'buy', 3, order_id='0000001', status='accepted', requested_at=requested)

    def responses(self, fills):
        return {
            'kt00007': {'acnt_ord_cntr_prps_dtl': [{
                'stk_cd': 'A005930', 'ord_no': '0000001', 'dmst_stex_tp': 'KRX',
                'io_tp_nm': '현금매수', 'ord_qty': 3, 'ord_remnq': 0}]},
            'kt00009': {'acnt_ord_cntr_prst_array': fills},
        }

    @staticmethod
    def fill(number, quantity, price):
        return {'ord_no': '0000001', 'stk_cd': 'A005930', 'dmst_stex_tp': 'KRX',
                'io_tp_nm': '현금매수', 'cntr_no': number, 'cntr_qty': str(quantity),
                'cntr_uv': str(price)}

    async def test_snapshot_passes_real_payload_validation(self):
        trs = ValidatingTRs(self.responses([self.fill('1', 1, 70000), self.fill('2', 2, 70100)]))
        snapshot = await TradingAccount(trs, '1234567890').snapshot('005930', self.order())
        self.assertIsNotNone(snapshot)
        self.assertEqual((snapshot.filled_quantity, snapshot.filled_amount), (3, D(210200)))
        self.assertEqual(trs.payloads['kt00009']['dmst_stex_tp'], 'KRX')
        self.assertEqual(trs.payloads['kt00009']['ord_dt'], '20261130')

    async def test_fill_count_mismatch_still_returns_no_evidence(self):
        # 체결 합계가 주문수량과 맞지 않으면 기존처럼 "근거 없음"으로 남아야 한다.
        trs = ValidatingTRs(self.responses([self.fill('1', 1, 70000)]))
        self.assertIsNone(await TradingAccount(trs, '1234567890').snapshot('005930', self.order()))


class EmptyExecutionRowSnapshotTests(KT00009SnapshotTests):
    """리뷰 2026-12-04 R9. 체결번호·체결수량이 빈 접수 행은 건너뛰고 대조를 이어 간다."""

    async def test_unfilled_row_is_skipped(self):
        empty = {**self.fill('', 0, 0), 'cntr_qty': '', 'cntr_uv': ''}
        trs = ValidatingTRs(self.responses([empty, self.fill('1', 1, 70000), self.fill('2', 2, 70100)]))
        snapshot = await TradingAccount(trs, '1234567890').snapshot('005930', self.order())
        self.assertEqual((snapshot.filled_quantity, snapshot.filled_amount), (3, D(210200)))

    async def test_row_with_quantity_but_no_number_is_still_rejected(self):
        broken = self.fill('', 1, 70000)
        trs = ValidatingTRs(self.responses([broken, self.fill('2', 2, 70100)]))
        self.assertIsNone(await TradingAccount(trs, '1234567890').snapshot('005930', self.order()))


class LostCancelResponseSnapshotTests(KT00009SnapshotTests):
    """리뷰 2026-12-04 R4. 취소 응답을 잃어 취소 주문번호를 모를 때도 대조한다."""

    def responses_with_cancels(self, *cancel_numbers):
        responses = self.responses([self.fill('1', 1, 70000)])
        for number in cancel_numbers:
            responses['kt00007']['acnt_ord_cntr_prps_dtl'].append({
                'stk_cd': 'A005930', 'ord_no': number, 'ori_ord': '0000001', 'dmst_stex_tp': 'KRX',
                'io_tp_nm': '현금매수', 'mdfy_cncl': '매수취소', 'cnfm_tm': '100100', 'cnfm_qty': '2'})
        return responses

    async def test_single_cancel_row_is_used_and_number_kept(self):
        trs = ValidatingTRs(self.responses_with_cancels('0000002'))
        snapshot = await TradingAccount(trs, '1234567890').snapshot('005930', self.order())
        self.assertEqual((snapshot.filled_quantity, snapshot.cancelled_quantity, snapshot.cancel_order_id),
                         (1, 2, '0000002'))

    async def test_several_cancel_rows_stay_without_evidence(self):
        trs = ValidatingTRs(self.responses_with_cancels('0000002', '0000003'))
        self.assertIsNone(await TradingAccount(trs, '1234567890').snapshot('005930', self.order()))


class IdentifyAccountTests(unittest.IsolatedAsyncioTestCase):
    """ka00001은 8자리 계좌번호 뒤에 상품코드 2자리를 붙여 10자리로 돌려준다."""

    async def identify(self, given, server='1234567811'):
        broker = TradingAccount(ValidatingTRs({'ka00001': {'acctNo': server}}), given)
        await broker.identify()
        return broker.account

    async def test_eight_or_ten_digits_match_server_number(self):
        # 사용자가 8자리·10자리·생략 중 무엇을 줘도 이후에는 서버의 10자리를 쓴다.
        for given in ('12345678', '1234567811', None):
            self.assertEqual(await self.identify(given), '1234567811')

    async def test_mismatch_or_bad_server_format_is_rejected(self):
        for given in ('87654321', '1234567810'):
            with self.assertRaisesRegex(ValueError, '일치하지'):
                await self.identify(given)
        with self.assertRaisesRegex(ValueError, '형식'):
            await self.identify('12345678', server='12345678')


class SamePositionTests(unittest.TestCase):
    """C2: 장부 평균단가 70066.666…과 증권사 평균매입가 70066/70067을 같은 값으로 본다."""

    def test_fractional_average_matches_broker_integer(self):
        average = (D(70000) + D(70100) * 2) / 3
        self.assertTrue(same_position(3, average, 3, 70066))   # 버림
        self.assertTrue(same_position(3, average, 3, 70067))   # 반올림
        self.assertTrue(same_position(0, D(0), 0, 0))

    def test_real_differences_are_still_detected(self):
        self.assertFalse(same_position(3, D(70066), 3, 70067))  # 정확히 1원 차이는 불일치
        self.assertFalse(same_position(3, D('70066.5'), 2, 70066))  # 수량 불일치
        self.assertFalse(same_position(3, D(70000), 3, 69000))


class LedgerTestCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = sqlite3.connect(':memory:', isolation_level=None)
        self.addCleanup(self.db.close)
        self.db.executescript(LEDGER_DDL)
        self.connections = []
        self.connection = self.new_connection()
        self.trs = FakeTRs()

        async def connect():
            return self.new_connection()

        self.store = OrderStore(self.connection, 'test', connect=connect)

    def new_connection(self):
        connection = SqliteConnection(self.db)
        self.connections.append(connection)
        return connection

    async def open_manager(self, stocks, cash=D(1_000_000)):
        async def no_snapshot(code, order):
            return None
        manager = OrderManager(account='test', store=self.store, trs=self.trs, fetch=no_snapshot,
                               cash=cash, stocks=stocks, max_order_quantity=100)
        await manager.open()
        return manager

    def journal_kinds(self):
        return [row[0] for row in self.db.execute('SELECT 사건종류 FROM mytrader_주문일지')]


class ResumeAverageTests(LedgerTestCase):
    """C2: resume이 분할 체결로 생긴 소수 평균단가 때문에 매번 실패하던 문제."""

    async def test_resume_accepts_broker_integer_average(self):
        average = (D(70000) + D(70100) * 2) / 3
        manager = await self.open_manager((Stock('005930', quantity=3, average_price=average,
                                                 highest_price=D(70100)),))
        await manager.resume(cash=D(1_000_000), positions={'005930': (3, D(70066))})
        self.assertFalse(manager.halted)

    async def test_resume_still_rejects_real_mismatch(self):
        manager = await self.open_manager((Stock('005930', quantity=3, average_price=D(70000),
                                                 highest_price=D(70000)),))
        # R5: 불일치 종목만 정지하고 계좌 전체 신규 매수를 막는다.
        self.assertEqual(await manager.resume(cash=D(1_000_000), positions={'005930': (3, D(71000))}),
                         ['005930'])
        self.assertTrue(manager.stocks['005930'].suspended)
        self.assertTrue(manager.buy_blocked)


class StorageRecoveryTests(LedgerTestCase):
    """C3: 이전에는 저장이 한 번 실패하면 그날 매도까지 영구히 막혔다."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.manager = await self.open_manager((Stock('005930', quantity=10, average_price=D(100),
                                                      highest_price=D(100)),))
        await self.manager.resume(cash=D(1_000_000), positions={'005930': (10, D(100))})

    async def resume(self):
        await self.manager.resume(cash=D(1_000_000), positions={'005930': (10, D(100))})

    async def sell(self, signal):
        return await self.manager.request_order('005930', 'sell', 10, signal_id=signal,
                                                reserve_price=D(1))

    async def test_ping_keeps_connection_and_failure_marks_storage_failed(self):
        await self.manager.ping_storage()
        self.assertFalse(self.manager.storage_failed)
        # 연결이 죽어 핑이 실패하면 저장 실패와 같은 상태가 되고, recover_storage가 새 연결로 복구한다.
        self.store.ping = AsyncMock(side_effect=OSError('끊김'))
        with self.assertRaises(OSError):
            await self.manager.ping_storage()
        self.assertTrue(self.manager.storage_failed and self.manager.halted)
        await self.manager.ping_storage()  # 실패 상태에서는 다시 보내지 않는다
        self.assertEqual(self.store.ping.await_count, 1)
        del self.store.ping
        self.assertTrue(await self.manager.recover_storage())
        await self.manager.ping_storage()

    async def test_failed_request_is_not_sent_and_recovery_allows_sell(self):
        self.connection.fail_kind = 'order_requested'
        with self.assertRaises(OSError):
            await self.sell('s1')
        self.assertTrue(self.manager.storage_failed)
        self.assertFalse(self.trs.calls)
        # 전송하지 않은 요청은 거절로 닫혀 복구 뒤 '응답 대기'로 남지 않는다.
        self.assertEqual(self.manager.stocks['005930'].active.status, 'rejected')
        with self.assertRaises(RuntimeError):
            await self.sell('s2')

        self.assertTrue(await self.manager.recover_storage())
        self.assertTrue(self.connection.closed)
        self.assertIs(self.store.connection, self.connections[-1])
        self.assertTrue(self.manager.halted)  # 복구 직후에는 계좌 대조 전까지 정지 상태다.
        self.assertIn('storage_recovered', self.journal_kinds())

        await self.manager.clear_order('005930')
        await self.resume()
        order = await self.sell('s3')
        self.assertEqual((order.status, order.order_id), ('accepted', '0000001'))
        self.assertEqual(len(self.trs.calls), 1)

    async def test_recover_when_failed_commit_was_actually_applied(self):
        # 커밋은 DB에 반영됐지만 응답이 유실되면 DB 장부버전이 메모리보다 1 앞선다.
        self.connection.fail_after_commit = True
        with self.assertRaises(OSError):
            await self.sell('s1')
        before = self.store.version
        self.assertTrue(await self.manager.recover_storage())
        self.assertEqual(self.store.version, before + 2)  # 반영된 커밋 + 복구 기록
        stored = self.db.execute('SELECT 장부버전 FROM mytrader_주문계좌상태').fetchone()[0]
        self.assertEqual(stored, self.store.version)

    async def test_refuses_to_overwrite_ledger_changed_by_other_process(self):
        self.connection.fail_kind = 'order_requested'
        with self.assertRaises(OSError):
            await self.sell('s1')
        self.db.execute('UPDATE mytrader_주문계좌상태 SET 장부버전=장부버전+5')
        with self.assertRaisesRegex(RuntimeError, '다른 주문 관리자'):
            await self.manager.recover_storage()
        self.assertTrue(self.manager.storage_failed)

    async def test_failed_reconnect_can_be_retried(self):
        self.connection.fail_kind = 'order_requested'
        with self.assertRaises(OSError):
            await self.sell('s1')
        original = self.store._connect
        attempts = []

        async def broken():
            attempts.append(1)
            raise OSError('db down')

        self.store._connect = broken
        with self.assertRaises(OSError):
            await self.manager.recover_storage()
        self.assertTrue(self.manager.storage_failed)
        self.store._connect = original
        self.assertTrue(await self.manager.recover_storage())
        self.assertEqual(len(attempts), 1)

    async def test_failed_cancel_save_restores_order_for_retry(self):
        order = await self.sell('s1')
        self.assertEqual(order.status, 'accepted')
        self.connections[-1].fail_kind = 'cancel_requested'
        with self.assertRaises(OSError):
            await self.manager.request_cancel('005930')
        self.assertEqual(len(self.trs.calls), 1)  # 취소는 전송되지 않았다.
        # 취소 요청 전 상태로 되돌아가 15시 청산의 '잔량 취소' 조건(cancel_status none)을 다시 만족한다.
        active = self.manager.stocks['005930'].active
        self.assertEqual((active.cancel_status, active.status), ('none', 'accepted'))
        self.assertIsNone(self.manager.meta[active.request_id]['cancel_id'])
        self.assertTrue(await self.manager.recover_storage())
        self.assertEqual(self.manager.stocks['005930'].active.cancel_status, 'none')

    async def test_no_recovery_needed_returns_false(self):
        self.assertFalse(await self.manager.recover_storage())

    async def test_store_without_connect_cannot_recover(self):
        store = OrderStore(self.new_connection(), 'test')
        with self.assertRaises(RuntimeError):
            await store.reconnect()


if __name__ == '__main__':
    unittest.main()
