"""MyZeroMQ 통신 규격(버전 1)의 소비자 C. C가 지킬 내용은 docs/guide-c.md 에 있다.

게이트웨이(P, p.ipc)에 여러 종목을 구독하고, 일정 시간마다 가장 오래된 종목 하나를 해지하고 새 종목 하나를 구독한다.
받은 시세를 종목별로 세고 주기마다 표로 남긴다(MyGateway 의 확인용 샘플 C `mygateway-sample`과 같은 동작이다).
구독하지 않은 종목의 시세가 오면 "잘못 온 시세"로 센다. D(d.ipc)에 상태를 보고하며 D의 제어(pause·resume·stop)를 받는다.
P나 D가 꺼져 있어도 죽지 않고, 다시 뜨면 ZeroMQ 가 알아서 다시 붙는다.
"""

import argparse
import asyncio
import itertools
import json
import logging
import os
import random
import re
import signal
import time
import tomllib
import uuid
from pathlib import Path

import zmq
import zmq.asyncio

from mydaytrader import dashlink, settings

log = logging.getLogger(__name__)

VERSION = 1
REPLY_TIMEOUT = 10.0  # 요청의 답을 기다리는 시간(초). 게이트웨이는 증권사 응답을 최대 5초 기다리고 요청을 하나씩 처리한다
# 기본 종목 묶음(거래가 많아 장중에 시세가 자주 온다). 실행할 때마다 순서를 섞어 프로그램마다 다른 종목부터 구독한다.
CODES = ["005930", "000660", "035420", "005380", "000270", "051910", "035720", "068270", "105560", "055550", "006400", "012330"]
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
    link_interval = 1.0  # MyOrganizer 로 상태를 발행하는 주기(초)

    def __init__(
        self,
        node_id: str = "c.daytrader",
        codes: list[str] = CODES,
        count: int = 5,
        interval: float = 10.0,
        ipc_path: str | None = None,
        heartbeat: float = 1.0,
        kind: str = "daytrader",
        link: dict | None = None,
    ) -> None:
        """node_id: 다른 C와 겹치지 않는 id. codes: 돌려 가며 구독할 종목 묶음(count 보다 많아야 바꿀 종목이 있다).

        count: 동시에 구독할 종목 수. interval: 종목 하나를 바꾸는 주기(초). ipc_path: ipc 폴더(None 이면 ipc_dir 의 기본값).
        heartbeat: 상태 보고 주기(초). kind: D 화면에 보이는 종류 이름.
        link: dashboard.toml 의 [link]. 주면 MyOrganizer 모듈로도 붙는다(dashlink.py). 없으면 C로만 돈다.
        """
        if len(set(codes)) <= count:
            raise ValueError(f"종목이 {count}개보다 많아야 한다(지금 {len(set(codes))}개)")
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", node_id) or node_id in ("p", "d") or node_id.startswith("cli."):
            raise ValueError(f"쓸 수 없는 노드 id 다: {node_id!r}")
        self.id = node_id
        self.kind = kind
        self.link = link
        self.codes = codes
        self.count_max = count
        self.interval = interval
        self.heartbeat = heartbeat
        self.state = "running"
        self.counters: dict[str, int] = {}
        self.started = time.time()
        self.held: list[str] = []      # 구독 중인 종목(오래된 것부터). 구독 요청을 보내기 전에 넣고, 해지 응답을 받은 뒤에 뺀다
        self.got: dict[str, int] = {}  # 종목코드 → 받은 시세 수
        self.last: dict[tuple[str, str], list] = {}  # (종목코드, topic) → [받은 수, 마지막 payload]. 표(quotes)에 쓴다
        self.stray = 0                 # 잘못 온 시세 수: 구독하지 않은 종목이거나 받는 쪽(dst)이 내가 아니다. 0이어야 정상이다
        self._waiting: dict[str, asyncio.Future] = {}  # 요청 id → 그 답을 기다리는 Future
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
            "detail": {"held": self.held, "received": sum(self.got.values()), "stray": self.stray},
        }
        return await send(self.d, make("status", self.id, body, reply_to))

    async def _ask(self, topic: str, code: str) -> bool:
        """subscribe 또는 unsubscribe 요청 하나를 보내고 답을 기다린다. 반환: 성공(data 로 답이 옴) 여부."""
        if topic == "subscribe":
            self.held.append(code)  # 답보다 시세가 먼저 올 수도 있으므로 보내기 전에 넣는다
        req = make("data_req", self.id, {"topic": topic, "params": {"code": code}})
        future = self._waiting[req["id"]] = asyncio.get_running_loop().create_future()
        log.info("요청 %s %s", topic, code)
        reply = None
        sent = await send(self.p, req)  # False: P에 붙어 있지 않다(P가 떠 있지 않거나 ipc 폴더가 다르다)
        if sent:
            try:
                reply = await asyncio.wait_for(future, REPLY_TIMEOUT)
            except TimeoutError:
                pass
        del self._waiting[req["id"]]
        ok = reply is not None and reply["type"] == "data"
        if ok:
            payload = reply["body"].get("payload")
            log.info("응답 %s %s 구독자 %s명", topic, code, payload.get("subscribers") if isinstance(payload, dict) else None)
        else:
            why = f"{reply['body'].get('code')} {reply['body'].get('message')}" if reply else (
                f"{REPLY_TIMEOUT:.0f}초 안에 답이 없다" if sent else "게이트웨이에 붙지 못했다. 게이트웨이를 먼저 띄운다(ipc 폴더도 같아야 한다)")
            log.warning("실패 %s %s: %s", topic, code, why)
        # 구독이 실패했으면 넣은 것을 되돌리고, 해지는 성공했을 때만 뺀다(실패한 해지는 다음 주기에 다시 한다)
        if (topic == "subscribe" and not ok) or (topic == "unsubscribe" and ok):
            self.held.remove(code)
        return ok

    def quotes(self) -> list[dict]:
        """구독 중인 종목마다 마지막 체결과 가장 좋은 호가 한 줄씩(로그의 표와 대시보드의 표에 함께 쓴다).

        칸 이름은 토스 payload 기준이다(MyGateway README 의 표). 다른 증권사라 칸이 없으면 ""로 나온다.
        """
        def best(book: dict, side: str) -> tuple:
            try:
                price, quantity = book[side][0]  # asks 는 낮은 가격부터, bids 는 높은 가격부터라 첫 줄이 1호가다
                return (price, quantity) if isinstance(price, int) and isinstance(quantity, int) else ("", "")
            except (KeyError, IndexError, TypeError, ValueError):
                return "", ""

        rows = []
        for code in self.held:
            trades, trade = self.last.get((code, "trade"), (0, {}))
            books, book = self.last.get((code, "orderbook"), (0, {}))
            price, volume, at = trade.get("price"), trade.get("volume"), str(trade.get("exchange_time") or "")
            (ask, ask_left), (bid, bid_left) = best(book, "asks"), best(book, "bids")
            rows.append({
                "종목": code,  # 문자열이라 대시보드가 쉼표를 넣지 않는다
                "체결가": price if isinstance(price, int) else "", "수량": volume if isinstance(volume, int) else "",
                "체결시각": f"{at[:2]}:{at[2:4]}:{at[4:6]}" if len(at) == 6 else "",
                "매도1호가": ask, "매도잔량": ask_left, "매수1호가": bid, "매수잔량": bid_left,
                "체결수": trades, "호가수": books,
            })
        return rows

    def _table(self) -> str:
        """quotes() 를 로그에 찍을 글자 표로 만든다. 시세가 너무 잦아(종목당 초당 여러 건) 하나하나 찍지 않고 주기마다 모아 보여 준다."""
        def num(value) -> str:
            return f"{value:,}" if isinstance(value, int) else "-"

        def best(price, left) -> str:
            return f"{price:,}({left:,})" if isinstance(price, int) else "-"

        lines = ["  종목       체결가     수량  체결시각   매도1호가(잔량)   매수1호가(잔량)  체결수  호가수"]
        for r in self.quotes():
            lines.append(
                f"  {r['종목']:<6} {num(r['체결가']):>10} {num(r['수량']):>8}  {r['체결시각'] or '-':>8}"
                f" {best(r['매도1호가'], r['매도잔량']):>17} {best(r['매수1호가'], r['매수잔량']):>17} {r['체결수']:>7} {r['호가수']:>7}")
        return "\n".join(lines)

    async def _rotate(self) -> None:
        """count_max 개를 구독하고, 주기마다 가장 오래된 하나를 해지한 뒤 묶음의 다음 종목을 구독한다. 끝날 때 모두 해지한다."""
        pool = itertools.cycle(self.codes)
        try:
            while True:
                if self.state == "running":
                    if len(self.held) >= self.count_max:
                        await self._ask("unsubscribe", self.held[0])
                    # shortcut: 게이트웨이가 다시 뜨면 그쪽 구독표가 비는데 여기서는 모른다,
                    # 종목이 한 바퀴 바뀌면(count_max 주기) 저절로 맞는다. 바로 맞춰야 하면 P의 status 를 보고 다시 구독한다.
                    while len(self.held) < self.count_max:
                        if not await self._ask("subscribe", next(c for c in pool if c not in self.held)):
                            break
                    self.count("rounds")
                    log.info("구독 중 %s / 잘못 온 시세 %s\n%s", self.held, self.stray, self._table())
                await asyncio.sleep(self.interval)
        finally:
            # 답은 기다리지 않는다(받는 작업도 함께 끝나는 중이다). 못 보내도 게이트웨이가 시세를 보내다 실패하면 정리한다
            for code in self.held:
                await send(self.p, make("data_req", self.id, {"topic": "unsubscribe", "params": {"code": code}}))
            log.info("종료: 해지 요청 %s / 받은 시세 %s / 잘못 온 시세 %s", self.held, self.got, self.stray)

    async def _receive(self) -> None:
        """P가 보낸 것을 받는다: re 가 있으면 내 요청의 답, 없는 data 는 시세다."""
        while True:
            msg = decode(await self.p.recv())
            payload = msg["body"].get("payload") if msg else None
            topic = msg["body"].get("topic") if msg else None
            if msg is None:
                self.count("bad")
            elif "re" in msg:
                future = self._waiting.get(msg["re"]) if isinstance(msg["re"], str) else None
                if future and not future.done():  # 기다리다 포기한 요청의 늦은 답은 버린다
                    future.set_result(msg)
            elif msg["type"] != "data" or not isinstance(payload, dict) or not isinstance(topic, str):
                self.count("bad")  # 시세의 틀이 아니다: 버리고 계속 돈다
            elif payload.get("code") in self.held and msg.get("dst") == self.id:
                code = payload["code"]
                self.got[code] = self.got.get(code, 0) + 1
                self.last[code, topic] = [self.last.get((code, topic), [0])[0] + 1, payload]
            else:
                self.stray += 1
                log.warning("잘못 온 시세: 종목 %s, dst %s (구독 중 %s)", payload.get("code"), msg.get("dst"), self.held)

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
        coros = [self._stop.wait(), self._heartbeat(), self._control_loop(), self._rotate(), self._receive()]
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
    parser = argparse.ArgumentParser(prog="mydaytrader", description="MyZeroMQ 규격의 소비자 C. 게이트웨이에 종목을 구독해 시세를 받는다")
    parser.add_argument("--id", default="c.daytrader", help="노드 id(기본: c.daytrader). 동시에 띄우는 것끼리 달라야 한다")
    parser.add_argument("--codes", nargs="+", default=CODES, metavar="CODE", help="돌려 가며 구독할 종목코드 묶음")
    parser.add_argument("--count", type=int, default=5, help="동시에 구독할 종목 수(기본 5)")
    parser.add_argument("--interval", type=float, default=10.0, help="종목 하나를 바꾸는 주기(초, 기본 10)")
    parser.add_argument("--ipc-dir", help="ipc 소켓 폴더(기본: $MYZEROMQ_IPC_DIR 또는 /tmp/myzeromq-<uid>). 게이트웨이와 같아야 한다")
    parser.add_argument("--log-dir", type=Path, default=Path("runtime"), help="로그 폴더(기본: runtime). 파일 이름은 mydaytrader-<id>.log")
    parser.add_argument("--dashboard", metavar="FILE", help="MyOrganizer 등록 파일(dashboard.toml). 주면 그 [link] 주소로 상태·명령 소켓을 연다")
    parser.add_argument("--settings", metavar="FILE", type=Path, default=Path("settings.toml"), help="설정 파일(기본: settings.toml). [env_files] 절에 증권사 키 파일(broker, 없으면 ../.key_env)과 데이터베이스 설정 파일(sys, 없으면 .sys_env)의 위치를 적는다")
    opt = parser.parse_args(argv)

    opt.log_dir.mkdir(parents=True, exist_ok=True)
    log_file = opt.log_dir / f"mydaytrader-{Path(opt.id).name}.log"  # id 검사는 Consumer 가 한다. 그 전에 경로가 폴더 밖으로 나가지 않게 이름만 쓴다
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s",
                        handlers=[logging.StreamHandler(), logging.FileHandler(log_file, encoding="utf-8")])
    codes = random.sample(opt.codes, len(opt.codes))  # 프로그램마다 다른 종목부터 구독하게 섞는다

    try:
        conf = settings.load(opt.settings)  # 증권사 키(conf.env)와 데이터베이스 접속 정보(conf.database). 아직 쓰는 곳이 없다. 비밀값은 로그에 찍지 않는다
    except ValueError as error:
        print(f"시작하지 못했다: {error}")
        return 1

    link = None
    if opt.dashboard:
        try:
            link = tomllib.loads(Path(opt.dashboard).read_text(encoding="utf-8"))["link"]
        except (OSError, ValueError, KeyError) as error:  # 파일 없음, TOML 문법 오류, [link] 없음
            print(f"시작하지 못했다: {opt.dashboard} 를 읽지 못했다({error!r})")
            return 1

    async def go() -> None:
        node = Consumer(opt.id, codes, opt.count, opt.interval, opt.ipc_dir, link=link)  # 소켓이 이벤트 루프에 묶이므로 루프 안에서 만든다
        for sig in (signal.SIGINT, signal.SIGTERM):
            asyncio.get_running_loop().add_signal_handler(sig, node.stop)
        log.info("시작 %s: 종목 묶음 %s, 동시 %s개, %s초마다 교체, 로그 %s", opt.id, codes, opt.count, opt.interval, log_file)
        log.info("증권사 키 파일 %s%s", conf.broker_env_file, "" if conf.broker_env_file.exists() else " (파일이 없다)")
        db = conf.database
        log.info("데이터베이스 %s, 설정 파일 %s%s", "{user}@{host}:{port}/{name}".format(**db) if db else "설정 없음",
                 conf.sys_env_file, "" if conf.sys_env_file.exists() else " (파일이 없다)")
        await node.run()

    try:
        asyncio.run(go())
    except (RuntimeError, ValueError) as error:  # 예약된 id, 종목 수 부족, 남의 ipc 폴더 같은 시작 실패는 한 줄로 알린다
        print(f"시작하지 못했다: {error}")
        return 1
    return 0
