# PROJECT-RULES.md

MyDayTrader 프로젝트에만 해당하는 기준이다. 범용 기준인 `CLAUDE.md`, 언어 기준인 `PYTHON-RULES.md`와 함께 따른다.

## 1. 저장소 구성

- 원격 저장소는 `origin`(`git@github.com:namacin/MyDayTrader.git`)이다.
- `.venv/`, `.env`·`.key_env`·`.sys_env`(비밀값), `graphify-out/`, `runtime/`(로그 파일), `.trading-state/`(단계 명령의 결과 파일)는 로컬 생성물이므로 Git에 포함하지 않는다(`.gitignore`).
- `MyBrokers`(키움 접속)와 `MyDB`(데이터베이스 접속)는 GitHub 주소로 받는다. 이 프로젝트에서 두 라이브러리 코드를 고치지 않는다(`PYTHON-RULES.md` 4절).
- `strategy/`·`trading/`·`stages.py`·`backtest_cli.py`·`time_utils.py`·`strategy.toml`은 MyTrader(`../MyTrader_devel`)에서 옮긴 것이다. 그쪽에서 로직을 고치면 여기도 맞춘다.

## 2. 함께 갱신할 프로젝트 문서

- 기능을 추가·수정·삭제하면 `docs/features.md`, `README.md`, `docs/current-work-status.md`를 같은 작업에서 갱신한다(`CLAUDE.md` 4절).
- `dashboard.toml`의 부품 `topic`과 `src/mydaytrader/dashlink.py`의 `data()` 키는 함께 고친다.
- 커밋하기 전에 `docs/glossary.md`(용어 정리)를 확인한다. 새로 생긴 낱말(화면 문구, 설정 이름, 규격의 용어)을 더하고, 뜻이 바뀐 낱말을 고치고, 없어진 낱말은 지운다. 바뀐 낱말이 없으면 그대로 둔다.

## 3. 브랜치 표

작업 순서와 머지 방식은 `CLAUDE.md` 5절을 따른다.

| 작업 주제 | 브랜치 |
| --- | --- |
| 코드를 만들고 고치고 지우는 작업(`src/`, `tests/`, `dashboard.toml`, `settings.toml`, `strategy.toml`, `.sys_env.example`, `pyproject.toml`·`uv.lock`) | `develop` |
| 단순한 문서 작업(코드 변경이 없는 문서 수정) | `main`(직접 작업) |
| 프로젝트 운영(규칙 문서, 브랜치·커밋 절차, Git 설정) | `main`(직접 작업) |

- 코드 작업에 딸린 문서 갱신(2절, `NOTE.md`)은 그 코드와 같은 커밋으로 `develop`에서 한다.
- `main`에서 문서를 고친 뒤 `develop`으로 이동하면 먼저 `main`을 머지해온다(`git merge --no-ff main`).

## 4. 코드 규칙

```text
MyDayTrader/
├─ src/mydaytrader/   실제 패키지 코드
│  ├─ __init__.py·consumer.py·dashlink.py   소비자(C): 게이트웨이 시세 받기, 대시보드 연결(uv run mydaytrader)
│  ├─ settings.py·db.py·broker.py           설정 읽기, MyDB 접속, MyBrokers 키움 접속
│  ├─ stages.py                             2~6단계 명령(calc-indicator·market-trend·select·stock·account)
│  ├─ strategy/                             지표 계산, 시장 상태 판정, 종목 선정
│  ├─ trading/                              하루 자동매매(uv run mytrader). app.py의 main이 진입점
│  └─ backtest_cli.py                       백테스트(uv run backtest)
├─ tests/             unittest. 실서버 없이 돈다
├─ docs/              기능 목록, 규격 안내서, 작업 상태 기록
├─ dashboard.toml     대시보드 등록 파일
├─ settings.toml      설정 파일(키 파일·데이터베이스 설정 파일의 위치, 장 시각, 매매 설정)
└─ strategy.toml      전략 설정(지표 기간, 선정 조건)
```

실행 명령의 목록은 `pyproject.toml`의 `[project.scripts]`에 있다.

- `src/` 밖에 실행 코드를 두지 않는다.
- 키움 서버에 붙는 코드는 `broker.py`의 `connect()`로, 데이터베이스에 붙는 코드는 `db.py`의 `database()`로 접속을 만든다. 다른 곳에서 따로 만들지 않는다.
- 주석과 docstring은 한국어로 쓴다. "무엇을"보다 "왜", "어떤 조건에서 위험한지"를 적는다.

## 5. 테스트·검증

커밋 전에 순서대로 실행한다. 하나라도 실패하면 커밋하지 않는다.

| 순서 | 종류 | 명령 | 통과 기준 |
| --- | --- | --- | --- |
| 1 | 테스트 | `uv run python -X utf8 -m unittest discover -s tests -q` | 전부 `OK` |
| 2 | 린트 | `uvx pyflakes src tests` | 출력 없음 |

- 표준 라이브러리 `unittest`를 쓴다. 실서버(게이트웨이·증권사·데이터베이스) 없이 돌아야 한다.
- 실제 게이트웨이·대시보드와 붙여 볼 때는 임시 ipc 폴더(`--ipc-dir`)를 써서 떠 있는 것과 섞이지 않게 한다.
- `uv run account`와 `uv run mytrader`는 키움 토큰을 새로 받는다. 같은 앱키를 쓰는 다른 프로그램의 토큰이 끊길 수 있으므로 사용자가 허락할 때만 실행한다. `mytrader`는 실제 주문을 낸다(기본은 모의투자).
