"""연속된 완료 분봉으로 후보의 실시간 패턴을 계산한다. 단절·무거래 구간은 다시 준비한다."""

from collections import deque
from statistics import mean

from ..strategy.settings import STRATEGY_SETTINGS
from ..strategy.stock_selection import SelectionStrategy

# 분봉 매수 신호 기준값(strategy.toml [entry]).
VOLUME_MULTIPLE = STRATEGY_SETTINGS["entry"]["volume_multiple"]            # 거래량 확인: 20분봉 평균의 몇 배
VWAP_DEVIATION_RATIO = STRATEGY_SETTINGS["entry"]["vwap_deviation_ratio"]  # VWAP 이탈: 현재가 < VWAP × 이 값
SQUEEZE_RANGE_RATIO = STRATEGY_SETTINGS["entry"]["squeeze_range_ratio"]    # 수축: 20분봉 고가/저가 < 이 값
RSI_OVERSOLD = STRATEGY_SETTINGS["entry"]["rsi_oversold"]                  # 분봉 RSI 과매도 경계
# 후보의 전일 기준값(단기 이평, N일 고가·저가, 지수 대비 ROC)을 계산한 일봉 기간. 신호 설명 문구에만 쓴다.
# 분봉 개수 20·분봉 RSI 14는 이 값과 무관한 코드 고정값이다.
_DAILY = STRATEGY_SETTINGS["selection"]

# 주문일지에 남기는 분봉 신호 정의. update의 계산식을 바꾸면 함께 고친다. 숫자는 strategy.toml [entry] 값을 따라간다.
# "분봉"은 직전까지 완료된 1분봉이며 최근 20개를 사용한다.
FLAG_RULES = {
    "uptrend": f"현재가>최근 20분봉 종가 평균, 현재가>전일 MA{_DAILY['ma_short']}",
    "pullback_rebound": "직전 분봉 종가<그 전 분봉 종가(조정) 후 현재가>직전 분봉 종가(반등)",
    "high_break": "현재가>최근 20분봉 고가",
    "volume_confirmed": f"현재 분봉 거래량≥최근 20분봉 평균 거래량×{VOLUME_MULTIPLE:g}",
    # rvol_high·range_break는 각각 volume_confirmed·high_break와 같은 식이다(B35). 전략 조건 이름을
    # 기법 설명에 맞춰 따로 두었을 뿐이며, 한쪽 식만 바꾸면 두 전략의 의미가 어긋나므로 update에서 한 번만 계산한다.
    "rvol_high": f"현재 분봉 거래량≥최근 20분봉 평균 거래량×{VOLUME_MULTIPLE:g}(volume_confirmed와 같은 식)",
    "vwap_reclaim": "직전 완료 분봉 종가≤그때 VWAP이고 현재가>당일 VWAP(VWAP=누적거래대금÷누적거래량)",
    "vwap_deviation": f"현재가<당일 VWAP×{VWAP_DEVIATION_RATIO:g}",
    "price_momentum": "현재가>5번째 전 분봉 종가, 현재가>직전 분봉 종가",
    "rebound_confirmed": "직전 분봉 종가≤그 전 분봉 종가, 현재가>직전 분봉 종가",
    "breakout_retest_confirmed": f"현재 분봉 저가≤전일 {_DAILY['range_window']}일 고가<현재가, 현재가>직전 분봉 종가",
    "squeeze": f"최근 20분봉 고가/저가<{SQUEEZE_RANGE_RATIO:g}",
    "range_break": "현재가>최근 20분봉 고가(high_break와 같은 식, squeeze와 함께 수축 구간 상단 돌파)",
    "relative_strength_high": f"후보 선정에서 상대강도(ROC{_DAILY['roc_long']}>대표지수 ROC{_DAILY['roc_long']}) 통과",
    "trend_break": "현재가<최근 20분봉 종가 평균",
    "momentum_fade": "현재가<5번째 전 분봉 종가",
    "rebound_failure": "현재가<최근 20분봉 저가(반등하려던 가격이 직전 저점을 다시 깸)",
    # B41: 아래 세 신호는 전에는 계산하지 않아 range_bounce·support_bounce·short_rebound·oversold_rebound 진입이
    # 늘 거짓이었다. breakout_retest_confirmed와 같은 "닿았다가 반등" 모양과 분봉 과매도 경계(RSI_OVERSOLD)를 쓴다.
    "range_support_rebound": f"현재 분봉 저가≤전일 {_DAILY['range_window']}일 저가<현재가, 현재가>직전 분봉 종가",
    "support_rebound": "현재 분봉 저가≤최근 20분봉 저가≤현재가, 현재가>직전 분봉 종가",
    "rsi_recovery": f"분봉 RSI14가 직전 분봉 기준 {RSI_OVERSOLD:g} 미만에서 현재가 기준 {RSI_OVERSOLD:g} 이상으로 회복",
}

# 키움 0B의 누적거래대금(FID 14)은 백만원 단위다(2026-12-03 모의 시세 실측: 539,422 ↔ 2,746,290주 × 약 196,418원.
# 키움 명세로는 단위를 확인하지 못했다). 백만원 미만이 잘려 있으므로 누적이 이 값(10억원) 이상일 때만 VWAP을
# 계산해 오차를 0.1% 이하로 둔다.
AMOUNT_UNIT = 1_000_000
MIN_VWAP_AMOUNT = 1_000


def _rsi(closes) -> float:
    """종가 15개(변화 14개)의 단순평균 RSI. 변화가 없으면 중립 50(B31과 같은 취급)."""
    changes = [b - a for a, b in zip(closes, closes[1:])]
    gain = sum(c for c in changes if c > 0)
    loss = -sum(c for c in changes if c < 0)
    return 50.0 if gain == loss == 0 else 100.0 * gain / (gain + loss)


class IntradayBars:
    def __init__(self):
        self.bars = deque(maxlen=21)
        self.minute = None
        self.generation = None
        self.cumulative = None
        self.vwap = None          # 마지막 틱의 당일 VWAP(계산할 수 없으면 None)
        self.below_vwap = False   # 직전 분봉이 VWAP 이하로 끝났는지(vwap_reclaim의 앞 조건)
        self.latest = None

    def update(self, tick, candidate):
        """체결 틱을 분봉에 반영한다. 반영했으면 True, 버린 틱(형식 오류·시간 밖·중복·지연)이면 False.

        전에는 버린 사유에 따라 False와 None이 섞였다(B34). 호출자는 참/거짓으로만 판단한다.
        """
        stamp = tick.exchange_time
        if not stamp or len(stamp) != 6 or tick.price <= 0 or not tick.volume:
            return False
        minute = int(stamp[:2]) * 60 + int(stamp[2:4])
        if not 540 <= minute < 900:
            return False
        size = abs(tick.volume)
        if self.cumulative is not None and tick.cumulative_volume is not None:
            if tick.cumulative_volume <= self.cumulative:
                return False  # 중복·지연 체결. 재접속 뒤 다시 받은 과거 체결도 여기서 버린다.
            gap = tick.cumulative_volume != self.cumulative + size
            if gap:
                # 놓친 체결이 있다. 이전에는 분봉 전체를 버려 20분을 다시 기다렸다.
                # 누적거래량 차이로 놓친 수량까지 이번 체결에 반영해 분봉을 이어 간다.
                size = tick.cumulative_volume - self.cumulative
            self.generation = tick.generation
        elif self.generation != tick.generation:
            # 첫 체결이거나, 누적거래량이 없어 연속성을 확인할 수 없는 재접속이다.
            self.__init__()
            self.generation = tick.generation
        if self.minute is not None and minute < self.minute:
            return False
        self.cumulative = tick.cumulative_volume
        if self.minute != minute:
            # 분이 바뀌는 순간의 self.close·self.vwap은 직전 분봉의 마지막 체결 값이다.
            self.below_vwap = self.minute is not None and self.vwap is not None and self.close <= self.vwap
            if self.minute is not None and minute == self.minute + 1:
                self.bars.append((self.close, self.high, self.low, self.bar_volume))
            else:
                self.bars.clear()
            self.minute = minute
            self.high = self.low = tick.price
            self.bar_volume = 0
        self.high = max(self.high, tick.price)
        self.low = min(self.low, tick.price)
        self.close = tick.price
        self.bar_volume += size
        price = tick.price
        flags = {"price": price}
        # VWAP은 거래소 누적값으로 구한다. 전에는 받은 체결을 직접 더해, 장중에 시작했거나 체결을 한 번이라도
        # 놓친 날은 VWAP이 없어 vwap_reclaim을 쓰는 매수(상대강도 등)가 종일 불가능했다(2026-12-07 실측).
        # 재돌파도 한 틱에서만 참이어서 수 초 간격 판단이 놓쳤다. 다른 신호처럼 분봉 기준으로 그 분 동안 유지한다.
        self.vwap = vwap = (tick.cumulative_amount * AMOUNT_UNIT / tick.cumulative_volume
                            if tick.cumulative_volume and (tick.cumulative_amount or 0) >= MIN_VWAP_AMOUNT else None)
        if vwap is not None:
            flags.update(vwap=vwap, vwap_reclaim=self.below_vwap and price > vwap,
                         vwap_deviation=price < vwap * VWAP_DEVIATION_RATIO)
        if len(self.bars) >= 20:
            bars = list(self.bars)[-20:]
            closes = [b[0] for b in bars]
            top, bottom = max(b[1] for b in bars), min(b[2] for b in bars)
            ma20 = mean(closes)
            volume_threshold = VOLUME_MULTIPLE * mean(b[3] for b in bars)
            volume_high = self.bar_volume >= volume_threshold
            above_top = price > top  # high_break·range_break 공용
            rising = price > closes[-1]
            flags.update(minute_high20=top, minute_low20=bottom, minute_ma20=ma20,
                         minute_volume=self.bar_volume, volume_threshold=volume_threshold)
            # 상대강도로 선정한 후보는 전일 개별 ROC와 대표지수 ROC 비교를 통과했다.
            flags["relative_strength_high"] = SelectionStrategy.RELATIVE_STRENGTH in candidate.strategies
            flags.update(uptrend=price > ma20 and price > candidate.ma_short,
                         high_break=above_top, volume_confirmed=volume_high,
                         rvol_high=volume_high, price_momentum=price > closes[-5] and rising,
                         pullback_rebound=closes[-2] > closes[-1] and rising,
                         rebound_confirmed=rising and closes[-1] <= closes[-2],
                         breakout_retest_confirmed=self.low <= candidate.range_high < price and rising,
                         squeeze=top / bottom < SQUEEZE_RANGE_RATIO, range_break=above_top,
                         trend_break=price < ma20, momentum_fade=price < closes[-5],
                         rebound_failure=price < bottom,
                         range_support_rebound=self.low <= candidate.range_low < price and rising,
                         support_rebound=self.low <= bottom <= price and rising,
                         rsi_recovery=_rsi(closes[-15:]) < RSI_OVERSOLD <= _rsi(closes[-14:] + [price]))
        self.latest = flags
        return True
