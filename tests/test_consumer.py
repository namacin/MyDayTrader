"""가짜 게이트웨이(P)와 가짜 D(ROUTER)를 임시 ipc 폴더에 띄워 C의 구독·교체·시세 집계·상태·제어를 확인한다. 실서버 없이 돈다."""

import asyncio
import json
import logging
import shutil
import tempfile
import time
import unittest

import zmq
import zmq.asyncio

from myzeromq.protocol import decode, make

from mydaytrader.consumer import Consumer

ME = b"c.t"
CODES = ["000001", "000002", "000003", "000004"]


def setUpModule():
    logging.disable(logging.CRITICAL)  # 일부러 실패시키는 요청의 경고가 테스트 출력에 섞이지 않게


def tearDownModule():
    logging.disable(logging.NOTSET)


class DecodeTest(unittest.TestCase):
    def test_decode(self):
        msg = make("ctl", "d", {"cmd": "stop"}, re="r1")
        self.assertEqual(decode(json.dumps(msg).encode()), msg)
        for bad in (b"x", b"\xff", b"[]", b'{"v": 2, "type": "ctl", "id": "a", "body": {}}', b'{"v": 1, "type": "ctl", "id": "a"}'):
            self.assertIsNone(decode(bad))

    def test_bad_arguments(self):
        for bad in ("p", "d", "cli.x", "", "한글", "a" * 65):
            with self.assertRaises(ValueError):
                Consumer(bad)
        with self.assertRaises(ValueError):  # 종목이 count 보다 많아야 바꿀 종목이 있다
            Consumer("c.t", CODES, count=4)


class FlowTest(unittest.IsolatedAsyncioTestCase):
    """가짜 P는 게이트웨이처럼 subscribe·unsubscribe 에 답하고 구독표(subs)를 든다. 종목 999999 는 거절한다."""

    async def asyncSetUp(self):
        self.dir = tempfile.mkdtemp(prefix="mdt")
        self.ctx = zmq.asyncio.Context()
        self.p, self.d = self.ctx.socket(zmq.ROUTER), self.ctx.socket(zmq.ROUTER)
        self.p.bind(f"ipc://{self.dir}/p.ipc")
        self.d.bind(f"ipc://{self.dir}/d.ipc")
        self.subs: set[str] = set()
        self.gateway = asyncio.create_task(self.serve())
        self.c: Consumer | None = None

    async def start(self, codes=CODES, count=2, interval=0.05) -> None:
        self.c = Consumer("c.t", codes, count, interval, self.dir, 0.05)
        self.task = asyncio.create_task(self.c.run())

    async def asyncTearDown(self):
        self.c.stop()
        await self.task  # C가 예외로 죽었으면 여기서 드러난다
        self.gateway.cancel()
        self.ctx.destroy(linger=0)
        shutil.rmtree(self.dir)

    async def serve(self) -> None:
        while True:
            ident, raw = await self.p.recv_multipart()
            req = json.loads(raw)
            topic, code = req["body"]["topic"], req["body"]["params"]["code"]
            if code == "999999":
                reply = make("error", "p", {"code": "bad_params", "message": "no"}, re=req["id"])
            else:
                (self.subs.add if topic == "subscribe" else self.subs.discard)(code)
                reply = make("data", "p", {"topic": topic, "payload": {"code": code, "subscribers": 1}}, re=req["id"])
            await self.p.send_multipart([ident, json.dumps(reply | {"dst": "c.t"}).encode()])

    async def push(self, topic: str, payload, dst: str = "c.t") -> None:
        """P가 시세 하나를 밀어 준다(re 가 없는 data)."""
        await self.p.send_multipart([ME, json.dumps(make("data", "p", {"topic": topic, "payload": payload}) | {"dst": dst}).encode()])

    async def recv(self, kind: str, want=lambda msg: True) -> dict:
        """D에서 kind 종류이고 want 를 채우는 메시지가 올 때까지 받는다(3초 시한)."""

        async def loop() -> dict:
            while True:
                ident, raw = await self.d.recv_multipart()
                msg = json.loads(raw)
                self.assertEqual((ident, msg["src"]), (ME, "c.t"))
                if msg["type"] == kind and want(msg):
                    return msg

        return await asyncio.wait_for(loop(), 3)

    async def ctl(self, cmd) -> dict:
        sent = make("ctl", "d", {"cmd": cmd})
        await self.d.send_multipart([ME, json.dumps(sent).encode()])
        return (await self.recv("ack", lambda m: m["re"] == sent["id"]))["body"]

    async def until(self, cond) -> None:
        end = time.time() + 3
        while not cond():
            self.assertLess(time.time(), end, "시간 안에 조건이 채워지지 않았다")
            await asyncio.sleep(0.01)

    async def test_rotate_and_quotes(self):
        await self.start(interval=3600)  # 처음 둘을 구독한 채로 둔다
        await self.until(lambda: self.c.counters.get("rounds") == 1)
        self.assertEqual((self.c.held, self.subs), (["000001", "000002"], {"000001", "000002"}))
        # 구독한 종목의 시세는 세고, 구독하지 않은 종목·남 앞으로 된 시세는 "잘못 온 시세"다
        trade = {"code": "000001", "price": 70000, "volume": 1, "exchange_time": "090000"}
        for _ in range(3):
            await self.push("trade", trade)
        await self.push("orderbook", {"code": "000001", "asks": [[70100, 150], [70200, 9]], "bids": [[70000, 1234]]})
        await self.push("trade", {"code": "000004"})
        await self.push("trade", trade, dst="c.other")
        # 틀이 다른 것은 버리고 계속 돈다
        await self.p.send_multipart([ME, b"not json"])
        await self.push("trade", ["000001"])
        await self.push(["trade"], trade)
        await self.until(lambda: self.c.stray == 2 and self.c.counters.get("bad") == 3)
        self.assertEqual(self.c.got, {"000001": 4})
        self.assertEqual(self.c.quotes()[0], {
            "종목": "000001", "체결가": 70000, "수량": 1, "체결시각": "09:00:00",
            "매도1호가": 70100, "매도잔량": 150, "매수1호가": 70000, "매수잔량": 1234, "체결수": 3, "호가수": 1})
        lines = self.c._table().splitlines()
        self.assertEqual(lines[1].split(), ["000001", "70,000", "1", "09:00:00", "70,100(150)", "70,000(1,234)", "3", "1"])
        self.assertEqual(lines[2].split(), ["000002", "-", "-", "-", "-", "-", "0", "0"])  # 아직 받은 것이 없는 종목
        # 끝나면 구독 중인 종목을 모두 해지한다
        self.c.stop()
        await self.until(lambda: self.subs == set())

    async def test_rotation_keeps_gateway_in_sync(self):
        await self.start()
        await self.until(lambda: self.c.counters.get("rounds", 0) >= 6)  # 종목을 여러 번 바꾼 뒤에도
        await self.ctl("pause")  # 멈춘 뒤 견줘야 바뀌는 도중과 겹치지 않는다
        await self.until(lambda: len(self.c.held) == 2 and self.subs == set(self.c.held))

    async def test_failed_subscribe(self):
        await self.start(codes=["999999", "000001", "000002"], count=2, interval=3600)
        await self.until(lambda: self.c.counters.get("rounds") == 1)
        self.assertEqual((self.c.held, self.subs), ([], set()))  # 거절된 구독은 되돌리고, 그 주기에는 더 요청하지 않는다

    async def test_status_and_control(self):
        await self.start()
        body = (await self.recv("status"))["body"]
        self.assertEqual((body["role"], body["kind"], body["state"]), ("C", "daytrader", "running"))
        self.assertEqual(body["commands"], ["pause", "resume", "stop"])
        self.assertEqual(set(body["detail"]), {"held", "received", "stray"})
        ask = make("status_req", "d", {})
        await self.d.send_multipart([ME, json.dumps(ask).encode()])
        await self.recv("status", lambda m: m.get("re") == ask["id"])
        # 일시정지: 상태 보고는 계속되고 종목 교체만 멈춘다.
        self.assertEqual(await self.ctl("pause"), {"ok": True, "message": "", "state": "paused"})
        await self.recv("status", lambda m: m["body"]["state"] == "paused")
        await asyncio.sleep(0.1)  # 처리 중이던 한 바퀴가 끝나게
        rounds = self.c.counters["rounds"]
        await asyncio.sleep(0.2)
        self.assertEqual(self.c.counters["rounds"], rounds)
        self.assertEqual((await self.ctl("resume"))["state"], "running")
        await self.until(lambda: self.c.counters["rounds"] > rounds)
        # 모르는 명령, 문자열이 아닌 명령에도 답한다(ok=false).
        self.assertFalse((await self.ctl("nope"))["ok"])
        self.assertFalse((await self.ctl(["pause"]))["ok"])
        # 종료: ack 뒤에 프로세스가 끝나며 stopped 를 마지막으로 보고하고, 구독을 모두 해지한다.
        self.assertEqual((await self.ctl("stop"))["state"], "stopping")
        await self.recv("status", lambda m: m["body"]["state"] == "stopped")
        await asyncio.wait_for(asyncio.shield(self.task), 3)
        await self.until(lambda: self.subs == set())

    async def test_survives_without_p_and_d(self):
        self.gateway.cancel()
        self.p.close(0)
        self.d.close(0)
        await self.start()
        await self.until(lambda: self.c.counters.get("rounds", 0) >= 2)  # 구독에 실패해도 주기마다 다시 한다
        self.assertEqual(self.c.held, [])
        self.assertFalse(self.task.done())


if __name__ == "__main__":
    unittest.main()
