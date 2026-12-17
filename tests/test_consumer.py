"""가짜 P·D(ROUTER)를 임시 ipc 폴더에 띄워 C의 데이터·상태·제어 흐름을 확인한다. 실서버 없이 돈다."""

import asyncio
import json
import shutil
import tempfile
import time
import unittest

import zmq
import zmq.asyncio

from mydaytrader.consumer import Consumer, decode, make

ME = b"c.t"


class DecodeTest(unittest.TestCase):
    def test_decode(self):
        msg = make("ctl", "d", {"cmd": "stop"}, "r1")
        self.assertEqual(decode(json.dumps(msg).encode()), msg)
        for bad in (b"x", b"\xff", b"[]", b'{"v": 2, "type": "ctl", "id": "a", "body": {}}', b'{"v": 1, "type": "ctl", "id": "a"}'):
            self.assertIsNone(decode(bad))

    def test_bad_id(self):
        for bad in ("p", "d", "cli.x", "", "한글", "a" * 65):
            with self.assertRaises(ValueError):
                Consumer(bad)


class FlowTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.dir = tempfile.mkdtemp(prefix="mdt")
        self.ctx = zmq.asyncio.Context()
        self.p, self.d = self.ctx.socket(zmq.ROUTER), self.ctx.socket(zmq.ROUTER)
        self.p.bind(f"ipc://{self.dir}/p.ipc")
        self.d.bind(f"ipc://{self.dir}/d.ipc")
        self.c = Consumer("c.t", "time", 0.05, self.dir, 0.05)
        self.task = asyncio.create_task(self.c.run())

    async def asyncTearDown(self):
        self.c.stop()
        await self.task  # C가 예외로 죽었으면 여기서 드러난다
        self.ctx.destroy(linger=0)
        shutil.rmtree(self.dir)

    async def recv(self, sock, kind: str, want=lambda msg: True) -> dict:
        """sock 에서 kind 종류이고 want 를 채우는 메시지가 올 때까지 받는다(3초 시한)."""

        async def loop() -> dict:
            while True:
                ident, raw = await sock.recv_multipart()
                msg = json.loads(raw)
                self.assertEqual((ident, msg["src"]), (ME, "c.t"))
                if msg["type"] == kind and want(msg):
                    return msg

        return await asyncio.wait_for(loop(), 3)

    async def to_c(self, sock, msg: dict) -> dict:
        await sock.send_multipart([ME, json.dumps(msg).encode()])
        return msg

    async def ctl(self, cmd) -> dict:
        sent = await self.to_c(self.d, make("ctl", "d", {"cmd": cmd}))
        return (await self.recv(self.d, "ack", lambda m: m["re"] == sent["id"]))["body"]

    async def until(self, cond) -> None:
        end = time.time() + 3
        while not cond():
            self.assertLess(time.time(), end, "시간 안에 조건이 채워지지 않았다")
            await asyncio.sleep(0.01)

    async def test_data(self):
        req = await self.recv(self.p, "data_req")
        self.assertEqual(req["body"], {"topic": "time", "params": {}})
        # 규격에 맞지 않는 메시지와 남의 답은 버리고 계속 돈다.
        await self.p.send_multipart([ME, b"not json"])
        await self.d.send_multipart([ME, b"not json"])
        await self.to_c(self.p, make("data", "p", {"payload": 1}, "no-such-request"))
        await self.to_c(self.p, make("data", "p", {"payload": 1}) | {"re": ["x"]})
        await self.until(lambda: self.c.counters.get("unmatched") == 2 and self.c.counters.get("bad") == 2)
        self.assertIsNone(self.c.last)
        data = await self.to_c(self.p, make("data", "p", {"topic": "time", "seq": 1, "payload": {"now": "x"}}, req["id"]))
        await self.until(lambda: self.c.last == data)
        # 모르는 code 의 error 도 실패로 센다.
        req = await self.recv(self.p, "data_req")
        await self.to_c(self.p, make("error", "p", {"code": "whatever"}, req["id"]))
        await self.until(lambda: self.c.counters.get("errors") == 1)

    async def test_status_and_control(self):
        body = (await self.recv(self.d, "status"))["body"]
        self.assertEqual((body["role"], body["kind"], body["state"]), ("C", "daytrader", "running"))
        self.assertEqual(body["commands"], ["pause", "resume", "stop"])
        ask = await self.to_c(self.d, make("status_req", "d", {}))
        await self.recv(self.d, "status", lambda m: m.get("re") == ask["id"])
        # 일시정지: 상태 보고는 계속되고 요청만 멈춘다.
        self.assertEqual(await self.ctl("pause"), {"ok": True, "message": "", "state": "paused"})
        await self.recv(self.d, "status", lambda m: m["body"]["state"] == "paused")
        sent = self.c.counters["sent"]
        await asyncio.sleep(0.2)
        self.assertEqual(self.c.counters["sent"], sent)
        self.assertEqual((await self.ctl("resume"))["state"], "running")
        await self.until(lambda: self.c.counters["sent"] > sent)
        # 모르는 명령, 문자열이 아닌 명령에도 답한다(ok=false).
        self.assertFalse((await self.ctl("nope"))["ok"])
        self.assertFalse((await self.ctl(["pause"]))["ok"])
        # 종료: ack 뒤에 프로세스가 끝나며 stopped 를 마지막으로 보고한다.
        self.assertEqual((await self.ctl("stop"))["state"], "stopping")
        await self.recv(self.d, "status", lambda m: m["body"]["state"] == "stopped")
        await asyncio.wait_for(asyncio.shield(self.task), 3)

    async def test_survives_without_p_and_d(self):
        self.p.close(0)
        self.d.close(0)
        await self.until(lambda: self.c.counters.get("dropped", 0) >= 2)
        self.assertFalse(self.task.done())


if __name__ == "__main__":
    unittest.main()
