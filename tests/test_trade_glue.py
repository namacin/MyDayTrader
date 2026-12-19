"""MyTrader 에서 옮긴 매매 코드를 이 프로젝트(MyDB·MyBrokers·settings.toml)에 잇는 부분의 테스트. 실서버·DB 없이 돈다."""
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from mybrokers.brokers.kiwoom.trs_account import KT00001
from mybrokers.brokers.kiwoom.trs_order import KT10000, KT10001
from mydb import LockTimeout

from mydaytrader import broker, db, settings, stages
from mydaytrader.time_utils import KST
from mydaytrader.trading import app


class FlatSettingsTests(unittest.TestCase):
    def test_sections_become_dotted_names_without_env_files(self):
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / "settings.toml"
            file.write_text('[env_files]\nsys = ".sys_env"\n[market]\nopen = "09:00"\n[trading]\nmax_stocks = 10\n', encoding="utf-8")
            self.assertEqual(settings.flat(file), {"market.open": "09:00", "trading.max_stocks": "10"})
            self.assertEqual(settings.flat(Path(folder) / "none.toml"), {})  # 파일이 없으면 기본값을 쓰게 빈 dict


class FakeDb:
    """시장 → 마지막 저장일. latest_saved_date 가 부르는 fetch_value 만 흉내 낸다."""

    def __init__(self, latest):
        self.latest = latest

    async def fetch_value(self, sql, params):
        return self.latest.get(params["market"])


class SavedDateTests(unittest.IsolatedAsyncioTestCase):
    async def test_earliest_market_date_is_used(self):
        fake = FakeDb({"KOSPI": date(2026, 12, 18), "KOSDAQ": date(2026, 12, 17)})  # 코스닥이 하루 뒤처졌다
        self.assertEqual(await db.latest_saved_date(fake, "일별주가정보", "시장구분", ("KOSPI", "KOSDAQ")), date(2026, 12, 17))

    async def test_market_without_rows_is_an_error(self):
        with self.assertRaises(ValueError):
            await db.latest_saved_date(FakeDb({"KOSPI": date(2026, 12, 18)}), "일별주가정보", "시장구분", ("KOSPI", "KOSDAQ"))

    async def test_stage_stops_when_daily_bars_are_behind(self):
        fake = FakeDb({"KOSPI": date(2026, 12, 17), "KOSDAQ": date(2026, 12, 17)})
        with self.assertRaisesRegex(RuntimeError, "2026-12-17까지만"):
            await stages.require_collected(fake, date(2026, 12, 18))
        await stages.require_collected(fake, date(2026, 12, 17))  # 기준일까지 있으면 통과


class StageListTests(unittest.TestCase):
    def test_collect_stage_is_gone_and_numbers_start_at_two(self):
        self.assertEqual(stages.STAGES, ("calc-indicator", "market-trend", "select", "stock", "account"))
        lines = stages.stage_lines().splitlines()
        self.assertTrue(lines[0].lstrip().startswith("2단계  uv run calc-indicator"))
        self.assertTrue(lines[-1].lstrip().startswith("6단계  uv run account"))


class EnvironmentTests(unittest.TestCase):
    def test_names(self):
        self.assertEqual(broker.kiwoom_environment("production"), "real")
        self.assertEqual(broker.kiwoom_environment("mock"), "mock")
        self.assertEqual(broker.credential_prefix("real"), "KIWOOM_REAL_")
        with self.assertRaises(ValueError):
            broker.kiwoom_environment("demo")


class OrderTimeGuardTests(unittest.IsolatedAsyncioTestCase):
    """주문 TR 은 보내는 순간의 시각으로 다시 검사하고, 막히면 HTTP 요청을 하지 않는다."""

    def rest(self, trading_date):
        rest = broker.TradingRest.__new__(broker.TradingRest)  # 접속 없이 _send 의 검사만 본다
        rest.trading_date = trading_date
        rest._get_token = AsyncMock(return_value="token")
        return rest

    async def send(self, rest, tr, now):
        with patch.object(broker, "datetime", SimpleNamespace(now=lambda tz: now)), \
                patch.object(broker.KiwoomRest, "_send", AsyncMock(return_value="sent")) as sent:
            try:
                return await rest._send(tr, "/api/dostk/ordr", {}, {}), sent.await_count
            except broker.OrderNotSentError:
                return "blocked", sent.await_count

    async def test_buy_only_in_entry_window_and_sell_until_close(self):
        day = date(2026, 11, 30)
        at = lambda h, m: datetime(2026, 11, 30, h, m, tzinfo=KST)
        rest = self.rest(day)
        self.assertEqual(await self.send(rest, KT10000(), at(9, 0)), ("blocked", 0))    # 매수 시작(09:05) 전
        self.assertEqual(await self.send(rest, KT10000(), at(10, 0)), ("sent", 1))
        self.assertEqual(await self.send(rest, KT10000(), at(15, 0)), ("blocked", 0))   # 매수 마감
        self.assertEqual(await self.send(rest, KT10001(), at(15, 10)), ("sent", 1))     # 청산 매도는 마감 전까지
        self.assertEqual(await self.send(rest, KT10001(), at(15, 30)), ("blocked", 0))  # 장 마감
        self.assertEqual(await self.send(rest, KT10001(), at(10, 0) + timedelta(days=1)), ("blocked", 0))  # 다른 날

    async def test_queries_and_stage_commands_are_not_checked(self):
        late = datetime(2026, 11, 30, 20, 0, tzinfo=KST)
        self.assertEqual(await self.send(self.rest(date(2026, 11, 30)), KT00001(), late), ("sent", 1))
        self.assertEqual(await self.send(self.rest(None), KT10001(), late), ("sent", 1))  # trading_date 가 없으면 검사하지 않는다

    async def test_token_failure_means_order_was_not_sent(self):
        rest = self.rest(None)
        rest._get_token = AsyncMock(side_effect=OSError("down"))
        self.assertEqual(await self.send(rest, KT10001(), datetime(2026, 11, 30, 10, 0, tzinfo=KST)), ("blocked", 0))


class LedgerConnectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_lock_held_by_other_program_closes_connection(self):
        connection = SimpleNamespace(lock=AsyncMock(side_effect=LockTimeout("busy")), close=AsyncMock())
        fake = SimpleNamespace(connect=AsyncMock(return_value=connection))
        with self.assertRaisesRegex(RuntimeError, "실행 중"):
            await app.open_ledger_connection(fake, "1234567811", wait=0)
        connection.lock.assert_awaited_once_with("mytrader-1234567811", wait=0)
        connection.close.assert_awaited_once()

    async def test_lock_acquired_returns_connection(self):
        connection = SimpleNamespace(lock=AsyncMock(), execute=AsyncMock(), rollback=AsyncMock(), close=AsyncMock())
        fake = SimpleNamespace(connect=AsyncMock(return_value=connection))
        self.assertIs(await app.open_ledger_connection(fake, "1234567811", wait=0), connection)
        connection.close.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
