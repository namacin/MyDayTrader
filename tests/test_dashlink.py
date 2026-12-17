"""C를 대시보드 연결(dashlink)과 함께 띄우고, 대시보드 쪽 소켓(SUB·REQ)으로 상태와 명령을 확인한다."""

import asyncio
import json
import shutil
import tempfile
import unittest

import zmq
import zmq.asyncio

from mydaytrader.consumer import Consumer


class DashlinkTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.dir = tempfile.mkdtemp(prefix="mdt")
        link = {"pub": f"ipc://{self.dir}/pub.sock", "control": f"ipc://{self.dir}/control.sock"}
        self.p = Consumer("c.t", "time", 0.05, self.dir, 0.1, link=link)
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
        self.assertEqual(msg["type"], "status")
        self.assertEqual(set(msg["metrics"]), {"요청", "수신", "오류"})

        self.assertTrue((await self.command(b'{"cmd": "stop", "args": {}}'))["ok"])
        self.assertEqual(self.p.state, "paused")  # 프로세스는 남고 요청만 멈춘다
        await self.state("idle")

        self.assertTrue((await self.command(b'{"cmd": "start"}'))["ok"])
        await self.state("running")

    async def test_bad_commands_still_get_a_reply(self):
        # REP 는 답하지 않으면 다음 요청을 못 받는다. 모르는 명령과 깨진 JSON 뒤에도 명령이 통해야 한다
        self.assertFalse((await self.command(b'{"cmd": "reset"}'))["ok"])
        self.assertFalse((await self.command(b"not json"))["ok"])
        self.assertFalse((await self.command(b"[1]"))["ok"])
        self.assertTrue((await self.command(b'{"cmd": "stop"}'))["ok"])

    async def test_stopping_node_is_not_revived(self):
        self.p.state = "stopping"
        self.assertFalse((await self.command(b'{"cmd": "start"}'))["ok"])
        self.assertEqual(self.p.state, "stopping")
