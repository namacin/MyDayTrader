"""MyOrganizer 모듈 규격의 프로그램 쪽: 상태와 페이지 데이터를 PUB 로 발행하고 start·stop·set_broker 명령을 REP 로 받는다.

규격은 MyOrganizer 저장소의 docs/module-guide.md 4.1절이다. 주소는 dashboard.toml 의 [link]에만 적는다.
MyZeroMQ 규격의 D 연결(consumer.py 의 d 소켓)과는 별개다. 이쪽은 대시보드가 프로세스를 띄우고 끄는 "모듈"로 붙기 위한 것이다.
"""

from myzeromq import pubrep

from mydaytrader import settings

# C의 state → 모듈 규격의 (state, 화면에 보일 한 줄 설명). 표에 없는 값(stopping 등)은 idle 로 보낸다.
STATES = {"running": ("running", "종목을 구독해 시세를 받고 있어요"), "paused": ("idle", "종목 교체를 멈췄어요")}
# 모듈 규격의 명령 → (C의 state, 응답 문구). 프로세스는 그대로 두고 종목 교체만 켜고 끈다(구독 중인 종목의 시세는 계속 온다).
COMMANDS = {"start": ("running", "종목 교체를 시작했어요"), "stop": ("paused", "종목 교체를 멈췄어요")}


def status(node) -> dict:
    """node(Consumer)의 현재 상태를 모듈 규격의 status 메시지로 만든다."""
    state, message = STATES.get(node.state, ("idle", node.state))
    metrics = {"구독 종목": len(node.held), "받은 시세": sum(node.got.values()), "잘못 온 시세": node.stray}
    return {"type": "status", "state": state, "message": message, "metrics": metrics}


def data(node) -> dict:
    """대시보드 페이지의 부품에 보낼 데이터. 반환: 주제 → 데이터(dashboard.toml 의 [[pages.parts]] topic 과 이름이 같아야 한다)."""
    return {
        # cards 부품: 객체 하나
        "summary": {"구독 종목": len(node.held), "받은 시세": sum(node.got.values()),
                    "잘못 온 시세": node.stray, "교체 횟수": node.counters.get("rounds", 0)},
        # table 부품: 객체의 목록. 첫 열(종목)이 줄의 이름이다
        "quotes": node.quotes(),
        # "포지션"·"거래 내역" 메뉴. 칸 이름은 MyScalpingTrader 의 enginelink.py 와 같다.
        # shortcut: 주문은 따로 도는 mytrader 가 DB(mytrader_주문계좌상태·mytrader_주문일지·mytrader_주문체결)에 써서 이 프로그램에는 없다. 늘 빈 값이라
        # 화면에 카드와 열 제목만 나온다(사용자 지시). 채우려면 여기서 그 DB 를 읽거나 mytrader 가 직접 발행한다
        "position_summary": {"보유 종목": 0, "평가 손익": 0, "실현 손익": 0},
        "positions": [], "orders": [], "order_log": [], "fills": [], "trades": [], "cancels": [],
    }


def handle(node, request) -> dict:
    """명령 하나를 적용하고 응답을 만든다. 모르는 명령·깨진 JSON 에도 반드시 응답한다(REP 는 답해야 다음을 받는다).

    request: pubrep.serve 가 JSON 으로 풀어 준 값. 깨진 JSON 이면 None 이다.
    """
    cmd = request.get("cmd") if isinstance(request, dict) else None
    if cmd == "set_broker":  # 대시보드 설정 화면의 "증권사" 구역(규격 2.5절). 노드의 상태와 상관없이 받는다(연결을 바꾸지 않는 기록이다)
        args = request.get("args")
        if not isinstance(args, dict) or args.get("broker") != "kiwoom":
            return {"ok": False, "message": "키움만 쓸 수 있어요"}
        try:
            settings.save_broker("kiwoom")
        except (OSError, ValueError) as error:  # 쓰기 실패, settings.toml 문법 오류, 손으로 적은 다른 [broker] 절
            return {"ok": False, "message": f"설정 파일에 기록하지 못했어요: {error}"}
        return {"ok": True, "message": "키움을 골랐어요"}
    if not isinstance(cmd, str) or cmd not in COMMANDS:
        return {"ok": False, "message": f"모르는 명령이에요: {cmd}"}
    if node.state not in STATES:  # 끝나는 중(stopping)인 노드를 다시 살리지 않는다
        return {"ok": False, "message": f"지금은 받을 수 없어요({node.state})"}
    node.state, message = COMMANDS[cmd]
    return {"ok": True, "message": message}


async def serve(node, link: dict, interval: float = 1.0) -> None:
    """link: dashboard.toml 의 [link](pub·control 주소). interval: 상태 발행 주기(초, 규격은 5초 이하).

    소켓을 다루는 일(남은 소켓 파일 지우고 bind, 주기 발행, 명령에 답한 뒤 바로 한 번 더 발행)은 myzeromq.pubrep.serve 가 한다.
    소켓을 node.ctx 로 만들어서 노드가 끝날 때 함께 닫힌다.
    """

    def messages() -> list[tuple[str, dict]]:
        # 첫 프레임이 될 주제와, 둘째 프레임이 될 규격 JSON
        topics = [(f"data.{topic}", {"type": "data", "topic": topic, "data": value}) for topic, value in data(node).items()]
        return [("status", status(node)), *topics]

    await pubrep.serve(node.ctx, link["pub"], link["control"], messages, lambda request: handle(node, request), interval)
