"""하루 자동매매(mytrader 명령). 계좌별 DB 잠금과 주문 장부 안에서만 주문을 전송한다.

장중 판단과 주문(TradingDay)은 trading/day.py에 있다. 이 모듈은 인자 해석(main),
접속·잠금·장부 준비(execute)를 맡는다. 주문 시간 검사(TradingRest)는 broker.py 에 있다.
MyTrader 의 trading/app.py 를 옮겼다. 그쪽의 웹 대시보드는 옮기지 않았다.
"""

import argparse
import asyncio
import atexit
from contextlib import suppress
import logging
import queue
import sys
import threading
import time
from datetime import date, datetime
from decimal import Decimal
from logging.handlers import QueueHandler
import os
from pathlib import Path

import httpx
from mybrokers.websocketclient import WebSocketClientError
from mydb import LockTimeout

from ..broker import connect, credential_prefix, kiwoom_environment
from ..db import DbError as DatabaseError, database, db_error_summary
from .order_management import OrderManager, trade_logger
from .order_store import OrderStore
from ..strategy.regime_cross_strategy import STOP_LOSS_RATIO, TRAILING_STOP_RATIO
from ..settings import SETTINGS, load_dotenv
from ..time_utils import ENTRY_END, KST, MARKET_CLOSE, MARKET_OPEN, ENTRY_START, xkrx_calendar
from .account import TradingAccount
from .budget import MAX_TRADING_STOCKS
from .preparation import SELECT_DIR
from .schedule import PREPARATION_START, run_day
from .day import SHOW_CHOICES, TradingDay


# 미해결 주문을 다시 TR 대조하는 간격(초). tick이 이 간격으로 check_pending_orders를 실행한다.
RECONCILE_RETRY_SECONDS = 30
# 주문 대조 TR(kt00007+kt00009 전체 페이지) 1회의 제한시간(초). 모의서버는 페이지마다 1초를 기다린다.
RECONCILE_FETCH_TIMEOUT = 30
# 매매 로그 파일 폴더. runtime/은 .gitignore 대상이라 커밋되지 않는다(realtime 명령의 runtime/realtime/과 같은 방식).
# 장부 연결(계좌 잠금을 쥔 DB 세션) 유지 값. 프로그램이 어떻게 죽어도(강제 종료·정전·공유기가 유휴 연결을 잊음)
# 서버가 LEDGER_IDLE_SECONDS 뒤 세션을 끊어 잠금을 풀게 하고, 살아 있는 동안은 LEDGER_PING_SECONDS마다 질의를 보내
# 끊기지 않게 한다. 2026-12-08에 67분 쉰 세션이 서버에 남아 재시작이 막혔다. 핑 간격은 유휴 제한보다 충분히 짧아야 한다.
LEDGER_IDLE_SECONDS = 300
LEDGER_PING_SECONDS = 60
LEDGER_QUIT_TIMEOUT = 5  # 종료 때 QUIT 전송을 기다리는 최대 초. 통신이 죽어 있으면 로컬에서만 닫는다

LOG_DIR = Path("runtime") / "mytrader"
# 텔레그램으로 보내는 매매 줄의 머리말. 주문·취소·체결, 체결 뒤 그 종목 보유([보유]), 주기적인 계좌 전체([계좌])다.
# 근거 줄([주문근거]·[취소근거])은 길고, [체결통보]·[잔고]는 [체결]·[보유]와 겹쳐 보내지 않는다.
TELEGRAM_TAGS = ("[주문요청]", "[주문결과]", "[취소요청]", "[취소결과]", "[외부취소요청]", "[외부취소결과]",
                 "[체결]", "[보유]", "[계좌]")
# 한 메시지에 묶는 글자 수 한도(텔레그램 한도 4096자보다 작게)와 메시지 사이 대기(초, 같은 대화방 초당 1건 권장).
TELEGRAM_BATCH_CHARS = 3500
TELEGRAM_PAUSE_SECONDS = 1
# 텔레그램 명령 수신(getUpdates 롱폴링)에서 서버가 새 메시지를 기다려 주는 시간(초).
TELEGRAM_POLL_SECONDS = 25

logger = logging.getLogger(__name__)


def log_to_file(path):
    """매매 로그(주문·체결·계좌 줄)와 경고·오류 로그를 path 파일에도 남긴다. 붙인 핸들러를 돌려준다.

    mytrader --no-log를 주지 않으면 부른다(기본은 저장). 파일에는 --show와 관계없이 남긴다.
    같은 날 다시 실행하면 같은 파일 뒤에 이어 쓴다. 계좌번호는 줄 내용에 넣지 않는다.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = logging.FileHandler(path, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logging.getLogger().addHandler(handler)  # 다른 모듈의 WARNING 이상 경고·오류
    trade_logger.addHandler(handler)  # 매매 줄(INFO)
    trade_logger.setLevel(logging.INFO)
    # 루트로 올리면 루트의 콘솔 핸들러가 같은 줄을 화면에 한 번 더 찍고, 이 파일에도 두 번 남는다.
    trade_logger.propagate = False
    return handler


def telegram_settings(*, load_env=load_dotenv):
    """증권사 키 파일의 TELEGRAM_BOT_TOKEN·TELEGRAM_CHAT_ID를 (토큰, 대화방) 으로 돌려준다. 둘 다 비우면 None(알림 끔).

    하나만 있으면 설정 실수이므로 조용히 끄지 않고 ValueError로 알린다.
    """
    load_env()
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token and not chat_id:
        return None
    if not (token and chat_id):
        raise ValueError("TELEGRAM_BOT_TOKEN과 TELEGRAM_CHAT_ID는 둘 다 설정하거나 둘 다 비워야 합니다.")
    return token, chat_id


def send_telegram(token, chat_id, text):
    """텔레그램 봇 API로 메시지 1건을 보낸다(동기 호출이라 전송 스레드에서만 부른다). 실패하면 예외."""
    httpx.post(f"https://api.telegram.org/bot{token}/sendMessage",
               json={"chat_id": chat_id, "text": text}, timeout=10).raise_for_status()


def telegram_worker(records, send, pause):
    """큐에 쌓인 매매 줄을 한 메시지로 묶어 send(text)로 보낸다. 큐에서 None을 받으면 남은 줄을 보내고 끝낸다.

    같이 찍힌 줄([계좌] 여러 줄 등)을 한 메시지로 묶어 텔레그램 전송 횟수 제한에 걸리지 않게 한다.
    전송 실패는 매매를 멈추지 않도록 경고만 남긴다. 예외 문구에는 토큰이 든 주소가 있어 종류만 적는다.
    """
    done = False
    while not done:
        batch = [records.get()]
        try:
            while batch[-1] is not None and sum(len(r.getMessage()) for r in batch) < TELEGRAM_BATCH_CHARS:
                batch.append(records.get_nowait())
        except queue.Empty:
            pass
        done = batch[-1] is None
        text = "\n".join(record.getMessage() for record in batch if record is not None)
        if text:
            try:
                send(text)
            except Exception as error:
                logger.warning("텔레그램 알림 전송 실패 (%s)", type(error).__name__)
            time.sleep(pause)


def log_to_telegram(token, chat_id, *, send=send_telegram, pause=TELEGRAM_PAUSE_SECONDS):
    """매매 줄 중 TELEGRAM_TAGS로 시작하는 줄을 텔레그램으로도 보낸다. 끝낼 때 부를 함수를 돌려준다.

    HTTP 전송이 매매 루프(asyncio)를 막지 않도록 줄은 큐에만 넣고 별도 스레드가 보낸다.
    --show·--no-log와 관계없이 보낸다. 돌려준 함수는 남은 줄을 보낼 때까지 최대 15초 기다린다.
    """
    records = queue.SimpleQueue()
    handler = QueueHandler(records)
    handler.addFilter(lambda record: record.getMessage().startswith(TELEGRAM_TAGS))
    trade_logger.addHandler(handler)
    trade_logger.setLevel(logging.INFO)
    trade_logger.propagate = False  # log_to_file과 같은 이유(루트 콘솔 핸들러의 중복 출력 방지)
    thread = threading.Thread(target=telegram_worker, daemon=True,
                              args=(records, lambda text: send(token, chat_id, text), pause))
    thread.start()

    def stop():
        trade_logger.removeHandler(handler)
        records.put(None)
        thread.join(15)
    return stop


async def telegram_commands(token, chat_id, replies, *, client=None, sleep=asyncio.sleep):
    """텔레그램 대화방에서 받은 글자가 replies의 키('계좌'·'현황')와 같으면 replies[키]()의 결과를 답장한다.

    매매 루프와 같은 asyncio 루프의 태스크로 돈다(스레드가 아니라 장부를 읽는 중에 값이 바뀌지 않는다).
    getUpdates 롱폴링이라 기다리는 동안 매매 루프를 막지 않는다. 취소(cancel)될 때까지 끝나지 않는다.
    - 설정한 대화방(chat_id)이 아닌 곳에서 온 메시지는 무시한다(다른 사람이 봇에게 말을 걸어도 계좌를 알려 주지 않는다).
    - 시작 전에 쌓인 메시지는 답하지 않는다(첫 조회는 offset=-1로 마지막 1건만 받아 버린다).
    - 수신·답장 실패는 경고만 남기고 5초 뒤 다시 시도한다. 예외 문구에는 토큰이 든 주소가 있어 종류만 적는다.
    shortcut: 한 봇의 getUpdates는 한 프로그램만 쓸 수 있다(둘이 쓰면 409). 모의·실전을 동시에 돌리려면 봇을 따로 만든다.
    """
    url = f"https://api.telegram.org/bot{token}/"
    offset, wait = -1, 0
    async with client or httpx.AsyncClient(timeout=TELEGRAM_POLL_SECONDS + 10) as http:
        while True:
            try:
                response = await http.get(url + "getUpdates", params={"offset": offset, "timeout": wait})
                response.raise_for_status()
                for update in response.json()["result"]:
                    # 답장이 실패해도 같은 메시지를 다시 받지 않도록 먼저 넘긴다.
                    offset = update["update_id"] + 1
                    message = update.get("message") or {}
                    reply = replies.get((message.get("text") or "").strip())
                    if wait and reply and str((message.get("chat") or {}).get("id")) == chat_id:
                        (await http.post(url + "sendMessage",
                                         json={"chat_id": chat_id, "text": reply()})).raise_for_status()
                if not wait:
                    offset, wait = max(offset, 0), TELEGRAM_POLL_SECONDS
            except Exception as error:
                logger.warning("텔레그램 명령 처리 실패 (%s)", type(error).__name__)
                await sleep(5)


def previous_session(day):
    """XKRX 달력으로 휴장일을 제외한다. 현장 개장 여부는 실시간 0s로 추가 확인한다."""
    calendar = xkrx_calendar(start=day.replace(year=day.year - 1, day=1),
                             end=day.replace(year=day.year + 1, day=1))
    if not calendar.is_session(day.isoformat()):
        return None
    return calendar.previous_session(day.isoformat()).date()


async def open_ledger_connection(db, account, *, wait):
    """주문 장부용 전용 DB 연결(MyDB Connection)을 열고 계좌 잠금을 얻는다. 잠금을 못 얻으면 연결을 닫는다.

    잠금은 연결(세션)이 끊기면 서버가 풀어 준다. 시작할 때(wait=0)는 다른 프로그램이
    실행 중인지 바로 판단한다. 장애 복구 재연결(wait>0)은 서버가 끊긴 이전 세션을
    정리할 시간을 기다린다. 이전 세션이 서버에 남아 있으면 잠금을 얻지 못해 실패한다.
    잠금 이름은 MyTrader 와 같다("mytrader-<계좌>"). 같은 계좌로 두 프로그램이 함께 주문하지 못한다.
    """
    connection = await db.connect()
    try:
        try:
            await connection.lock("mytrader-" + account, wait=wait)
        except LockTimeout:
            raise RuntimeError("같은 계좌의 자동매매 프로그램이 실행 중입니다") from None
        # 이 세션만 유휴 제한을 줄인다. 주인이 사라진 세션을 서버가 스스로 정리해 잠금이 남지 않는다.
        await connection.execute(f"SET SESSION wait_timeout={LEDGER_IDLE_SECONDS}")  # 상수라 SQL 에 그대로 넣는다
        await connection.rollback()
    except BaseException:
        await connection.close()
        raise
    return connection


async def keep_ledger_alive(manager, *, sleep=asyncio.sleep):
    """LEDGER_PING_SECONDS마다 장부 연결에 질의를 보낸다. execute가 백그라운드 태스크로 돌린다.

    하루 일정(run_day) 안에 두지 않은 이유: 장전 준비처럼 한 단계가 몇 분 걸려도 핑이 밀리지 않아야 한다.
    실패하면 OrderManager가 저장 실패와 같은 상태로 표시하고, 다음 장중 주기의 recover_storage가 재연결한다.
    """
    while True:
        await sleep(LEDGER_PING_SECONDS)
        try:
            await manager.ping_storage()
        except Exception as error:
            logger.warning("장부 DB 연결 확인 실패 (%s). 다음 주기에 재연결합니다", db_error_summary(error))


async def close_ledger_connection(connection):
    """종료할 때 연결을 닫아 계좌 잠금을 바로 푼다. 통신이 죽어 있으면 LEDGER_QUIT_TIMEOUT 초만 기다리고 넘어간다."""
    with suppress(Exception, asyncio.TimeoutError):
        async with asyncio.timeout(LEDGER_QUIT_TIMEOUT):
            await connection.close()


def max_trading_stocks(settings=SETTINGS) -> int:
    """settings.toml의 trading.max_stocks(한 번에 매매할 종목 수). 없거나 비어 있으면 기본값 5.

    구독 종목 수, 동시 보유·미체결 한도, 종목당 예산(시작 주문가능금액의 1/N)이 이 값을 따른다.
    settings는 {"섹션.항목": 문자열 값}이다. 테스트는 직접 만든 값을 넘겨 실제 settings.toml과 무관하게 돈다.
    """
    raw = settings.get("trading.max_stocks", "").strip()
    if not raw:
        return MAX_TRADING_STOCKS
    if not (raw.isascii() and raw.isdigit()) or int(raw) < 1:
        raise ValueError("trading.max_stocks는 1 이상의 정수여야 합니다.")
    return int(raw)



def account_report_minutes(settings=SETTINGS) -> int:
    """settings.toml의 trading.account_report_minutes([계좌] 전체 내역을 남기는 간격, 분). 없거나 비어 있으면 1.

    화면·로그 파일·텔레그램의 [계좌] 줄이 모두 이 간격을 따른다(같은 줄이다).
    """
    raw = settings.get("trading.account_report_minutes", "").strip()
    if not raw:
        return 1
    if not (raw.isascii() and raw.isdigit()) or int(raw) < 1:
        raise ValueError("ACCOUNT_REPORT_MINUTES는 1 이상의 정수여야 합니다.")
    return int(raw)


# 수수료율 기본값(매수·매도 같은 비율, 모의·실전 구분 없음). 키움 HTS·API 0.015%.
FEE_RATIO_DEFAULT = "0.00015"
# 매도 세율 기본값: 증권거래세 + 농어촌특별세 0.20%(2026-01-01부터 코스피·코스닥 동일).
SELL_TAX_RATIO_DEFAULT = "0.002"


def cost_ratios(settings=SETTINGS) -> tuple[float, float]:
    """settings.toml의 (매수·매도 수수료율, 매도 세율). 비율로 적는다(0.00015 = 0.015%).

    수수료율은 trading.fee_ratio(모의·실전 공통), 세율은 trading.sell_tax_ratio다.
    없거나 비어 있으면 기본값(수수료율 0.00015, 세율 0.002). 0 이상 1 미만이 아니면 ValueError.
    손절·트레일링·익절의 본전가(break_even_price)와 종료 주문의 추정 비용(주문결과_보기 실현손익)에 쓴다.
    """
    result = []
    for key, default in (("trading.fee_ratio", FEE_RATIO_DEFAULT), ("trading.sell_tax_ratio", SELL_TAX_RATIO_DEFAULT)):
        raw = settings.get(key, "").strip() or default
        try:
            value = float(raw)
        except ValueError:
            value = -1  # 숫자가 아니면 아래 범위 검사에서 같은 메시지로 멈춘다
        if not 0 <= value < 1:  # NaN도 여기서 걸린다
            raise ValueError(f"{key}는 0 이상 1 미만의 숫자여야 합니다(예: 0.00015 = 0.015%).")
        result.append(value)
    return tuple(result)


async def execute(args):
    """하루 매매: 08:01까지 기다렸다가 접속·계좌 잠금·장부를 준비하고 run_day를 돈다. 마감 대조가 끝나면 돌아온다."""
    # 설정 오류는 08:01까지 기다리기 전에 바로 알린다(main이 ValueError를 한 줄 메시지로 끝낸다).
    trading_stocks = max_trading_stocks()
    report_minutes = account_report_minutes()
    fee_ratio, tax_ratio = cost_ratios()
    telegram = telegram_settings()
    if telegram:
        # 어떤 경로로 끝나든(정상 종료·오류·sys.exit) 프로그램이 끝날 때 남은 알림을 보내고 스레드를 멈춘다.
        atexit.register(log_to_telegram(*telegram))
    # 파일 저장이 기본이다(--no-log면 끈다).
    # main이 아니라 여기서 여는 이유: 인자 오류·휴장일 종료 때는 빈 로그 파일을 만들지 않는다.
    if not args.no_log:
        log_to_file(LOG_DIR / f"{args.day}-{args.environment}.log")
    # 긴 대기 중 연결과 인증 토큰이 만료되지 않도록 08:01부터 접속한다.
    starts = datetime.combine(args.day, PREPARATION_START, KST)
    if datetime.now(KST) < starts:
        print(f"{args.day} 한국시간 08:01까지 대기합니다.", flush=True)
        while (remaining := (starts - datetime.now(KST)).total_seconds()) > 0:
            await asyncio.sleep(min(60, remaining))
    async with database() as db, connect(args.environment) as (oauth, rest):
        uri = database(ohlcv=True).uri()  # 일봉·종목마스터는 시세 DB 에서 읽는다(uri 만 만들고 접속하지 않는다). 주문 장부는 db
        rest.trading_date = args.day
        broker = TradingAccount(rest, args.account)
        await broker.identify()
        args.account = broker.account
        account = args.account
        connection = await open_ledger_connection(db, account, wait=0)
        store = commands = ping = None
        try:
            # OrderStore 생성이 실패해도 잠금 연결을 닫도록 try 안에서 만든다(리뷰 L8).
            store = OrderStore(connection, account,
                               connect=lambda: open_ledger_connection(db, account, wait=10))
            # retry_after: 결과 불명 주문을 5·10·20초 뒤, 이후 30초마다 다시 대조한다(tick). 미체결 매수를 자동 취소하지는 않는다.
            manager = OrderManager(account=args.account, store=store,
                trs=broker.trs, fetch=broker.snapshot, cash=Decimal(0), stocks=(),
                max_order_quantity=args.max_quantity, retry_after=RECONCILE_RETRY_SECONDS,
                fetch_timeout=RECONCILE_FETCH_TIMEOUT, show="order" in args.show,
                max_trading_stocks=trading_stocks, fee_ratio=fee_ratio, tax_ratio=tax_ratio)
            await manager.open()
            ping = asyncio.create_task(keep_ledger_alive(manager))  # 참조를 잡아 둬야 태스크가 사라지지 않는다
            directory = args.state_dir / args.environment / args.account / args.day.isoformat()
            app = TradingDay(args, oauth, broker, manager, uri, directory, show=args.show)
            app.account_report_minutes = report_minutes
            app.cost_ratios = (fee_ratio, tax_ratio)
            if telegram:
                # 대화방에서 '계좌'·'현황'을 보내면 답한다. 참조를 잡아 둬야 태스크가 중간에 사라지지 않는다.
                commands = asyncio.create_task(telegram_commands(
                    *telegram, {"계좌": app.account_reply, "현황": app.status_reply}))
            await run_day(args.day, app)
        finally:
            if commands is not None:
                commands.cancel()
            if ping is not None:
                # 핑 질의가 끝난 뒤에 닫는다. 같은 연결을 두 곳에서 동시에 쓰면 안 된다.
                ping.cancel()
                await asyncio.gather(ping, return_exceptions=True)
            current = store.connection if store is not None else connection
            if current is not None:  # 재연결이 실패한 직후에는 연결이 없다.
                await close_ledger_connection(current)


def main(*, authenticated_mock_account=False):
    # 시각은 settings.toml로 바꿀 수 있으므로 고정 문구 대신 실제 적용 값을 보여 준다.
    hm = "{:%H:%M}".format
    drop = lambda ratio: f"-{(1 - ratio) * 100:g}%"  # 0.97 → "-3%"
    parser = argparse.ArgumentParser(
        formatter_class=argparse.RawDescriptionHelpFormatter,  # 일정 줄바꿈을 그대로 보여 준다
        description=(
            "한국시간 기준 KRX 하루 자동매매. 인자 없이 실행하면 모의투자(mock)로 오늘 하루 일정을 돈다.\n"
            "XKRX 휴장일에는 매매하지 않는다. 같은 날 다시 실행하면 저장된 상태에서 이어 간다.\n"
            "매매는 실행한 그 하루만 한다. 다음 거래일에 매매하려면 끝내고 다시 실행한다.\n\n"
            "하루 일정(장 시각은 settings.toml로 변경 가능, 아래는 현재 적용 값):\n"
            f"  {hm(PREPARATION_START)}  장전 준비: 2~6단계(uv run account와 같은 일)를 실행해 후보를 받는다(--only면 저장된 6단계 파일)\n"
            f"  {hm(MARKET_OPEN)}  실시간 구독 시작, 보유 종목 손절·트레일링·전략 청산 판단\n"
            f"  {hm(ENTRY_START)}  신규 매수 판단 시작(시장가, 종목당 예산 = 시작 주문가능금액 ÷ trading.max_stocks)\n"
            f"  {hm(ENTRY_END)}  신규 매수 마감, 미체결 취소와 보유 전량 시장가 청산\n"
            f"  {hm(MARKET_CLOSE)}  계좌·주문 장부 대조 후 종료(보유·미체결이 남으면 종료 코드 1)"),
        # 리뷰 R14: 프로그램이 사지 않은 보유 종목도 -3% 손절과 15시 시장가 청산 대상이다.
        epilog=(
            "설정: 키·계좌번호, 텔레그램 알림과 '계좌'·'현황' 응답(TELEGRAM_BOT_TOKEN·TELEGRAM_CHAT_ID, 비우면 끔),\n"
            "      모의/실전 환경(KIWOOM_ENVIRONMENT)은 증권사 키 파일(.key_env), DB 접속 정보는 .sys_env,\n"
            "      장 시각, 동시 매매 종목 수(trading.max_stocks, 기본 5),\n"
            "      계좌 내역 간격(trading.account_report_minutes), 수수료율·매도 세율(trading.fee_ratio·trading.sell_tax_ratio)은 settings.toml,\n"
            "      시장 상태·후보 선정·매수 신호·손절/익절 기준값은 strategy.toml에서 읽는다.\n"
            "일봉·지수·종목마스터는 수집 프로그램이 같은 DB에 미리 저장해 둬야 한다(이 프로그램은 수집하지 않는다).\n"
            "주문 없이 단계별로 확인: uv run calc-indicator / market-trend / select / stock / account "
            "(목록: uv run stages)\n\n"
            f"주의: 계좌의 모든 보유 종목(프로그램 밖에서 산 장기 보유 포함)에 {drop(STOP_LOSS_RATIO)} 손절·고점 대비 {drop(TRAILING_STOP_RATIO)}\n"
            f"      트레일링과 {hm(ENTRY_END)} 시장가 전량 청산이 적용됩니다. 자동매매 전용 계좌에서 실행하세요."))
    parser.add_argument("--account", help="계좌번호 8자리 또는 상품코드 포함 10자리. 인증 토큰의 계좌와 대조한다 "
                                          "(기본 증권사 키 파일의 KIWOOM_MOCK_ACCOUNT_NUMBER/KIWOOM_REAL_ACCOUNT_NUMBER, 모의는 생략 가능)")
    parser.add_argument("--day", type=date.fromisoformat, default=datetime.now(KST).date(),
                        help="거래일 YYYY-MM-DD. 한국시간 오늘만 허용한다(기본 오늘)")
    parser.add_argument("--as-of", type=date.fromisoformat,
                        help="후보 선정 기준일 YYYY-MM-DD. XKRX 직전 거래일과 다르면 오류(기본 직전 거래일)")
    parser.add_argument("--environment", choices=["mock", "real"],
                        help="mock=모의투자, real=실전. 기본 증권사 키 파일의 KIWOOM_ENVIRONMENT, 없으면 mock")
    parser.add_argument("--max-quantity", type=int, default=100,
                        help="매수 1회 수량 상한, 1 이상(기본 100). 매도는 보유 전량까지")
    parser.add_argument("--state-dir", type=Path, default=Path(".trading-state"),
                        help="재실행 복구용 상태 폴더(기본 .trading-state). 아래에 <환경>/<계좌>/<날짜>/ 로 저장")
    parser.add_argument("--confirm-real", action="store_true",
                        help="실전(real) 계좌 매매를 명시적으로 확인. 실전 환경에서는 필수")
    parser.add_argument("--cancel-external-orders", action="store_true",
                        help="청산 때 이 프로그램이 내지 않은 미체결 주문(HTS/MTS 수동 주문 포함)도 취소. "
                             "기본은 건드리지 않고 경고만 하며 그 종목은 자동 청산에서 빠진다")
    parser.add_argument("--show", nargs="*", choices=SHOW_CHOICES, default=SHOW_CHOICES,
                        help="장중 화면 출력 종류: market=시세, order=주문·취소·체결·보유(근거 포함), "
                             "account=체결통보·잔고·계좌 내역(기본 1분마다, settings.toml trading.account_report_minutes) (기본 전부). "
                             "예: --show order account, 값 없이 --show만 주면 출력 안 함")
    parser.add_argument("--only", action="store_true",
                        help="장전 준비에서 2~6단계를 실행하지 않고 uv run account가 저장한 "
                             f"{SELECT_DIR.as_posix()}/<거래일>/account.json을 읽는다. 파일이 없으면 시작하지 않는다. "
                             "당일 아침이나 휴장일에 저장한 파일만 읽힌다(거래일 저녁에 저장한 파일은 다음 날 읽히지 않는다)")
    parser.add_argument("--no-log", action="store_true",
                        help=f"로그 파일을 만들지 않는다. 기본은 매매 줄(시세 제외)과 경고·오류를 "
                             f"{LOG_DIR.as_posix()}/<날짜>-<환경>.log에 저장한다(--show 선택과 관계없이 남는다)")
    args = parser.parse_args()
    # 환경을 명시해도 해당 계좌번호는 파일에서 읽을 수 있어야 한다.
    if args.environment is not None and args.account is None:
        load_dotenv()
    try:
        args.environment = kiwoom_environment(args.environment)
    except ValueError as error:
        parser.error(str(error))
    if args.environment == "real" and not args.confirm_real:
        # 키 파일의 KIWOOM_ENVIRONMENT=real만으로 실계좌 주문이 시작되지 않게 한다.
        parser.error("실전 계좌 매매입니다. 의도한 실행이면 uv run mytrader --confirm-real로 다시 실행하세요")
    account_key = credential_prefix(args.environment) + "ACCOUNT_NUMBER"
    if args.account is None:
        args.account = os.environ.get(account_key) or None
    if args.account is None and (not authenticated_mock_account or args.environment != "mock"):
        parser.error(f"증권사 키 파일에 {account_key}를 설정하거나 --account를 지정하세요")
    if ((args.account is not None and (not args.account.isascii() or not args.account.isdigit() or len(args.account) not in (8, 10)))
            or args.day != datetime.now(KST).date() or args.max_quantity < 1):
        parser.error("계좌번호 8자리(상품코드 포함 10자리)·오늘 정규 거래일·직전 기준일·양수 수량을 확인하세요")
    previous = previous_session(args.day)
    if previous is None:
        sys.exit(f"{args.day} XKRX 휴장일입니다. 자동매매 일정을 시작하지 않습니다.")
    if args.as_of is not None and args.as_of != previous:
        parser.error(f"XKRX 직전 거래일은 {previous}입니다")
    args.as_of = previous
    staged = SELECT_DIR / args.day.isoformat() / "account.json"
    if args.only and not staged.exists():
        # 08:01 장전 준비에서 실패하면 재시도만 반복하다 후보 없이 장을 시작하므로, 시작할 때 바로 알린다.
        parser.error(f"6단계 결과 파일이 없습니다: {staged}. 먼저 `uv run account`를 실행하세요")
    # 로그에 시각·수준을 붙인다(리뷰 L9). WARNING 이상만 보여 httpx 요청 INFO 로그로 화면이 덮이지 않게 한다.
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        asyncio.run(execute(args))
    except KeyboardInterrupt:
        pass  # Ctrl+C로 끝낸다. 정리(잠금 해제·연결 닫기)는 execute의 finally가 이미 했다
    except DatabaseError as error:
        # DB 예외 문자열에는 접속 정보가 섞일 수 있어 종류와 오류 코드만 보인다(stages._main과 같다, B25).
        sys.exit(f"mytrader DB 오류 ({db_error_summary(error)})")
    except (ValueError, RuntimeError, OSError, WebSocketClientError) as error:
        # WebSocketClientError(재연결 한도 초과 등)는 Exception 직계라 따로 잡는다(B25).
        sys.exit(str(error))


if __name__ == "__main__":
    main()
