"""자동매매 하루 일정(run_day): 시계를 보고 준비 → 관찰 → 장중 처리 → 청산 → 최종 확인 순으로 TradingDay를 부른다."""

from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, time


from ..time_utils import ENTRY_END, ENTRY_START, KST, MARKET_CLOSE, MARKET_OPEN
from ..db import DbError as DatabaseError, db_error_summary

# 루트 logging.* 대신 모듈 logger를 쓴다(11단계). 문구·수준은 그대로이고 logger 이름만 모듈 경로가 된다.
# 출력 형식은 실행하는 쪽의 로그 설정을 따른다(mytrader는 trading.app.main의 basicConfig, WARNING 이상).
logger = logging.getLogger(__name__)


PREPARATION_START = time(8, 1)

# run_day 일정 값. 바꾸면 하루 일정이 달라진다(tests/test_schedule.py가 고정).
MAX_PREPARATION_FAILURES = 3   # 08:50 이후 이만큼 실패해 있으면 후보 없이 관찰만 하고 하루 동안 매수하지 않는다
# 08:50 전에는 횟수와 관계없이 1분마다 다시 준비한다. 전에는 5초 간격 3회라 KRX 게시가 조금만 늦어도
# 08:01에 시작해 십수 초 만에 그날 매수를 포기했다(리뷰 2026-12-05 P4).
PREPARATION_DEADLINE = time(8, 50)
PREPARATION_RETRY_SECONDS = 60
MAX_WAIT_SECONDS = 60          # 08:01·09:00을 기다릴 때 한 번에 쉬는 최대 시간
CHECK_INTERVAL_SECONDS = 1     # 청산·장중 처리 한 회차 뒤 쉬는 시간
ERROR_RETRY_SECONDS = 5        # 단계 오류 뒤 다시 확인하기까지 쉬는 시간


def seconds_until(day: date, at: time, current: datetime) -> float:
    """current부터 day의 한국 시각 at까지 남은 초. 이미 지났으면 음수다."""
    return (datetime.combine(day, at, KST) - current).total_seconds()


def wait_seconds(day: date, at: time, current: datetime):
    """at까지 기다릴 시간. 시계를 자주 다시 보도록 한 번에 최대 MAX_WAIT_SECONDS만 기다린다.

    min()의 결과를 그대로 돌려준다(상한이면 int 60, 아니면 float). 반올림하지 않는다.
    """
    return min(MAX_WAIT_SECONDS, seconds_until(day, at, current))


def market_closed(day: date, current: datetime) -> bool:
    """매매일 15:30 이후이거나 매매일이 지났으면 True. 이때 run_day는 최종 확인만 하고 끝난다."""
    return current.date() > day or (current.date() == day and current.time() >= MARKET_CLOSE)


def before_preparation(day: date, current: datetime) -> bool:
    """매매일 전이거나 08:01 전이면 True. 이때는 장전 준비도 하지 않고 기다리기만 한다."""
    return current.date() < day or current.time() < PREPARATION_START


def next_step(clock: time, *, prepared: bool, observing: bool, preparation_failures: int) -> str:
    """08:01~15:30 사이에 이번 회차에 할 일을 고른다. 판정 순서가 곧 우선순위다.

    - "liquidate": 15:00 이후. 준비·관찰 여부와 관계없이 청산 대조가 가장 먼저다.
    - "wait_open": 08:50 이후이고 준비가 MAX_PREPARATION_FAILURES번 이상 실패했고 09:00 전. 후보 없이 장 시작을 기다린다.
    - "observe_without_candidates": 위와 같지만 09:00 이후. 후보 없이 보유·미체결 관리만 시작한다.
    - "prepare": 아직 준비 전.
    - "observe": 준비를 마쳤고 09:00 이후인데 관찰을 시작하지 않았다.
    - "pulse": 관찰 중. 장중 처리를 한 번 한다.
    - "idle": 준비를 마쳤지만 09:00 전. 1초 뒤 다시 본다.
    """
    if clock >= ENTRY_END:
        return "liquidate"
    if not prepared:
        if preparation_failures >= MAX_PREPARATION_FAILURES and clock >= PREPARATION_DEADLINE:
            return "wait_open" if clock < MARKET_OPEN else "observe_without_candidates"
        return "prepare"
    if clock >= MARKET_OPEN and not observing:
        return "observe"
    if observing:
        return "pulse"
    return "idle"


async def run_day(day, operations, *, now=lambda: datetime.now(KST), sleep=asyncio.sleep):
    """시간 제어는 시세 수신과 독립한다. 작업이 오래 걸리면 현재 단계부터 재평가한다.

    operations의 observe는 세션을 시작하고 즉시 반환한다. pulse는 한 번의 장중
    처리, liquidate는 진행 중 청산의 한 번 대조다. verify는 미해결 시 예외를 낸다.

    회차마다 시계를 다시 읽고 next_step으로 할 일을 고른다. 준비·관찰을 시작한 직후에는
    기다리지 않고 바로 다음 판정을 하고(continue), 청산·장중 처리·대기 뒤에는 1초를 쉰다.
    """
    prepared = observing = False
    liquidating = False
    preparation_failures = 0
    try:
        while True:
            current = now().astimezone(KST)
            if market_closed(day, current):
                print("마감 시각이 지나 계좌·미체결·주문 장부를 최종 확인합니다.", flush=True)
                await operations.verify()
                return
            if before_preparation(day, current):
                await sleep(wait_seconds(day, PREPARATION_START, current))
                continue
            clock = current.time()
            step = next_step(clock, prepared=prepared, observing=observing,
                             preparation_failures=preparation_failures)
            try:
                if step == "liquidate":
                    if not liquidating:
                        print("15시 청산 시간입니다. 미체결과 잔고부터 대조합니다.", flush=True)
                        liquidating = True
                    await operations.liquidate()
                elif step == "wait_open":
                    await sleep(wait_seconds(day, MARKET_OPEN, current))
                    continue
                elif step == "observe_without_candidates":
                    # 후보 자료가 없어도 중단 중 체결과 보유·미체결은 장중에 관리한다.
                    await operations.observe()
                    observing = True
                    prepared = True
                    continue
                elif step == "prepare":
                    # 준비가 15:00까지 끝나지 않으면 TimeoutError로 끊어 청산 시계를 지킨다(준비 실패 1회).
                    async with asyncio.timeout(seconds_until(day, ENTRY_END, current)):
                        await operations.prepare()
                    prepared = True
                    preparation_failures = 0  # 08:50 전 재시도 끝에 성공했으면 매수를 막지 않는다
                    continue
                elif step == "observe":
                    await operations.observe()
                    observing = True
                    continue
                elif step == "pulse":
                    allow_buy = preparation_failures < MAX_PREPARATION_FAILURES and clock >= ENTRY_START
                    await operations.pulse(allow_buy=allow_buy)
            except Exception as error:
                # 시세·장전 오류가 발생해도 15시 청산 시계는 계속 진행한다.
                retry = ERROR_RETRY_SECONDS
                if not prepared and clock < ENTRY_END:
                    preparation_failures += 1
                    if clock < PREPARATION_DEADLINE:
                        retry = PREPARATION_RETRY_SECONDS
                # 예외 이름만으로는 원인을 알 수 없어 문구도 남긴다(리뷰 L9). DB 오류 문구에는 접속 정보가
                # 섞일 수 있어 종류·코드만 남긴다(trading.app.main과 같은 기준).
                detail = (db_error_summary(error) if isinstance(error, DatabaseError)
                          else f"{type(error).__name__}: {error}")
                logger.error("자동매매 단계 오류 (%s), %d초 후 다시 확인합니다", detail, retry)
                await sleep(retry)
                continue
            await sleep(CHECK_INTERVAL_SECONDS)
    finally:
        await operations.close()
