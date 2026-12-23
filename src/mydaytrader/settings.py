"""설정 읽기: settings.toml 에는 .env 형식의 파일 두 개(.key_env, .sys_env)의 위치만 적는다. [env_files] 절의 broker(증권사 키)와 sys(데이터베이스 접속 정보).

MyGateway 의 settings.py 에서 .env 를 찾고 읽는 부분만 옮겼다. 키 값은 오류 문구나 로그에 넣지 않는다.
"""

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

# settings.toml 이 없거나 그 줄이 없을 때 읽는 곳(settings.toml 이 있는 폴더 기준)
BROKER_ENV_FILE = "../.key_env"   # 증권사 키: 여러 프로젝트가 같이 쓰게 한 단계 위
SYS_ENV_FILE = ".sys_env"   # 데이터베이스 접속 정보: 이 프로젝트 것


def read_env(path: Path) -> dict[str, str]:
    """.env 파일을 읽는다. 반환: 키 → 값. 파일이 없으면 빈 dict.

    한 줄에 `키=값` 하나. 빈 줄과 # 으로 시작하는 줄은 넘긴다. 값을 감싼 따옴표는 뗀다.
    shortcut: 값 뒤의 주석(`키=값 # 설명`)·`export 키=값`·여러 줄 값은 다루지 않는다, 그런 .env 가 필요해지면 python-dotenv 로 바꾼다.
    """
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        key, eq, value = line.strip().partition("=")
        if eq and key and not key.startswith("#"):
            values[key.strip()] = value.strip().strip("\"'")
    return values


@dataclass(frozen=True)
class Settings:
    """설정 한 벌. 비밀값이 든 칸은 출력해도 찍히지 않게 repr 에서 뺀다."""

    broker_env_file: Path                                       # 증권사 키를 읽은(또는 읽으려 한) .env 의 경로
    env: dict[str, str] = field(repr=False)              # 그 .env + 운영체제 환경변수(환경변수가 이긴다)
    sys_env_file: Path                                    # 데이터베이스 접속 정보를 읽은(또는 읽으려 한) .env 의 경로
    database: dict | None = field(repr=False)            # host·port·user·password·name·ohlcv_name. DB_ 값이 하나도 없으면 None


def env_path(file: Path, section: dict, key: str, default: str) -> Path:
    """settings.toml(file)의 [env_files] 절(section)에서 key 가 가리키는 파일의 경로. 줄이 없으면 default. 문자열이 아니거나 비었으면 ValueError.

    상대 경로는 실행한 폴더가 아니라 file 이 있는 폴더 기준이다(대시보드가 띄우든 손으로 띄우든 같은 파일을 읽게).
    """
    path = section.get(key, default)
    if not isinstance(path, str) or not path:
        raise ValueError(f"{file} 의 [env_files] {key} 는 파일 경로(문자열)여야 한다: {path!r}")
    return file.parent / Path(path).expanduser()  # 절대 경로면 file.parent 는 무시된다


def load(file: Path = Path("settings.toml")) -> Settings:
    """설정 파일(file)과 그것이 가리키는 .env 두 개를 읽는다. 설정이 잘못됐으면 ValueError(비밀값은 문구에 담지 않는다).

    file 이 없으면 기본 위치(BROKER_ENV_FILE, SYS_ENV_FILE)를 읽는다. .env 가 없으면 운영체제 환경변수만 쓴다.
    같은 이름이 운영체제 환경변수에도 있으면 환경변수가 이긴다(.env 를 고치지 않고 한 번만 바꿔 띄울 수 있게).
    """
    try:
        raw = tomllib.loads(file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raw = {}
    except tomllib.TOMLDecodeError as error:
        raise ValueError(f"{file} 문법 오류: {error}") from None
    section = raw.get("env_files", {})
    if not isinstance(section, dict):
        raise ValueError(f"{file} 의 env_files 는 [env_files] 절이어야 한다")
    broker_env_file = env_path(file, section, "broker", BROKER_ENV_FILE)
    sys_env_file = env_path(file, section, "sys", SYS_ENV_FILE)
    return Settings(broker_env_file, {**read_env(broker_env_file), **os.environ},
                    sys_env_file, database(sys_env_file, {**read_env(sys_env_file), **os.environ}))


def database(file: Path, env: dict[str, str]) -> dict | None:
    """env(.env 파일 file + 환경변수)의 DB_HOST·DB_PORT·DB_USER·DB_PASSWORD·DB_NAME·DB_OHLCV_NAME.
    반환: host·port·user·password·name·ohlcv_name. ohlcv_name(시세 DB 이름)이 비어 있으면 name 과 같다.

    다섯 개가 하나도 없으면 None(데이터베이스 설정 없음). DB_PORT 가 없으면 3306(MariaDB 기본), 1~65535 정수가 아니면 ValueError.
    빈 값은 여기서 막지 않는다: 아직 접속하는 코드가 없어, 무엇이 꼭 있어야 하는지는 접속하는 쪽이 정한다.
    """
    values = {key: env.get(f"DB_{key.upper()}", "") for key in ("host", "port", "user", "password", "name")}
    if not any(values.values()):
        return None
    try:
        values["port"] = int(values["port"] or 3306)
    except ValueError:
        values["port"] = 0
    if not 1 <= values["port"] <= 65535:
        raise ValueError(f"{file} 의 DB_PORT 는 1~65535 정수여야 한다")
    # 시세(수집 프로그램이 쓰는 일봉·지수·종목마스터)는 다른 DB 에 있을 수 있다(MyTrader 의 DB_OHLCV_NAME 과 같다).
    values["ohlcv_name"] = env.get("DB_OHLCV_NAME") or values["name"]
    return values


# --- 매매 코드(MyTrader 에서 옮긴 stages·strategy·trading)가 쓰는 값 ---
# 그 코드는 실행한 폴더와 상관없이 저장소 루트의 settings.toml 을 읽는다(strategy.toml 과 같은 위치).
SETTINGS_PATH = Path(__file__).resolve().parents[2] / "settings.toml"


def flat(file: Path = SETTINGS_PATH) -> dict[str, str]:
    """settings.toml 의 [market]·[trading] 같은 절을 {"절.항목": 문자열 값}으로 편다. [env_files]는 뺀다(load 가 읽는다).

    예: `[market]` 아래 `open = "09:00"` → {"market.open": "09:00"}. 파일이 없으면 빈 dict(값을 쓰는 함수의 기본값이 적용된다).
    값의 형식·범위는 값을 쓰는 함수가 검사한다(time_utils.market_times, trading.app.max_trading_stocks 등).
    """
    try:
        raw = tomllib.loads(file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    return {f"{section}.{key}": str(value) for section, items in raw.items()
            if section != "env_files" and isinstance(items, dict) for key, value in items.items()}


# import 시점에 한 번 읽는다. 값을 바꾸면 다음 실행부터 적용된다.
try:
    SETTINGS = flat()
except ValueError as _error:  # tomllib.TOMLDecodeError 도 ValueError 다
    raise SystemExit(f"settings.toml 설정 오류: {_error}") from None


def save_broker(name: str, file: Path = SETTINGS_PATH) -> None:
    """고른 증권사를 settings.toml(file)의 [broker] name 에 기록한다. 이미 같은 값이면 파일을 건드리지 않는다.

    [broker] 절이 없으면 파일 끝에 더한다(파일이 없으면 만든다). 다른 내용의 [broker] 절이 이미 있으면 ValueError:
    shortcut: 있는 절을 고쳐 쓰지 않는다(TOML 을 쓰는 표준 라이브러리가 없고 고를 수 있는 값이 키움 하나뿐이다), 증권사가 둘 이상이 되면 값을 바꿔 쓰는 코드로 바꾼다.
    """
    try:
        text = file.read_text(encoding="utf-8")
    except FileNotFoundError:
        text = ""
    section = tomllib.loads(text).get("broker")  # 문법 오류(TOMLDecodeError)도 ValueError 다
    if section == {"name": name}:
        return
    if section is not None:
        raise ValueError(f"{file.name} 의 [broker] 절을 손으로 고쳐 주세요")
    file.write_text(f'{text.rstrip()}\n\n[broker]\nname = "{name}"\n'.lstrip(), encoding="utf-8")


def load_dotenv() -> None:
    """증권사 키 파일(.key_env)의 값을 환경변수로 올린다. 이미 있는 환경변수는 덮어쓰지 않는다.

    매매 코드는 키움 환경·계좌번호·텔레그램 값을 os.environ 에서 찾는다. DB_ 로 시작하는 이름은 올리지 않는다(DB 접속 정보는 db.py 가 .sys_env 에서 읽는다).
    """
    for name, value in read_env(load(SETTINGS_PATH).broker_env_file).items():
        if not name.startswith("DB_"):
            os.environ.setdefault(name, value)
