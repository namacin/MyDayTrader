"""여러 기법을 합쳐 날짜·시장별 시장 동향(상승/횡보/하락)과 점수(-1~+1)를 계산한다.

계층 2(도메인): DB·파일을 다루지 않는다. 입력은 DataLoader가 읽은(수정주가 적용) 일봉이다.
장전 시장 상태 판정(StockSelector.market_indicators·judge_regimes, 기준일 하루: uv run calc-indicator·market-trend·mytrader)이 쓴다.

  1. 이동평균      : 정배열/역배열, 장기선(200일) 위·아래, 장기선 기울기
  2. 추세 강도     : ADX(+DI/-DI), Choppiness Index, Efficiency Ratio
  3. 가격 구조     : 스윙 고점·저점(HH/HL, LH/LL), 돈치안 채널 위치, 52주 신고가/신저가
  4. 모멘텀/변동성 : RSI, MACD, 볼린저 밴드 폭 위치, 일목균형표 구름, 슈퍼트렌드

두 관점으로 계산해 합친다.
  - 지수 관점(INDEX_)   : 대표 지수(코스피·코스닥) 일봉 자체에 지표를 적용
  - 종목 집계(BREADTH_) : 시장의 모든 종목에 지표를 적용한 뒤 날짜별 비율·평균으로 집계

이동평균·ADX·RSI·MACD·볼린저 밴드 폭은 기존 TechnicalIndicators를 그대로 쓴다.
모든 계산은 당일 종가까지의 자료만 쓰므로(미래 자료 없음) 결과는 그 봉 마감 후에 이용한다.
기간은 달력 일수가 아닌 관측(거래일) 수다.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date

import polars as pl

from .indicators import TechnicalIndicators
from .settings import STRATEGY_SETTINGS

# 방향 판정 기준값·기간·지표 파라미터(strategy.toml [market_trend]). MarketTrendConfig의 기본값이 된다.
_S = STRATEGY_SETTINGS["market_trend"]

# 시장구분 → 대표 지수명. 종목선정(stock_selection)이 이 동향을 쓰므로 순환 import를 피해 여기 둔다.
MARKET_INDEX = {"KOSPI": "코스피", "KOSDAQ": "코스닥"}

# 계열별 방향 신호(-1~+1). 종합 점수는 이 넷의 평균이다.
SIGNALS = ["SIGNAL_MA", "SIGNAL_STRENGTH", "SIGNAL_STRUCTURE", "SIGNAL_MOMENTUM"]
# 계산 중에만 쓰는 임시 컬럼 접두사. 마지막에 지운다.
_TEMP = "_mt_"


@dataclass
class MarketTrendConfig:
    """시장 동향 계산 설정. 바꾸고 싶은 값만 생성 시 넘긴다. 예) MarketTrendConfig(long_ma=150)

    판정 기준값·기간·지표 파라미터의 기본값은 strategy.toml [market_trend]에서 읽는다.
    exclude_preferred는 [universe]에서 읽고, cap_weighted와 index_map만 여기 코드에 기본값이 있다.
    """

    # 1. 이동평균
    ma_windows: tuple[int, int, int] = tuple(_S["ma_windows"])  # 단기·중기·장기. 정배열 판단용(오름차순)
    long_ma: int = _S["long_ma"]  # 이 이평선 위/아래와 기울기로 큰 추세를 본다
    slope_lag: int = _S["slope_lag"]  # 장기이평의 N 거래일 변화율(%)을 기울기로 쓴다

    # 2. 추세 강도
    adx_period: int = _S["adx_period"]
    adx_trend: float = _S["adx_trend"]  # ADX가 이 이상이면 추세장
    adx_range: float = _S["adx_range"]  # ADX가 이 이하면 횡보장
    chop_period: int = _S["chop_period"]  # Choppiness Index 기간(2 이상)
    er_period: int = _S["er_period"]  # Efficiency Ratio 기간

    # 3. 가격 구조
    swing_bars: int = _S["swing_bars"]  # 피벗 확정에 필요한 좌우 봉 수. 확정까지 이만큼 늦어진다(미래 자료 미사용)
    donchian_period: int = _S["donchian_period"]  # 돈치안 채널(당일 제외 N일 고가·저가)
    high_low_period: int = _S["high_low_period"]  # 52주 신고가/신저가 기간

    # 4. 모멘텀/변동성
    rsi_period: int = _S["rsi_period"]
    macd: tuple[int, int, int] = tuple(_S["macd"])  # 단기, 장기, 시그널
    bb_period: int = _S["bb_period"]
    bb_k: float = _S["bb_k"]
    bb_rank_period: int = _S["bb_rank_period"]  # 밴드 폭이 최근 N일 중 어디쯤인지(0=최저, 1=최고)
    atr_period: int = _S["atr_period"]  # MACD를 ATR로 나눠 종목 간 비교 가능하게 한다
    ichimoku: tuple[int, int, int] = tuple(_S["ichimoku"])  # 전환선, 기준선(=선행 이동), 선행스팬B
    supertrend_period: int = _S["supertrend_period"]
    supertrend_multiplier: float = _S["supertrend_multiplier"]

    # 종목 집계 대상(유니버스) 필터
    min_history: int = _S["min_history"]  # 읽어 온 구간에서 이만큼 거래일이 쌓인 종목만 집계(지표 안정 전 제외)
    amount_window: int = _S["amount_window"]
    min_avg_amount: float = _S["min_avg_amount"]  # amount_window일 평균 거래대금(원) 하한
    # 종목코드 끝자리가 0이 아니면 우선주로 보고 제외(근사 규칙). strategy.toml [universe] exclude_preferred를 따른다
    exclude_preferred: bool = bool(STRATEGY_SETTINGS["universe"]["exclude_preferred"])
    cap_weighted: bool = False    # True면 종목 집계 비율·평균을 시가총액 가중으로

    # 종합 판단
    index_weight: float = _S["index_weight"]  # 종합 점수에서 지수 관점 비중(나머지는 종목 집계). 0~1
    up_threshold: float = _S["up_threshold"]  # 종합 점수가 이 이상이면 상승
    down_threshold: float = _S["down_threshold"]  # 종합 점수가 이 이하면 하락
    range_trend_ratio: float = _S["range_trend_ratio"]  # 지수 ADX가 adx_range 미만이고 추세장 종목 비율도 이 미만이면 점수와 무관하게 횡보

    # 시장구분 → 대표 지수명(일별지수정보.지수명). 기본은 종목선정과 같은 코스피·코스닥이다.
    index_map: dict[str, str] = field(default_factory=lambda: dict(MARKET_INDEX))

    def __post_init__(self):
        # 잘못된 기간은 polars 안쪽에서 알아보기 힘든 오류나 조용한 null이 되므로 생성 시 막는다.
        periods = ("long_ma", "slope_lag", "adx_period", "er_period", "swing_bars", "donchian_period",
                   "high_low_period", "rsi_period", "bb_period", "bb_rank_period", "atr_period",
                   "supertrend_period", "min_history", "amount_window")
        for name in periods:
            value = getattr(self, name)
            if type(value) is not int or value < 1:
                raise ValueError(f"{name}는 1 이상의 정수여야 합니다.")
        for name in ("ma_windows", "macd", "ichimoku"):
            value = tuple(getattr(self, name))
            if len(value) != 3 or any(type(v) is not int or v < 1 for v in value):
                raise ValueError(f"{name}는 1 이상의 정수 3개여야 합니다.")
            setattr(self, name, value)
        if type(self.chop_period) is not int or self.chop_period < 2:
            raise ValueError("chop_period는 2 이상의 정수여야 합니다.")  # log10(1)=0으로 나누게 된다
        if not self.ma_windows[0] < self.ma_windows[1] < self.ma_windows[2]:
            raise ValueError("ma_windows는 단기 < 중기 < 장기 순이어야 합니다.")
        if self.long_ma in self.ma_windows:
            raise ValueError("long_ma는 ma_windows와 달라야 합니다.")  # 같은 MA 컬럼이 두 번 생긴다
        if self.macd[0] >= self.macd[1]:
            raise ValueError("macd는 단기 < 장기여야 합니다.")
        if not 0 <= self.index_weight <= 1:
            raise ValueError("index_weight는 0 이상 1 이하여야 합니다.")
        if not self.down_threshold < self.up_threshold:
            raise ValueError("down_threshold는 up_threshold보다 작아야 합니다.")
        if not self.adx_range <= self.adx_trend:
            raise ValueError("adx_range는 adx_trend 이하여야 합니다.")
        if not self.index_map:
            raise ValueError("index_map이 비어 있습니다.")

    def warmup_days(self) -> int:
        """지표 준비에 필요한 과거 기간(달력일). 최장 거래일 기간 × 1.6(주말·휴장) + 여유 30일."""
        longest = max(self.long_ma + self.slope_lag, self.high_low_period, self.bb_period + self.bb_rank_period,
                      self.ichimoku[2] + self.ichimoku[1], self.min_history, self.amount_window)
        return int(longest * 1.6) + 30


# strategy.toml 값의 형식·조합 오류(예: 기간이 정수가 아님, down_threshold ≥ up_threshold)를 traceback 대신 한 줄로 끝낸다(settings와 같은 방식).
try:
    MarketTrendConfig()
except ValueError as _error:
    raise SystemExit(f"strategy.toml 설정 오류: [market_trend] {_error}") from None


def _vote(up: pl.Expr, down: pl.Expr) -> pl.Expr:
    """up이면 +1, down이면 -1, 둘 다 아니면 0. 판단 재료가 없으면(null) null로 남겨 '준비 안 됨'을 구분한다."""
    return (pl.when(up).then(1.0).when(down).then(-1.0)
            .when(up.is_not_null() & down.is_not_null()).then(0.0))


def supertrend_direction(high: list, low: list, close: list, period: int, multiplier: float) -> list:
    """슈퍼트렌드 방향(+1 상승, -1 하락). ATR 준비 전(period-1개 관측)은 None.

    이전 밴드 값에 의존하는 재귀 계산이라 식(expr)으로 못 쓰고 한 종목씩 루프로 계산한다.
    ATR은 첫 period개 TR의 평균으로 시작하는 Wilder 평활이다. 밴드는 추세 방향으로만 좁혀지고,
    직전 종가가 밴드를 넘었으면 새 밴드로 다시 시작한다. 종가가 반대 밴드를 뚫으면 방향이 바뀐다.
    """
    out = [None] * len(close)
    first_trs, atr, final_upper, final_lower, direction = [], None, None, None, 1.0
    for i in range(len(close)):
        tr = high[i] - low[i]
        if i > 0:
            tr = max(tr, abs(high[i] - close[i - 1]), abs(low[i] - close[i - 1]))
        if atr is None:
            first_trs.append(tr)
            if len(first_trs) < period:
                continue
            atr = sum(first_trs) / period
        else:
            atr = (atr * (period - 1) + tr) / period
        middle = (high[i] + low[i]) / 2
        upper, lower = middle + multiplier * atr, middle - multiplier * atr
        if final_upper is not None:
            if not (upper < final_upper or close[i - 1] > final_upper):
                upper = final_upper
            if not (lower > final_lower or close[i - 1] < final_lower):
                lower = final_lower
            if direction == 1.0 and close[i] < lower:
                direction = -1.0
            elif direction == -1.0 and close[i] > upper:
                direction = 1.0
        final_upper, final_lower = upper, lower
        out[i] = direction
    return out


def clean_prices(data: pl.DataFrame | pl.LazyFrame) -> pl.LazyFrame:
    """종가가 없거나 0 이하인 행(거래정지 등)은 빼고, 고가·저가가 비었거나 0 이하면 종가로 채운다."""
    close = pl.col("종가").cast(pl.Float64)
    return (data.lazy()
            .with_columns(pl.col("고가", "저가", "종가").cast(pl.Float64))
            .filter(close.is_finite() & (close > 0))
            .with_columns(pl.when(pl.col(c).is_null() | ~pl.col(c).is_finite() | (pl.col(c) <= 0))
                          .then(pl.col("종가")).otherwise(pl.col(c)).alias(c) for c in ("고가", "저가")))


def add_trend_signals(data: pl.DataFrame | pl.LazyFrame, group: str,
                      config: MarketTrendConfig | None = None) -> pl.LazyFrame:
    """1~4번 계열 지표와 계열별 방향 신호(SIGNAL_*, -1~+1)를 붙인다. group별로 독립 계산한다.

    입력: group, 기준일자, 고가, 저가, 종가 컬럼. 고가·저가·종가에 결측이 없어야 한다(clean_prices 이후).
    출력: 입력 행 그대로 + 지표·신호 컬럼(LazyFrame). 준비 기간 중의 신호는 null이다.
    """
    cfg = config or MarketTrendConfig()
    short, mid, long_ = cfg.ma_windows
    # 기존 지표 계산기를 재사용한다. 같은 기간이면 한 번만 계산된다(ADX와 ATR 기간이 같을 때 등).
    lf = TechnicalIndicators(
        cols={"group": group, "date": "기준일자"},
        sma={"windows": (*cfg.ma_windows, cfg.long_ma)},
        atr_adx={"periods": tuple(sorted({cfg.adx_period, cfg.atr_period}))},
        rsi={"periods": (cfg.rsi_period,)},
        macd=dict(zip(("fast", "slow", "signal"), cfg.macd)),
        bbw={"window": cfg.bb_period, "k": cfg.bb_k},
    ).apply(data.lazy(), only=["sma", "atr_adx", "rsi", "macd", "bbw"])  # group·기준일자 순으로 정렬된다

    def g(e: pl.Expr) -> pl.Expr:
        return e.over(group)

    c, h, l = pl.col("종가"), pl.col("고가"), pl.col("저가")
    ma = {n: pl.col(f"MA{n}") for n in (*cfg.ma_windows, cfg.long_ma)}
    t = _TEMP

    # ── 1. 이동평균: 정배열/역배열, 장기선 위·아래, 장기선 기울기 세 표의 평균 ──
    lf = lf.with_columns(
        MA_BULL=(ma[short] > ma[mid]) & (ma[mid] > ma[long_]),
        MA_BEAR=(ma[short] < ma[mid]) & (ma[mid] < ma[long_]),
        ABOVE_LONG_MA=c > ma[cfg.long_ma],
        MA_LONG_SLOPE=g((ma[cfg.long_ma] / ma[cfg.long_ma].shift(cfg.slope_lag) - 1) * 100),
    ).with_columns(
        SIGNAL_MA=(_vote(pl.col("MA_BULL"), pl.col("MA_BEAR"))
                   + _vote(c > ma[cfg.long_ma], c < ma[cfg.long_ma])
                   + pl.col("MA_LONG_SLOPE").sign()) / 3,
    )

    # ── 2. 추세 강도: 추세장(ADX 높음)일 때만 DI 방향을 주고, 아니면 0 ──
    adx = pl.col(f"ADX{cfg.adx_period}")
    plus_di, minus_di = pl.col(f"PLUS_DI{cfg.adx_period}"), pl.col(f"MINUS_DI{cfg.adx_period}")
    prev_close = g(c.shift(1))
    m = cfg.chop_period
    lf = lf.with_columns(
        pl.max_horizontal(h - l, (h - prev_close).abs(), (l - prev_close).abs()).alias(f"{t}tr"),
        g(c.diff().abs().rolling_sum(cfg.er_period)).alias(f"{t}path"),
        (g(h.rolling_max(m)) - g(l.rolling_min(m))).alias(f"{t}range"),
    ).with_columns(g(pl.col(f"{t}tr").rolling_sum(m)).alias(f"{t}tr_sum"))
    tr_sum, price_range, path = pl.col(f"{t}tr_sum"), pl.col(f"{t}range"), pl.col(f"{t}path")
    trending = adx >= cfg.adx_trend
    lf = lf.with_columns(
        # CHOP: 100에 가까우면 횡보, 낮으면 추세. 가격 범위가 0(가격 변동 없음)이면 계산하지 않는다.
        CHOP=pl.when((price_range > 0) & (tr_sum > 0))
        .then(100 * (tr_sum / price_range).log10() / math.log10(m)),
        # ER: 순 이동 거리 / 총 이동 거리. 1에 가까우면 한 방향으로 곧게 움직인 것이다.
        ER=pl.when(path > 0).then(g((c - c.shift(cfg.er_period)).abs()) / path),
        TRENDING=trending,
        RANGING=adx <= cfg.adx_range,
        SIGNAL_STRENGTH=_vote(trending & (plus_di > minus_di), trending & (minus_di > plus_di)),
    )

    # ── 3. 가격 구조 ──
    k = cfg.swing_bars
    width = 2 * k + 1
    # k봉 전 봉이 좌우 k봉 중 최고/최저이면 오늘 그 봉을 피벗으로 '확정'한다(오늘까지의 자료만 사용).
    # 같은 값의 고점이 연달아 나오면 같은 피벗이 두 번 잡혀 HH/LH 어느 쪽도 아니게(0) 된다.
    pivot_high = pl.when(g(h.shift(k)) == g(h.rolling_max(width))).then(g(h.shift(k)))
    pivot_low = pl.when(g(l.shift(k)) == g(l.rolling_min(width))).then(g(l.shift(k)))
    lf = lf.with_columns(pivot_high.alias(f"{t}ph"), pivot_low.alias(f"{t}pl")).with_columns(
        g(pl.col(f"{t}ph").forward_fill()).alias(f"{t}ph_last"),
        g(pl.col(f"{t}pl").forward_fill()).alias(f"{t}pl_last"),
    ).with_columns(
        # 새 피벗이 생긴 날, 그 직전까지의 마지막 피벗을 '이전 피벗'으로 기록하고 다음 피벗까지 유지한다.
        g(pl.when(pl.col(f"{t}ph").is_not_null()).then(pl.col(f"{t}ph_last").shift(1)).forward_fill())
        .alias(f"{t}ph_prev"),
        g(pl.when(pl.col(f"{t}pl").is_not_null()).then(pl.col(f"{t}pl_last").shift(1)).forward_fill())
        .alias(f"{t}pl_prev"),
    )
    ph_last, ph_prev = pl.col(f"{t}ph_last"), pl.col(f"{t}ph_prev")
    pl_last, pl_prev = pl.col(f"{t}pl_last"), pl.col(f"{t}pl_prev")
    higher = (ph_last > ph_prev) & (pl_last > pl_prev)   # 고점·저점 모두 높아짐(HH/HL)
    lower = (ph_last < ph_prev) & (pl_last < pl_prev)    # 고점·저점 모두 낮아짐(LH/LL)
    d = cfg.donchian_period
    upper, lower_band = g(h.shift(1).rolling_max(d)), g(l.shift(1).rolling_min(d))
    lf = lf.with_columns(
        # 상승 구조라도 종가가 마지막 확정 저점을 깨면 무효, 하락 구조도 마지막 확정 고점을 넘으면 무효.
        # 피벗이 아직 두 개씩 없으면(쉼 없이 한 방향으로만 간 경우 포함) 구조를 모르는 것으로 보고 0이다.
        SWING_DIR=pl.when(higher & (c >= pl_last)).then(1.0)
        .when(lower & (c <= ph_last)).then(-1.0).otherwise(0.0),
        # 채널 위치 0=하단, 1=상단. 채널 폭이 0이면(가격 변동 없음) 방향이 없으므로 가운데(0.5, 신호 0)로 둔다.
        # 전에는 null이라 그 종목·지수의 가격 구조 신호가 통째로 빠졌다(B31). 준비 기간(채널 null)은 null 그대로.
        DONCHIAN_POS=pl.when(upper > lower_band).then(((c - lower_band) / (upper - lower_band)).clip(0, 1))
        .when(upper == lower_band).then(0.5),
        # 전일까지의 고가·저가와 비교한다. 당일 고가를 창에 넣으면 종가 ≤ 고가라서 거의 참이 되지 않는다(R10).
        NEW_HIGH=c >= g(h.shift(1).rolling_max(cfg.high_low_period)),
        NEW_LOW=c <= g(l.shift(1).rolling_min(cfg.high_low_period)),
    ).with_columns(
        SIGNAL_STRUCTURE=(pl.col("SWING_DIR") + (pl.col("DONCHIAN_POS") * 2 - 1)
                          + _vote(pl.col("NEW_HIGH"), pl.col("NEW_LOW"))) / 3,
    )

    # ── 4. 모멘텀/변동성 ──
    atr = pl.col(f"ATR{cfg.atr_period}")
    rsi = pl.col(f"RSI{cfg.rsi_period}")
    bbw = pl.col(f"BBW{cfg.bb_period}")
    bbw_low, bbw_high = g(bbw.rolling_min(cfg.bb_rank_period)), g(bbw.rolling_max(cfg.bb_rank_period))
    tenkan_n, kijun_n, span_b_n = cfg.ichimoku

    def midpoint(n: int) -> pl.Expr:
        return (g(h.rolling_max(n)) + g(l.rolling_min(n))) / 2

    lf = lf.with_columns(
        # MACD는 가격 단위라 ATR로 나눠 종목 간 비교 가능하게 한다.
        # ATR이 0이면(가격 변동 없음) MACD도 0이므로 정규화 값을 0(중립)으로 둔다(B31). ATR 준비 전은 null.
        MACD_NORM=pl.when(atr > 0).then(pl.col("MACD") / atr).when(atr == 0).then(0.0),
        MACD_HIST_NORM=pl.when(atr > 0).then(pl.col("MACD_HIST") / atr).when(atr == 0).then(0.0),
        BBW_RANK=pl.when(bbw_high > bbw_low).then((bbw - bbw_low) / (bbw_high - bbw_low)),
        **{f"{t}tenkan": midpoint(tenkan_n), f"{t}kijun": midpoint(kijun_n), f"{t}span_b": midpoint(span_b_n)},
    ).with_columns(
        # 오늘 보이는 구름 = 기준선 기간(26) 전에 계산된 선행스팬A·B
        g(((pl.col(f"{t}tenkan") + pl.col(f"{t}kijun")) / 2).shift(kijun_n)).alias(f"{t}cloud_a"),
        g(pl.col(f"{t}span_b").shift(kijun_n)).alias(f"{t}cloud_b"),
    )
    cloud_a, cloud_b = pl.col(f"{t}cloud_a"), pl.col(f"{t}cloud_b")
    tenkan, kijun = pl.col(f"{t}tenkan"), pl.col(f"{t}kijun")
    # max/min_horizontal은 null을 건너뛰므로 두 선행스팬이 모두 준비된 뒤에만 판정한다.
    cloud_ready = cloud_a.is_not_null() & cloud_b.is_not_null()
    period, multiplier = cfg.supertrend_period, cfg.supertrend_multiplier
    lf = lf.with_columns(
        ICHIMOKU_ABOVE=pl.when(cloud_ready).then((c > pl.max_horizontal(cloud_a, cloud_b)) & (tenkan > kijun)),
        ICHIMOKU_BELOW=pl.when(cloud_ready).then((c < pl.min_horizontal(cloud_a, cloud_b)) & (tenkan < kijun)),
        SUPERTREND=pl.struct("고가", "저가", "종가").map_batches(
            lambda s: pl.Series(supertrend_direction(
                *(s.struct.field(name).to_list() for name in ("고가", "저가", "종가")), period, multiplier),
                dtype=pl.Float64),
            return_dtype=pl.Float64,
        ).over(group),  # over 안에서는 종목별로 나눠 호출된다
        BARS=pl.int_range(1, pl.len() + 1).over(group),  # 읽어 온 구간에서 몇 번째 거래일인지
    ).with_columns(
        SIGNAL_MOMENTUM=(_vote(rsi > 50, rsi < 50)
                         + _vote(pl.col("MACD_NORM") > 0, pl.col("MACD_NORM") < 0)
                         + _vote(pl.col("ICHIMOKU_ABOVE"), pl.col("ICHIMOKU_BELOW"))
                         + pl.col("SUPERTREND")) / 4,
    )
    return lf.drop(pl.selectors.starts_with(t))


def _mean_signals(prefix: str) -> pl.Expr:
    """네 계열 신호의 평균. 하나라도 준비 안 됐으면(null) 점수도 null이다(일부 계열만으로 판정하지 않는다)."""
    return sum(pl.col(prefix + s) for s in SIGNALS) / len(SIGNALS)


def index_trend(index: pl.DataFrame | pl.LazyFrame, config: MarketTrendConfig | None = None) -> pl.LazyFrame:
    """대표 지수 일봉(기준일자·지수명·고가·저가·종가) → 기준일자·시장구분별 INDEX_ 지표·점수.

    지수명을 index_map으로 시장구분(KOSPI/KOSDAQ)에 대응시킨다. 매핑에 없는 지수는 버린다.
    """
    cfg = config or MarketTrendConfig()
    market_of = {name: market for market, name in cfg.index_map.items()}
    lf = clean_prices(index).with_columns(
        pl.col("지수명").replace_strict(market_of, default=None, return_dtype=pl.String).alias("시장구분"),
    ).filter(pl.col("시장구분").is_not_null())
    lf = add_trend_signals(lf, "시장구분", cfg)
    return lf.select(
        "기준일자", "시장구분",
        INDEX_CLOSE=pl.col("종가"),
        INDEX_ADX=pl.col(f"ADX{cfg.adx_period}"),
        INDEX_ER=pl.col("ER"),
        INDEX_CHOP=pl.col("CHOP"),
        INDEX_RSI=pl.col(f"RSI{cfg.rsi_period}"),
        INDEX_BBW_RANK=pl.col("BBW_RANK"),
        *[pl.col(s).alias(f"INDEX_{s}") for s in SIGNALS],
    ).with_columns(INDEX_SCORE=_mean_signals("INDEX_"))


def breadth_trend(stocks: pl.DataFrame | pl.LazyFrame, config: MarketTrendConfig | None = None) -> pl.LazyFrame:
    """종목 일봉(기준일자·종목코드·시장구분·고가·저가·종가·거래대금[, 시가총액]) → 기준일자·시장구분별 집계.

    비율(_RATIO)은 0~1, 평균 신호(BREADTH_SIGNAL_*)는 -1~+1이다. 분모는 그 값이 준비된 종목만이다.
    cap_weighted면 시가총액 컬럼이 필요하고, 시가총액이 없는 종목은 그날 집계에서 빠진다.
    """
    cfg = config or MarketTrendConfig()
    lf = clean_prices(stocks)
    # 6자리 숫자 코드만 집계한다(장전 선정의 usable_history와 같은 기준, B32).
    lf = lf.filter(pl.col("종목코드").str.contains(r"^[0-9]{6}$"))
    if cfg.exclude_preferred:
        lf = lf.filter(pl.col("종목코드").str.ends_with("0"))
    # 입력에 종목명이 있으면 그날의 종목명으로 스팩을 뺀다(B32).
    # 장전 판정 입력(load_market)은 이미 종목마스터로 걸러져 종목명 컬럼이 없으므로 이 필터를 건너뛴다.
    if "종목명" in lf.collect_schema().names():
        lf = lf.filter(~pl.col("종목명").str.contains("스팩", literal=True))
    avg_amount = pl.col("거래대금").cast(pl.Float64).rolling_mean(cfg.amount_window).over("종목코드")
    lf = add_trend_signals(lf, "종목코드", cfg).filter(
        (pl.col("BARS") >= cfg.min_history) & (avg_amount >= cfg.min_avg_amount)
    ).with_columns(
        (pl.col("시가총액").cast(pl.Float64) if cfg.cap_weighted else pl.lit(1.0)).alias(f"{_TEMP}w"),
    )
    w = pl.col(f"{_TEMP}w")

    def share(value: pl.Expr) -> pl.Expr:
        """(가중) 평균. 조건식을 넣으면 비율이 된다. 대상 종목이 없으면 null."""
        value = value.cast(pl.Float64)
        valid = value.is_not_null() & w.is_not_null()
        total = w.filter(valid).sum()
        return pl.when(total > 0).then((value * w).filter(valid).sum() / total)

    return lf.group_by("기준일자", "시장구분").agg(
        BREADTH_COUNT=pl.len(),
        # 1. 이동평균
        ABOVE_LONG_MA_RATIO=share(pl.col("ABOVE_LONG_MA")),
        MA_BULL_RATIO=share(pl.col("MA_BULL")),
        MA_BEAR_RATIO=share(pl.col("MA_BEAR")),
        # 2. 추세 강도
        TRENDING_RATIO=share(pl.col("TRENDING")),
        RANGING_RATIO=share(pl.col("RANGING")),
        ER_MEDIAN=pl.col("ER").median(),
        # 3. 가격 구조
        SWING_UP_RATIO=share(pl.col("SWING_DIR") == 1),
        SWING_DOWN_RATIO=share(pl.col("SWING_DIR") == -1),
        NEW_HIGH_RATIO=share(pl.col("NEW_HIGH")),
        NEW_LOW_RATIO=share(pl.col("NEW_LOW")),
        # 4. 모멘텀/변동성
        RSI_ABOVE50_RATIO=share(pl.col(f"RSI{cfg.rsi_period}") > 50),
        MACD_POSITIVE_RATIO=share(pl.col("MACD_NORM") > 0),
        ABOVE_CLOUD_RATIO=share(pl.col("ICHIMOKU_ABOVE")),
        SUPERTREND_UP_RATIO=share(pl.col("SUPERTREND") == 1),
        BBW_RANK_MEDIAN=pl.col("BBW_RANK").median(),
        # 계열별 평균 신호
        **{f"BREADTH_{s}": share(pl.col(s)) for s in SIGNALS},
    ).with_columns(BREADTH_SCORE=_mean_signals("BREADTH_"))


def trend_indicators(stocks: pl.DataFrame | pl.LazyFrame, index: pl.DataFrame | pl.LazyFrame,
                     start: date, end: date, config: MarketTrendConfig | None = None) -> pl.LazyFrame:
    """지표 계산(uv run calc-indicator): 지수 관점(INDEX_) + 종목 집계(BREADTH_) 지표·점수 행.

    입력에는 start보다 warmup_days() 앞선 자료부터 있어야 지표가 준비된다. 결과는 start~end만 남긴다.
    방향 판정(TOTAL_SCORE·MARKET_TREND)은 하지 않는다. judge_trend가 이 결과로 판정한다.
    """
    cfg = config or MarketTrendConfig()
    return breadth_trend(stocks, cfg).join(
        index_trend(index, cfg), on=["기준일자", "시장구분"], how="full", coalesce=True,
    ).filter(pl.col("기준일자").is_between(start, end))


def judge_trend(indicators: pl.DataFrame | pl.LazyFrame, config: MarketTrendConfig | None = None) -> pl.LazyFrame:
    """방향 판정(uv run market-trend): trend_indicators 행 → TOTAL_SCORE와 MARKET_TREND(상승/횡보/하락).

    일봉을 다시 읽지 않고 지표 행만으로 판정한다(파일로 저장했다 읽은 행도 된다).
    한쪽 관점이 없는 날은 있는 쪽 점수만 쓴다. 판정 순서:
      1) 지수 ADX < adx_range 이고 추세장 종목 비율 < range_trend_ratio → 횡보(추세 자체가 약함)
      2) TOTAL_SCORE ≥ up_threshold → 상승, ≤ down_threshold → 하락, 그 사이 → 횡보
    """
    cfg = config or MarketTrendConfig()
    index_score, breadth_score = pl.col("INDEX_SCORE"), pl.col("BREADTH_SCORE")
    lf = indicators.lazy().with_columns(
        TOTAL_SCORE=pl.when(index_score.is_not_null() & breadth_score.is_not_null())
        .then(cfg.index_weight * index_score + (1 - cfg.index_weight) * breadth_score)
        .otherwise(pl.coalesce(index_score, breadth_score)),
    )
    score = pl.col("TOTAL_SCORE")
    # 한쪽 관점이 없는 날은 있는 쪽 조건만으로 '추세 약함'을 판단한다(점수 규칙과 같다, B31).
    # 둘 다 있으면 둘 다 약해야 한다. null & False = False, null & True = null이라 coalesce로 이어 쓴다.
    index_weak = pl.col("INDEX_ADX") < cfg.adx_range
    breadth_weak = pl.col("TRENDING_RATIO") < cfg.range_trend_ratio
    weak = pl.coalesce(index_weak & breadth_weak, index_weak, breadth_weak)
    return lf.with_columns(
        MARKET_TREND=pl.when(score.is_null()).then(None)
        .when(weak).then(pl.lit("횡보"))
        .when(score >= cfg.up_threshold).then(pl.lit("상승"))
        .when(score <= cfg.down_threshold).then(pl.lit("하락"))
        .otherwise(pl.lit("횡보")),
    ).sort("시장구분", "기준일자")


def market_trend(stocks: pl.DataFrame | pl.LazyFrame, index: pl.DataFrame | pl.LazyFrame,
                 start: date, end: date, config: MarketTrendConfig | None = None) -> pl.LazyFrame:
    """지표 계산(trend_indicators) + 방향 판정(judge_trend)을 한 번에 한다."""
    return judge_trend(trend_indicators(stocks, index, start, end, config), config)
