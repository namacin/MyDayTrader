"""strategy.toml(전략 기준값) 읽기. 다른 mytrader 모듈을 import하지 않는다.

stock_selection이 regime_cross_strategy를 import하므로 로더를 stock_selection에 두면
청산 기준(regime_cross_strategy)·분봉 신호(intraday)가 값을 읽을 때 순환 import가 된다. 그래서 따로 둔다.
"""
from __future__ import annotations

import math
import tomllib
from pathlib import Path

# strategy.toml에 반드시 있어야 하는 섹션과 항목. 값과 의미는 저장소 루트 strategy.toml에 적는다(코드 기본값 없음).
# 분봉 개수(20)는 신호 이름과 묶여 있어 여기에 두지 않는다.
# 시장 동향([market_trend])과 종목 선정([selection] ma_short 이하 13개)의 일봉 기간은 설정에 둔다.
# 선정 기간을 바꾸면 지표 이름도 따라 바뀐다(MA20 → MA10. stock_selection.selection_columns).
STRATEGY_KEYS = {
    'market_trend': ('volatility_threshold', 'adx_trend', 'adx_range', 'min_avg_amount', 'index_weight',
                     'up_threshold', 'down_threshold', 'range_trend_ratio',
                     'ma_windows', 'long_ma', 'slope_lag', 'adx_period', 'chop_period', 'er_period',
                     'swing_bars', 'donchian_period', 'high_low_period', 'rsi_period', 'macd', 'bb_period',
                     'bb_k', 'bb_rank_period', 'atr_period', 'ichimoku', 'supertrend_period',
                     'supertrend_multiplier', 'min_history', 'amount_window'),
    'selection': ('min_amount', 'pullback_ma_band', 'pullback_min_adx', 'strong_liquidity_max_rank',
                  'strong_liquidity_min_rvol', 'strong_liquidity_min_rsi', 'breakout_high_ratio',
                  'breakout_min_rvol', 'volume_surge_min_rvol', 'squeeze_max_bbw_pct', 'mean_reversion_max_rsi',
                  'mean_reversion_low_ratio', 'max_candidates',
                  'ma_short', 'ma_long', 'ma_slope_lag', 'range_window', 'amount_window', 'rvol_window',
                  'roc_short', 'roc_long', 'rsi_period', 'adx_period', 'natr_lag', 'bbw_window', 'bbw_rank_window'),
    'entry': ('volume_multiple', 'vwap_deviation_ratio', 'squeeze_range_ratio', 'rsi_oversold',
              'daily_loss_ratio'),
    'exit': ('stop_loss_ratio', 'trailing_stop_ratio', 'short_target_ratio'),
    # 계산·선정 대상에서 뺄 종목 종류. 1이면 제외, 0이면 포함(이 파일은 숫자만 받으므로 true/false 대신 0·1로 적는다).
    'universe': ('exclude_preferred', 'exclude_holdings'),
}
# 숫자 하나가 아니라 숫자 목록([a, b, c])으로 적는 항목.
STRATEGY_LIST_KEYS = {'market_trend': ('ma_windows', 'macd', 'ichimoku')}
# 값의 허용 범위(양 끝 제외). [entry]·[exit]는 import 때 모듈 상수가 되어 따로 검사할 곳이 없고,
# 방향이 뒤집히면(예: 손절 비율 1 이상) 사자마자 파는 주문이 나가므로 읽을 때 막는다.
# [market_trend]는 지표 눈금(ADX 0~100, 점수 -1~+1) 밖의 값과 0 이하 배수만 막는다. 기간(1 이상 정수),
# 값 사이의 조합(down < up 등), index_weight는 MarketTrendConfig가, volatility_threshold와 [selection]은 StockSelector가 검사한다
# ([selection]의 기간은 stock_selection.check_periods가 import 때도 검사한다).
STRATEGY_RANGES = {
    'market_trend': {'adx_trend': (0, 100), 'adx_range': (0, 100),
                     'up_threshold': (-1, 1), 'down_threshold': (-1, 1),
                     'bb_k': (0, math.inf), 'supertrend_multiplier': (0, math.inf)},
    'entry': {'volume_multiple': (0, math.inf), 'vwap_deviation_ratio': (0, 1),
              'squeeze_range_ratio': (1, math.inf), 'rsi_oversold': (0, 100), 'daily_loss_ratio': (0, 1)},
    'exit': {'stop_loss_ratio': (0, 1), 'trailing_stop_ratio': (0, 1), 'short_target_ratio': (1, math.inf)},
}
# .env와 같이 저장소 루트에서 찾는다(실행 위치와 무관).
STRATEGY_SETTINGS_PATH = Path(__file__).resolve().parents[3] / 'strategy.toml'


def load_strategy_settings(path: Path = STRATEGY_SETTINGS_PATH) -> dict:
    """strategy.toml을 {"market_trend": {...}, "selection": {...}, "entry": {...}, "exit": {...}, "universe": {...}}로 읽는다.

    값은 이 파일 한 곳에만 둔다. 파일이 없거나, 섹션·항목이 빠졌거나 모르는 이름이 있거나,
    숫자(STRATEGY_LIST_KEYS 항목은 숫자 목록)가 아니거나, 값이 STRATEGY_RANGES 범위 밖이거나,
    [universe] 값이 0·1이 아니면 ValueError로 멈춘다
    (오타로 기준값이 조용히 무시되지 않게).
    """
    if not path.exists():
        raise ValueError(f'{path.name} 파일이 없습니다: {path}')
    with path.open('rb') as stream:
        data = tomllib.load(stream)
    for section, values in data.items():
        if section not in STRATEGY_KEYS or not isinstance(values, dict):
            raise ValueError(f'{path.name}: 알 수 없는 섹션 [{section}]')
        for key, value in values.items():
            if key not in STRATEGY_KEYS[section]:
                raise ValueError(f'{path.name}: [{section}]에 알 수 없는 항목 {key}')
            is_list = key in STRATEGY_LIST_KEYS.get(section, ())
            if is_list != isinstance(value, list):
                raise ValueError(f'{path.name}: [{section}] {key}는 '
                                 + ('숫자 목록([a, b, c])이어야 합니다' if is_list else '숫자 하나여야 합니다'))
            for item in (value if is_list else [value]):
                if isinstance(item, bool) or not isinstance(item, (int, float)) or not math.isfinite(item):
                    raise ValueError(f'{path.name}: [{section}] {key}는 유한한 숫자여야 합니다')
            low, high = STRATEGY_RANGES.get(section, {}).get(key, (-math.inf, math.inf))
            if not is_list and not low < value < high:
                raise ValueError(f'{path.name}: [{section}] {key}는 {low:g} 초과 {high:g} 미만이어야 합니다')
            if section == 'universe' and value not in (0, 1):
                raise ValueError(f'{path.name}: [universe] {key}는 0(포함) 또는 1(제외)이어야 합니다')
    for section, keys in STRATEGY_KEYS.items():
        missing = [key for key in keys if key not in data.get(section, {})]
        if missing:
            raise ValueError(f'{path.name}: [{section}]에 항목이 없습니다: {", ".join(missing)}')
    return {section: dict(data[section]) for section in STRATEGY_KEYS}


# import 시점에 한 번 읽는다. 값을 바꾸면 다음 실행부터 적용된다.
try:
    STRATEGY_SETTINGS = load_strategy_settings()
except (ValueError, OSError) as _error:  # tomllib.TOMLDecodeError도 ValueError다
    # 오타 하나로 traceback이 나지 않게 한 줄로 끝낸다(리뷰 L10).
    raise SystemExit(f'strategy.toml 설정 오류: {_error}') from None
