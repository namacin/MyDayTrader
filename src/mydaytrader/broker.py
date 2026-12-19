"""증권사(키움) 접속: MyBrokers 라이브러리의 키움 OAuth·REST 를 이 프로그램의 설정(.key_env)으로 만든다.

MyTrader 의 kiwoom/ 묶음 자리다. TR 선언·응답 모델·토큰 캐시·8005(토큰 무효) 재전송은 MyBrokers 가 한다.
여기에는 설정에서 키를 읽는 일과, 주문 TR 을 보내기 직전에 주문 가능 시간을 다시 보는 일만 둔다.
"""

import os
from contextlib import asynccontextmanager
from datetime import datetime

from mybrokers.brokers.kiwoom.oauth import KiwoomOAuth
from mybrokers.brokers.kiwoom.rest import KiwoomRest

from .settings import load_dotenv
from .time_utils import ENTRY_END, ENTRY_START, KST, MARKET_CLOSE


class OrderNotSentError(ValueError):
    """주문을 서버로 보내지 않았다(시간이 지났거나 토큰을 얻지 못했다). 주문 장부는 이를 거절(미전송)로 처리한다."""


def kiwoom_environment(environment: str | None, *, default: str = "mock") -> str:
    """키움 환경 이름 "mock"(모의투자) 또는 "real"(실전). 명시한 값이 우선이고 "production"은 "real"과 같다.

    None 이면 증권사 키 파일을 읽고 KIWOOM_ENVIRONMENT 를 본다(없으면 default).
    호출하는 쪽이 이어서 os.environ 에서 찾는 그 환경의 키·계좌번호도 이때 함께 읽힌다.
    """
    if environment is None:
        load_dotenv()
        environment = os.environ.get("KIWOOM_ENVIRONMENT", default)
    if environment in ("real", "production"):
        return "real"
    if environment == "mock":
        return "mock"
    raise ValueError("KIWOOM_ENVIRONMENT에는 mock 또는 real을 지정하세요.")


def credential_prefix(environment: str) -> str:
    """그 환경의 키 이름 앞 글자. 다른 환경의 키를 읽지 않게 한다. 예: "mock" → "KIWOOM_MOCK_"."""
    return {"mock": "KIWOOM_MOCK_", "real": "KIWOOM_REAL_"}[environment]


class TradingRest(KiwoomRest):
    """주문 TR 을 HTTP 로 보내기 직전에 주문 가능한 날짜·시간인지 다시 본다.

    조회나 요청 간격 대기 중에 시각이 넘어갈 수 있어, 신호를 판단한 때가 아니라 보내는 순간에 검사한다.
    trading_date 를 정하지 않으면(단계 명령) 검사하지 않는다. 단계 명령은 주문 TR 을 부르지 않는다.
    """

    trading_date = None

    async def _send(self, tr, path, payload, extra_headers):
        if tr.is_order:
            if self.trading_date is not None:
                now = datetime.now(KST)
                if now.date() != self.trading_date or now.time() >= MARKET_CLOSE:
                    raise OrderNotSentError("주문 가능한 거래일·시간이 지났습니다")
                if tr.tr_id == "kt10000" and not ENTRY_START <= now.time() < ENTRY_END:
                    raise OrderNotSentError("신규 매수 시간이 아닙니다")
            try:
                # 토큰은 캐시에 있으면 바로 온다. 여기서 실패하면 아직 아무것도 보내지 않은 것이라,
                # 주문이 '결과 불명'으로 남아 대조를 기다리지 않게 미전송으로 알린다.
                await self._get_token()
            except Exception as error:
                raise OrderNotSentError("인증 토큰을 얻지 못해 요청을 보내지 않았습니다") from error
        return await super()._send(tr, path, payload, extra_headers)


@asynccontextmanager
async def connect(environment: str):
    """키움에 붙을 (oauth, rest)를 만든다. 블록이 끝나면 둘 다 닫는다. 토큰은 첫 TR 을 보낼 때 받는다.

    environment: kiwoom_environment 가 돌려준 "mock" 또는 "real". 키는 그 환경의 KIWOOM_*_APP_KEY·SECRET_KEY 다.
    """
    load_dotenv()
    prefix = credential_prefix(environment)
    key, secret = os.environ.get(prefix + "APP_KEY"), os.environ.get(prefix + "SECRET_KEY")
    if not key or not secret:
        raise ValueError(f"증권사 키 파일에 {prefix}APP_KEY와 {prefix}SECRET_KEY를 설정하세요.")
    async with KiwoomOAuth(environment=environment, app_key=key, secret_key=secret) as oauth:
        async with TradingRest(oauth) as rest:
            yield oauth, rest
