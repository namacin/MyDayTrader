"""데이터베이스(MariaDB) 접속: MyDB 라이브러리의 Database 를 만들고, 매매 코드가 같이 쓰는 조회를 둔다.

접속 정보는 settings.toml 의 [env_files] sys 가 가리키는 파일(기본 .sys_env)의 DB_HOST·DB_PORT·DB_USER·DB_PASSWORD·DB_NAME·DB_OHLCV_NAME 이다.
DB 는 두 개로 나눠 쓴다(MyTrader 와 같다).
- 시세 DB(DB_OHLCV_NAME, 예 collectorapp): 수집 프로그램이 쓰는 일별주가정보·일별지수정보·종목마스터·수정주가이벤트. database(ohlcv=True)
- 주문 DB(DB_NAME, 예 trader_test_db): 주문 장부 mytrader_주문계좌상태·mytrader_주문일지·mytrader_주문체결. database()
테이블 정의는 MyTrader 의 sql/mytrader.sql 에 있다.
"""

from datetime import date

from mydb import Database, DbConfig, DbError

from .settings import SETTINGS_PATH, load

__all__ = ["DbError", "database", "db_error_summary", "latest_saved_date", "require_mytrader_stopped"]


def database(*, ohlcv: bool = False) -> Database:
    """설정 파일대로 Database(연결 풀)를 만든다. 이때는 접속하지 않는다. 다 쓰면 `await db.close()`.

    ohlcv=True 면 시세 DB(DB_OHLCV_NAME, 없으면 DB_NAME), 아니면 주문 DB(DB_NAME)에 붙는다. 서버·계정은 같다.

    DB_ 값이 하나도 없으면 ValueError. 빠진 값(host·user·name)은 MyDB 가 ConfigError(ValueError 의 한 종류가 아니다)로 알린다.
    """
    conf = load(SETTINGS_PATH)
    if conf.database is None:
        raise ValueError(f"데이터베이스 접속 정보가 없습니다. {conf.sys_env_file} 에 DB_HOST 등을 적으세요(견본: .sys_env.example)")
    d = conf.database
    return Database(DbConfig("mariadb", host=d["host"], port=d["port"], user=d["user"],
                             password=d["password"], database=d["ohlcv_name" if ohlcv else "name"]))


def db_error_summary(error: BaseException) -> str:
    """DB 예외를 비밀정보 없이 요약한다. 예: 'IntegrityError, 오류코드 1062'. 예외 문구에는 접속 정보가 섞일 수 있어 쓰지 않는다."""
    code = getattr(error, "code", None)
    return type(error).__name__ + (f", 오류코드 {code}" if code is not None else "")


async def latest_saved_date(db: Database, table: str, market_column: str, markets: tuple[str, ...]) -> date:
    """markets 마다 마지막 저장일(기준일자)을 구해 그중 가장 이른 날을 돌려준다(일별주가정보·일별지수정보 공용).

    table·market_column 은 코드에 고정된 이름만 넘긴다(SQL 에 그대로 들어간다).
    시장별 MAX + GROUP BY 는 큰 테이블 전체를 훑으므로, 기준일자 인덱스를 거꾸로 읽다 첫 줄에서 멈추게 시장마다 따로 조회한다.
    한 시장이라도 저장된 줄이 없으면 ValueError.
    """
    latest = []
    for market in markets:
        day = await db.fetch_value(
            f"SELECT `기준일자` FROM `{table}` WHERE `{market_column}` = :market ORDER BY `기준일자` DESC LIMIT 1",
            {"market": market})
        if day is None:
            raise ValueError(f"{table}에 {market} 자료가 없습니다. 먼저 수집 프로그램으로 일봉·지수를 저장하세요")
        latest.append(day)
    return min(latest)


async def require_mytrader_stopped() -> None:
    """키움 토큰을 새로 받기 전에 부른다. 자동매매(mytrader)가 실행 중이면 RuntimeError 를 낸다.

    같은 앱키로 토큰을 새로 받으면 실행 중인 mytrader 의 토큰이 무효(8005)가 될 수 있다.
    mytrader 는 실행 내내 계좌 잠금 "mytrader-<계좌>"를 쥐고 있으므로(trading.app.open_ledger_connection) 그 잠금이 쓰이는 중인지만 본다.
    MyTrader 와 잠금 이름이 같아, 같은 DB 를 쓰는 MyTrader 의 mytrader 가 돌고 있어도 막힌다.
    DB 에 접속하지 못하면 그 오류가 그대로 올라가 명령이 시작되지 않는다(확인 못 한 채 발급하지 않는다).
    """
    async with database() as db:
        for (account,) in await db.fetch_all("SELECT `계좌식별자` FROM `mytrader_주문계좌상태`"):
            if await db.is_locked("mytrader-" + account):
                raise RuntimeError("자동매매 프로그램(mytrader)이 실행 중입니다. 키움 토큰을 새로 받으면 "
                                   "실행 중인 mytrader의 토큰이 끊길 수 있어 시작하지 않습니다. 종료 후 다시 실행하세요")
