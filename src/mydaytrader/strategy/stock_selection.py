"""확정 일봉 후보 선정·JSON 보관·후보별 진입 연결. DB/API/주문을 실행하지 않는다.

선정 임계값은 첨부 문서의 초기 실험 가설이며 수익성이 검증된 정책이 아니다.
일봉 지표는 선정에만 사용하고 실시간 패턴은 기존 진입 평가기에 별도로 전달한다.
"""
from __future__ import annotations

import json
import math
import os
import tempfile
from collections import Counter
from dataclasses import asdict, dataclass, field, fields
from datetime import date, datetime
from pathlib import Path
from typing import Mapping

import polars as pl

from ..time_utils import KST
from .indicators import TechnicalIndicators
from .market_trend import MARKET_INDEX, MarketTrendConfig, judge_trend, trend_indicators
from .regime_cross_strategy import EntryDecision, EntrySignalEvaluator, EntryStrategy, Regime, StrategyName
from .settings import STRATEGY_SETTINGS


class SelectionStrategy(StrategyName):
    """장전 후보 선정 전략(전일 확정 일봉 기준). 값(한글 이름)이 선정 로그·candidates.json·주문일지에 나온다."""

    PULLBACK = '눌림목'
    STRONG_LIQUIDITY = '거래대금 상위'
    BREAKOUT = '고점 근접'
    VOLUME_SURGE = '거래량 급증'
    VOLATILITY_SQUEEZE = '변동성 수축'
    MEAN_REVERSION = '과매도'
    RELATIVE_STRENGTH = '상대강도'


SELECTION_BY_REGIME: dict[Regime, tuple[SelectionStrategy, ...]] = {
    Regime.UP_LOW: (SelectionStrategy.PULLBACK, SelectionStrategy.STRONG_LIQUIDITY),
    Regime.UP_HIGH: (SelectionStrategy.BREAKOUT, SelectionStrategy.VOLUME_SURGE),
    Regime.SIDE_LOW: (SelectionStrategy.VOLATILITY_SQUEEZE,),
    Regime.SIDE_HIGH: (SelectionStrategy.MEAN_REVERSION,),
    Regime.DOWN_LOW: (SelectionStrategy.RELATIVE_STRENGTH,),
    Regime.DOWN_HIGH: (),
}
# 선정 전략(일봉으로 후보를 고르는 기준)과 진입 전략(장중 분봉으로 사는 기준)은 역할이 달라 연결을 명시한다.
ENTRY_BY_SELECTION: dict[SelectionStrategy, tuple[EntryStrategy, ...]] = {
    SelectionStrategy.PULLBACK: (EntryStrategy.PULLBACK,),
    SelectionStrategy.STRONG_LIQUIDITY: (EntryStrategy.TREND_FOLLOW, EntryStrategy.VWAP_RECLAIM),
    SelectionStrategy.BREAKOUT: (EntryStrategy.BREAKOUT, EntryStrategy.BREAKOUT_RETEST),
    SelectionStrategy.VOLUME_SURGE: (EntryStrategy.MOMENTUM,),
    SelectionStrategy.VOLATILITY_SQUEEZE: (EntryStrategy.SQUEEZE_BREAKOUT,),
    SelectionStrategy.MEAN_REVERSION: (EntryStrategy.MEAN_REVERSION,),
    SelectionStrategy.RELATIVE_STRENGTH: (EntryStrategy.RELATIVE_STRENGTH,),
}
# 선정 기준값(strategy.toml [selection])과 고변동 기준(strategy.toml [market_trend])
_T = STRATEGY_SETTINGS['selection']
_V = STRATEGY_SETTINGS['market_trend']['volatility_threshold']
# 장 시작 평가액 대비 이 비율 이하로 떨어지면 그날 신규 매수를 막는다(strategy.toml [entry], 0.95 = -5%).
_DAILY_LOSS_RATIO = STRATEGY_SETTINGS['entry']['daily_loss_ratio']
# 장전 시장 방향은 MarketTrendConfig 기본값(판정 기준값은 strategy.toml [market_trend])으로 계산한다.
_TREND = MarketTrendConfig()
# 선정 지표의 일봉 기간 항목(strategy.toml [selection]). 초기값은 업계 관행값(20·60·14·252)이다.
PERIOD_KEYS = ('ma_short', 'ma_long', 'ma_slope_lag', 'range_window', 'amount_window', 'rvol_window',
               'roc_short', 'roc_long', 'rsi_period', 'adx_period', 'natr_lag', 'bbw_window', 'bbw_rank_window')


def check_periods(thresholds) -> None:
    """[selection]의 기간 값을 검사한다. 정수가 아니거나 조합이 맞지 않으면 ValueError."""
    for key in PERIOD_KEYS:
        minimum = 2 if key == 'bbw_window' else 1  # 표준편차는 값이 2개 있어야 나온다
        if type(thresholds[key]) is not int or thresholds[key] < minimum:
            raise ValueError(f'{key}는 {minimum} 이상의 정수여야 합니다')
    if not thresholds['ma_short'] < thresholds['ma_long']:
        raise ValueError('ma_short는 ma_long보다 작아야 합니다')  # 같거나 크면 정배열(단기>장기)을 볼 수 없다


def selection_columns(thresholds=_T) -> dict[str, str]:
    """선정 조건이 읽는 값의 역할 이름 → 실제 이름(기간 포함). 예: 'ma_short' → 'MA20'.

    기간이 이름에 들어가므로 strategy.toml의 기간을 바꾸면 지표 열·선정 로그·후보 파일의 값 이름이 함께 바뀐다
    (ma_short = 10이면 'MA10'). 이름만 보고 어떤 기간으로 계산한 값인지 알 수 있게 하려는 것이다.
    'index_roc'는 시장 동향 행의 열, 'index_roc_value'·'bbw_label'은 로그·후보 파일에 쓰는 이름이다.
    """
    t = thresholds
    return {
        'ma_short': f"MA{t['ma_short']}", 'ma_long': f"MA{t['ma_long']}",
        'ma_slope': f"MA{t['ma_short']}_SLOPE{t['ma_slope_lag']}",
        'adx': f"ADX{t['adx_period']}", 'natr': f"NATR{t['adx_period']}", 'natr_prev': f"NATR_PREV{t['natr_lag']}",
        'rsi': f"RSI{t['rsi_period']}", 'rvol': f"RVOL{t['rvol_window']}",
        'roc_short': f"ROC{t['roc_short']}", 'roc_long': f"ROC{t['roc_long']}",
        'index_roc': f"INDEX_ROC{t['roc_long']}", 'index_roc_value': f"index_roc{t['roc_long']}",
        'amount': f"AMOUNT{t['amount_window']}",
        'high': f"HIGH{t['range_window']}", 'low': f"LOW{t['range_window']}",
        'bbw': f"BBW{t['bbw_window']}_PCT{t['bbw_rank_window']}", 'bbw_label': f"BBW{t['bbw_window']}_PCT",
    }


def selection_warmup_days(thresholds=_T) -> int:
    """선정 지표가 준비되는 데 필요한 과거 기간(달력일). MarketTrendConfig.warmup_days와 같은 환산이다.

    일봉을 읽는 쪽(load_market·backtest)이 이 값만큼은 읽어야 한다. 모자라면 지표가 비어 오류 없이 후보가 0개가 된다.
    """
    t = thresholds
    longest = max(t['ma_long'], t['ma_short'] + t['ma_slope_lag'], t['bbw_window'] + t['bbw_rank_window'],
                  2 * t['adx_period'] + t['natr_lag'], t['rsi_period'] + 1, t['roc_short'] + 1, t['roc_long'] + 1,
                  t['rvol_window'] + 1, t['amount_window'], t['range_window'])
    return int(longest * 1.6) + 30


def selection_criteria(thresholds=_T, volatility_threshold=_V) -> dict[str, str]:
    """선정 기준 설명 문구(키: 'regime'·'common'과 선정 전략). _matches의 조건식을 바꾸면 함께 고친다.

    전략 문구에는 이름을 넣지 않는다. 키(SelectionStrategy 값)가 한글 이름이라 쓰는 쪽이 "이름: 문구"로 잇는다.

    StockSelector가 자기 기준값으로 만들어(self.criteria) 선정 사유 로그에 쓴다. 전에는 모듈 상수만 써서
    thresholds를 덮어쓰면 로그 문구가 실제 기준과 달랐다(B33). 지표 이름의 숫자(MA20의 20)도 thresholds의 기간을 따른다.
    """
    t, v, c = thresholds, volatility_threshold, selection_columns(thresholds)
    return {
        'regime': (f"시장 동향(market-trend): 지수·종목 집계의 이동평균·추세 강도·가격 구조·모멘텀 종합 점수"
                   f"≥{_TREND.up_threshold:g}이면 상승, ≤{_TREND.down_threshold:g}이면 하락, 그 외·추세 약함은 횡보 / "
                   f"대표지수 볼린저 밴드 폭의 {_TREND.bb_rank_period}일 위치(0~1)≥{v:g}이면 고변동, 아니면 저변동"),
        'common': (f"{t['amount_window']}일 평균 거래대금({c['amount']})≥{t['min_amount'] / 1e8:g}억원, "
                   "기준일 거래량·거래대금>0"),
        SelectionStrategy.PULLBACK: (
            f"{c['ma_short']}>{c['ma_long']}, {c['ma_short']} {t['ma_slope_lag']}일 기울기>0, "
            f"종가가 {c['ma_short']}의 ±{t['pullback_ma_band'] * 100:g}% "
            f"이내, {c['adx']}>{t['pullback_min_adx']:g}"),
        SelectionStrategy.STRONG_LIQUIDITY: (
            f"시장 내 거래대금 순위≤{t['strong_liquidity_max_rank']:g}, 종가>{c['ma_short']}, "
            f"{c['rvol']}>{t['strong_liquidity_min_rvol']:g}, {c['rsi']}>{t['strong_liquidity_min_rsi']:g}"),
        SelectionStrategy.BREAKOUT: (
            f"종가≥{t['range_window']}일 고가×{t['breakout_high_ratio']:g}, {c['rvol']}>{t['breakout_min_rvol']:g}"),
        SelectionStrategy.VOLUME_SURGE: (
            f"{c['rvol']}>{t['volume_surge_min_rvol']:g}, {c['roc_short']}>0, 종가>{c['ma_short']}"),
        SelectionStrategy.VOLATILITY_SQUEEZE: (
            f"BBW{t['bbw_window']}의 {t['bbw_rank_window']}일 백분위≤{t['squeeze_max_bbw_pct']:g}, "
            f"{c['natr']}<{t['natr_lag']}거래일 전 {c['natr']}"),
        SelectionStrategy.MEAN_REVERSION: (
            f"{c['rsi']}<{t['mean_reversion_max_rsi']:g}, "
            f"종가≤{t['range_window']}일 저가×{t['mean_reversion_low_ratio']:g}"),
        SelectionStrategy.RELATIVE_STRENGTH: (
            f"{c['roc_long']}>대표지수 {c['roc_long']}, 종가>{c['ma_short']}>{c['ma_long']}"),
    }


# strategy.toml의 기간 오류(정수가 아님, ma_short ≥ ma_long)를 traceback 대신 한 줄로 끝낸다(market_trend와 같은 방식).
try:
    check_periods(_T)
except ValueError as _error:
    raise SystemExit(f'strategy.toml 설정 오류: [selection] {_error}') from None


# 기본 기준값(strategy.toml)으로 만든 문구. mytrader 장전 선정은 StockSelector() 기본값을 쓰므로
# 주문일지 decision.basis(trading.day.basis)는 이 상수를 쓴다.
SELECTION_CRITERIA = selection_criteria()

# 선정 사유 로그에 함께 보여 줄 실제 지표값. _matches 조건식이 쓰는 지표와 맞춘다.
# 지표는 selection_columns의 역할 이름으로 적는다. 로그에는 실제 이름(기본값이면 MA20·RSI14 등)으로 나온다.
# 종가는 일봉 열, amount_rank·index_roc_value는 select에서 따로 넣는 값이다.
REASON_VALUES = {
    SelectionStrategy.PULLBACK: ('종가', 'ma_short', 'ma_long', 'ma_slope', 'adx'),
    SelectionStrategy.STRONG_LIQUIDITY: ('amount_rank', '종가', 'ma_short', 'rvol', 'rsi'),
    SelectionStrategy.BREAKOUT: ('종가', 'high', 'rvol'),
    SelectionStrategy.VOLUME_SURGE: ('rvol', 'roc_short', '종가', 'ma_short'),
    SelectionStrategy.VOLATILITY_SQUEEZE: ('bbw_label', 'natr', 'natr_prev'),
    SelectionStrategy.MEAN_REVERSION: ('rsi', '종가', 'low'),
    SelectionStrategy.RELATIVE_STRENGTH: ('roc_long', 'index_roc_value', '종가', 'ma_short', 'ma_long'),
}


def _korea_time(now: datetime) -> datetime:
    # 기존 예제의 naive datetime은 한국 현지 시각으로 해석한다.
    return now if now.tzinfo is None else now.astimezone(KST)


def _positive(value, label):
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or value <= 0):
        raise ValueError(f'{label}는 유한한 양수여야 합니다')


def write_json(path: Path, payload):
    """같은 디렉터리 임시 파일을 교체해 기록 도중의 손상을 줄인다."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8',
                                         dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(payload, stream, ensure_ascii=False, allow_nan=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def group_values(row: dict, keys: tuple, groups: dict, rest: str) -> dict:
    """한 행의 값을 묶음(이름 → 그 안에 넣을 키들)으로 나눈다. 4~6단계 결과 파일이 값을 구한 곳별로 나눠 저장할 때 쓴다.

    keys는 묶음 밖에 두는 키(종목코드 등)다. 어느 묶음에도 없는 나머지 키는 rest 묶음에 넣어 맨 뒤에 둔다.
    값과 키 이름은 바꾸지 않고 비어 있는 묶음은 만들지 않는다. ungroup_values가 되돌린다.
    """
    named = set(keys).union(*groups.values())
    result = {k: row[k] for k in keys}
    for name, names in {**groups, rest: [k for k in row if k not in named]}.items():
        if values := {k: row[k] for k in names if k in row}:
            result[name] = values
    return result


def ungroup_values(row: dict, names) -> dict:
    """group_values가 나눈 행을 묶음 없는 한 줄로 되돌린다(names는 묶음 이름들). 묶음이 없는 옛 파일의 행은 그대로 나온다."""
    flat = {k: v for k, v in row.items() if k not in names}
    for name in names:
        flat.update(row.get(name, {}))
    return flat


# 후보 파일(candidates.json·stocks.json·account.json의 "candidates")에서 후보 행의 값을 나누는 묶음.
# 앞 단계 값: "판정"은 3단계가 정한 시장 상태, "지수"는 2단계가 지수 일봉에서 구한 값(market-trend.json의 같은 이름 묶음에서 온다).
# 이 단계(4단계) 값: "선정"은 종목들을 비교해 정한 결과, 나머지("종목")는 그 종목의 일봉에서 구한 값이다.
CANDIDATE_GROUPS = {'판정': ('regime',), '지수': (selection_columns()['index_roc_value'],),
                    '선정': ('strategies', 'priority')}
CANDIDATE_REST_GROUP = '종목'
# 2026-12-09 이전 후보 파일의 칸 이름. 기간을 설정으로 옮기면서 이름에서 숫자를 뺐다(load가 새 이름으로 읽는다).
OLD_CANDIDATE_FIELDS = {'high20': 'range_high', 'low20': 'range_low', 'ma20': 'ma_short'}


@dataclass(frozen=True)
class Candidate:
    stock_code: str
    market: str
    regime: Regime
    strategies: tuple[SelectionStrategy, ...]
    priority: int
    # 전일 기준값이다. 당일 VWAP/분봉 지표로 사용하면 안 된다.
    # range_high·range_low는 range_window일 고가·저가, ma_short는 단기 이평 값이다(기간은 strategy.toml [selection]).
    close: float
    range_high: float
    range_low: float
    ma_short: float
    # 기존 후보 파일은 당시 보존하지 않은 지표를 빈 사전으로 복원한다.
    selection_values: dict = field(default_factory=dict)

    def __post_init__(self):
        if (not isinstance(self.stock_code, str) or len(self.stock_code) != 6
                or not self.stock_code.isascii() or not self.stock_code.isalnum()):
            raise ValueError('종목코드는 선행 0을 보존한 영숫자 6자리여야 합니다')
        if self.market not in MARKET_INDEX:
            raise ValueError('지원하지 않는 시장입니다')
        regime = Regime(self.regime)
        if (not isinstance(self.strategies, tuple) or not self.strategies
                or len(set(self.strategies)) != len(self.strategies)
                or any(s not in SELECTION_BY_REGIME[regime] for s in self.strategies)):
            raise ValueError('레짐과 후보 선정 전략이 일치하지 않습니다')
        if type(self.priority) is not int or self.priority < 1:
            raise ValueError('우선순위는 1 이상의 정수여야 합니다')
        for name in ('close', 'range_high', 'range_low', 'ma_short'):
            _positive(getattr(self, name), name)
        if not self.range_low <= self.close <= self.range_high:
            raise ValueError('후보 종가는 최근 고가/저가 범위 안이어야 합니다')


@dataclass(frozen=True)
class CandidateBatch:
    as_of: date
    trading_date: date
    candidates: tuple[Candidate, ...]

    def __post_init__(self):
        if (type(self.as_of) is not date or type(self.trading_date) is not date
                or self.as_of >= self.trading_date):
            raise ValueError('확정 일봉 기준일은 매매일보다 앞서야 합니다')
        keys = [(c.market, c.stock_code) for c in self.candidates]
        if len(set(keys)) != len(keys):
            raise ValueError('후보 종목이 중복되었습니다')
        if sorted(c.priority for c in self.candidates) != list(range(1, len(keys) + 1)):
            raise ValueError('후보 우선순위는 1부터 연속되어야 합니다')

    def save(self, path: str | Path):
        """후보 행의 값을 구한 곳별 묶음(CANDIDATE_GROUPS)으로 나눠 저장한다. 값과 이름은 바꾸지 않는다.

        선정 근거 값(selection_values)은 칸 하나에 두지 않고 풀어서 "지수"·"종목" 묶음에 넣는다. load가 되돌린다.
        """
        rows = []
        for c in self.candidates:
            values = asdict(c)
            extra = values.pop('selection_values')
            if extra.keys() & values.keys():  # 풀어 넣으면 후보 칸을 덮어써 값이 사라진다
                raise ValueError('선정 근거 값의 이름이 후보 칸 이름과 겹칩니다')
            rows.append(group_values({**values, **extra}, ('stock_code', 'market'),
                                     CANDIDATE_GROUPS, CANDIDATE_REST_GROUP))
        write_json(Path(path), {
            'version': 1, 'as_of': self.as_of.isoformat(),
            'trading_date': self.trading_date.isoformat(),
            'candidates': rows,
        })

    @classmethod
    def load(cls, path: str | Path) -> CandidateBatch:
        payload = json.loads(Path(path).read_text(encoding='utf-8'))
        if payload['version'] != 1:
            raise ValueError('지원하지 않는 후보 파일 버전입니다')
        candidates = []
        names = {f.name for f in fields(Candidate)}
        for row in payload['candidates']:
            row = ungroup_values(row, (*CANDIDATE_GROUPS, CANDIDATE_REST_GROUP))
            row = {OLD_CANDIDATE_FIELDS.get(k, k): v for k, v in row.items()}
            # 후보 칸이 아닌 값은 선정 근거 값이다. 2026-12-08 이전에 저장한 묶음 없는 파일은 selection_values 칸에 그대로 들어 있다.
            row['selection_values'] = {**row.get('selection_values', {}),
                                       **{k: row.pop(k) for k in list(row) if k not in names}}
            row['regime'] = Regime(row['regime'])
            try:
                # 2026-12-08 이전 파일의 영문 이름('pullback')도 같은 전략으로 읽는다(StrategyName).
                row['strategies'] = tuple(SelectionStrategy(s) for s in row['strategies'])
            except ValueError:
                # 전략 이름이 바뀐 뒤 옛 후보 파일을 읽으면 쓰는 곳마다 KeyError가 났다(리뷰 L11).
                raise ValueError(f"후보 파일에 알 수 없는 선정 전략 {row['strategies']}: select를 다시 실행하세요") from None
            candidates.append(Candidate(**row))
        return cls(date.fromisoformat(payload['as_of']),
                   date.fromisoformat(payload['trading_date']), tuple(candidates))

    def evaluate_entry(
        self, market: str, stock_code: str, snapshot: Mapping[str, float | bool],
        now: datetime, *, risk: 'RiskManager', equity: float,
        market_safe: bool, funds_ok: bool, data_fresh: bool,
    ) -> EntryDecision:
        """한국 거래소 현지 시각을 받는다. 저장 후보 밖의 실시간 종목은 진입 불가."""
        now = _korea_time(now)
        allowed = risk.allow_buy(now, equity, market_safe=market_safe,
                                 funds_ok=funds_ok, data_fresh=data_fresh)
        if now.date() != self.trading_date:
            return EntryDecision(False, None, (), '후보 매매일 불일치')
        candidate = next((c for c in self.candidates
                          if (c.market, c.stock_code) == (market, stock_code)), None)
        if candidate is None:
            return EntryDecision(False, None, (), '저장된 후보가 아님')
        strategies = tuple(dict.fromkeys(
            entry for strategy in candidate.strategies for entry in ENTRY_BY_SELECTION[strategy]
        ))
        return EntrySignalEvaluator().evaluate(
            candidate.regime, snapshot, now.time(), allowed=allowed, strategies=strategies,
        )


class StockSelector:
    """market-trend 시장 동향과 공통 기술지표를 재사용하는 V1 전일 후보 선정기."""

    def __init__(self, *, thresholds=None, volatility_threshold=_V):
        """thresholds는 strategy.toml [selection] 값(기준값·기간) 중 일부를 덮어쓴다(테스트·실험용).

        volatility_threshold는 대표지수 INDEX_BBW_RANK(0~1) 기준이다. 이 값 이상이면 고변동.
        """
        unknown = set(thresholds or {}) - set(_T)
        if unknown:
            raise ValueError(f'알 수 없는 선정 기준값: {sorted(unknown)}')
        self.thresholds = {**_T, **(thresholds or {})}
        limit = self.thresholds['max_candidates']
        if type(limit) is not int or limit < 0:
            raise ValueError('max_candidates는 0 이상의 정수여야 합니다(0은 제한 없음)')
        if (isinstance(volatility_threshold, bool) or not isinstance(volatility_threshold, (int, float))
                or not 0 < volatility_threshold <= 1):
            raise ValueError('volatility_threshold는 0 초과 1 이하여야 합니다')
        self.volatility_threshold = volatility_threshold
        t = self.thresholds
        check_periods(t)
        # 조건이 읽는 기간만 계산한다. 열 이름에 기간이 들어가므로(MA20·RSI14) 읽는 쪽은 self.columns로 찾는다.
        self.columns = selection_columns(t)
        self.indicators = TechnicalIndicators(
            cols={'date': '기준일자'}, sma={'windows': (t['ma_short'], t['ma_long'])},
            sma_slope={'window': t['ma_short'], 'lag': t['ma_slope_lag']},
            rsi={'periods': (t['rsi_period'],)}, atr_adx={'periods': (t['adx_period'],)},
            rvol={'window': t['rvol_window']},
            roc={'periods': tuple(sorted({t['roc_short'], t['roc_long']}))},  # 두 기간이 같으면 한 번만 계산한다
            bbw={'window': t['bbw_window']}, bbw_percentile={'window': t['bbw_rank_window']},
        )
        self.criteria = selection_criteria(t, volatility_threshold)

    @staticmethod
    def _prepare(data: pl.DataFrame, keys: list[str], as_of: date,
                 *, stock=False) -> pl.DataFrame:
        required = keys + ['기준일자', '고가', '저가', '종가']
        if stock:
            required += ['시장구분', '거래량', '거래대금']
        missing = set(required) - set(data.columns)
        if missing:
            raise ValueError(f'일봉 필수 컬럼 누락: {sorted(missing)}')
        if data.schema['기준일자'] != pl.Date:
            raise ValueError('기준일자는 polars Date 형식이어야 합니다')
        if data.select(pl.any_horizontal(pl.col(k).is_null() for k in keys + ['기준일자']).any()).item():
            raise ValueError('일봉 식별자/기준일자에 NULL이 있습니다')
        # 계산 전에 잘라야 미래 가격이 이동평균·백분위에 섞이지 않는다.
        frame = data.filter(pl.col('기준일자') <= as_of).select(required)
        if frame.select(pl.struct(keys + ['기준일자']).is_duplicated().any()).item():
            raise ValueError('중복 일봉이 있습니다')
        prices = ['고가', '저가', '종가'] + (['거래량', '거래대금'] if stock else [])
        frame = frame.with_columns(pl.col(prices).cast(pl.Float64))
        valid = (pl.all_horizontal(pl.col(p).is_finite() for p in prices)
                 & (pl.col('저가') > 0) & (pl.col('고가') >= pl.col('종가'))
                 & (pl.col('종가') >= pl.col('저가')))
        if stock:
            valid &= (pl.col('거래량') >= 0) & (pl.col('거래대금') >= 0)
        bad = frame.filter(~valid.fill_null(False))
        if bad.height:
            # 잘못된 봉을 삭제하면 앞뒤 거래일을 연속 봉으로 오인하므로 조용히 보정하지 않는다.
            # 600일 중 하루만 비어도 선정이 멈추므로 어느 행인지 보여 DB를 바로 고치게 한다(리뷰 L15).
            sample = ', '.join(' '.join(str(v) for v in row)
                               for row in bad.select(keys + ['기준일자']).head(3).iter_rows())
            raise ValueError(f'유효하지 않은 일봉 가격/거래량/거래대금입니다 ({bad.height}행, 예: {sample})')
        return frame

    def market_indicators(self, stocks: pl.DataFrame, indices: pl.DataFrame, as_of: date) -> pl.DataFrame:
        """기준일 시장별 지표 행(uv run calc-indicator). 방향·변동성 판정은 judge_regimes가 한다.

        출력: 시장구분, INDEX_SCORE·BREADTH_SCORE·BREADTH_COUNT·INDEX_BBW_RANK 등 trend_indicators 열과
        INDEX_ROC20(상대강도 선정 비교용. 숫자는 roc_long을 따른다).
        점수(지수·종목 집계 둘 다 없음)·밴드 폭 위치·지수 ROC 중 하나라도 준비 안 된 시장은 행이 없다(그 시장은 선정하지 않는다).
        stocks·indices는 as_of 이후 행이 없어야 한다(select는 _prepare로 자른 뒤 부른다).
        """
        trend = trend_indicators(stocks, indices, as_of, as_of).collect()
        # 상대강도 선정의 지수 비교값. 종목 ROC와 같은 계산기·같은 기간(roc_long)을 쓴다.
        c = self.columns
        roc = TechnicalIndicators(cols={'group': '지수명', 'date': '기준일자'},
                                  roc={'periods': (self.thresholds['roc_long'],)}).apply(
            indices.filter(pl.col('지수명').is_in(list(MARKET_INDEX.values()))), only=['roc'],
        ).filter(pl.col('기준일자') == as_of).select(
            pl.col('지수명').replace_strict({v: k for k, v in MARKET_INDEX.items()}).alias('시장구분'),
            pl.col(c['roc_long']).alias(c['index_roc']),
        )
        # 두 점수가 모두 없으면 judge_trend의 MARKET_TREND가 null이 된다. 그런 시장은 여기서 뺀다.
        return trend.join(roc, on='시장구분', how='inner').filter(
            pl.coalesce('INDEX_SCORE', 'BREADTH_SCORE').is_not_null() & pl.col('INDEX_BBW_RANK').is_finite()
            & pl.col(c['index_roc']).is_finite())

    def judge_regimes(self, indicators: pl.DataFrame) -> pl.DataFrame:
        """market_indicators 행 → 시장별 상태 행(uv run market-trend). 일봉 없이 지표 행만으로 판정한다.

        방향(MARKET_TREND·TOTAL_SCORE, judge_trend)에 지수 변동성을 붙여 MARKET_REGIME(예: '상승_고변동', Regime 값)을 만든다.
        """
        volatility = pl.when(pl.col('INDEX_BBW_RANK') >= self.volatility_threshold).then(
            pl.lit('고변동')).otherwise(pl.lit('저변동'))
        return judge_trend(indicators).collect().with_columns(
            pl.concat_str(pl.col('MARKET_TREND'), volatility, separator='_').alias('MARKET_REGIME'))

    def market_regimes(self, stocks: pl.DataFrame, indices: pl.DataFrame, as_of: date) -> pl.DataFrame:
        """기준일 시장별 상태 행: 지표 계산(market_indicators) + 판정(judge_regimes)을 한 번에 한다."""
        return self.judge_regimes(self.market_indicators(stocks, indices, as_of))

    def select(self, stocks: pl.DataFrame, indices: pl.DataFrame, *,
               as_of: date, trading_date: date, regimes: pl.DataFrame | None = None,
               log=None) -> CandidateBatch:
        """입력은 일봉 원본/수정 OHLC와 거래대금. 지수는 대표 지수만 사용한다.

        as_of는 호출자가 확인한 직전 확정 거래일이다. 거래소 휴일표를 추정하지 않는다.
        해당 날짜가 없는 종목·지수, 지표 준비 부족은 후보에서 제외한다.
        regimes는 market_regimes() 결과다. 호출자가 이미 계산했으면 넘겨 재계산(수 초)을 피한다.
        log(문자열)를 주면 계산 절차마다 안내를 남긴다(후보가 0개인 이유를 알 수 있게).
        """
        log = log or (lambda message: None)
        t, c = self.thresholds, self.columns
        CandidateBatch(as_of, trading_date, ())  # 계산 전 날짜 계약부터 확인한다.
        stock = self._prepare(stocks, ['종목코드'], as_of, stock=True)
        index = self._prepare(indices, ['지수구분', '지수명'], as_of)
        log(f"선정 입력 확인: 종목 일봉 {stock.height:,}행, 지수 {index.height:,}행({as_of} 이후 제외)")
        if stock.filter(~pl.col('시장구분').is_in(list(MARKET_INDEX)).fill_null(False)).height:
            raise ValueError('종목 시장구분은 KOSPI/KOSDAQ만 지원합니다')
        if stock.group_by('종목코드').agg(pl.col('시장구분').n_unique().alias('n')).filter(pl.col('n') > 1).height:
            raise ValueError('기간 중 소속 시장이 바뀐 종목은 시장별로 입력을 분리하세요')
        if regimes is None:
            log("시장 동향 계산 중(market-trend: 지수 + 종목 집계)...")
            regimes = self.market_regimes(stock, index, as_of)
        if c['index_roc'] not in regimes.columns:
            # roc_long을 바꾼 뒤 그 전에 저장한 market-trend.json을 읽은 경우다. 기간이 다른 ROC끼리 비교하지 않게 멈춘다.
            raise ValueError(f"시장 동향 자료에 {c['index_roc']} 열이 없습니다. strategy.toml의 roc_long을 바꿨다면 "
                             "calc-indicator부터 다시 실행하세요")
        market_rows = {r['시장구분']: r for r in regimes.iter_rows(named=True)}
        for code, name in MARKET_INDEX.items():
            if code not in market_rows:
                log(f"{name}: 기준일 시장 동향 지표 준비 안 됨 → 이 시장 종목은 선정하지 않음")
                continue
            m = market_rows[code]
            names = SELECTION_BY_REGIME[Regime(m['MARKET_REGIME'])]
            log(f"{name}: {m['MARKET_REGIME']} (동향 {m['MARKET_TREND']}, 종합 {m['TOTAL_SCORE']:.2f}, "
                f"밴드 폭 위치 {m['INDEX_BBW_RANK']:.2f}) → 선정 전략 "
                + (', '.join(names) if names else '없음(신규 매수 금지)'))
        log(f"종목 지표 계산 중(MA·기울기·RVOL·RSI·ROC·ADX·NATR·BBW 백분위·{t['range_window']}일 고저·평균 거래대금)...")
        # 외부에서 같은 이름의 지표를 주어도 이 일봉 데이터로 다시 계산한다.
        features = self.indicators.apply(stock, only=[
            'sma', 'sma_slope', 'rvol', 'rsi', 'roc', 'atr_adx', 'bbw_percentile',
        ]).with_columns(
            pl.col('거래대금').rolling_mean(t['amount_window']).over('종목코드').alias(c['amount']),
            pl.col('고가').rolling_max(t['range_window']).over('종목코드').alias(c['high']),
            pl.col('저가').rolling_min(t['range_window']).over('종목코드').alias(c['low']),
            pl.col(c['natr']).shift(t['natr_lag']).over('종목코드').alias(c['natr_prev']),
        ).filter(pl.col('기준일자') == as_of)
        rows = sorted(features.iter_rows(named=True),
                      key=lambda r: (-r['거래대금'], r['종목코드']))
        # 동률은 종목코드로 고정한다. 상위 100개는 두 시장 각각 계산한다.
        amount_rank = {}
        counts = dict.fromkeys(MARKET_INDEX, 0)
        for row in rows:
            counts[row['시장구분']] += 1
            amount_rank[row['종목코드']] = counts[row['시장구분']]
        log("지표 계산 완료: 기준일 종목 " + ", ".join(
            f"{name} {counts[code]:,}개" for code, name in MARKET_INDEX.items()))
        selected = []
        # 시장별 공통 조건 통과 수와 전략별 통과 수. 한 종목이 여러 전략을 통과하면 각각 센다.
        passed = {code: Counter() for code in MARKET_INDEX}
        for row in rows:
            market = market_rows.get(row['시장구분'])
            if market is None:
                continue
            regime = Regime(market['MARKET_REGIME'])
            strategies = self._matches(row, regime, market[c['index_roc']],
                                       amount_rank[row['종목코드']])
            passed[row['시장구분']]['공통'] += self._liquid(row)
            passed[row['시장구분']].update(strategies)
            if strategies:
                selected.append((row, regime, strategies))
        for code, name in MARKET_INDEX.items():
            if code not in market_rows:
                continue
            names = SELECTION_BY_REGIME[Regime(market_rows[code]['MARKET_REGIME'])]
            log(f"{name}: 공통 조건({t['amount_window']}일 평균 거래대금≥{t['min_amount'] / 1e8:g}억·기준일 거래 있음) 통과 {passed[code]['공통']:,}개"
                + "".join(f", {s} 통과 {passed[code][s]:,}개" for s in names))
        # 복수 전략 통과 → 평균 거래대금 → 종목코드 순. 수익 확률을 뜻하지 않는다.
        selected.sort(key=lambda item: (-len(item[2]), -item[0][c['amount']], item[0]['종목코드']))
        limit = self.thresholds['max_candidates']
        if limit:
            # 상한은 시장마다 따로 센다. 합쳐서 자르면 평균 거래대금이 큰 코스피 종목이 코스닥 후보를 밀어낸다.
            # 정렬 순서는 그대로 두므로 후보 순위(1위~)는 두 시장을 합친 우선순위다.
            kept, cut = [], {code: [] for code in MARKET_INDEX}
            for item in selected:
                code = item[0]['시장구분']
                (kept if sum(k[0]['시장구분'] == code for k in kept) < limit else cut[code]).append(item)
            for code, name in MARKET_INDEX.items():
                if cut[code]:
                    log(f"{name}: 조건 통과 {limit + len(cut[code])}종목 중 우선순위 상위 {limit}종목만 선택"
                        f"(max_candidates={limit}, 시장별), 제외: " + ", ".join(r['종목코드'] for r, _, _ in cut[code]))
            selected = kept
        log(f"후보 {len(selected)}종목 확정(통과 전략 수 → {t['amount_window']}일 평균 거래대금 → 종목코드 순)")
        for rank, (r, regime, strategies) in enumerate(selected, 1):
            log(f"{rank:>3}. {r['종목코드']} {r['시장구분']} {regime.value} 통과 전략 {len(strategies)}개, "
                f"{t['amount_window']}일 평균 거래대금 {r[c['amount']] / 1e8:,.0f}억, 종가 {r['종가']:,.0f}")
            values = {**r, 'amount_rank': amount_rank[r['종목코드']],
                      c['index_roc_value']: market_rows[r['시장구분']][c['index_roc']],
                      c['bbw_label']: r[c['bbw']]}
            for s in strategies:
                # REASON_VALUES의 역할 이름을 실제 이름(기간 포함)으로 바꿔 보인다. 역할 이름이 아닌 것(종가 등)은 그대로다.
                log(f"       - {s} [{self.criteria[s]}] 실제값: " + ", ".join(
                    f"{k} {values[k]:,.2f}" if isinstance(values[k], float) else f"{k} {values[k]}"
                    for k in (c.get(role, role) for role in REASON_VALUES[s])))
        return CandidateBatch(as_of, trading_date, tuple(
            Candidate(r['종목코드'], r['시장구분'], regime, strategies, rank,
                      r['종가'], r[c['high']], r[c['low']], r[c['ma_short']],
                      # 지수 값을 종목 값보다 앞에 둔다. 후보 파일이 "지수" 묶음을 "종목" 묶음보다 먼저 저장하므로,
                      # 파일에서 다시 읽은 후보도 값 순서(매매 근거 문구에 나오는 순서)가 같아진다.
                      # 값 이름에 기간이 들어간다(기본값이면 AMOUNT20·MA60·…). 어떤 기간으로 계산했는지가 파일에 남는다.
                      {c['index_roc_value']: market_rows[r['시장구분']][c['index_roc']],
                       "amount_rank": amount_rank[r['종목코드']],
                       **{c[role]: r[c[role]] for role in (
                          'amount', 'ma_long', 'ma_slope', 'adx', 'rvol', 'rsi', 'roc_short', 'roc_long', 'natr',
                          'natr_prev', 'bbw')
                          if r[c[role]] is not None and math.isfinite(r[c[role]])}})
            for rank, (r, regime, strategies) in enumerate(selected, 1)
        ))

    def _liquid(self, r) -> bool:
        """모든 전략의 공통 조건: 기본 지표 준비, 평균 거래대금 하한 이상, 기준일 거래 있음."""
        c = self.columns
        return (all(r[c[role]] is not None and math.isfinite(r[c[role]])
                    for role in ('amount', 'ma_short', 'ma_long', 'high', 'low'))
                and r[c['amount']] >= self.thresholds['min_amount'] and r['거래량'] > 0 and r['거래대금'] > 0)

    def _matches(self, r, regime, index_roc, amount_rank):
        # 역할 이름 → 이 행의 값. 조건식은 기간이 든 열 이름(MA20 등) 대신 역할 이름으로 읽는다.
        v = {role: r.get(column) for role, column in self.columns.items()}

        def ready(*roles):
            return all(v[role] is not None and math.isfinite(v[role]) for role in roles)

        if not self._liquid(r):
            return ()
        close = r['종가']
        t = self.thresholds
        band = t['pullback_ma_band']
        checks = {
            SelectionStrategy.PULLBACK: (
                ready('ma_slope', 'adx') and v['ma_short'] > v['ma_long'] and v['ma_slope'] > 0
                and v['ma_short'] * (1 - band) <= close <= v['ma_short'] * (1 + band)
                and v['adx'] > t['pullback_min_adx']),
            SelectionStrategy.STRONG_LIQUIDITY: (
                ready('rvol', 'rsi') and amount_rank <= t['strong_liquidity_max_rank']
                and close > v['ma_short'] and v['rvol'] > t['strong_liquidity_min_rvol']
                and v['rsi'] > t['strong_liquidity_min_rsi']),
            SelectionStrategy.BREAKOUT: (
                ready('rvol') and close >= v['high'] * t['breakout_high_ratio']
                and v['rvol'] > t['breakout_min_rvol']),
            SelectionStrategy.VOLUME_SURGE: (
                ready('rvol', 'roc_short') and v['rvol'] > t['volume_surge_min_rvol']
                and v['roc_short'] > 0 and close > v['ma_short']),
            SelectionStrategy.VOLATILITY_SQUEEZE: (
                ready('bbw', 'natr', 'natr_prev') and v['bbw'] <= t['squeeze_max_bbw_pct']
                and v['natr'] < v['natr_prev']),
            SelectionStrategy.MEAN_REVERSION: (
                ready('rsi') and v['rsi'] < t['mean_reversion_max_rsi']
                and close <= v['low'] * t['mean_reversion_low_ratio']),
            SelectionStrategy.RELATIVE_STRENGTH: (
                ready('roc_long') and v['roc_long'] > index_roc and close > v['ma_short'] > v['ma_long']),
        }
        return tuple(s for s in SELECTION_BY_REGIME[regime] if checks[s])


class RiskManager:
    """단일 거래일 매수 허가. 일일 손실 차단(strategy.toml [entry] daily_loss_ratio, 현재 -5%)을 디스크에 보존한 뒤 결과를 반환한다.

    equity는 수수료·세금 및 평가손익을 반영하고 입출금을 보정한 계좌 평가액이다.
    계좌 조회/보정은 호출자 책임이다. 청산 판단은 이 허가와 별도로 계속 실행한다.
    """

    def __init__(self, trading_date: date, opening_equity: float, *, state_path: str | Path):
        if type(trading_date) is not date:
            raise ValueError('매매일은 date 형식이어야 합니다')
        _positive(opening_equity, '장 시작 평가액')
        self.trading_date = trading_date
        self.opening_equity = opening_equity
        self.state_path = Path(state_path)
        self.latched = False
        if self.state_path.exists():
            state = json.loads(self.state_path.read_text(encoding='utf-8'))
            if (state['version'] != 1 or state['trading_date'] != trading_date.isoformat()
                    or state['opening_equity'] != opening_equity or type(state['latched']) is not bool):
                raise ValueError('위험 상태 파일의 날짜/시작 평가액/형식이 다릅니다')
            self.latched = state['latched']
        else:
            self._save()

    def _save(self):
        write_json(self.state_path, {
            'version': 1, 'trading_date': self.trading_date.isoformat(),
            'opening_equity': self.opening_equity, 'latched': self.latched,
        })

    def allow_buy(self, now: datetime, equity: float, *,
                  market_safe: bool, funds_ok: bool, data_fresh: bool) -> bool:
        now = _korea_time(now)
        if now.date() != self.trading_date:
            return False
        # 0 이하의 계좌 평가액도 손실 한도 초과이므로 양수 검증으로 버리지 않는다.
        if (isinstance(equity, bool) or not isinstance(equity, (int, float))
                or not math.isfinite(equity)):
            raise ValueError('계좌 평가액은 유한한 숫자여야 합니다')
        if equity <= self.opening_equity * _DAILY_LOSS_RATIO and not self.latched:
            self.latched = True
            # 차단이 처음 걸릴 때만 저장한다(매초 호출되므로 매번 쓰지 않는다).
            # 저장 실패 시 예외로 중단한다. 매수 허가를 먼저 반환하지 않는다.
            self._save()
        return (not self.latched and market_safe is True
                and funds_ok is True and data_fresh is True)
