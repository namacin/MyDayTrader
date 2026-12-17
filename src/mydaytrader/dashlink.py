"""MyDashboard2 모듈 규격의 프로그램 쪽: 상태와 페이지 데이터를 PUB 로 발행하고 start·stop 명령을 REP 로 받는다.

규격은 MyDashboard2 저장소의 docs/module-guide.md 4.1절이다. 주소는 dashboard.toml 의 [link]에만 적는다.
MyZeroMQ 규격의 D 연결(consumer.py 의 d 소켓)과는 별개다. 이쪽은 대시보드가 프로세스를 띄우고 끄는 "모듈"로 붙기 위한 것이다.
"""

import asyncio
import json
import time

import zmq

# C의 state → 모듈 규격의 (state, 화면에 보일 한 줄 설명). 표에 없는 값(stopping 등)은 idle 로 보낸다.
STATES = {"running": ("running", "데이터를 요청하고 있어요"), "paused": ("idle", "요청을 멈췄어요")}
# 모듈 규격의 명령 → (C의 state, 응답 문구). 프로세스는 그대로 두고 하는 일만 켜고 끈다.
COMMANDS = {"start": ("running", "요청을 시작했어요"), "stop": ("paused", "요청을 멈췄어요")}


def status(node) -> dict:
    """node(Consumer)의 현재 상태를 모듈 규격의 status 메시지로 만든다."""
    state, message = STATES.get(node.state, ("idle", node.state))
    count = node.counters.get
    metrics = {"요청": count("sent", 0), "수신": count("received", 0), "오류": count("errors", 0) + count("timeout", 0)}
    return {"type": "status", "state": state, "message": message, "metrics": metrics}


def data(node) -> dict:
    """대시보드 페이지의 부품에 보낼 데이터. 반환: 주제 → 데이터(dashboard.toml 의 [[pages.parts]] topic 과 이름이 같아야 한다)."""
    count = node.counters.get
    # cards 부품: 객체 하나
    out = {"summary": {"보낸 요청": count("sent", 0), "받은 데이터": count("received", 0),
                       "오류 응답": count("errors", 0), "시간 초과": count("timeout", 0)}}
    if node.last:  # 아직 받은 것이 없으면 주제를 보내지 않는다(화면에 "아직 받은 데이터가 없어요"로 나온다)
        body, ts = node.last["body"], node.last.get("ts")
        # table 부품: 객체 하나면 이름-값 표로 나온다. payload 는 모양이 topic 마다 달라서 글자로 보낸다.
        out["last"] = {
            "topic": str(body.get("topic", "")),
            "seq": body.get("seq", ""),
            "P가 보낸 시각": time.strftime("%H:%M:%S", time.localtime(ts)) if isinstance(ts, (int, float)) else "",
            "내용": json.dumps(body.get("payload"), ensure_ascii=False),
        }
    return out


def handle(node, raw: bytes) -> dict:
    """명령 하나를 적용하고 응답을 만든다. 모르는 명령·깨진 JSON 에도 반드시 응답한다(REP 는 답해야 다음을 받는다)."""
    try:
        cmd = json.loads(raw).get("cmd")
    except (ValueError, AttributeError):
        cmd = None
    if not isinstance(cmd, str) or cmd not in COMMANDS:
        return {"ok": False, "message": f"모르는 명령이에요: {cmd}"}
    if node.state not in STATES:  # 끝나는 중(stopping)인 노드를 다시 살리지 않는다
        return {"ok": False, "message": f"지금은 받을 수 없어요({node.state})"}
    node.state, message = COMMANDS[cmd]
    return {"ok": True, "message": message}


async def serve(node, link: dict, interval: float = 1.0) -> None:
    """link: dashboard.toml 의 [link](pub·control 주소). interval: 상태 발행 주기(초, 규격은 5초 이하).

    소켓을 node.ctx 로 만들어서 노드가 끝날 때 함께 닫힌다.
    """
    pub = node.ctx.socket(zmq.PUB)
    pub.bind(link["pub"])
    rep = node.ctx.socket(zmq.REP)
    rep.bind(link["control"])

    async def publish() -> None:
        # 첫 프레임은 주제, 둘째 프레임이 규격 JSON
        await pub.send_multipart([b"status", json.dumps(status(node)).encode()])
        for topic, value in data(node).items():
            message = {"type": "data", "topic": topic, "data": value}
            await pub.send_multipart([f"data.{topic}".encode(), json.dumps(message).encode()])

    async def report() -> None:
        while True:
            await publish()
            await asyncio.sleep(interval)

    async def control() -> None:
        while True:
            reply = handle(node, await rep.recv())
            await rep.send(json.dumps(reply).encode())
            await publish()  # 바뀐 상태가 다음 주기를 기다리지 않고 화면에 보이게

    await asyncio.gather(report(), control())
