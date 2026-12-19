"""일봉 백테스터(backtest_cli)의 매매 가정·건너뛰기·집계 테스트. DB에 접속하지 않는다."""
import unittest
from datetime import date

import polars as pl

from mydaytrader.backtest_cli import max_drawdown, simulate, summarize, trade
from mydaytrader.strategy.regime_cross_strategy import Regime
from mydaytrader.strategy.stock_selection import Candidate, CandidateBatch, SelectionStrategy

D = [date(2026, 11, d) for d in (2, 3, 4, 5, 6)]


def bar(day, open_price, low, close):
    return (day, open_price, low, close)


def batch(code="005930"):
    candidate = Candidate(code, "KOSPI", Regime.SIDE_HIGH, (SelectionStrategy.MEAN_REVERSION,), 1, 100.0, 120.0, 90.0, 110.0)
    return CandidateBatch(D[0], D[1], (candidate,))


class TradeTest(unittest.TestCase):
    def test_sells_at_last_close_minus_costs(self):
        day, price, reason, net = trade([bar(D[1], 100, 99, 101), bar(D[2], 101, 100, 110)], 0.97, 0.00015, 0.002)
        self.assertEqual((day, price, reason), (D[2], 110, "close"))
        self.assertAlmostEqual(net, 110 * (1 - 0.00215) / (100 * 1.00015) - 1)

    def test_no_cost_no_move_is_zero(self):
        self.assertEqual(trade([bar(D[1], 100, 98, 100)], 0.97, 0, 0)[3], 0)

    def test_intraday_stop_sells_at_stop_price(self):
        # 둘째 날 저가 96 ≤ 손절가 97 → 97에 매도, 셋째 날 반등은 반영하지 않는다
        day, price, reason, net = trade(
            [bar(D[1], 100, 98, 99), bar(D[2], 99, 96, 98), bar(D[3], 98, 98, 120)], 0.97, 0, 0)
        self.assertEqual((day, price, reason), (D[2], 97, "stop"))
        self.assertAlmostEqual(net, -0.03)

    def test_gap_down_sells_at_open_not_stop_price(self):
        day, price, reason, _ = trade([bar(D[1], 100, 98, 99), bar(D[2], 90, 89, 95)], 0.97, 0, 0)
        self.assertEqual((day, price, reason), (D[2], 90, "stop_gap"))

    def test_stop_on_entry_day(self):
        self.assertEqual(trade([bar(D[1], 100, 97, 99)], 0.97, 0, 0)[1:3], (97, "stop"))


class SimulateTest(unittest.TestCase):
    def test_buys_next_session_open_for_each_hold(self):
        bars = {"005930": [bar(D[0], 50, 50, 50), bar(D[1], 100, 99, 102), bar(D[2], 102, 101, 105)]}
        trades, skipped = simulate([batch()], bars, [1, 2], 0.97, 0, 0)
        self.assertEqual([(t["보유일"], t["매수가"], t["매도일"], t["매도가"]) for t in trades],
                         [(1, 100, D[1], 102), (2, 100, D[2], 105)])
        self.assertEqual(trades[0]["선정전략"], "과매도")
        self.assertFalse(skipped)

    def test_skips_missing_entry_bar_short_window_and_halted_bar(self):
        cases = {
            "매수일 봉 없음": [bar(D[0], 50, 50, 50), bar(D[2], 100, 99, 102)],
            "보유 기간 봉 부족(자료 끝)": [bar(D[1], 100, 99, 102)],
            "가격 없는 봉(거래정지 등)": [bar(D[1], 100, 99, 102), bar(D[2], 0, 0, 102)],
        }
        for reason, rows in cases.items():
            with self.subTest(reason):
                trades, skipped = simulate([batch()], {"005930": rows}, [2], 0.97, 0, 0)
                self.assertEqual((trades, dict(skipped)), ([], {reason: 1}))

    def test_unknown_code_is_skipped(self):
        self.assertEqual(dict(simulate([batch()], {}, [1], 0.97, 0, 0)[1]), {"매수일 봉 없음": 1})


class SummaryTest(unittest.TestCase):
    def test_per_trade_and_per_day_average_differ_when_signals_cluster(self):
        # 첫날 3건 +10%, 둘째 날 1건 -10% → 건별 평균 +5%, 날짜별 평균 0%
        trades = pl.DataFrame({
            "시장": ["KOSPI"] * 4, "매수일": [D[1]] * 3 + [D[2]],
            "수익률": [0.1, 0.1, 0.1, -0.1], "사유": ["close"] * 3 + ["stop"],
        })
        row = summarize(trades, ["시장"]).row(0, named=True)
        self.assertEqual(row["거래수"], 4)
        self.assertAlmostEqual(row["평균%"], 5)
        self.assertAlmostEqual(row["승률%"], 75)
        self.assertAlmostEqual(row["손절%"], 25)
        self.assertAlmostEqual(row["날짜별평균%"], 0)

    def test_max_drawdown(self):
        self.assertAlmostEqual(max_drawdown([0.1, -0.5, 0.2]), -0.5)
        self.assertEqual(max_drawdown([0.1, 0.2]), 0)


if __name__ == "__main__":
    unittest.main()
