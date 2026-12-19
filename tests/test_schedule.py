"""8단계(run_day 일정 정리) 동작 고정 테스트.

run_day의 대기 시간 계산과 단계 판정을 작은 함수로 나누기 전에, 가짜 시계와 가짜 operations로
"몇 시에 무엇을 부르고 얼마나 기다리는지"를 지금 결과 그대로 고정한다.

- 가짜 시계: now()는 현재 시각을 돌려주고, sleep(초)는 기록한 뒤 그만큼 시계를 앞으로 돌린다.
- 가짜 operations: 호출 이름·시각(·allow_buy)을 기록한다. 작업이 오래 걸리는 상황은
  호출 안에서 시계를 지정 시각으로 옮겨 흉내 낸다. 모듈 전역은 patch하지 않는다(인자로 넣는다).
- 로그는 루트 logger를 assertLogs로 캡처하고 "수준:문구"만 비교한다(error_lines). logger 이름은 단언하지 않는다.
  11단계에서 루트 logging을 모듈 logger로 바꾸면 이름이 root → mydaytrader.trading.schedule로 바뀌기 때문이다(사용자 승인).

이미 다른 곳에서 고정한 동작은 다시 단언하지 않는다.
- trade-day 시작 전 08:01 대기(execute): trading.app.execute 쪽이며 run_day 밖이다.
- TradingDay 각 단계의 내용(prepare·pulse·liquidate·verify): tests/test_day.py
"""
import asyncio
import io
import unittest
from contextlib import redirect_stdout
from datetime import date, datetime, time, timedelta, timezone

from mydaytrader.time_utils import KST
from mydaytrader.trading.schedule import run_day

DAY = date(2026, 11, 30)
LIQUIDATE_MESSAGE = "15시 청산 시간입니다. 미체결과 잔고부터 대조합니다.\n"
VERIFY_MESSAGE = "마감 시각이 지나 계좌·미체결·주문 장부를 최종 확인합니다.\n"
ERROR_LOG = "ERROR:자동매매 단계 오류 ({}), 5초 후 다시 확인합니다"


def error_lines(logs):
    """assertLogs 결과를 logger 이름 없이 \"수준:문구\" 목록으로 바꾼다."""
    return [f"{record.levelname}:{record.getMessage()}" for record in logs.records]


def at(hour, minute=0, second=0, microsecond=0, day=DAY):
    return datetime.combine(day, time(hour, minute, second, microsecond), KST)


class Clock:
    def __init__(self, start):
        self.current = start
        self.sleeps = []

    def now(self):
        return self.current

    async def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.current += timedelta(seconds=seconds)


class Operations:
    """run_day가 부르는 6개 메서드의 가짜.

    plan[이름]은 호출마다 하나씩 꺼내 쓰는 동작 목록이다. 항목이 예외면 던지고, datetime이면 시계를 그 시각으로 옮기고,
    async 함수면 기다린다. 목록이 비면 아무 일 없이 돌아온다. verify를 부르면 run_day가 끝난다.
    """

    def __init__(self, clock, **plan):
        self.clock = clock
        self.plan = {name: list(actions) for name, actions in plan.items()}
        self.calls = []

    async def _run(self, name, *extra):
        self.calls.append((name, self.clock.current.astimezone(KST).strftime("%H:%M:%S"), *extra))
        actions = self.plan.get(name)
        if not actions:
            return
        action = actions.pop(0)
        if isinstance(action, BaseException):
            raise action
        if isinstance(action, datetime):
            self.clock.current = action
        elif callable(action):
            await action()

    async def prepare(self):
        await self._run("prepare")

    async def observe(self):
        await self._run("observe")

    async def pulse(self, *, allow_buy):
        await self._run("pulse", allow_buy)

    async def liquidate(self):
        await self._run("liquidate")

    async def verify(self):
        await self._run("verify")

    async def close(self):
        await self._run("close")


def run(clock, operations):
    output = io.StringIO()
    with redirect_stdout(output):
        asyncio.run(run_day(DAY, operations, now=clock.now, sleep=clock.sleep))
    return output.getvalue()


class TimelineTests(unittest.TestCase):
    """정상 하루: 08:00 → 08:01 준비 → 09:00 관찰 → 09:05 매수 허용 → 15:00 청산 → 15:30 확인."""

    def test_full_day(self):
        clock = Clock(at(8))
        operations = Operations(
            clock,
            prepare=[at(8, 59, 58)],                     # 준비가 08:59:58까지 걸렸다
            pulse=[at(9, 4, 59), at(14, 59, 59)],
            liquidate=[at(15), at(15, 29, 59)],          # 첫 대조는 바로 끝나고 두 번째에서 시간이 흐른다
        )
        output = run(clock, operations)
        self.assertEqual(operations.calls, [
            ("prepare", "08:01:00"),
            ("observe", "09:00:00"),
            ("pulse", "09:00:00", False),                # 09:05 전에는 매수하지 않는다
            ("pulse", "09:05:00", True),
            ("liquidate", "15:00:00"),
            ("liquidate", "15:00:01"),
            ("verify", "15:30:00"),
            ("close", "15:30:00"),
        ])
        # 08:00 → 08:01은 최대 60초 대기 한 번. 준비·관찰 직후는 대기 없이 다시 판정, 나머지는 1초 간격.
        self.assertEqual(clock.sleeps, [60, 1, 1, 1, 1, 1, 1])
        # 청산 안내는 청산 대조를 여러 번 해도 한 번만 출력한다.
        self.assertEqual(output, LIQUIDATE_MESSAGE + VERIFY_MESSAGE)

    def test_waits_until_preparation_start_in_steps_of_at_most_60_seconds(self):
        clock = Clock(at(7, 58, 30, 500000))
        operations = Operations(clock, prepare=[at(15, 30)])
        output = run(clock, operations)
        self.assertEqual(clock.sleeps, [60, 60, 29.5])
        self.assertEqual(operations.calls, [("prepare", "08:01:00"), ("verify", "15:30:00"), ("close", "15:30:00")])
        self.assertEqual(output, VERIFY_MESSAGE)

    def test_previous_calendar_day_waits_60_seconds(self):
        clock = Clock(at(23, day=DAY - timedelta(days=1)))
        operations = Operations(clock)
        clock_sleep = clock.sleep

        async def sleep_then_close(seconds):
            await clock_sleep(seconds)
            clock.current = at(15, 30)                   # 한 번 기다린 뒤 마감 시각으로 건너뛴다

        clock.sleep = sleep_then_close
        run(clock, operations)
        self.assertEqual(clock.sleeps, [60])
        self.assertEqual(operations.calls, [("verify", "15:30:00"), ("close", "15:30:00")])

    def test_after_close_or_next_day_verifies_immediately(self):
        for start in (at(15, 30), at(7, day=DAY + timedelta(days=1))):
            with self.subTest(start=start):
                clock = Clock(start)
                operations = Operations(clock)
                output = run(clock, operations)
                self.assertEqual([name for name, *_ in operations.calls], ["verify", "close"])
                self.assertEqual(clock.sleeps, [])
                self.assertEqual(output, VERIFY_MESSAGE)

    def test_15_29_59_is_still_liquidation(self):
        clock = Clock(at(15, 29, 59, 999999))
        operations = Operations(clock)
        output = run(clock, operations)
        self.assertEqual([name for name, *_ in operations.calls], ["liquidate", "verify", "close"])
        self.assertEqual(clock.sleeps, [1])
        self.assertEqual(output, LIQUIDATE_MESSAGE + VERIFY_MESSAGE)

    def test_start_after_15_liquidates_without_prepare(self):
        clock = Clock(at(15))
        operations = Operations(clock, liquidate=[at(15, 29, 59)])
        run(clock, operations)
        self.assertEqual([name for name, *_ in operations.calls], ["liquidate", "verify", "close"])

    def test_other_timezone_is_converted_to_kst(self):
        # UTC 23:01(전날)은 한국 08:01이다.
        clock = Clock(datetime(2026, 11, 29, 23, 1, tzinfo=timezone.utc))
        operations = Operations(clock, prepare=[at(15, 30)])
        run(clock, operations)
        self.assertEqual(operations.calls[0], ("prepare", "08:01:00"))
        self.assertEqual(clock.sleeps, [])

    def test_prepared_before_open_waits_one_second_at_a_time(self):
        clock = Clock(at(8, 59, 57))
        operations = Operations(clock, pulse=[at(15, 29, 59)])
        run(clock, operations)
        self.assertEqual(clock.sleeps, [1, 1, 1, 1])
        self.assertEqual([name for name, *_ in operations.calls], ["prepare", "observe", "pulse", "verify", "close"])


class PreparationFailureTests(unittest.TestCase):
    """08:50 전에는 1분마다 다시 준비한다. 08:50 이후 3번 이상 실패해 있으면 후보 없이 관찰만 하고 매수를 막는다."""

    def test_failures_until_deadline_wait_for_open_then_observe_without_buying(self):
        # P4: 08:01부터 1분 간격으로 08:49까지 49번 시도하고, 08:50에 포기해 09:00을 기다린다.
        clock = Clock(at(8, 1))
        failures = [RuntimeError("x") for _ in range(49)]
        operations = Operations(clock, prepare=failures, pulse=[at(9, 10), at(15, 29, 59)])
        with self.assertLogs(level="ERROR") as logs:
            output = run(clock, operations)
        self.assertEqual(error_lines(logs), [ERROR_LOG.replace("5초", "60초").format("RuntimeError: x")] * 49)
        self.assertEqual(operations.calls, [
            *(("prepare", f"08:{minute:02}:00") for minute in range(1, 50)),
            ("observe", "09:00:00"),
            ("pulse", "09:00:00", False),
            ("pulse", "09:10:01", False),                # 09:05가 지나도 매수하지 않는다
            ("verify", "15:30:00"),
            ("close", "15:30:00"),
        ])
        # 실패마다 60초(49번), 08:50부터 09:00까지 60초씩 10번, 관찰 뒤 1초 간격.
        self.assertEqual(clock.sleeps, [60] * 59 + [1, 1])
        self.assertEqual(output, VERIFY_MESSAGE)

    def test_many_failures_before_deadline_then_success_allows_buying(self):
        # P4: KRX 게시가 늦어 4번 실패해도 08:50 전에 성공하면 그날 매수를 막지 않는다.
        clock = Clock(at(8, 1))
        operations = Operations(clock, prepare=[RuntimeError("x")] * 4, pulse=[at(9, 5), at(15, 29, 59)])
        with self.assertLogs(level="ERROR"):
            run(clock, operations)
        self.assertEqual(operations.calls[3:8], [
            ("prepare", "08:04:00"), ("prepare", "08:05:00"), ("observe", "09:00:00"),
            ("pulse", "09:00:00", False), ("pulse", "09:05:01", True)])

    def test_three_failures_after_open_observe_immediately(self):
        clock = Clock(at(9, 30))
        failures = [RuntimeError("x") for _ in range(3)]
        operations = Operations(clock, prepare=failures, pulse=[at(15, 29, 59)])
        with self.assertLogs(level="ERROR"):
            run(clock, operations)
        self.assertEqual(operations.calls, [
            ("prepare", "09:30:00"),
            ("prepare", "09:30:05"),
            ("prepare", "09:30:10"),
            ("observe", "09:30:15"),
            ("pulse", "09:30:15", False),
            ("verify", "15:30:00"),
            ("close", "15:30:00"),
        ])
        self.assertEqual(clock.sleeps, [5, 5, 5, 1])

    def test_two_failures_then_success_allows_buying(self):
        clock = Clock(at(9, 30))
        operations = Operations(clock, prepare=[RuntimeError("x"), RuntimeError("x")], pulse=[at(15, 29, 59)])
        with self.assertLogs(level="ERROR") as logs:
            run(clock, operations)
        self.assertEqual(len(logs.output), 2)
        self.assertEqual(operations.calls, [
            ("prepare", "09:30:00"),
            ("prepare", "09:30:05"),
            ("prepare", "09:30:10"),
            ("observe", "09:30:10"),
            ("pulse", "09:30:10", True),
            ("verify", "15:30:00"),
            ("close", "15:30:00"),
        ])

    def test_observe_failure_after_three_preparation_failures_is_retried(self):
        clock = Clock(at(9, 30))
        failures = [RuntimeError("x") for _ in range(3)]
        operations = Operations(clock, prepare=failures, observe=[ValueError("y")], pulse=[at(15, 29, 59)])
        with self.assertLogs(level="ERROR") as logs:
            run(clock, operations)
        self.assertEqual(error_lines(logs)[-1], ERROR_LOG.format("ValueError: y"))
        self.assertEqual([call[:2] for call in operations.calls], [
            ("prepare", "09:30:00"), ("prepare", "09:30:05"), ("prepare", "09:30:10"),
            ("observe", "09:30:15"), ("observe", "09:30:20"),
            ("pulse", "09:30:20"), ("verify", "15:30:00"), ("close", "15:30:00"),
        ])
        self.assertEqual(operations.calls[5], ("pulse", "09:30:20", False))

    def test_prepare_times_out_at_15(self):
        # 준비 제한 시간은 15:00까지 남은 시간이다. 시간을 넘기면 TimeoutError로 실패 1회가 되고 청산으로 넘어간다.
        clock = Clock(at(14, 59, 59, 950000))
        async def hang():
            await asyncio.Event().wait()             # 끝나지 않는 준비

        operations = Operations(clock, prepare=[hang], liquidate=[at(15, 29, 59)])
        with self.assertLogs(level="ERROR") as logs:
            output = run(clock, operations)
        self.assertEqual(error_lines(logs), [ERROR_LOG.format("TimeoutError: ")])
        self.assertEqual([name for name, *_ in operations.calls], ["prepare", "liquidate", "verify", "close"])
        self.assertEqual(clock.sleeps, [5, 1])
        self.assertEqual(output, LIQUIDATE_MESSAGE + VERIFY_MESSAGE)


class StepErrorTests(unittest.TestCase):
    """준비 뒤의 단계 오류는 준비 실패로 세지 않고 5초 뒤 같은 단계부터 다시 판정한다."""

    def test_observe_error_is_retried_without_blocking_buy(self):
        clock = Clock(at(9, 5))
        operations = Operations(clock, observe=[ValueError("y")], pulse=[at(15, 29, 59)])
        with self.assertLogs(level="ERROR") as logs:
            run(clock, operations)
        self.assertEqual(error_lines(logs), [ERROR_LOG.format("ValueError: y")])
        self.assertEqual(operations.calls, [
            ("prepare", "09:05:00"), ("observe", "09:05:00"), ("observe", "09:05:05"),
            ("pulse", "09:05:05", True), ("verify", "15:30:00"), ("close", "15:30:00"),
        ])

    def test_pulse_and_liquidate_errors_wait_5_seconds(self):
        clock = Clock(at(14, 59, 50))
        operations = Operations(clock, pulse=[KeyError("k"), at(15)], liquidate=[OSError("o"), at(15, 29, 59)])
        with self.assertLogs(level="ERROR") as logs:
            output = run(clock, operations)
        self.assertEqual(error_lines(logs), [ERROR_LOG.format("KeyError: 'k'"), ERROR_LOG.format("OSError: o")])
        self.assertEqual(operations.calls, [
            ("prepare", "14:59:50"), ("observe", "14:59:50"),
            ("pulse", "14:59:50", True), ("pulse", "14:59:55", True),
            ("liquidate", "15:00:01"), ("liquidate", "15:00:06"),
            ("verify", "15:30:00"), ("close", "15:30:00"),
        ])
        self.assertEqual(clock.sleeps, [5, 1, 5, 1])
        # 청산 대조가 실패해도 안내는 한 번만 출력한다.
        self.assertEqual(output, LIQUIDATE_MESSAGE + VERIFY_MESSAGE)

    def test_verify_error_propagates_and_close_still_runs(self):
        clock = Clock(at(15, 30))
        operations = Operations(clock, verify=[RuntimeError("미해결")])
        with redirect_stdout(io.StringIO()), self.assertRaisesRegex(RuntimeError, r"^미해결$"):
            asyncio.run(run_day(DAY, operations, now=clock.now, sleep=clock.sleep))
        self.assertEqual([name for name, *_ in operations.calls], ["verify", "close"])

    def test_cancellation_is_not_caught_and_close_still_runs(self):
        clock = Clock(at(9, 30))
        operations = Operations(clock, prepare=[asyncio.CancelledError()])
        with self.assertRaises(asyncio.CancelledError):
            asyncio.run(run_day(DAY, operations, now=clock.now, sleep=clock.sleep))
        self.assertEqual([name for name, *_ in operations.calls], ["prepare", "close"])


if __name__ == "__main__":
    unittest.main()
