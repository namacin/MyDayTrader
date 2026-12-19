"""시장 동향(strategy/market_trend.py): 합성 일봉으로 판정·집계·설정 검사를 확인한다. DB는 쓰지 않는다."""
import math
import unittest
from datetime import date, timedelta

import polars as pl

from mydaytrader.strategy.market_trend import (MarketTrendConfig, add_trend_signals, breadth_trend, clean_prices,
                                            index_trend,
                                            market_trend, supertrend_direction)

DAYS = [date(2023, 1, 2) + timedelta(days=i) for i in range(400)]
START, END = DAYS[300], DAYS[-1]


def closes(slope: float, wave: float = 0.05) -> list[float]:
    """일정 기울기 추세에 20일 주기 파동을 얹는다. 파동이 있어야 스윙 고점·저점이 생긴다."""
    return [1000 * math.exp(slope * i) * (1 + wave * math.sin(2 * math.pi * i / 20)) for i in range(len(DAYS))]


def stock_rows(code: str, market: str, slope: float, *, amount=5e9, cap=1e11, wave=0.05) -> list[dict]:
    return [dict(기준일자=d, 종목코드=code, 시장구분=market, 고가=c * 1.01, 저가=c * 0.99, 종가=c,
                 거래대금=amount, 시가총액=cap) for d, c in zip(DAYS, closes(slope, wave))]


def index_rows(name: str, slope: float, wave=0.05) -> list[dict]:
    return [dict(기준일자=d, 지수구분="X", 지수명=name, 고가=c * 1.01, 저가=c * 0.99, 종가=c)
            for d, c in zip(DAYS, closes(slope, wave))]


def last(frame: pl.DataFrame, market: str) -> dict:
    return frame.filter(pl.col("시장구분") == market).sort("기준일자").row(-1, named=True)


class MarketTrendTest(unittest.TestCase):
    def test_uptrend_and_downtrend_markets(self):
        stocks = pl.DataFrame(stock_rows("000010", "KOSPI", 0.003) + stock_rows("000020", "KOSPI", 0.003)
                              + stock_rows("000030", "KOSDAQ", -0.003))
        index = pl.DataFrame(index_rows("코스피", 0.003) + index_rows("코스닥", -0.003))
        result = market_trend(stocks, index, START, END).collect()
        self.assertEqual(result["기준일자"].min(), START)  # 준비 기간 행은 결과에서 빠진다
        up, down = last(result, "KOSPI"), last(result, "KOSDAQ")
        self.assertEqual(up["MARKET_TREND"], "상승")
        self.assertGreater(up["TOTAL_SCORE"], 0.2)
        self.assertEqual(up["BREADTH_COUNT"], 2)
        self.assertEqual(up["ABOVE_LONG_MA_RATIO"], 1.0)
        self.assertEqual(down["MARKET_TREND"], "하락")
        self.assertLess(down["TOTAL_SCORE"], -0.2)

    def test_flat_market_is_range(self):
        stocks = pl.DataFrame(stock_rows("000010", "KOSPI", 0.0))
        index = pl.DataFrame(index_rows("코스피", 0.0))
        # 기울기 없는 파동은 짧은 상승·하락 구간이 번갈아 나오지만 평균 점수는 0 근처다.
        result = market_trend(stocks, index, START, END).collect()
        self.assertLess(abs(result["TOTAL_SCORE"].mean()), 0.1)
        # 지수 ADX < adx_range 이고 추세장 종목 비율 < range_trend_ratio면 점수와 무관하게 횡보다.
        weak = MarketTrendConfig(adx_trend=100.0, adx_range=100.0)
        result = market_trend(stocks, index, START, END, weak).collect()
        self.assertEqual(set(result["MARKET_TREND"]), {"횡보"})

    def test_weights_and_missing_side(self):
        stocks = pl.DataFrame(stock_rows("000010", "KOSPI", 0.003))
        index = pl.DataFrame(index_rows("코스피", -0.003))
        row = last(market_trend(stocks, index, START, END, MarketTrendConfig(index_weight=1.0)).collect(), "KOSPI")
        self.assertEqual(row["TOTAL_SCORE"], row["INDEX_SCORE"])
        # 지수가 없으면 종목 집계 점수만으로 판정한다.
        empty = index.filter(pl.lit(False))
        row = last(market_trend(stocks, empty, START, END).collect(), "KOSPI")
        self.assertIsNone(row["INDEX_SCORE"])
        self.assertEqual(row["TOTAL_SCORE"], row["BREADTH_SCORE"])

    def test_breadth_filters_and_cap_weight(self):
        stocks = pl.DataFrame(
            stock_rows("000010", "KOSPI", 0.003, cap=3e11)       # 장기선 위, 시총 3
            + stock_rows("000020", "KOSPI", -0.003, cap=1e11)    # 장기선 아래, 시총 1
            + stock_rows("000015", "KOSPI", 0.003)               # 우선주(끝자리 5) → 제외
            + stock_rows("000040", "KOSPI", 0.003, amount=1e8)  # 거래대금 부족 → 제외
        )
        row = last(breadth_trend(stocks).collect(), "KOSPI")
        self.assertEqual(row["BREADTH_COUNT"], 2)
        self.assertEqual(row["ABOVE_LONG_MA_RATIO"], 0.5)
        row = last(breadth_trend(stocks, MarketTrendConfig(cap_weighted=True)).collect(), "KOSPI")
        self.assertAlmostEqual(row["ABOVE_LONG_MA_RATIO"], 0.75)
        # 준비 기간(min_history) 전 날짜는 집계 대상이 없다.
        self.assertGreaterEqual(breadth_trend(stocks).collect()["기준일자"].min(), DAYS[251])

    def test_breadth_excludes_non_numeric_codes_and_spac(self):
        # B32: 6자리 숫자가 아닌 코드와 그날 종목명에 '스팩'이 있는 종목은 집계하지 않는다.
        rows = (stock_rows("000010", "KOSPI", 0.003) + stock_rows("0000A0", "KOSPI", 0.003)
                + stock_rows("000020", "KOSPI", 0.003))
        names = {"000010": "보통주", "0000A0": "영문코드", "000020": "하나스팩1호"}
        stocks = pl.DataFrame([{**r, "종목명": names[r["종목코드"]]} for r in rows])
        self.assertEqual(last(breadth_trend(stocks).collect(), "KOSPI")["BREADTH_COUNT"], 1)
        # 종목명 컬럼이 없으면(장전 입력) 스팩 필터는 건너뛴다.
        self.assertEqual(last(breadth_trend(stocks.drop("종목명")).collect(), "KOSPI")["BREADTH_COUNT"], 2)

    def test_flat_prices_give_neutral_structure_and_momentum(self):
        # B31: 가격 변동이 없으면 채널 위치 0.5, MACD 정규화 0으로 신호가 null이 되지 않는다.
        rows = [dict(기준일자=d, 종목코드="000010", 시장구분="KOSPI", 고가=1000.0, 저가=1000.0, 종가=1000.0)
                for d in DAYS]
        frame = add_trend_signals(pl.DataFrame(rows), "종목코드").collect().row(-1, named=True)
        self.assertEqual(frame["DONCHIAN_POS"], 0.5)
        self.assertEqual(frame["MACD_NORM"], 0.0)
        self.assertIsNotNone(frame["SIGNAL_STRUCTURE"])

    def test_weak_trend_rule_uses_available_side(self):
        # B31: 지수 자료가 없는 날도 추세장 종목 비율만으로 '추세 약함 → 횡보'를 적용한다.
        stocks = pl.DataFrame(stock_rows("000010", "KOSPI", 0.003))
        empty = pl.DataFrame(index_rows("코스피", 0.0)).filter(pl.lit(False))
        weak = MarketTrendConfig(adx_trend=100.0, adx_range=100.0)
        result = market_trend(stocks, empty, START, END, weak).collect()
        self.assertEqual(set(result["MARKET_TREND"]), {"횡보"})

    def test_index_trend_maps_only_configured_indices(self):
        index = pl.DataFrame(index_rows("코스피", 0.003) + index_rows("코스피 200", 0.003))
        result = index_trend(index).collect()
        self.assertEqual(set(result["시장구분"]), {"KOSPI"})
        self.assertEqual(result.height, len(DAYS))

    def test_bad_rows_are_dropped_or_filled(self):
        rows = stock_rows("000010", "KOSPI", 0.003)
        rows[100] = {**rows[100], "종가": None}
        rows[101] = {**rows[101], "고가": 0.0, "저가": None}
        frame = add_trend_signals(clean_prices(pl.DataFrame(rows)), "종목코드").collect()
        self.assertEqual(frame.height, len(DAYS) - 1)
        filled = frame.filter(pl.col("기준일자") == DAYS[101]).row(0, named=True)
        self.assertEqual((filled["고가"], filled["저가"]), (filled["종가"], filled["종가"]))
        self.assertFalse(any(name.startswith("_mt_") for name in frame.columns))

    def test_new_high_and_low_compare_with_previous_days(self):
        # R10: 하루 2%씩 오르면(고가·저가 폭 ±1%보다 큼) 종가가 매일 전일 고가를 넘어 신고가다.
        # 내리면 매일 신저가다. 당일 고가·저가를 창에 넣던 예전 식에서는 둘 다 0회였다.
        for slope, column in ((0.02, "NEW_HIGH"), (-0.02, "NEW_LOW")):
            with self.subTest(column=column):
                rows = stock_rows("000010", "KOSPI", slope, wave=0.0)
                frame = add_trend_signals(pl.DataFrame(rows), "종목코드").collect()
                ready = frame[column].drop_nulls()
                self.assertEqual(len(ready), len(DAYS) - 252)  # 전일까지 252일이 쌓인 뒤부터
                self.assertTrue(ready.all())

    def test_supertrend_direction_turns(self):
        up = [100.0 + i for i in range(30)]
        down = [129.0 - 3 * i for i in range(1, 21)]
        close = up + down
        result = supertrend_direction([c + 1 for c in close], [c - 1 for c in close], close, 10, 3.0)
        self.assertEqual(result[:9], [None] * 9)  # ATR 준비 전
        self.assertEqual(result[29], 1.0)
        self.assertEqual(result[-1], -1.0)

    def test_config_validation(self):
        self.assertEqual(MarketTrendConfig().warmup_days(), int(252 * 1.6) + 30)
        for bad in (dict(ma_windows=(60, 20, 120)), dict(long_ma=120), dict(index_weight=1.5),
                    dict(chop_period=1), dict(up_threshold=-0.3), dict(swing_bars=0),
                    dict(macd=(26, 12, 9)), dict(adx_range=30.0), dict(index_map={})):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                MarketTrendConfig(**bad)


if __name__ == "__main__":
    unittest.main()
