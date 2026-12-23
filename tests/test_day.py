"""7단계(TradingDay 분리) 동작 고정 테스트.

TradingDay를 trading/day.py로 옮기고 중복 판정을 헬퍼로 빼기 전에, 가짜 계좌·세션과
SQLite 장부(test_critical_fixes.LedgerTestCase)로 지금 결과를 그대로 고정한다.
2026-12-05 옛 경로 재export를 없앤 뒤로는 `mydaytrader.trading.day.TradingDay`로 부른다.

모듈 전역 이름(uuid4, monotonic, RealtimeSession 등)은 가짜로 바꾸지 않는다. 옮긴 뒤에는 patch 경로가
달라지기 때문이다. 신호 ID(uuid4 hex)는 형식만 확인하고, 장부에 기록된 값과 같은지로 연결을 확인한다.

이미 다른 곳에서 고정한 동작은 다시 단언하지 않는다.
- 정상 진입의 TR 호출 순서, VI·기준가 차단: test_medium_fixes.EntryGuardTests (M1·M9)
- 후보 밖 보유의 손절·트레일링 TR 호출, 정규장 밖 무평가: test_high_fixes.CarriedHoldingExitTests (H4)
- 외부 주문 기본값 미취소·경고 1회, 옵트인 재시도 3회: test_high_fixes.ExternalOrderTests (H5)
- 09:02 청산 평가: test_low_fixes.OpeningExitTests (L2)
"""
import io
import json
import re
import time
import unittest
from contextlib import redirect_stdout
from dataclasses import asdict, replace
from datetime import date, datetime, timedelta
from decimal import Decimal as D
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from mydaytrader.trading.stock_management import Stock
from mydaytrader.strategy.regime_cross_strategy import EntryDecision, EntryStrategy, ExitStrategy, Position, Regime, break_even_price
from mydaytrader.strategy.stock_selection import Candidate, CandidateBatch, RiskManager, SelectionStrategy
from mydaytrader.trading.account import AccountView
from mydaytrader.trading.preparation import load_stage_stocks, save_stage_stocks
from mydaytrader.trading.day import TradingDay
from mydaytrader.trading.day import basis
from mydaytrader.time_utils import KST
from mybrokers.brokers.kiwoom.trs_account_orders import KT00007Response
from test_critical_fixes import FakeTRs, LedgerTestCase

DAY = date(2026, 11, 30)  # 월요일, XKRX 거래일


def at(hour, minute=0):
    return datetime(2026, 11, 30, hour, minute, tzinfo=KST)

SIGNAL_ID = re.compile(r"^[0-9a-f]{32}$")
# 평균가 10,000원의 실전 본전가(수수료 0.015%×2 + 세금 0.20% 포함, 약 10,023원). 손절가는 그 -3%(약 9,722원)다.
COSTS = (0.00015, 0.002)  # (수수료율, 매도 세율): .env 기본값의 실전 비율
BE = break_even_price(10000.0, *COSTS)
CANDIDATE = Candidate("005930", "KOSPI", Regime.UP_LOW, (SelectionStrategy.PULLBACK,), 1,
                      close=10000.0, range_high=10500.0, range_low=9500.0, ma_short=9900.0)


def held(code, quantity, average):
    return Stock(code, quantity=quantity, average_price=D(average), highest_price=D(average))


def holding(quantity, average=10000, sellable=None):
    # 현재가·평가손익·수익률은 1분마다 남기는 [계좌] 줄(report_account)이 읽는다.
    return NS(종목명="삼성전자", 보유수량=quantity, 매매가능수량=quantity if sellable is None else sellable, 평균매입가=average,
              현재가=average, 평가손익=0, 수익률=0)


def order_row(code, *, exchange="KRX", quantity="2", remaining="1"):
    return NS(종목코드="A" + code, 종목명="테스트종목", 거래소구분텍스트=exchange, 주문구분="+매수", 주문수량=quantity, 미체결수량=remaining)


class SessionTRs(FakeTRs):
    """주문 TR은 FakeTRs처럼 번호를 발급하고, 시세·주문내역 조회는 정해 둔 응답을 돌려준다."""

    def __init__(self):
        super().__init__()
        self.kt00007 = []
        self.ka10001 = NS(상한가="13000", 기준가="10000")

    async def run(self, tr, **params):
        if tr.tr_id == "ka10001":
            self.calls.append((tr.tr_id, params))
            return [self.ka10001]
        if tr.tr_id == "kt00007":
            self.calls.append((tr.tr_id, params))
            return [KT00007Response.model_validate({"acnt_ord_cntr_prps_dtl": self.kt00007})]
        return await super().run(tr, **params)


class SessionCase(LedgerTestCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.trs = SessionTRs()

    async def open_app(self, *, ledger, view, now, cancel_external=False):
        self.manager = await self.open_manager(tuple(ledger))
        await self.manager.resume(cash=D(1_000_000), positions={
            s.stock_code: (s.quantity, s.average_price) for s in ledger})
        self.view, self.view_calls = view, 0

        async def get_view():
            self.view_calls += 1
            if isinstance(self.view, Exception):
                raise self.view
            return self.view

        # request_order의 인자(decision 포함)를 기록한 뒤 실제 장부 주문을 그대로 실행한다.
        self.orders = []
        original = self.manager.request_order

        async def record(code, side, quantity, **kwargs):
            self.orders.append((code, side, quantity, kwargs))
            return await original(code, side, quantity, **kwargs)

        self.manager.request_order = record
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        app = TradingDay(NS(day=DAY, cancel_external_orders=cancel_external), None,
                         NS(view=get_view, trs=self.trs, account="test"), self.manager, "",
                         self.directory, now=lambda: now)
        app.synced, app.generation = True, 1
        app.cost_ratios = COSTS
        return app

    def attach_session(self, app, event, codes, *, state="running", generation=1, account_errors=0):
        app.task = NS(done=lambda: False)
        self.subscriptions = []
        subscribed = list(codes)

        async def subscribe(code):
            self.subscriptions.append(("+", code))
            subscribed.append(code)

        async def unsubscribe(code):
            self.subscriptions.append(("-", code))
            subscribed.remove(code)

        app.session = NS(status=lambda: NS(state=state, generation=generation, account_errors=account_errors),
                         subscribed_codes=subscribed, is_current=lambda _: True,
                         subscribe_stock=subscribe, unsubscribe_stock=unsubscribe,
                         snapshot=lambda _: NS(trade_valid=True, trade=event, vi=None))

    def tr_ids(self):
        return [tr_id for tr_id, _ in self.trs.calls]


class EntryTests(SessionCase):
    """진입과 계좌 단위 매수 차단 3가지(외부 주문, 잔고 불일치, 5종목 상한)."""

    async def entry_app(self, *, ledger=(), holdings=None, orders=None):
        view = AccountView(D(1_000_000), D(1_000_000), holdings or {}, orders or {})
        app = await self.open_app(ledger=(Stock("005930"), *ledger), view=view, now=at(10))
        app.candidates = {"005930": CANDIDATE}
        app.state["opening_cash"] = "1000000"
        app.risk = RiskManager(DAY, 1_000_000.0, state_path=self.directory / "risk.json")
        self.decisions = []

        def evaluate_entry(market, code, flags, now, **kwargs):
            self.decisions.append((market, code, flags, now, kwargs))
            return EntryDecision(True, EntryStrategy.PULLBACK, (EntryStrategy.PULLBACK,), "테스트")

        app.batch = NS(evaluate_entry=evaluate_entry, as_of=date(2026, 11, 27))
        event = NS(generation=1, price=10000)
        self.attach_session(app, event, ["005930"])
        app.bars["005930"] = NS(latest={"price": 10000})
        app.updated["005930"] = event
        return app

    async def test_entry_records_position_and_sends_budgeted_buy(self):
        app = await self.entry_app()
        await app.pulse(allow_buy=True)
        # 상한가 13,000원 × 1.005 = 예약단가 13,065원. 시작 예산 1/5(200,000원) // 13,065 = 15주.
        reserve = D("13065.000")
        self.assertEqual(app.ceilings, {"005930": reserve})
        self.assertEqual(len(self.orders), 1)
        code, side, quantity, kwargs = self.orders[0]
        self.assertEqual((code, side, quantity, kwargs["reserve_price"]), ("005930", "buy", 15, reserve))
        signal_id = kwargs["signal_id"]
        self.assertRegex(signal_id, SIGNAL_ID)
        self.assertEqual(app.state["positions"],
                         {"005930": {"name": EntryStrategy.PULLBACK, "peak": 10000, "signal_id": signal_id,
                                     "breakout_level": None}})  # 분봉 20개 전 가짜 신호라 기준선 없음
        self.assertEqual(json.loads((self.directory / "day.json").read_text(encoding="utf8"))["positions"],
                         app.state["positions"])
        self.assertEqual(kwargs["decision"], {
            "as_of": "2026-11-27", "observed_at": at(10).isoformat(), "candidate": asdict(CANDIDATE),
            "entry": asdict(EntryDecision(True, EntryStrategy.PULLBACK, (EntryStrategy.PULLBACK,), "테스트")),
            "signals": {"price": 10000}, "reserve_price": reserve,
            "opening_cash": "1000000", "available_cash": D(1_000_000),
            "basis": basis(CANDIDATE, (EntryStrategy.PULLBACK,))})
        self.assertEqual(self.trs.calls[-1], ("kt10000", {"종목코드": "005930", "수량": 15}))
        # evaluate_entry에 넘기는 계좌·시장 판단값
        market, code, flags, now, kwargs = self.decisions[0]
        self.assertEqual((market, code, flags, now), ("KOSPI", "005930", {"price": 10000}, at(10)))
        self.assertIs(kwargs.pop("risk"), app.risk)
        self.assertEqual(kwargs, {"equity": 1_000_000.0, "market_safe": True, "funds_ok": True,
                                  "data_fresh": True})

    async def entered_breakout_level(self, strategy):
        app = await self.entry_app()
        app.batch.evaluate_entry = lambda *a, **k: EntryDecision(True, strategy, (strategy,), "테스트")
        # 현재가 11,000원이 두 돌파선(전일 20일 고가 10,500원, 20분봉 고가 9,900원) 위에 있어야 매수한다.
        # 돌파선 아래면 breakout_failure 청산이 이미 참이라 매수가 막힌다.
        app.updated["005930"].price = 11000
        app.bars["005930"] = NS(latest={"price": 11000, "minute_high20": 9900})
        await app.pulse(allow_buy=True)
        return app.state["positions"]["005930"]["breakout_level"]

    async def test_breakout_entry_records_minute_high_as_breakout_level(self):
        # P1: 돌파 매수의 청산 기준선은 매수 때 넘어선 20분봉 고가다(전일 20일 고가 10,500원이 아니다).
        self.assertEqual(await self.entered_breakout_level(EntryStrategy.BREAKOUT), 9900)

    async def test_breakout_retest_entry_keeps_daily_high20_as_breakout_level(self):
        self.assertEqual(await self.entered_breakout_level(EntryStrategy.BREAKOUT_RETEST), 10500.0)

    async def test_exit_condition_already_true_blocks_buy(self):
        # 2026-12-07 모의 018260: 상대강도 매수(현재가>VWAP) 직후 추세 이탈(현재가<20분봉 평균)로 바로 팔렸다.
        app = await self.entry_app()
        app.batch.evaluate_entry = lambda *a, **k: EntryDecision(
            True, EntryStrategy.RELATIVE_STRENGTH, (EntryStrategy.RELATIVE_STRENGTH,), "테스트")
        app.bars["005930"] = NS(latest={"price": 10000, "trend_break": True})
        await app.pulse(allow_buy=True)
        self.assertEqual((self.orders, app.state["positions"]), ([], {}))
        # 청산 조건이 풀리면 같은 신호로 매수한다.
        app.bars["005930"] = NS(latest={"price": 10000, "trend_break": False})
        app.updated["005930"] = app.session.snapshot("005930").trade
        await app.pulse(allow_buy=True)
        self.assertEqual([order[:2] for order in self.orders], [("005930", "buy")])

    async def test_external_order_blocks_buy(self):
        app = await self.entry_app(orders={"0000099": order_row("000660")})
        await app.pulse(allow_buy=True)
        self.assertEqual((self.decisions, self.orders, self.trs.calls), ([], [], []))

    async def test_holding_missing_from_ledger_blocks_buy(self):
        app = await self.entry_app(holdings={"000660": holding(3)})
        await app.pulse(allow_buy=True)
        self.assertEqual((self.decisions, self.orders, self.trs.calls), ([], [], []))

    async def test_ledger_quantity_differs_from_account_blocks_buy(self):
        # 장부는 3주 보유, 계좌에는 없다(주문 없이 수량이 다름).
        app = await self.entry_app(ledger=(held("000660", 3, 10000),))
        await app.pulse(allow_buy=True)
        self.assertEqual((self.decisions, self.orders, self.trs.calls), ([], [], []))

    async def test_five_stocks_block_buy(self):
        codes = ("000010", "000020", "000030", "000040", "000050")
        app = await self.entry_app(ledger=tuple(held(c, 1, 10000) for c in codes),
                                   holdings={c: holding(1) for c in codes})
        # 보유 5종목이 구독 자리를 모두 차지해 후보는 구독 대상에도 들어가지 못한다.
        self.assertEqual(app.subscription_plan(self.view), codes)
        await app.pulse(allow_buy=True)
        self.assertEqual((self.decisions, self.orders, self.trs.calls), ([], [], []))

    async def test_more_than_five_holdings_keep_watching_and_block_buy(self):
        # R1: 보유 6종목이면 예외 없이 6종목 모두 구독하고(손절·청산 판단 유지) 신규 매수만 막는다.
        codes = ("000010", "000020", "000030", "000040", "000050", "000060")
        app = await self.entry_app(ledger=tuple(held(c, 1, 10000) for c in codes),
                                   holdings={c: holding(1) for c in codes})
        with self.assertLogs("mydaytrader.trading.day", "WARNING") as logs:
            self.assertEqual(app.subscription_plan(self.view), codes)
            await app.pulse(allow_buy=True)
        self.assertEqual(len(logs.records), 1)  # 경고는 한 번만
        self.assertEqual((self.decisions, self.orders, self.trs.calls), ([], [], []))

    async def test_allow_buy_false_blocks_buy(self):
        app = await self.entry_app()
        await app.pulse(allow_buy=False)
        self.assertEqual((self.decisions, self.orders, self.trs.calls), ([], [], []))


class ReconcileGateTests(SessionCase):
    async def test_order_missing_from_account_is_reconciled_once_per_retry_interval(self):
        # P3: 계좌 미체결에 없는 진행 주문을 매 주기 대조해 주문일지가 쌓이던 문제. 30초 안에는 한 번만 대조한다.
        view = AccountView(D(1_000_000), D(1_000_000), {}, {})
        app = await self.open_app(ledger=(Stock("005930"),), view=view, now=at(10))
        self.manager.retry_after = 30
        await self.manager.request_order("005930", "buy", 1, signal_id="s1", reserve_price=D(10000))
        self.attach_session(app, NS(generation=1, price=10000), ["005930"])
        await app.pulse(allow_buy=False)
        await app.pulse(allow_buy=False)
        self.assertEqual(self.journal_kinds().count("reconciliation"), 1)
        self.assertFalse(self.manager.reconcile_due("005930"))
        self.manager.meta[self.manager.stocks["005930"].active.request_id]["next_query"] = 0  # 30초 경과
        await app.pulse(allow_buy=False)
        self.assertEqual(self.journal_kinds().count("reconciliation"), 2)

    async def test_unfinished_order_is_rechecked_quickly_at_first_then_every_retry_interval(self):
        # 리뷰 2026-12-06 Q3: 통보를 놓친 주문은 5 → 10 → 20초 뒤에 다시 대조하고 그 뒤로는 30초 간격을 지킨다.
        view = AccountView(D(1_000_000), D(1_000_000), {}, {})
        app = await self.open_app(ledger=(Stock("005930"),), view=view, now=at(10))
        self.manager.retry_after = 30
        await self.manager.request_order("005930", "buy", 1, signal_id="s1", reserve_price=D(10000))
        self.attach_session(app, NS(generation=1, price=10000), ["005930"])
        meta = self.manager.meta[self.manager.stocks["005930"].active.request_id]
        waits = []
        for _ in range(5):
            before = time.time()
            await app.pulse(allow_buy=False)
            waits.append(round(meta["next_query"] - before))
            meta["next_query"] = 0
        self.assertEqual(waits, [5, 10, 20, 30, 30])


class ExitTests(SessionCase):
    """후보 보유의 전략 청산(손절·트레일링)과 후보 밖 보유의 보호 청산 기록."""

    async def exit_app(self, *, candidate, record=None):
        view = AccountView(D(1_000_000), D(1_000_000), {"005930": holding(10)}, {})
        app = await self.open_app(ledger=(held("005930", 10, 10000),), view=view, now=at(10))
        if candidate:
            app.candidates = {"005930": CANDIDATE}
        if record is not None:
            app.state["positions"]["005930"] = record
        return app

    async def tick_price(self, app, price):
        event = NS(generation=1, price=price)
        self.attach_session(app, event, ["005930"])
        app.bars["005930"] = NS(latest={"price": price})
        app.updated["005930"] = event
        await app.pulse(allow_buy=False)

    async def test_stop_loss_sells_whole_holding_above_quantity_cap(self):
        # B27: 매도는 1회 수량 상한(테스트 장부 100주)으로 자르지 않고 매매가능수량 전량을 판다.
        view = AccountView(D(1_000_000), D(1_000_000), {"005930": holding(150)}, {})
        app = await self.open_app(ledger=(held("005930", 150, 10000),), view=view, now=at(10))
        self.assertEqual(self.manager.max_order_quantity, 100)
        await self.tick_price(app, 9600)
        self.assertEqual(self.orders[0][:3], ("005930", "sell", 150))

    async def test_candidate_stop_loss_decision(self):
        app = await self.exit_app(candidate=True,
                                  record={"name": EntryStrategy.PULLBACK, "peak": 10000.0, "signal_id": "s-entry"})
        self.manager.signals["s-entry"] = "r-entry"
        await self.tick_price(app, 9600)
        code, side, quantity, kwargs = self.orders[0]
        self.assertEqual((code, side, quantity, kwargs["reserve_price"]), ("005930", "sell", 10, D(9600)))
        self.assertRegex(kwargs["signal_id"], SIGNAL_ID)
        position = Position(EntryStrategy.PULLBACK, BE, BE, breakout_level=10500.0, support_level=9500.0,
                            range_upper=10500.0)  # B22: 박스권 상단도 주문 근거에 남는다
        self.assertEqual(kwargs["decision"], {
            "candidate": asdict(CANDIDATE), "position": asdict(position), "entry_request_id": "r-entry",
            "signals": {"price": 9600}, "reasons": (ExitStrategy.STOP_LOSS,),
            "stop_price": BE * 0.97, "trailing_price": None,
            "basis": basis(CANDIDATE, (EntryStrategy.PULLBACK,), (ExitStrategy.STOP_LOSS,))})
        self.assertEqual(self.trs.calls, [("kt10001", {"종목코드": "005930", "수량": 10})])

    async def test_candidate_peak_then_trailing_decision(self):
        app = await self.exit_app(candidate=True,
                                  record={"name": EntryStrategy.PULLBACK, "peak": 10000.0, "signal_id": "s-entry"})
        await self.tick_price(app, 10600)
        self.assertEqual(self.orders, [])
        self.assertEqual(app.state["positions"]["005930"]["peak"], 10600)
        self.assertEqual(json.loads((self.directory / "day.json").read_text(encoding="utf8"))
                         ["positions"]["005930"]["peak"], 10600)
        await self.tick_price(app, 10380)  # 10,600 × 0.98 = 10,388 이하
        decision = self.orders[0][3]["decision"]
        self.assertEqual(decision["reasons"], (ExitStrategy.TRAILING_STOP,))
        self.assertIsNone(decision["entry_request_id"])
        self.assertEqual(decision["position"]["highest_price"], 10600)
        self.assertEqual((decision["stop_price"], decision["trailing_price"]), (BE * 0.97, 10388.0))

    async def test_candidate_without_strategy_record_uses_protective_exit(self):
        # 후보지만 진입 기법 기록이 없으면(전일 이월 등) 분봉 없이 보호 청산 규칙을 쓴다.
        app = await self.exit_app(candidate=True)
        await self.tick_price(app, 9600)
        self.assertEqual(self.orders[0][3]["decision"]["reason"], "후보 밖 보유 보호성 청산")

    async def test_protective_stop_loss_decision(self):
        app = await self.exit_app(candidate=False)
        await self.tick_price(app, 9600)
        self.assertEqual(app.state["positions"], {"005930": {"name": None, "peak": 10000.0}})
        code, side, quantity, kwargs = self.orders[0]
        self.assertEqual((code, side, quantity, kwargs["reserve_price"]), ("005930", "sell", 10, D(9600)))
        self.assertRegex(kwargs["signal_id"], SIGNAL_ID)
        self.assertEqual(kwargs["decision"], {
            "reason": "후보 밖 보유 보호성 청산", "reasons": [ExitStrategy.STOP_LOSS], "average_price": "10000",
            "break_even_price": BE, "peak": 10000.0, "price": 9600, "stop_price": BE * 0.97, "trailing_price": None,
            "basis": basis(exits=[ExitStrategy.STOP_LOSS])})

    async def test_protective_trailing_decision(self):
        app = await self.exit_app(candidate=False)
        await self.tick_price(app, 10500)
        self.assertEqual(self.orders, [])
        await self.tick_price(app, 10290)
        self.assertEqual(self.orders[0][3]["decision"], {
            "reason": "후보 밖 보유 보호성 청산", "reasons": [ExitStrategy.TRAILING_STOP], "average_price": "10000",
            "break_even_price": BE, "peak": 10500, "price": 10290, "stop_price": BE * 0.97, "trailing_price": 10290.0,
            "basis": basis(exits=[ExitStrategy.TRAILING_STOP])})

    async def test_stop_loss_and_trailing_use_break_even_price(self):
        # 손절은 매수가 -3%(9,700원)가 아니라 본전가 -3%(약 9,722.4원)에서 나간다(순손익 -3%).
        app = await self.exit_app(candidate=False)
        await self.tick_price(app, 10010)  # 매수가보다 높지만 본전가(약 10,023원) 아래: 트레일링이 켜지지 않는다
        await self.tick_price(app, 9723)   # 고점 10,010 × 0.98 = 9,809.8 이하여도 팔지 않는다
        self.assertEqual(self.orders, [])
        await self.tick_price(app, 9722)
        self.assertEqual(self.orders[0][3]["decision"]["reasons"], [ExitStrategy.STOP_LOSS])

    async def test_sell_quantity_is_capped_by_sellable(self):
        app = await self.exit_app(candidate=False)
        self.view = AccountView(D(1_000_000), D(1_000_000), {"005930": holding(10, sellable=4)}, {})
        await self.tick_price(app, 9600)
        self.assertEqual(self.orders[0][2], 4)


class LiquidateTests(SessionCase):
    """15시 청산."""

    async def liquidate_app(self, *, holdings=None, orders=None, ledger=None, now=at(15)):
        holdings = {"005930": holding(10)} if holdings is None else holdings
        ledger = (held("005930", 10, 10000),) if ledger is None else ledger
        view = AccountView(D(1_000_000), D(1_000_000), holdings, orders or {})
        return await self.open_app(ledger=ledger, view=view, now=now)

    async def test_market_sell_of_holding(self):
        app = await self.liquidate_app()
        app.state["positions"]["005930"] = {"name": EntryStrategy.PULLBACK, "peak": 10000.0, "signal_id": "s-entry"}
        self.manager.signals["s-entry"] = "r-entry"
        await app.liquidate()
        self.assertTrue(self.manager.entries_closed)
        code, side, quantity, kwargs = self.orders[0]
        self.assertEqual((code, side, quantity, kwargs["reserve_price"]), ("005930", "sell", 10, D(1)))
        self.assertEqual(app.state["close_signal"], {"005930": kwargs["signal_id"]})
        self.assertRegex(kwargs["signal_id"], SIGNAL_ID)
        self.assertEqual(kwargs["decision"], {
            "reason": "15시 당일 시장가 청산",
            "position": {"name": EntryStrategy.PULLBACK, "peak": 10000.0, "signal_id": "s-entry"},
            "sellable": 10, "entry_request_id": "r-entry", "basis": basis(exits=(ExitStrategy.TIME_EXIT,))})
        self.assertEqual(self.trs.calls, [("kt10001", {"종목코드": "005930", "수량": 10})])

    async def test_open_order_is_cancelled_first(self):
        app = await self.liquidate_app()
        await self.manager.request_order("005930", "sell", 5, signal_id="s-x", reserve_price=D(1))
        self.orders.clear()
        self.view = AccountView(D(1_000_000), D(1_000_000), {"005930": holding(10)},
                                {"0000001": order_row("005930")})
        await app.liquidate()
        self.assertEqual(self.orders, [])
        self.assertEqual(self.trs.calls[-1], ("kt10003", {"종목코드": "005930", "원주문번호": "0000001"}))
        self.assertIn("cancel_requested", self.journal_kinds())

    async def test_own_close_order_is_not_cancelled(self):
        app = await self.liquidate_app()
        await self.manager.request_order("005930", "sell", 5, signal_id="s-close", reserve_price=D(1))
        app.state["close_signal"] = {"005930": "s-close"}
        self.view = AccountView(D(1_000_000), D(1_000_000), {"005930": holding(10)},
                                {"0000001": order_row("005930")})
        calls = len(self.trs.calls)
        await app.liquidate()
        self.assertNotIn("kt10003", self.tr_ids()[calls:])
        self.assertEqual(len(self.orders), 1)

    async def test_holding_with_external_order_is_skipped(self):
        app = await self.liquidate_app(orders={"0000099": order_row("005930")})
        with self.assertLogs(level="WARNING"):
            await app.liquidate()
        self.assertEqual((self.orders, self.trs.calls), ([], []))

    async def test_nothing_after_market_close(self):
        app = await self.liquidate_app(now=at(15, 30))
        await app.liquidate()
        self.assertTrue(self.manager.entries_closed)
        self.assertEqual((self.orders, self.trs.calls), ([], []))

    async def test_ledger_mismatch_disconnects_and_recovers_before_selling(self):
        # 장부에 없는 계좌 보유 000660 → 장부 정지 후 재대조, 두 종목 모두 청산한다.
        app = await self.liquidate_app(holdings={"005930": holding(10), "000660": holding(3, 20000)})
        before = len(self.journal_kinds())
        await app.liquidate()
        kinds = self.journal_kinds()[before:]
        self.assertEqual(kinds[:3], ["disconnected", "stocks_registered", "resume"])
        self.assertEqual([(c, s, q) for c, s, q, _ in self.orders],
                         [("005930", "sell", 10), ("000660", "sell", 3)])
        self.assertTrue(app.synced)


class LateBudgetTests(unittest.TestCase):
    """09:05 뒤 첫 조회면 추정예탁자산을 시작 예산으로 기록한다(전에는 기록하지 않아 그날 매수가 막혔다)."""

    def budget(self, now, view):
        with TemporaryDirectory() as tmp:
            app = TradingDay(NS(day=DAY), None, None, None, "", Path(tmp), now=lambda: now)
            app.record_opening_budget(view)
            return app

    def test_late_start_uses_equity_and_warns_once(self):
        # 이미 30만원어치를 산 뒤 재시작: 주문가능 70만원, 추정예탁자산 100만원.
        view = AccountView(D(700_000), D(1_000_000), {}, {})
        with self.assertLogs("mydaytrader.trading.day", "WARNING") as logs:
            app = self.budget(at(10), view)
            app.record_opening_budget(AccountView(D(1), D(1), {}, {}))  # 이미 기록했으면 바꾸지 않는다
        self.assertEqual(len(logs.records), 1)
        self.assertEqual((app.state["opening_cash"], app.state["opening_equity"]), ("1000000", "1000000"))

    def test_open_window_uses_cash_and_before_open_records_nothing(self):
        view = AccountView(D(700_000), D(1_000_000), {}, {})
        self.assertEqual(self.budget(at(9, 2), view).state["opening_cash"], "700000")
        self.assertNotIn("opening_cash", self.budget(at(8, 59), view).state)


class ExternalCancelTests(SessionCase):
    """--cancel-external-orders가 있을 때의 외부 주문 취소와 결과 대조."""

    async def cancel_app(self, orders):
        view = AccountView(D(0), D(0), {}, orders)
        return await self.open_app(ledger=(), view=view, now=at(15), cancel_external=True)

    RECORD = {"code": "005930", "name": "테스트종목", "exchange": "KRX", "quantity": 2,
              "reason": "15시 당일 청산 전 외부 미체결 취소", "day": "2026-11-30", "attempts": 1}

    async def test_cancel_is_recorded_before_sending_and_not_resent(self):
        app = await self.cancel_app({"0000099": order_row("005930")})
        await app.external_cancels(self.view)
        await app.external_cancels(self.view)
        self.assertEqual(app.state["external_cancels"], {"0000099": self.RECORD})
        self.assertEqual(self.trs.calls, [("kt10003", {"종목코드": "005930", "원주문번호": "0000099",
                                                       "거래소": "KRX"})])
        self.assertEqual(self.journal_kinds().count("external_cancel_requested"), 1)
        saved = json.loads((self.directory / "day.json").read_text(encoding="utf8"))
        self.assertEqual(saved["external_cancels"], {"0000099": self.RECORD})

    async def test_resolved_when_fill_and_cancel_cover_quantity(self):
        app = await self.cancel_app({"0000099": order_row("005930")})
        await app.external_cancels(self.view)
        self.view = AccountView(D(0), D(0), {}, {})
        self.trs.kt00007 = [
            {"stk_cd": "A005930", "ord_no": "0000099", "dmst_stex_tp": "KRX",
             "ord_qty": 2, "cntr_qty": 1, "ord_remnq": 0},
            {"stk_cd": "A005930", "ord_no": "0000100", "ori_ord": "0000099", "dmst_stex_tp": "KRX",
             "mdfy_cncl": "취소", "cnfm_tm": "150001", "cnfm_qty": "1"}]
        await app.external_cancels(self.view)
        self.assertEqual(self.trs.calls[-1], ("kt00007", {"조회구분": "1", "주문일자": "20261130",
                                                          "종목코드": "005930", "거래소": "KRX"}))
        self.assertEqual(app.state["external_cancels"], {})
        self.assertEqual(self.journal_kinds()[-1], "external_order_resolved")

    async def test_unresolved_when_quantity_does_not_add_up(self):
        app = await self.cancel_app({"0000099": order_row("005930")})
        await app.external_cancels(self.view)
        self.view = AccountView(D(0), D(0), {}, {})
        self.trs.kt00007 = [{"stk_cd": "A005930", "ord_no": "0000099", "dmst_stex_tp": "KRX",
                             "ord_qty": 2, "cntr_qty": 1, "ord_remnq": 0}]
        await app.external_cancels(self.view)
        self.assertEqual(app.state["external_cancels"], {"0000099": self.RECORD})

    async def test_unresolved_check_is_throttled(self):
        """리뷰 2026-12-04 R7. 해소되지 않은 외부 취소는 30초 간격으로만 KT00007을 조회한다."""
        app = await self.cancel_app({"0000099": order_row("005930")})
        await app.external_cancels(self.view)
        self.view = AccountView(D(0), D(0), {}, {})
        await app.external_cancels(self.view)
        await app.external_cancels(self.view)
        self.assertEqual(self.tr_ids().count("kt00007"), 1)
        app.now = lambda: at(15) + timedelta(seconds=31)
        await app.external_cancels(self.view)
        self.assertEqual(self.tr_ids().count("kt00007"), 2)
        await app.external_cancels(self.view, verify_only=True)   # 마감 검증은 간격과 상관없이 확인
        self.assertEqual(self.tr_ids().count("kt00007"), 3)

    async def test_unknown_exchange_and_quantity_mismatch_are_logged(self):
        app = await self.cancel_app({"0000098": order_row("005930", exchange="SOR"),
                                     "0000099": order_row("000660", quantity="1", remaining="2")})
        with self.assertLogs(level="ERROR") as logs:
            await app.external_cancels(self.view)
        self.assertEqual([r.getMessage() for r in logs.records],
                         ["미체결 주문의 거래소 확인 필요: 0000098", "0000099 외부 주문 수량 대조 필요"])
        self.assertEqual((self.trs.calls, app.state["external_cancels"]), ([], {}))

    async def test_verify_only_and_after_close_do_not_cancel(self):
        app = await self.cancel_app({"0000099": order_row("005930")})
        await app.external_cancels(self.view, verify_only=True)
        app.now = lambda: at(15, 30)
        await app.external_cancels(self.view)
        self.assertEqual((self.trs.calls, app.state["external_cancels"]), ([], {}))


class CloseReportTests(SessionCase):
    """마감 대조 보고서(close-report.json) 내용."""

    def report(self):
        return json.loads((self.directory / "close-report.json").read_text(encoding="utf8"))

    async def test_complete_report(self):
        app = await self.open_app(ledger=(), view=AccountView(D(0), D(0), {}, {}), now=at(15, 31))
        out = io.StringIO()
        with redirect_stdout(out):
            await app.verify()
        self.assertTrue(self.manager.entries_closed)
        path = self.directory / "close-report.json"
        self.assertEqual(out.getvalue(), f"마감 대조 완료: {path}\n")
        self.assertEqual(self.report(), {"verified": True, "checked_at": at(15, 31).isoformat(),
                                         "holdings": {}, "open_orders": [], "ledger": [],
                                         "external_cancels": []})

    async def test_incomplete_report_raises(self):
        view = AccountView(D(0), D(0), {"005930": holding(10)}, {"0000099": order_row("005930")})
        app = await self.open_app(ledger=(held("005930", 10, 10000),), view=view, now=at(15, 31))
        # 결과를 아직 확인하지 못한 외부 취소 기록. 조회해도 원주문이 없어 해소되지 않는다.
        app.state["external_cancels"]["0000098"] = {"code": "000660", "exchange": "KRX", "quantity": 1}
        with self.assertRaisesRegex(RuntimeError, "^" + re.escape(
                f"미청산 내역 확인: {self.directory / 'close-report.json'}") + "$"):
            await app.verify()
        self.assertEqual(self.report(), {"verified": False, "checked_at": at(15, 31).isoformat(),
                                         "holdings": {"005930": 10}, "open_orders": ["0000099"],
                                         "ledger": ["005930"], "external_cancels": ["0000098"]})
        # 미청산이어도 그날 자산 기록(day_closed)은 남는다(대시보드 일별계좌_보기).
        body = json.loads(self.db.execute(
            "SELECT 저장내용 FROM mytrader_주문일지 WHERE 사건종류='day_closed'").fetchone()[0])
        body.pop("recorded_at")
        self.assertEqual(body, {"trade_date": DAY.isoformat(), "verified": False, "cash": "0",
                                "equity": "0", "ledger_cash": "1000000",
                                "holdings": {"005930": {"quantity": 10, "average_price": 10000}}})

    async def test_failed_check_records_error_type(self):
        app = await self.open_app(ledger=(), view=OSError("down"), now=at(15, 31))
        with self.assertRaises(OSError):
            await app.verify()
        self.assertEqual(self.report(), {"verified": False, "reason": "OSError"})


class PulseSyncTests(SessionCase):
    """pulse의 계좌 동기화: 세션 상태·세대에 따른 장부 정지와 재대조."""

    async def sync_app(self):
        view = AccountView(D(1_000_000), D(1_000_000), {"005930": holding(10)}, {})
        return await self.open_app(ledger=(held("005930", 10, 10000),), view=view, now=at(10))

    async def test_session_not_running_disconnects_synced_ledger(self):
        app = await self.sync_app()
        self.attach_session(app, None, ["005930"], state="reconnecting")
        await app.pulse(allow_buy=False)
        self.assertEqual((app.synced, self.manager.halted, self.view_calls), (False, True, 0))
        self.assertEqual(self.journal_kinds()[-1], "disconnected")
        # 이미 정지된 장부는 다시 disconnect하지 않는다.
        count = len(self.journal_kinds())
        await app.pulse(allow_buy=False)
        self.assertEqual(len(self.journal_kinds()), count)

    async def test_generation_change_disconnects_and_recovers(self):
        app = await self.sync_app()
        self.attach_session(app, None, ["005930"], generation=2)
        before = len(self.journal_kinds())
        await app.pulse(allow_buy=False)
        self.assertEqual(self.journal_kinds()[before:before + 3],
                         ["disconnected", "stocks_registered", "resume"])
        self.assertEqual((app.synced, app.generation, self.manager.halted, self.view_calls),
                         (True, 2, False, 1))

    async def test_account_parse_error_disconnects_once_and_recovers(self):
        """리뷰 2026-12-04 R13. 계좌 통지 해석 실패가 늘면 세션은 두고 장부만 REST로 다시 대조한다."""
        app = await self.sync_app()
        self.attach_session(app, None, ["005930"], account_errors=1)
        before = len(self.journal_kinds())
        await app.pulse(allow_buy=False)
        self.assertEqual(self.journal_kinds()[before:before + 3],
                         ["disconnected", "stocks_registered", "resume"])
        count = len(self.journal_kinds())
        await app.pulse(allow_buy=False)   # 같은 수면 다시 정지하지 않는다.
        self.assertNotIn("disconnected", self.journal_kinds()[count:])

    async def test_suspended_stock_is_retried_without_halting_account(self):
        """리뷰 2026-12-04 R5. 정지 종목만 매 주기 다시 대조하고, 해소되면 정지를 푼다."""
        app = await self.sync_app()
        self.attach_session(app, None, ["005930"])
        self.manager.stocks["005930"].suspended = True
        before = len(self.journal_kinds())
        with self.assertNoLogs("mydaytrader.trading.day", "ERROR"):
            await app.pulse(allow_buy=False)
        self.assertEqual(self.journal_kinds()[before:before + 1], ["resume"])
        self.assertFalse(self.manager.stocks["005930"].suspended or self.manager.halted)

    async def test_same_generation_does_not_recover(self):
        app = await self.sync_app()
        self.attach_session(app, None, ["005930"])
        before = len(self.journal_kinds())
        await app.pulse(allow_buy=False)
        self.assertNotIn("resume", self.journal_kinds()[before:])
        self.assertEqual((app.synced, app.generation, self.view_calls), (True, 1, 1))


class CandidateStockTests(unittest.IsolatedAsyncioTestCase):
    """mytrader는 6단계 결과(후보 + 채운 Stock)로 매매한다: 넘겨받기(기본)·5단계 파일(--only)·같은 날 재실행 복구."""

    FILLED = Stock("005930", stock_name="삼성전자", market_regime="상승_저변동",
                   buy_strategy="눌림목 매수", sell_strategy="추세 이탈 청산")
    # 6단계가 계좌 보유 수량까지 채운 모습
    STAGED = [replace(FILLED, quantity=3, average_price=D(10000), highest_price=D(10000))]

    async def prepared_app(self, *, only=False, own_file=False, stage_file=False):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        as_of = DAY - timedelta(days=3)  # 직전 거래일(금요일)
        batch = CandidateBatch(as_of, DAY, (CANDIDATE,))
        self.own = Path(tmp.name) / "state" / "candidates.json"
        if own_file:
            save_stage_stocks(self.own, batch, self.STAGED)
        if stage_file:
            save_stage_stocks(Path(tmp.name) / "select" / DAY.isoformat() / "account.json", batch, self.STAGED)
        self.run_until = AsyncMock(return_value=(batch, self.STAGED))
        self.manager = NS(stocks={}, entries_closed=False, cash=D(0), available_cash=D(0),
                          include_stocks=AsyncMock(), resume=AsyncMock(return_value=[]))
        app = TradingDay(NS(day=DAY, as_of=as_of, only=only), None, "broker", self.manager, "uri", self.own.parent,
                         now=lambda: at(8, 30))
        app.start_session = lambda codes: None  # 실시간 접속은 하지 않는다
        with patch("mydaytrader.stages.run_until", self.run_until), \
                patch("mydaytrader.trading.day.SELECT_DIR", Path(tmp.name) / "select"), \
                redirect_stdout(io.StringIO()):
            await app.prepare()
        return app

    async def test_default_runs_stages_and_recover_registers_their_stocks(self):
        app = await self.prepared_app()
        # 1~6단계를 자기 접속으로 실행해 결과를 그대로 받고, 재실행 복구용으로 저장한다.
        self.run_until.assert_awaited_once_with("account", DAY, broker="broker")
        self.assertEqual(load_stage_stocks(self.own)[1], self.STAGED)
        # 6단계 시점의 보유 수량은 버린다(그 뒤에 팔았을 수 있다). 수량은 recover가 계좌에서 다시 채운다.
        self.assertEqual((list(app.candidates), app.stock_info), (["005930"], {"005930": self.FILLED}))
        await app.recover(AccountView(D(1000), D(1000), {}, {}))
        self.assertEqual(self.manager.include_stocks.await_args.args[0], [self.FILLED])
        # 보유 중인 후보는 계좌 수량·평균단가를 덧붙이고, 후보가 아닌 보유 종목은 종목코드와 계좌 응답의 종목명만 있다.
        await app.recover(AccountView(D(1000), D(1000), {"005930": holding(5), "000660": holding(1)}, {}))
        self.assertEqual(self.manager.include_stocks.await_args.args[0], [
            replace(self.FILLED, quantity=5, average_price=D(10000), highest_price=D(10000)), replace(held("000660", 1, 10000), stock_name="삼성전자")])

    async def test_only_and_rerun_read_saved_file_without_running_stages(self):
        # --only는 6단계 파일을, 같은 날 재실행은 자기 상태 폴더의 파일을 읽는다. 둘 다 단계를 실행하지 않는다.
        for options in ({"only": True, "stage_file": True}, {"own_file": True}):
            with self.subTest(options):
                app = await self.prepared_app(**options)
                self.run_until.assert_not_awaited()
                self.assertEqual(app.stock_info, {"005930": self.FILLED})

    async def test_only_ignores_own_file_and_needs_stage_file(self):
        with self.assertRaises(FileNotFoundError):
            await self.prepared_app(only=True, own_file=True)


class BasisTests(unittest.TestCase):
    """주문일지에 남기는 판단 기준(기법·조건·파라미터) 설명."""

    def test_selection_entry_exit_rules_with_parameters(self):
        result = basis(CANDIDATE, (EntryStrategy.PULLBACK,), (ExitStrategy.STOP_LOSS, ExitStrategy.TREND_BREAK))
        self.assertEqual(list(result["selection"]), ["regime", "common", SelectionStrategy.PULLBACK])
        self.assertIn("ADX14>20", result["selection"][SelectionStrategy.PULLBACK])
        self.assertEqual(result["entry"][EntryStrategy.PULLBACK]["name"], "눌림목 매수")
        self.assertEqual(list(result["entry"][EntryStrategy.PULLBACK]["conditions"]), ["uptrend", "pullback_rebound"])
        self.assertIn("3%", result["exit"][ExitStrategy.STOP_LOSS]["rule"])
        self.assertNotIn("signal", result["exit"][ExitStrategy.STOP_LOSS])
        self.assertIn("20분봉 종가 평균", result["exit"][ExitStrategy.TREND_BREAK]["signal"])

    def test_without_candidate_only_exit(self):
        self.assertEqual(list(basis(exits=(ExitStrategy.TIME_EXIT,))), ["exit", "summary"])
        self.assertEqual(basis(exits=(ExitStrategy.TIME_EXIT,))["summary"],
                         ["[매도 판단] 장마감 시간 청산: 15:00 이후 보유 포지션의 청산 신호 발생"])

    def test_summary_is_readable_korean_sentences(self):
        # DB를 직접 보는 사람이 선정·매수·매도 이유와 파라미터·지표값을 한 줄씩 읽을 수 있어야 한다.
        candidate = replace(CANDIDATE, selection_values={"ADX14": 25.5, "amount_rank": 3})
        summary = basis(candidate, (EntryStrategy.PULLBACK,), (ExitStrategy.TREND_BREAK,))["summary"]
        self.assertEqual(len(summary), 3)
        self.assertTrue(summary[0].startswith("[종목 선정] 상승_저변동 장세, 우선순위 1위. 눌림목:"))
        self.assertIn("ADX14>20", summary[0])
        self.assertIn("종가=10,000.00, MA20=9,900.00", summary[0])
        self.assertIn("ADX14=25.50, amount_rank=3", summary[0])
        self.assertIn("[매수 판단] 눌림목 매수(", summary[1])
        self.assertIn("uptrend(현재가>최근 20분봉 종가 평균", summary[1])
        self.assertIn(" 그리고 pullback_rebound(", summary[1])
        self.assertIn("[매도 판단] 추세 이탈 청산:", summary[2])
        self.assertIn("(신호 계산식: 현재가<최근 20분봉 종가 평균)", summary[2])

    def test_every_reachable_entry_signal_has_rule(self):
        # 후보 선정에서 이어지는 진입 전략의 분봉 신호는 모두 계산식 설명이 있어야 한다.
        from mydaytrader.trading.intraday import FLAG_RULES
        from mydaytrader.strategy.regime_cross_strategy import ENTRY_CONDITIONS
        from mydaytrader.strategy.stock_selection import ENTRY_BY_SELECTION, SELECTION_CRITERIA
        for selection, entries in ENTRY_BY_SELECTION.items():
            self.assertIn(selection, SELECTION_CRITERIA)
            for entry in entries:
                for flag in ENTRY_CONDITIONS[entry]:
                    self.assertIn(flag, FLAG_RULES, (entry, flag))

    def test_every_entry_flag_is_computed(self):
        # B41: 모든 진입 전략의 신호를 분봉 계산기가 실제로 만든다(설명만 있고 계산이 없으면 늘 미충족).
        from types import SimpleNamespace as NS
        from mydaytrader.trading.intraday import FLAG_RULES, IntradayBars
        from mydaytrader.strategy.regime_cross_strategy import ENTRY_CONDITIONS
        bars, candidate = IntradayBars(), NS(strategies=(), ma_short=100.0, range_high=200.0, range_low=50.0)
        for minute in range(22):
            bars.update(NS(exchange_time=f"09{minute:02}00", price=100 + minute % 3, volume=10,
                           cumulative_volume=10 * (minute + 1), cumulative_amount=2_000, generation=1), candidate)
        flags = {flag for conditions in ENTRY_CONDITIONS.values() for flag in conditions}
        self.assertEqual(flags - set(bars.latest), set())
        self.assertEqual(flags - set(FLAG_RULES), set())



if __name__ == "__main__":
    unittest.main()


class ScreenOutputTests(SessionCase):
    """시세·주문요청/결과·체결통보·잔고가 화면(stdout)에 한 줄씩 출력되는지 확인한다."""

    async def test_market_order_and_balance_lines(self):
        from mybrokers.brokers.kiwoom.realtimeevents import BalanceEvent, TradeEvent
        app = await self.open_app(ledger=(Stock("005930"),), view=None, now=at(10))
        ctx = dict(session_id="s", generation=1, code="005930", raw=())
        out = io.StringIO()
        with redirect_stdout(out):
            # 주문 요청 전 틱은 찍지 않고, 주문 요청이 들어간 뒤의 틱만 찍는다.
            await app.market(TradeEvent(**ctx, price=69000, volume=5, exchange_time="095959"))
            await self.manager.request_order("005930", "buy", 1, signal_id="s1",
                                             reserve_price=D(70000), decision={"why": "test"})
            await app.market(TradeEvent(**ctx, price=70000, volume=10, exchange_time="100000"))
            # 체결통보는 장부 처리 전에 출력되므로 장부가 거절해도 화면에는 남는다.
            app.events.put_nowait(BalanceEvent(**ctx, account="test", quantity=1, available_quantity=1,
                                               average_price=D(70000), price=70000))
            await app.drain()
        lines = out.getvalue().splitlines()
        self.assertEqual([line for line in lines if line.startswith("[시세]")], ["[시세] 005930 70,000원 +10주 100000"])
        self.assertTrue(any(line.startswith("[주문요청] ") and "decision" not in line for line in lines))
        self.assertTrue(any(line.startswith("[주문결과] ") and "주문번호 0000001" in line for line in lines))
        self.assertEqual(lines[-1], "[잔고] 005930 보유 1주(주문가능 1) 평균 70000 현재가 70000")

    async def test_show_option_filters_lines(self):
        """--show order만 고르면 [시세]·[잔고]는 빠지고 주문 줄만 남는다. 장부 처리는 그대로다."""
        from mybrokers.brokers.kiwoom.realtimeevents import BalanceEvent, TradeEvent
        app = await self.open_app(ledger=(Stock("005930"),), view=None, now=at(10))
        app.show = {"order"}
        ctx = dict(session_id="s", generation=1, code="005930", raw=())
        out = io.StringIO()
        with redirect_stdout(out):
            await app.market(TradeEvent(**ctx, price=70000, volume=10, exchange_time="100000"))
            app.events.put_nowait(BalanceEvent(**ctx, account="test", quantity=1, available_quantity=1,
                                               average_price=D(70000), price=70000))
            await app.drain()
            self.manager.show = False
            await self.manager.request_order("005930", "buy", 1, signal_id="s1",
                                             reserve_price=D(70000), decision={"why": "test"})
        self.assertEqual(out.getvalue(), "")
        self.assertTrue(self.manager.stocks["005930"].active)
