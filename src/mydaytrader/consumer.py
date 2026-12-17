"""MyZeroMQ 통신 규격(버전 1)의 소비자 C. C가 지킬 내용은 docs/guide-c.md 에 있다.

P(p.ipc)에 데이터를 요청해 받고, D(d.ipc)에 상태를 보고하며 D의 제어(pause·resume·stop)를 받는다.
P나 D가 꺼져 있어도 죽지 않고, 다시 뜨면 ZeroMQ 가 알아서 다시 붙는다.
"""

import argparse
import asyncio
import json
import logging
import os
import re
import signal
import time
import tomllib
import uuid
from pathlib import Path

import zmq
import zmq.asyncio

from mydaytrader import dashlink

log = logging.getLogger(__name__)

VERSION = 1
REPLY_TIMEOUT = 3.0  # 요청 뒤 이 시간(초) 안에 답이 없으면 실패(timeout)로 센다. 규격에 재전송은 없다.
STATES = {"pause": "paused", "resume": "running", "stop": "stopping"}  # 표준 제어 명령 → 바뀌는 상태


def ipc_dir(path: str | None = None) -> Path:
    """ipc 소켓 파일을 두는 폴더를 돌려준다. P·D와 같은 폴더여야 한다.

    path: 폴더를 직접 지정. None 이면 환경변수 MYZEROMQ_IPC_DIR, 그것도 없으면 /tmp/myzeromq-<uid>.
    """
    chosen = path or os.environ.get("MYZEROMQ_IPC_DIR")
    folder = Path(chosen or f"/tmp/myzeromq-{os.getuid()}")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    # /tmp 는 누구나 쓸 수 있어서, 남이 먼저 만들어 둔 폴더면 제어 명령을 가로챌 수 있다.
    if not chosen and folder.stat().st_uid != os.getuid():
        raise RuntimeError(f"다른 사용자가 만든 폴더다: {folder}")
    return folder


def make(kind: str, src: str, body: dict, reply_to: str | None = None) -> dict:
    """메시지 하나를 만든다. kind: 메시지 종류. src: 내 노드 id. reply_to: 답하는 요청의 id(`re` 필드)."""
    msg = {"v": VERSION, "type": kind, "id": uuid.uuid4().hex, "src": src, "ts": time.time(), "body": body}
    if reply_to:
        msg["re"] = reply_to
    return msg


def decode(raw: bytes) -> dict | None:
    """받은 프레임을 메시지로 바꾼다. 규격에 맞지 않으면 None(받은 쪽은 버리고 계속 돈다)."""
    try:
        msg = json.loads(raw)
    except ValueError:  # JSON 오류와 UTF-8 오류 둘 다 ValueError 다
        return None
    ok = (
        isinstance(msg, dict)
        and msg.get("v") == VERSION
        and isinstance(msg.get("type"), str)
        and isinstance(msg.get("id"), str)
        and isinstance(msg.get("body"), dict)
    )
    return msg if ok else None


async def send(sock: zmq.asyncio.Socket, msg: dict) -> bool:
    """기다리지 않고 보낸다. 상대가 꺼져 있어 못 보내면 False(그 메시지는 버린다)."""
    try:
        # flags 는 키워드로 줘야 zmq.asyncio 가 "기다리지 않음"으로 알아본다.
        await sock.send(json.dumps(msg, ensure_ascii=False).encode(), flags=zmq.NOBLOCK)
        return True
    except zmq.ZMQError:
        return False


class Consumer:
    """소비자 노드 하나. run() 이 stop 명령이나 stop() 호출까지 돈다."""

    commands = list(STATES)  # status 에 실어 보내는, 이 노드가 받는 명령 목록
    link_interval = 1.0  # MyDashboard2 로 상태를 발행하는 주기(초)

    def __init__(
        self,
        node_id: str = "c.daytrader",
        topic: str = "time",
        interval: float = 1.0,
        ipc_path: str | None = None,
        heartbeat: float = 1.0,
        kind: str = "daytrader",
        link: dict | None = None,
    ) -> None:
        """node_id: 다른 C와 겹치지 않는 id. topic: P에 요청할 데이터 이름(P가 정한다).

        interval: 요청 주기(초). ipc_path: ipc 폴더(None 이면 ipc_dir 의 기본값).
        heartbeat: 상태 보고 주기(초). kind: D 화면에 보이는 종류 이름.
        link: dashboard.toml 의 [link]. 주면 MyDashboard2 모듈로도 붙는다(dashlink.py). 없으면 C로만 돈다.
        """
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", node_id) or node_id in ("p", "d") or node_id.startswith("cli."):
            raise ValueError(f"쓸 수 없는 노드 id 다: {node_id!r}")
        self.id = node_id
        self.kind = kind
        self.link = link
        self.topic = topic
        self.interval = interval
        self.heartbeat = heartbeat
        self.state = "running"
        self.counters: dict[str, int] = {}
        self.started = time.time()
        self.last: dict | None = None  # 마지막으로 받은 data 메시지
        self.pending: dict[str, float] = {}  # 답을 기다리는 요청 id → 보낸 시각
        self.ctx = zmq.asyncio.Context()
        folder = ipc_dir(ipc_path)
        self.p = self._dealer(f"ipc://{folder}/p.ipc")
        self.d = self._dealer(f"ipc://{folder}/d.ipc")
        self._stop = asyncio.Event()

    def _dealer(self, address: str) -> zmq.asyncio.Socket:
        sock = self.ctx.socket(zmq.DEALER)
        sock.setsockopt(zmq.IDENTITY, self.id.encode())  # P와 D는 src 가 아니라 이 값으로 나를 알아본다
        # 상대가 꺼져 있는 동안 메시지를 쌓아 두지 않는다(켜지는 순간 묵은 요청이 쏟아지는 것을 막는다).
        sock.setsockopt(zmq.IMMEDIATE, 1)
        sock.setsockopt(zmq.LINGER, 200)
        sock.connect(address)
        return sock

    def count(self, name: str) -> None:
        self.counters[name] = self.counters.get(name, 0) + 1

    def stop(self) -> None:
        """노드를 끝낸다(신호 처리기와 테스트에서 부른다)."""
        self._stop.set()

    async def send_status(self, reply_to: str | None = None) -> bool:
        """현재 상태를 D로 보낸다. reply_to: status_req 에 답할 때 그 요청의 id."""
        body = {
            "role": "C",
            "kind": self.kind,
            "state": self.state,
            "pid": os.getpid(),
            "started": self.started,
            "heartbeat": self.heartbeat,
            "commands": self.commands,
            "counters": self.counters,
            "detail": {"topic": self.topic, "interval": self.interval},
        }
        return await send(self.d, make("status", self.id, body, reply_to))

    async def _request_loop(self) -> None:
        while True:
            now = time.time()
            for rid in [r for r, sent in self.pending.items() if now - sent > REPLY_TIMEOUT]:
                del self.pending[rid]
                self.count("timeout")
            if self.state == "running":
                msg = make("data_req", self.id, {"topic": self.topic, "params": {}})
                if await send(self.p, msg):
                    self.pending[msg["id"]] = now
                    self.count("sent")
                else:
                    self.count("dropped")  # P가 꺼져 있어 보내지 못했다. 다음 주기에 다시 요청한다.
            await asyncio.sleep(self.interval)

    async def _receive_loop(self) -> None:
        while True:
            msg = decode(await self.p.recv())
            if msg is None or msg["type"] not in ("data", "error"):
                self.count("bad")
            elif not isinstance(msg.get("re"), str) or self.pending.pop(msg["re"], None) is None:
                self.count("unmatched")  # 내가 보낸 요청의 답이 아니다(또는 시간 초과 뒤에 왔다): 버린다
            elif msg["type"] == "data":
                self.count("received")
                self.last = msg
                log.info("%s data seq=%s %s", self.id, msg["body"].get("seq"), msg["body"].get("payload"))
            else:  # error: 모르는 code 도 실패로 처리한다
                self.count("errors")
                log.info("%s error %s", self.id, msg["body"].get("code"))

    async def _heartbeat(self) -> None:
        while True:
            sent = await self.send_status()
            # D가 아직 안 붙었으면 주기를 다 기다리지 않고 곧 다시 시도한다.
            await asyncio.sleep(self.heartbeat if sent else min(self.heartbeat, 0.2))

    async def _control_loop(self) -> None:
        """D가 보내는 status_req 와 ctl 을 받는다."""
        while True:
            msg = decode(await self.d.recv())
            if msg is None:
                self.count("bad")
            elif msg["type"] == "status_req":
                await self.send_status(msg["id"])
            elif msg["type"] == "ctl":
                cmd = msg["body"].get("cmd")
                new = STATES.get(cmd) if isinstance(cmd, str) else None
                self.state = new or self.state
                log.info("%s ctl %s -> %s", self.id, cmd, self.state if new else "unknown cmd")
                # 모르는 명령에도 반드시 답한다(답이 없으면 D가 2초 뒤 timeout 으로 처리한다).
                ack = {"ok": bool(new), "message": "" if new else f"unknown cmd: {cmd}", "state": self.state}
                await send(self.d, make("ack", self.id, ack, msg["id"]))
                await self.send_status()  # 바뀐 상태가 다음 주기를 기다리지 않고 D에 보이게
                if self.state == "stopping":
                    self._stop.set()

    async def run(self) -> None:
        """정지 신호(stop 명령, stop() 호출)가 올 때까지 돈다. 작업이 예외로 죽으면 그 예외를 다시 던진다."""
        coros = [self._stop.wait(), self._heartbeat(), self._control_loop(), self._request_loop(), self._receive_loop()]
        if self.link:
            coros.append(dashlink.serve(self, self.link, self.link_interval))
        tasks = [asyncio.create_task(c) for c in coros]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            for task in done:
                task.result()  # 조용히 반쯤 죽은 채 도는 것을 막는다
        finally:
            for task in tasks:
                task.cancel()
            self.state = "stopped"
            await self.send_status()  # D가 시간 초과를 기다리지 않고 종료를 알게 마지막으로 보고한다
            self.ctx.destroy(linger=200)


def main(argv: list[str] | None = None) -> int:
    """argv: 명령줄 인자(None 이면 sys.argv). 반환: 종료 코드."""
    parser = argparse.ArgumentParser(prog="mydaytrader", description="MyZeroMQ 규격의 소비자 C")
    parser.add_argument("--id", default="c.daytrader", help="노드 id(다른 C와 겹치면 안 된다)")
    parser.add_argument("--topic", default="time", help="P에 요청할 데이터 이름")
    parser.add_argument("--interval", type=float, default=1.0, help="요청 주기(초)")
    parser.add_argument("--ipc-dir", help="ipc 소켓 폴더(기본: $MYZEROMQ_IPC_DIR 또는 /tmp/myzeromq-<uid>)")
    parser.add_argument("--dashboard", metavar="FILE", help="MyDashboard2 등록 파일(dashboard.toml). 주면 그 [link] 주소로 상태·명령 소켓을 연다")
    opt = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")

    link = None
    if opt.dashboard:
        try:
            link = tomllib.loads(Path(opt.dashboard).read_text(encoding="utf-8"))["link"]
        except (OSError, ValueError, KeyError) as error:  # 파일 없음, TOML 문법 오류, [link] 없음
            print(f"시작하지 못했다: {opt.dashboard} 를 읽지 못했다({error!r})")
            return 1

    async def go() -> None:
        node = Consumer(opt.id, opt.topic, opt.interval, opt.ipc_dir, link=link)  # 소켓이 이벤트 루프에 묶이므로 루프 안에서 만든다
        for sig in (signal.SIGINT, signal.SIGTERM):
            asyncio.get_running_loop().add_signal_handler(sig, node.stop)
        await node.run()

    try:
        asyncio.run(go())
    except (RuntimeError, ValueError) as error:  # 예약된 id, 남의 ipc 폴더 같은 시작 실패는 한 줄로 알린다
        print(f"시작하지 못했다: {error}")
        return 1
    return 0
