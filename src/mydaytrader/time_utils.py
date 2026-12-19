"""한국 시각(KST), 장 시각, XKRX 거래일 달력.

계층 0(공통)이다. 같은 계층의 settings 말고는 다른 mytrader 모듈을 import하지 않는다.
장 시각은 settings.toml [market]의 open·entry_start·entry_end·closing_auction_start·close
값("HH:MM")으로 바꿀 수 있고, 없거나 비어 있으면 아래 기본값을 쓴다.
"""

from __future__ import annotations

from datetime import time, timedelta, timezone
from typing import Mapping

from .settings import SETTINGS


# 호스트 PC 시간대와 무관하게 한국 시각으로 비교한다. 한국은 서머타임이 없어 고정 +9시간이다.
KST = timezone(timedelta(hours=9))

# 장 시각 기본값(한국 시각). 값을 바꾸면 매수 허용·청산·주문 차단 시각이 함께 바뀐다.
MARKET_TIME_DEFAULTS = {
    "market.open": "09:00",                   # 정규장 시작. 장중 관찰 시작
    "market.entry_start": "09:05",            # 신규 매수 허용 시작(개장 직후 변동 회피)
    "market.entry_end": "15:00",              # 신규 매수 마감이자 15시 보유 청산 시작
    "market.closing_auction_start": "15:20",  # 장 마감 동시호가 시작. 이후는 장중 시세로 보지 않는다
    "market.close": "15:30",                  # 정규장 마감. 이후 주문 차단과 최종 확인
}


def market_times(env: Mapping[str, str]) -> dict[str, time]:
    """env의 장 시각("HH:MM")을 읽는다. 없거나 빈 값은 기본값이다.

    시각 순서(개장 < 매수 시작 < 매수 마감 ≤ 동시호가 시작 < 마감)가 어긋나면 매수·청산 일정이
    뒤엉키므로 ValueError로 멈춘다.
    """
    times = {}
    for name, default in MARKET_TIME_DEFAULTS.items():
        raw = (env.get(name) or "").strip() or default
        try:
            value = time.fromisoformat(raw)
        except ValueError:
            raise ValueError(f"{name}는 HH:MM 형식이어야 합니다 (현재 {raw!r})") from None
        if value.second or value.microsecond or value.tzinfo:
            raise ValueError(f"{name}는 HH:MM 형식이어야 합니다 (현재 {raw!r})")
        times[name] = value
    if not (times["market.open"] < times["market.entry_start"] < times["market.entry_end"]
            <= times["market.closing_auction_start"] < times["market.close"]):
        raise ValueError("장 시각 순서는 market.open < market.entry_start < market.entry_end "
                         "≤ market.closing_auction_start < market.close여야 합니다")
    return times


# import 시점에 한 번 읽는다(settings.toml).
try:
    _TIMES = market_times(SETTINGS)
except ValueError as _error:
    # 모든 명령이 이 모듈을 import하므로 traceback 대신 한 줄로 끝낸다(strategy.toml 오류와 같은 방식).
    raise SystemExit(f"settings.toml 장 시각 설정 오류: {_error}") from None
MARKET_OPEN = _TIMES["market.open"]
ENTRY_START = _TIMES["market.entry_start"]
ENTRY_END = _TIMES["market.entry_end"]
CLOSING_AUCTION_START = _TIMES["market.closing_auction_start"]
MARKET_CLOSE = _TIMES["market.close"]


def xkrx_calendar(**bounds):
    """XKRX(한국거래소) 거래일 달력을 만든다. bounds(start, end)는 그대로 넘긴다.

    exchange_calendars는 import가 느려서(pandas 포함) 달력이 필요할 때만 불러온다.
    호출하는 곳마다 범위가 달라 기본 범위를 정하지 않는다. 범위 밖 날짜는 예외가 난다.
    """
    import exchange_calendars
    return exchange_calendars.get_calendar("XKRX", **bounds)
