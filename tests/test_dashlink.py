"""C를 대시보드 연결(dashlink)과 함께 띄우고, 대시보드 쪽 소켓(SUB·REQ)으로 상태와 명령을 확인한다."""

import asyncio
import json
import logging
import shutil
import tempfile
from pathlib import Path
import unittest
from unittest import mock

import zmq
import zmq.asyncio

from mydaytrader.consumer import Consumer


def setUpModule():
    logging.disable(logging.CRITICAL)  # P 없이 띄워서 나는 구독 실패 경고가 테스트 출력에 섞이지 않게


def tearDownModule():
    logging.disable(logging.NOTSET)


class DashlinkTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.dir = tempfile.mkdtemp(prefix="mdt")
        link = {"pub": f"ipc://{self.dir}/pub.sock", "control": f"ipc://{self.dir}/control.sock"}
        for name in ("pub.sock", "control.sock"):  # 지난 실행이 남긴 파일이 있어도 새로 만들어 뜬다
            Path(self.dir, name).write_text("stale")
        self.p = Consumer("c.t", ["000001", "000002"], 1, 3600, self.dir, 0.1, link=link)  # P는 없다: 구독은 실패하고 held 는 빈 채다
        self.p.link_interval = 0.1
        self.task = asyncio.create_task(self.p.run())
        self.ctx = zmq.asyncio.Context()
        self.sub = self.ctx.socket(zmq.SUB)
        self.sub.setsockopt(zmq.SUBSCRIBE, b"")
        self.sub.connect(link["pub"])
        self.req = self.ctx.socket(zmq.REQ)
        self.req.connect(link["control"])

    async def asyncTearDown(self):
        self.p.stop()
        await self.task  # C가 예외로 죽었으면 여기서 드러난다
        self.ctx.destroy(linger=0)
        shutil.rmtree(self.dir)

    async def command(self, raw: bytes) -> dict:
        await asyncio.wait_for(self.req.send(raw), 3)
        return json.loads(await asyncio.wait_for(self.req.recv(), 3))

    async def state(self, want: str) -> dict:
        """상태가 want 인 status 가 나올 때까지 받는다(명령 전에 발행된 것이 끼어 있을 수 있다)."""

        async def wait() -> dict:
            while True:
                topic, raw = await self.sub.recv_multipart()
                msg = json.loads(raw)
                if topic == b"status" and msg["state"] == want:
                    return msg

        return await asyncio.wait_for(wait(), 3)

    async def test_status_and_commands(self):
        msg = await self.state("running")
        self.assertTrue(Path(self.dir, "pub.sock").is_socket() and Path(self.dir, "control.sock").is_socket())
        self.assertEqual(msg["type"], "status")
        self.assertEqual(set(msg["metrics"]), {"구독 종목", "받은 시세", "잘못 온 시세"})

        self.assertTrue((await self.command(b'{"cmd": "stop", "args": {}}'))["ok"])
        self.assertEqual(self.p.state, "paused")  # 프로세스는 남고 종목 교체만 멈춘다
        await self.state("idle")

        self.assertTrue((await self.command(b'{"cmd": "start"}'))["ok"])
        await self.state("running")

    async def data(self, topic: str, ready=lambda d: True) -> object:
        """주제 topic 의 data 중 ready(데이터)가 참인 것이 나올 때까지 받는다."""

        async def wait() -> object:
            while True:
                name, raw = await self.sub.recv_multipart()
                msg = json.loads(raw)
                if name == f"data.{topic}".encode() and ready(msg["data"]):
                    self.assertEqual((msg["type"], msg["topic"]), ("data", topic))
                    return msg["data"]

        return await asyncio.wait_for(wait(), 3)

    async def test_page_data(self):
        # 숫자 카드는 객체 하나, 시세 표는 구독 중인 종목마다 한 줄(구독 전에는 빈 목록)
        self.assertEqual(set(await self.data("summary")), {"구독 종목", "받은 시세", "잘못 온 시세", "교체 횟수"})
        self.assertEqual(await self.data("quotes"), [])
        self.assertEqual(await self.data("fills"), [])  # 거래 내역 메뉴: 주문이 이 프로그램에 없어 늘 빈 목록
        self.p.held = ["000001"]
        self.p.got = {"000001": 2}
        self.p.last["000001", "trade"] = [2, {"code": "000001", "price": 70000, "volume": 3, "exchange_time": "090001"}]
        rows = await self.data("quotes", lambda d: d)
        self.assertEqual(rows, [{"종목": "000001", "체결가": 70000, "수량": 3, "체결시각": "09:00:01",
                                 "매도1호가": "", "매도잔량": "", "매수1호가": "", "매수잔량": "", "체결수": 2, "호가수": 0}])
        summary = await self.data("summary", lambda d: d["구독 종목"] == 1)
        self.assertEqual((summary["받은 시세"], summary["잘못 온 시세"]), (2, 0))

    async def test_bad_commands_still_get_a_reply(self):
        # REP 는 답하지 않으면 다음 요청을 못 받는다. 모르는 명령과 깨진 JSON 뒤에도 명령이 통해야 한다
        self.assertFalse((await self.command(b'{"cmd": "reset"}'))["ok"])
        self.assertFalse((await self.command(b"not json"))["ok"])
        self.assertFalse((await self.command(b"[1]"))["ok"])
        self.assertTrue((await self.command(b'{"cmd": "stop"}'))["ok"])

    async def test_set_broker(self):
        # 키움만 받는다. 받으면 settings.toml 에 기록한다(진짜 파일을 건드리지 않게 기록 함수를 바꿔 끼운다)
        saved = []
        with mock.patch("mydaytrader.settings.save_broker", saved.append):
            self.assertEqual(await self.command(b'{"cmd": "set_broker", "args": {"broker": "kis"}}'),
                             {"ok": False, "message": "키움만 쓸 수 있어요"})
            self.assertFalse((await self.command(b'{"cmd": "set_broker"}'))["ok"])
            self.assertEqual(saved, [])
            self.assertTrue((await self.command(b'{"cmd": "set_broker", "args": {"broker": "kiwoom"}}'))["ok"])
            self.assertEqual(saved, ["kiwoom"])
        with mock.patch("mydaytrader.settings.save_broker", side_effect=OSError("읽기 전용")):  # 쓰지 못하면 대시보드도 기록하지 않게 ok: false
            self.assertFalse((await self.command(b'{"cmd": "set_broker", "args": {"broker": "kiwoom"}}'))["ok"])

    async def test_stopping_node_is_not_revived(self):
        self.p.state = "stopping"
        self.assertFalse((await self.command(b'{"cmd": "start"}'))["ok"])
        self.assertEqual(self.p.state, "stopping")
