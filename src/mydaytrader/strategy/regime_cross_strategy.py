"""시장 레짐별 진입 전략 OR 결합 및 진입 전략 연동 청산 판단.

입력 지표는 외부 계산기에서 제공한다. 손절·트레일링·익절 비율은 strategy.toml [exit]에서 읽는다(검증 전 값).
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import time
from enum import StrEnum
from typing import Mapping

from ..time_utils import ENTRY_END, ENTRY_START
from .settings import STRATEGY_SETTINGS

# 청산 비율(strategy.toml [exit]). 매수가·최고가에 곱하는 값이다. 예: 0.97 = 매수가 -3%.
# 단기 목표 익절은 손절과 대칭인 1:1 손익 목표로 시작했다(2026-12-04 사용자 결정).
# 분봉 계산기는 매수가를 모르므로 플래그가 아니라 Position의 매수가로 판단한다.
STOP_LOSS_RATIO = STRATEGY_SETTINGS['exit']['stop_loss_ratio']
TRAILING_STOP_RATIO = STRATEGY_SETTINGS['exit']['trailing_stop_ratio']
SHORT_TARGET_RATIO = STRATEGY_SETTINGS['exit']['short_target_ratio']


def break_even_price(average_price: float, fee_ratio: float, tax_ratio: float) -> float:
    """수수료·세금을 넣은 본전 매도가. 이 가격에 팔아야 순손익이 0이다.

    매수 원가 = 평균가 × (1 + 수수료), 매도 수령액 = 매도가 × (1 - 수수료 - 세금)이 같아지는 매도가다.
    손절·트레일링·익절의 매수가 자리에 이 값을 넣으면 "-3% 손절"이 비용을 뺀 순손익 -3%가 된다.
    비율은 .env에서 읽은 값이다(trading.app.cost_ratios). 둘 다 0이면 평균가 그대로다.
    """
    return average_price * (1 + fee_ratio) / (1 - fee_ratio - tax_ratio)


def _percent(ratio: float) -> str:
    """비율을 설명 문구용 퍼센트로. 0.97 → '3', 1.03 → '3'."""
    return f'{abs(ratio - 1) * 100:g}'


class Regime(StrEnum):
    """기존 분류기의 '상승_저변동성' 등도 문서의 식별자로 변환한다."""

    @classmethod
    def _missing_(cls, value):
        if isinstance(value, str) and value.endswith('변동성'):
            return cls(value[:-1])
        return None

    UP_LOW = '상승_저변동'
    UP_HIGH = '상승_고변동'
    SIDE_LOW = '횡보_저변동'
    SIDE_HIGH = '횡보_고변동'
    DOWN_LOW = '하락_저변동'
    DOWN_HIGH = '하락_고변동'


class StrategyName(StrEnum):
    """선정·매수·매도 전략 이름 enum의 공통 부모. 값(한글 이름)이 화면·결과 파일·주문일지에 그대로 나온다.

    2026-12-08까지는 영문 식별자('pullback')를 저장했다. 그 영문은 멤버 이름의 소문자와 같으므로
    옛 후보 파일·day.json의 값도 같은 멤버로 읽는다. 예: EntryStrategy('pullback') → EntryStrategy.PULLBACK
    """

    @classmethod
    def _missing_(cls, value):
        return cls.__members__.get(str(value).upper())


class EntryStrategy(StrategyName):
    """매수(진입) 전략. 선정 전략(stock_selection.SelectionStrategy)과 이름이 비슷해도 다른 것이다."""

    PULLBACK = '눌림목 매수'
    TREND_FOLLOW = '추세추종 매수'
    VWAP_RECLAIM = 'VWAP 재돌파 매수'
    BREAKOUT = '고점 돌파 매수'
    MOMENTUM = '모멘텀 매수'
    BREAKOUT_RETEST = '돌파 후 재진입 매수'
    RANGE_BOUNCE = '박스권 하단 반등 매수'
    SQUEEZE_BREAKOUT = '변동성 수축 돌파 매수'
    OVERSOLD_REBOUND = '과매도 반등 매수'
    MEAN_REVERSION = '평균회귀 매수'
    SUPPORT_BOUNCE = '지지선 반등 매수'
    RELATIVE_STRENGTH = '상대강도 매수'
    SHORT_REBOUND = '단기 반등 매수'
    SELECTIVE_TREND = '제한적 추세추종 매수'


class ExitStrategy(StrategyName):
    """매도(청산) 전략. 주문일지의 매도 사유(reasons)로도 남는다."""

    TREND_BREAK = '추세 이탈 청산'
    BREAKOUT_FAILURE = '돌파 실패 청산'
    MOMENTUM_FADE = '모멘텀 약화 청산'
    RANGE_TARGET = '박스권 상단 익절'
    RANGE_FAILURE = '박스권 지지 실패 청산'
    VWAP_TARGET = 'VWAP 복귀 익절'
    REBOUND_FAILURE = '반등 실패 청산'
    SHORT_TARGET = '단기 목표 익절'
    TIME_EXIT = '장마감 시간 청산'
    STOP_LOSS = '기본 손절'
    TRAILING_STOP = '트레일링 스탑'


ENTRY_BY_REGIME: dict[Regime, tuple[EntryStrategy, ...]] = {
    Regime.UP_LOW: (EntryStrategy.PULLBACK, EntryStrategy.TREND_FOLLOW, EntryStrategy.VWAP_RECLAIM),
    Regime.UP_HIGH: (EntryStrategy.BREAKOUT, EntryStrategy.MOMENTUM, EntryStrategy.BREAKOUT_RETEST),
    Regime.SIDE_LOW: (EntryStrategy.RANGE_BOUNCE, EntryStrategy.SQUEEZE_BREAKOUT),
    Regime.SIDE_HIGH: (EntryStrategy.OVERSOLD_REBOUND, EntryStrategy.MEAN_REVERSION, EntryStrategy.SUPPORT_BOUNCE),
    Regime.DOWN_LOW: (EntryStrategy.RELATIVE_STRENGTH, EntryStrategy.SHORT_REBOUND, EntryStrategy.SELECTIVE_TREND),
    Regime.DOWN_HIGH: (),
}

# 진입 전략에 맞는 청산 조건만 연결한다. 공통 청산은 별도 평가.
EXIT_BY_ENTRY: dict[EntryStrategy, tuple[ExitStrategy, ...]] = {
    EntryStrategy.PULLBACK: (ExitStrategy.TREND_BREAK,),
    EntryStrategy.TREND_FOLLOW: (ExitStrategy.TREND_BREAK,),
    EntryStrategy.VWAP_RECLAIM: (ExitStrategy.TREND_BREAK,),
    EntryStrategy.BREAKOUT: (ExitStrategy.BREAKOUT_FAILURE, ExitStrategy.MOMENTUM_FADE),
    EntryStrategy.MOMENTUM: (ExitStrategy.MOMENTUM_FADE,),
    EntryStrategy.BREAKOUT_RETEST: (ExitStrategy.BREAKOUT_FAILURE, ExitStrategy.MOMENTUM_FADE),
    EntryStrategy.RANGE_BOUNCE: (ExitStrategy.RANGE_TARGET, ExitStrategy.RANGE_FAILURE),
    EntryStrategy.SQUEEZE_BREAKOUT: (ExitStrategy.BREAKOUT_FAILURE,),
    EntryStrategy.OVERSOLD_REBOUND: (ExitStrategy.VWAP_TARGET, ExitStrategy.REBOUND_FAILURE),
    EntryStrategy.MEAN_REVERSION: (ExitStrategy.VWAP_TARGET, ExitStrategy.REBOUND_FAILURE),
    EntryStrategy.SUPPORT_BOUNCE: (ExitStrategy.VWAP_TARGET, ExitStrategy.REBOUND_FAILURE),
    EntryStrategy.RELATIVE_STRENGTH: (ExitStrategy.SHORT_TARGET, ExitStrategy.TREND_BREAK),
    EntryStrategy.SHORT_REBOUND: (ExitStrategy.SHORT_TARGET, ExitStrategy.TREND_BREAK),
    EntryStrategy.SELECTIVE_TREND: (ExitStrategy.TREND_BREAK,),
}

# 분봉 신호 하나로 판단하는 청산과 그 신호 이름(snapshot의 키). 전략 이름은 한글이지만 신호 이름은 영문 그대로다.
# 주문일지에 신호 계산식을 함께 남길 때 쓴다(trading.day.basis).
EXIT_FLAGS: dict[ExitStrategy, str] = {
    ExitStrategy.TREND_BREAK: 'trend_break',
    ExitStrategy.MOMENTUM_FADE: 'momentum_fade',
    ExitStrategy.REBOUND_FAILURE: 'rebound_failure',
}


# 전략별 설명 문장. 이름은 enum 값(한글)이라 따로 두지 않는다.
ENTRY_STRATEGY_INFO: dict[EntryStrategy, str] = {
    EntryStrategy.PULLBACK: '상승 추세 중 일시 조정 후 반등하면 매수',
    EntryStrategy.TREND_FOLLOW: '상승 추세에서 직전 고점 돌파와 거래량 증가를 확인하고 매수',
    EntryStrategy.VWAP_RECLAIM: '당일 거래량 가중 평균가격을 재돌파하고 거래량이 확인되면 매수',
    EntryStrategy.BREAKOUT: '직전 고점 돌파와 거래량 증가가 확인되면 매수',
    EntryStrategy.MOMENTUM: '가격 상승세와 상대 거래량 증가가 함께 나타나면 매수',
    EntryStrategy.BREAKOUT_RETEST: '돌파한 가격대의 지지 여부를 확인한 뒤 매수',
    EntryStrategy.RANGE_BOUNCE: '박스권 하단 지지와 반등이 확인되면 매수',
    EntryStrategy.SQUEEZE_BREAKOUT: '변동성 수축 후 박스권 상단 돌파와 거래량 증가를 확인하고 매수',
    EntryStrategy.OVERSOLD_REBOUND: 'RSI 과매도 상태에서 회복과 반등을 확인하고 매수',
    EntryStrategy.MEAN_REVERSION: 'VWAP에서 크게 이탈한 가격이 평균으로 복귀하기 시작하면 매수',
    EntryStrategy.SUPPORT_BOUNCE: '주요 지지선에서 반등을 확인하고 매수',
    EntryStrategy.RELATIVE_STRENGTH: '시장보다 강한 종목이 VWAP을 재돌파하면 매수',
    EntryStrategy.SHORT_REBOUND: '지지선에서 단기 반등을 확인하고 매수',
    EntryStrategy.SELECTIVE_TREND: '시장 약세에도 상대강도가 높고 상승 추세와 고점 돌파를 충족하면 매수',
}

EXIT_STRATEGY_INFO: dict[ExitStrategy, str] = {
    ExitStrategy.TREND_BREAK: '사전에 계산한 상승 추세 이탈 신호가 발생하면 매도',
    ExitStrategy.BREAKOUT_FAILURE: '현재가가 진입 시 기록한 돌파 기준가 아래로 내려가면 매도',
    ExitStrategy.MOMENTUM_FADE: '사전에 계산한 상승 동력 약화 신호가 발생하면 매도',
    ExitStrategy.RANGE_TARGET: '현재가가 기록된 박스권 상단에 도달하면 매도',
    ExitStrategy.RANGE_FAILURE: '현재가가 기록된 지지선 아래로 내려가면 매도',
    ExitStrategy.VWAP_TARGET: '현재가가 VWAP 이상으로 회복하면 매도',
    ExitStrategy.REBOUND_FAILURE: '현재가가 최근 20분봉 저가 아래로 내려가면 매도',
    ExitStrategy.SHORT_TARGET: f'현재가가 본전가(수수료·세금 포함 매수가) 대비 {_percent(SHORT_TARGET_RATIO)}% 이상 오르면 매도',
    ExitStrategy.TIME_EXIT: '15:00 이후 보유 포지션의 청산 신호 발생',
    ExitStrategy.STOP_LOSS: f'현재가가 본전가(수수료·세금 포함 매수가) 대비 {_percent(STOP_LOSS_RATIO)}% 이상 하락하면 매도',
    ExitStrategy.TRAILING_STOP: f'최고가가 본전가(수수료·세금 포함 매수가)보다 오른 뒤 현재가가 최고가 대비 {_percent(TRAILING_STOP_RATIO)}% 이상 하락하면 매도',
}


@dataclass(frozen=True)
class EntryDecision:
    buy: bool
    strategy: EntryStrategy | None
    matched: tuple[EntryStrategy, ...]
    reason: str


@dataclass(frozen=True)
class ExitDecision:
    sell: bool
    reasons: tuple[ExitStrategy, ...]


@dataclass(frozen=True)
class Position:
    """체결 후 만든 상태. 호출자가 최고가를 갱신하며 엔진은 상태를 변경하지 않는다."""

    entry_strategy: EntryStrategy
    entry_price: float
    highest_price: float
    # 진입 시점에 기록한 가격 기준선. 없으면 해당 조건은 평가하지 않는다.
    breakout_level: float | None = None
    support_level: float | None = None
    range_upper: float | None = None


def _flag(s: Mapping[str, float | bool], key: str) -> bool:
    """사전에 계산된 지표/패턴 조건. 누락 시 매수 조건 미충족."""
    return s.get(key) is True


# 진입 전략별로 모두 참이어야 하는 분봉 신호. 주문일지 근거 기록에도 사용한다.
ENTRY_CONDITIONS: dict[EntryStrategy, tuple[str, ...]] = {
    EntryStrategy.PULLBACK: ('uptrend', 'pullback_rebound'),
    EntryStrategy.TREND_FOLLOW: ('uptrend', 'high_break', 'volume_confirmed'),
    EntryStrategy.VWAP_RECLAIM: ('vwap_reclaim', 'volume_confirmed'),
    EntryStrategy.BREAKOUT: ('high_break', 'volume_confirmed'),
    EntryStrategy.MOMENTUM: ('price_momentum', 'rvol_high'),
    EntryStrategy.BREAKOUT_RETEST: ('breakout_retest_confirmed',),
    EntryStrategy.RANGE_BOUNCE: ('range_support_rebound',),
    EntryStrategy.SQUEEZE_BREAKOUT: ('squeeze', 'range_break', 'volume_confirmed'),
    EntryStrategy.OVERSOLD_REBOUND: ('rsi_recovery', 'rebound_confirmed'),
    EntryStrategy.MEAN_REVERSION: ('vwap_deviation', 'rebound_confirmed'),
    EntryStrategy.SUPPORT_BOUNCE: ('support_rebound',),
    EntryStrategy.RELATIVE_STRENGTH: ('relative_strength_high', 'vwap_reclaim'),
    EntryStrategy.SHORT_REBOUND: ('support_rebound', 'rebound_confirmed'),
    EntryStrategy.SELECTIVE_TREND: ('relative_strength_high', 'uptrend', 'high_break'),
}


def entry_signal(strategy: EntryStrategy, s: Mapping[str, float | bool]) -> bool:
    """각 전략의 독립 진입 조건. *_confirmed는 상위 모듈에서 계산."""
    return all(_flag(s, key) for key in ENTRY_CONDITIONS[strategy])



class EntrySignalEvaluator:
    def evaluate(
        self,
        regime: Regime,
        snapshot: Mapping[str, float | bool],
        now: time,
        *,
        allowed: bool,
        strategies: tuple[EntryStrategy, ...] | None = None,
    ) -> EntryDecision:
        regime = Regime(regime)
        # 후보에 연결된 전략만 평가한다. 생략하면 기존 레짐 전체 OR 평가를 유지한다.
        selected = ENTRY_BY_REGIME[regime] if strategies is None else strategies
        if any(strategy not in ENTRY_BY_REGIME[regime] for strategy in selected):
            raise ValueError('후보 진입 전략이 시장 레짐과 일치하지 않습니다')
        if not (ENTRY_START <= now < ENTRY_END):
            return EntryDecision(False, None, (), '매수 허용 시간 아님')
        if regime == Regime.DOWN_HIGH:
            return EntryDecision(False, None, (), '하락·고변동 신규 매수 금지')
        if allowed is not True:
            return EntryDecision(False, None, (), '공통 매수 필터 미통과')
        matches = tuple(
            strategy for strategy in selected
            if entry_signal(strategy, snapshot)
        )
        if not matches:
            return EntryDecision(False, None, (), '매수 신호 없음')
        # 명시된 튜플 순서가 대표 전략 우선순위이다.
        return EntryDecision(True, matches[0], matches, '매수 신호 발생')


def strategy_exit_signal(
    strategy: EntryStrategy, s: Mapping[str, float | bool], p: Position
) -> tuple[ExitStrategy, ...]:
    price = float(s['price'])
    checks = {
        ExitStrategy.TREND_BREAK: _flag(s, 'trend_break'),
        ExitStrategy.BREAKOUT_FAILURE: p.breakout_level is not None and price < p.breakout_level,
        ExitStrategy.MOMENTUM_FADE: _flag(s, 'momentum_fade'),
        ExitStrategy.RANGE_TARGET: p.range_upper is not None and price >= p.range_upper,
        ExitStrategy.RANGE_FAILURE: p.support_level is not None and price < p.support_level,
        ExitStrategy.VWAP_TARGET: s.get('vwap') is not None and price >= float(s['vwap']),
        ExitStrategy.REBOUND_FAILURE: _flag(s, 'rebound_failure'),
        ExitStrategy.SHORT_TARGET: price >= p.entry_price * SHORT_TARGET_RATIO,
    }
    # 실패/추세 이탈을 익절보다 우선 기록한다. 여러 사유도 청산 판단은 하나다.
    priority = (ExitStrategy.TREND_BREAK, ExitStrategy.BREAKOUT_FAILURE, ExitStrategy.MOMENTUM_FADE,
                ExitStrategy.RANGE_FAILURE, ExitStrategy.REBOUND_FAILURE, ExitStrategy.RANGE_TARGET,
                ExitStrategy.VWAP_TARGET, ExitStrategy.SHORT_TARGET)
    return tuple(name for name in priority
                 if name in EXIT_BY_ENTRY[strategy] and checks[name])


def protective_exit_reasons(entry_price: float, highest_price: float, price: float) -> list[ExitStrategy]:
    """진입 기법과 무관한 보호성 청산 조건.

    비율은 strategy.toml [exit]. 아래 숫자는 현재 값(0.97, 0.98) 기준 설명이다.
    - 손절: 진입가 대비 -3% 이하.
    - 트레일링: 고점이 진입가보다 오른 뒤에만, 고점 대비 -2% 이하.
      매수 직후에는 고점=진입가라서 이 조건을 무조건 적용하면 -2%에서 항상 먼저 팔려
      -3% 손절이 쓰이지 않았다(2026-11-30 변경, 사용자 결정). 1회 최대 손실은 -3%다.

    분봉 신호가 없는 보유 종목(전일 이월·후보 밖 보유)도 같은 기준으로 지키도록
    ExitSignalEvaluator와 하루 실행기가 함께 사용한다.
    """
    reasons = []
    if price <= entry_price * STOP_LOSS_RATIO:
        reasons.append(ExitStrategy.STOP_LOSS)
    if highest_price > entry_price and price <= highest_price * TRAILING_STOP_RATIO:
        reasons.append(ExitStrategy.TRAILING_STOP)
    return reasons


class ExitSignalEvaluator:
    def evaluate(
        self, position: Position, snapshot: Mapping[str, float | bool], now: time
    ) -> ExitDecision:
        # NaN/무한대가 비교를 우회해 청산을 누락시키지 않도록 경계에서 거부한다.
        for name, value in (('price', snapshot['price']),
                            ('entry_price', position.entry_price),
                            ('highest_price', position.highest_price),
                            ('breakout_level', position.breakout_level),
                            ('support_level', position.support_level),
                            ('range_upper', position.range_upper),
                            ('vwap', snapshot.get('vwap'))):
            if value is None and name not in ('price', 'entry_price', 'highest_price'):
                continue
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                    or not math.isfinite(value) or value <= 0):
                raise ValueError(f'{name}는 유한한 양수여야 합니다')
        if position.highest_price < position.entry_price:
            raise ValueError('highest_price는 entry_price 이상이어야 합니다')
        price = float(snapshot['price'])
        reasons: list[ExitStrategy] = []
        if now >= ENTRY_END:
            reasons.append(ExitStrategy.TIME_EXIT)
        reasons.extend(protective_exit_reasons(position.entry_price, position.highest_price, price))
        reasons.extend(strategy_exit_signal(position.entry_strategy, snapshot, position))
        return ExitDecision(bool(reasons), tuple(reasons))
