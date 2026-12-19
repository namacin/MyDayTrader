"""B22·B23: 박스권 상단·반등 실패·단기 목표 청산이 실제로 작동하는지 확인한다."""
import asyncio
import unittest
from datetime import datetime
from types import SimpleNamespace as NS
from unittest.mock import patch

from mydaytrader.trading.intraday import IntradayBars
from mydaytrader.time_utils import KST
from mydaytrader.strategy.regime_cross_strategy import (EntryStrategy, ExitDecision, ExitSignalEvaluator, ExitStrategy,
                                                     Position, break_even_price, entry_signal,
                                                     strategy_exit_signal)
from mydaytrader.strategy.stock_selection import SelectionStrategy
from mydaytrader.trading.day import TradingDay


def tick(minute, price):
    """09:mm 체결 10주. 누적거래량은 분 순서대로 늘린다."""
    return NS(exchange_time=f"09{minute:02}00", price=price, volume=10,
              cumulative_volume=10 * (minute + 1), cumulative_amount=None, generation=1)


class ReboundFailureFlagTests(unittest.TestCase):
    candidate = NS(strategies=(), ma_short=100.0, range_high=200.0, range_low=50.0)

    def feed(self, last_price):
        bars = IntradayBars()
        for minute in range(21):  # 100~104원을 오가는 완료 분봉 20개 이상
            bars.update(tick(minute, 100 + minute % 5), self.candidate)
        bars.update(tick(21, last_price), self.candidate)
        return bars.latest

    def test_price_below_20_minute_low_is_rebound_failure(self):
        self.assertTrue(self.feed(99)["rebound_failure"])

    def test_price_at_20_minute_low_is_not_failure(self):
        self.assertFalse(self.feed(100)["rebound_failure"])


class EntryFlagTests(unittest.TestCase):
    """B41: 전에는 계산하지 않던 지지·박스 하단 반등과 RSI 회복 신호."""

    def feed(self, prices, last_ticks, range_low=50.0):
        bars, candidate = IntradayBars(), NS(strategies=(), ma_short=100.0, range_high=200.0, range_low=range_low)
        for minute, price in enumerate(prices):
            bars.update(tick(minute, price), candidate)
        cumulative = 10 * len(prices)
        for price in last_ticks:  # 마지막 분봉 안의 체결들
            cumulative += 10
            bars.update(NS(exchange_time=f"09{len(prices):02}00", price=price, volume=10,
                           cumulative_volume=cumulative, cumulative_amount=None, generation=1), candidate)
        return bars.latest

    box = [100 + minute % 5 for minute in range(21)]  # 20분봉 저가 100, 직전 분봉 종가 100

    def test_support_rebound_needs_touch_and_rise(self):
        self.assertTrue(self.feed(self.box, [99, 101])["support_rebound"])
        self.assertFalse(self.feed(self.box, [101])["support_rebound"])       # 지지선에 닿지 않음
        self.assertFalse(self.feed(self.box, [101, 99])["support_rebound"])   # 지지선 아래로 마감

    def test_range_support_rebound_uses_daily_low20(self):
        self.assertTrue(self.feed(self.box, [99, 101], range_low=99.5)["range_support_rebound"])
        self.assertFalse(self.feed(self.box, [99, 101], range_low=98.0)["range_support_rebound"])

    def test_rsi_recovery_crosses_30(self):
        falling = [120 - minute for minute in range(21)]  # 계속 하락: 직전 RSI 0
        self.assertTrue(self.feed(falling, [106])["rsi_recovery"])    # 6/(6+13) ≈ 31.6
        self.assertFalse(self.feed(falling, [101])["rsi_recovery"])   # 1/(1+13) ≈ 7.1


class UpdateReturnTests(unittest.TestCase):
    def test_rejected_ticks_return_false(self):
        # B34: 버린 틱은 사유와 관계없이 False(이전에는 시간 밖·중복이 None).
        bars = IntradayBars()
        candidate = NS(strategies=(), ma_short=100.0, range_high=200.0, range_low=50.0)
        self.assertIs(bars.update(NS(exchange_time="085959", price=100, volume=10, cumulative_volume=10,
                                     cumulative_amount=None, generation=1), candidate), False)  # 09:00 전
        self.assertIs(bars.update(tick(0, 100), candidate), True)
        self.assertIs(bars.update(tick(0, 100), candidate), False)  # 같은 누적거래량(중복)
        self.assertIs(bars.update(NS(exchange_time="", price=100, volume=10, cumulative_volume=30,
                                     cumulative_amount=None, generation=1), candidate), False)  # 형식 오류


class SelectionCriteriaTests(unittest.TestCase):
    def test_selector_criteria_follow_overrides(self):
        # B33: 덮어쓴 기준값과 백분위 기간(bbw_rank_window)이 선정 사유 문구에 반영된다.
        from mydaytrader.strategy.stock_selection import SELECTION_CRITERIA, StockSelector
        selector = StockSelector(thresholds={"bbw_rank_window": 120, "min_amount": 10e9, "squeeze_max_bbw_pct": 15})
        self.assertIn("≥100억원", selector.criteria["common"])
        self.assertIn("BBW20의 120일 백분위≤15", selector.criteria[SelectionStrategy.VOLATILITY_SQUEEZE])
        self.assertEqual(StockSelector().criteria, SELECTION_CRITERIA)  # 기본값은 주문일지 상수와 같다


class AdjustedChangeTests(unittest.TestCase):
    def test_event_day_change_matches_adjusted_previous_close(self):
        # B38(버그 아님 확인): 수정비율 = (당일 종가 − 전일대비) / 직전 종가라서, 이벤트 당일의 원본 전일대비는
        # 이미 수정된 직전 종가 기준이다. 보정하지 않아도 종가 − 수정 직전 종가 = 전일대비가 성립한다.
        from datetime import date
        from decimal import Decimal

        import polars as pl

        from mydaytrader.strategy.loaddata import PriceAdjuster

        d1, d2, d3 = date(2026, 11, 2), date(2026, 11, 3), date(2026, 11, 4)
        # 1:2 분할: 직전 종가 10,000원, 당일 종가 5,100원, 전일대비 +100원(기준가 5,000원).
        factor = Decimal("0.5")  # 수정비율 = (당일 종가 5,100 − 전일대비 100) / 직전 종가 10,000. 계산은 수집 프로그램이 한다
        prices = pl.LazyFrame({"기준일자": [d1, d2, d3], "종목코드": ["000010"] * 3,
                               "시가": [10000.0, 5000.0, 5100.0], "고가": [10000.0, 5100.0, 5200.0],
                               "저가": [10000.0, 5000.0, 5100.0], "종가": [10000.0, 5100.0, 5200.0],
                               "전일대비": [0.0, 100.0, 100.0], "거래량": [10.0, 20.0, 20.0]})
        events = pl.LazyFrame({"종목코드": ["000010"], "수정비율": [float(factor)], "적용일": [d2]})
        import warnings
        with warnings.catch_warnings(record=True) as caught:
            # 종목별(by) asof 조인이 "Sortedness of columns cannot be checked" 경고를 내지 않아야 한다(장전 실행마다 찍혔다).
            # polars가 이 경고를 내부에서 내므로 "error" 필터로는 예외가 되지 않는다. 기록해서 확인한다.
            warnings.simplefilter("always")
            out = PriceAdjuster(prices, events).run().collect()
        self.assertEqual([str(w.message) for w in caught], [])
        closes, changes = out["종가"].to_list(), out["전일대비"].to_list()
        self.assertEqual(float(factor), 0.5)
        self.assertEqual(closes[0], 5000.0)                    # 직전 종가는 수정된다
        self.assertEqual(changes[1], closes[1] - closes[0])   # 이벤트 당일: 5,100 − 5,000 = 100
        self.assertEqual(changes[2], closes[2] - closes[1])

    def test_adjustment_with_two_stocks_in_mixed_row_order(self):
        # 종목 2개의 행이 날짜순이 아니게 섞여 들어와도 종목별로 맞는 비율이 붙어야 한다.
        # PriceAdjuster.run은 조인 앞에서 날짜순으로 정렬한다. polars는 종목별(by) 조인의 정렬을 확인해 주지 않으므로
        # 그 정렬이 빠지면 오류 없이 일부 날짜가 보정되지 않는다(이 테스트가 그때 실패한다).
        from datetime import date

        import polars as pl

        from mydaytrader.strategy.loaddata import PriceAdjuster

        d1, d2, d3 = date(2026, 11, 2), date(2026, 11, 3), date(2026, 11, 4)
        # A는 11-04에 1:2 분할(10,000 → 5,000원), B는 11-03에 1:10 분할(1,000 → 100원).
        close = {("A", d1): 10000.0, ("A", d2): 10000.0, ("A", d3): 5000.0,
                 ("B", d1): 1000.0, ("B", d2): 100.0, ("B", d3): 100.0}
        order = [("B", d3), ("A", d1), ("B", d1), ("A", d3), ("B", d2), ("A", d2)]  # 종목도 날짜도 섞인 순서
        prices = pl.LazyFrame({"기준일자": [d for _, d in order], "종목코드": [code for code, _ in order],
                               **{name: [close[key] for key in order] for name in ("시가", "고가", "저가", "종가")},
                               "거래량": [10.0] * 6})
        events = pl.LazyFrame({"종목코드": ["A", "B"], "수정비율": [0.5, 0.1], "적용일": [d3, d2]})  # 적용일 역순
        out = PriceAdjuster(prices, events).run().collect()
        result = {(r["종목코드"], r["기준일자"]): (r["종가"], r["거래량"]) for r in out.iter_rows(named=True)}
        self.assertEqual(result, {
            ("A", d1): (5000.0, 20.0), ("A", d2): (5000.0, 20.0), ("A", d3): (5000.0, 10.0),   # 분할 전 이틀만 0.5배
            ("B", d1): (100.0, 100.0), ("B", d2): (100.0, 10.0), ("B", d3): (100.0, 10.0)})    # 분할 전 하루만 0.1배


class ShortTargetTests(unittest.TestCase):
    position = Position(EntryStrategy.RELATIVE_STRENGTH, 10_000.0, 10_000.0)

    def test_three_percent_gain_hits_target(self):
        self.assertEqual(strategy_exit_signal(EntryStrategy.RELATIVE_STRENGTH, {"price": 10_300}, self.position),
                         (ExitStrategy.SHORT_TARGET,))

    def test_below_three_percent_holds(self):
        self.assertEqual(strategy_exit_signal(EntryStrategy.RELATIVE_STRENGTH, {"price": 10_299}, self.position), ())

    def test_mean_reversion_uses_rebound_failure_flag(self):
        pos = Position(EntryStrategy.MEAN_REVERSION, 10_000.0, 10_000.0)
        self.assertEqual(strategy_exit_signal(EntryStrategy.MEAN_REVERSION, {"price": 9_900, "rebound_failure": True}, pos),
                         (ExitStrategy.REBOUND_FAILURE,))


class BreakEvenPriceTests(unittest.TestCase):
    def test_selling_at_break_even_price_nets_zero(self):
        # 수수료율 두 가지(0.015%, 0.35%)와 매도 세금 0.20%
        for fee in (0.00015, 0.0035):
            price = break_even_price(10_000.0, fee, 0.002)
            self.assertAlmostEqual(price * (1 - fee - 0.002), 10_000 * (1 + fee))  # 매도 수령액 = 매수 원가
        self.assertAlmostEqual(break_even_price(10_000.0, 0.00015, 0.002), 10_023.05, places=2)
        self.assertAlmostEqual(break_even_price(10_000.0, 0.0035, 0.002), 10_090.50, places=2)
        self.assertEqual(break_even_price(10_000.0, 0, 0), 10_000.0)  # 비용 0이면 평균가 그대로


class RangeUpperTests(unittest.TestCase):
    def test_exit_signal_passes_box_upper_from_candidate(self):
        captured = []

        class Evaluator:
            def evaluate(self, pos, flags, now):
                captured.append(pos)
                return ExitDecision(False, ())

        candidate = NS(range_high=10_500.0, range_low=9_500.0)
        app = NS(state={"positions": {"005930": {"name": EntryStrategy.RANGE_BOUNCE, "peak": 10_000.0}}},
                 candidates={"005930": candidate},
                 bars={"005930": NS(latest={"price": 10_000})},
                 track_peak=lambda record, average, price: 10_000.0,
                 manager=NS(max_order_quantity=100), cost_ratios=(0.00015, 0.002))
        m = NS(stock=NS(average_price=10_000, quantity=1))
        view = NS(holdings={"005930": NS(매매가능수량=1)})
        with patch("mydaytrader.trading.day.ExitSignalEvaluator", Evaluator):
            sent = asyncio.run(TradingDay.exit_signal(app, "005930", m, NS(price=10_000), view,
                                                      datetime(2026, 12, 4, 10, tzinfo=KST)))
        self.assertFalse(sent)
        self.assertEqual(captured[0].range_upper, 10_500.0)
        # 상단 도달 시 range_target 청산
        self.assertIn(ExitStrategy.RANGE_TARGET,
                      strategy_exit_signal(EntryStrategy.RANGE_BOUNCE, {"price": 10_500}, captured[0]))


class StrategyNameTests(unittest.TestCase):
    """전략 이름은 한글 값의 enum이다. 2026-12-08 이전에 저장한 영문 이름도 같은 전략으로 읽는다."""

    def test_values_are_korean_and_old_english_names_still_resolve(self):
        import json
        self.assertEqual(f"{EntryStrategy.PULLBACK}", "눌림목 매수")  # 화면·로그
        self.assertEqual(json.dumps([ExitStrategy.STOP_LOSS], ensure_ascii=False), '["기본 손절"]')  # 파일·주문일지
        for strategy in (*SelectionStrategy, *EntryStrategy, *ExitStrategy):
            self.assertIs(type(strategy)(strategy.name.lower()), strategy)  # 옛 영문 이름
            self.assertIs(type(strategy)(strategy.value), strategy)         # 새 한글 이름
        # 영문 이름이 같아도 선정 전략과 매수 전략은 다른 값이다.
        self.assertEqual((SelectionStrategy("pullback"), EntryStrategy("pullback")), ("눌림목", "눌림목 매수"))
        with self.assertRaises(ValueError):
            EntryStrategy("없는전략")

    def test_every_strategy_has_its_table_rows(self):
        # 전략을 추가하고 표 한 곳을 빠뜨리면 장중에 KeyError가 난다. 표들이 enum과 어긋나지 않는지 확인한다.
        from mydaytrader.strategy.regime_cross_strategy import (ENTRY_CONDITIONS, ENTRY_STRATEGY_INFO, EXIT_BY_ENTRY,
                                                             EXIT_STRATEGY_INFO)
        from mydaytrader.strategy.stock_selection import ENTRY_BY_SELECTION, REASON_VALUES, SELECTION_CRITERIA
        for table in (ENTRY_CONDITIONS, ENTRY_STRATEGY_INFO, EXIT_BY_ENTRY):
            self.assertEqual(set(table), set(EntryStrategy))
        self.assertEqual(set(EXIT_STRATEGY_INFO), set(ExitStrategy))
        for table in (ENTRY_BY_SELECTION, REASON_VALUES):
            self.assertEqual(set(table), set(SelectionStrategy))
        self.assertEqual(set(SELECTION_CRITERIA), {"regime", "common", *SelectionStrategy})


class BreakoutLevelTests(unittest.TestCase):
    """P1(2026-12-05): 20일 고가 아래에서 산 돌파 매수가 같은 틱에 '돌파 실패'로 팔리지 않는다."""

    candidate = NS(strategies=(SelectionStrategy.BREAKOUT,), ma_short=9_500.0, range_high=10_000.0, range_low=9_000.0)

    def decide(self, bars, record, price, cumulative):
        """체결 한 건을 분봉에 넣고 TradingDay.exit_signal이 만든 Position으로 실제 청산 판단을 한다."""
        bars.update(NS(exchange_time="092100", price=price, volume=1_000, cumulative_volume=cumulative,
                       cumulative_amount=None, generation=1), self.candidate)
        captured = []

        class Evaluator:
            def evaluate(self, pos, flags, now):
                captured.append(pos)
                return ExitDecision(False, ())

        app = NS(state={"positions": {"005930": record}}, candidates={"005930": self.candidate},
                 bars={"005930": bars}, track_peak=lambda record, average, price: 9_800.0,
                 cost_ratios=(0.00015, 0.002))
        m = NS(stock=NS(average_price=9_800, quantity=1))
        view = NS(holdings={"005930": NS(매매가능수량=1)})
        when = datetime(2026, 12, 4, 10, tzinfo=KST)
        with patch("mydaytrader.trading.day.ExitSignalEvaluator", Evaluator):
            asyncio.run(TradingDay.exit_signal(app, "005930", m, NS(price=price), view, when))
        return ExitSignalEvaluator().evaluate(captured[0], bars.latest, when.time())

    def test_breakout_bought_below_daily_high_is_held_until_it_falls_back(self):
        bars = IntradayBars()
        for minute in range(21):  # 9,700원 횡보 분봉 20개 이상
            bars.update(NS(exchange_time=f"09{minute:02}00", price=9_700, volume=100,
                           cumulative_volume=100 * (minute + 1), cumulative_amount=None, generation=1), self.candidate)
        record = {"name": EntryStrategy.BREAKOUT, "peak": 9_800.0, "breakout_level": 9_700}  # 매수 때의 20분봉 고가
        held = self.decide(bars, record, 9_800, 3_100)  # 분봉 고가 돌파 + 거래량: 매수 틱
        self.assertTrue(entry_signal(EntryStrategy.BREAKOUT, bars.latest))
        self.assertEqual(bars.latest["minute_high20"], record["breakout_level"])
        self.assertFalse(held.sell)
        # 넘어선 가격 아래로 되밀리면 돌파 실패로 판다.
        self.assertIn(ExitStrategy.BREAKOUT_FAILURE, self.decide(bars, record, 9_690, 4_100).reasons)
        # 기준선 기록이 없는 예전 day.json은 전일 20일 고가를 그대로 쓴다.
        # 그런 day.json의 진입 기법 이름은 영문("breakout")이다(2026-12-08 이전). 같은 전략으로 읽는다.
        legacy = self.decide(bars, {"name": "breakout", "peak": 9_800.0}, 9_800, 5_100)
        self.assertIn(ExitStrategy.BREAKOUT_FAILURE, legacy.reasons)


if __name__ == "__main__":
    unittest.main()
