# 작업 상태

## 2026-12-23 시세 DB·주문 DB 분리, 주문 장부 테이블에 `mytrader_` 접두사(`develop`)

- 기준일: 2026-12-23.
- 완료 범위: 사용자 요청("collector 과정은 collectorapp 디비를 쓰고 그외에는 trader_test_db"). `uv run mytrader`가 `DbError 1146`(테이블 없음)으로 멈추던 것을 고쳤다.
  원인: 접속하던 `collectorapp`에 주문 장부 테이블이 없었다. 또 MyTrader 가 2026-12-21(`5c618fa`)에 주문 테이블 이름에 `mytrader_`를 붙이고 주문 DB 를 `trader_test_db`로 옮긴 것이 이 프로젝트에 들어오지 않았다.
  - MyTrader 와 같은 방식으로 `.sys_env`의 `DB_OHLCV_NAME`(시세 DB)을 새로 읽는다. 비우면 `DB_NAME`과 같다(예전처럼 DB 하나).
  - 시세(일봉·지수·종목마스터)를 읽는 곳(`stages.py` 2~5단계, `backtest_cli.py`, `trading/app.py`의 `uri`)은 `database(ohlcv=True)`, 주문 장부와 `require_mytrader_stopped`는 `database()`(`DB_NAME`).
  - 주문 장부 테이블 이름: `주문계좌상태`·`주문일지`·`주문체결` → `mytrader_주문계좌상태`·`mytrader_주문일지`·`mytrader_주문체결`(MyTrader 와 같다).
  - 이 폴더의 `.sys_env`(Git 밖): `DB_NAME=trader_test_db`, `DB_OHLCV_NAME=collectorapp`. 서버·계정·비밀번호는 MyTrader 의 `.sys_env`와 같다는 것을 확인했다.
- 변경 파일: `src/mydaytrader/settings.py`(`database`가 `ohlcv_name`도 돌려줌), `db.py`(`database(ohlcv=)`, 테이블 이름), `trading/order_store.py`, `trading/app.py`, `stages.py`, `backtest_cli.py`, `dashlink.py`(주석),
  `tests/test_settings.py`·`test_critical_fixes.py`·`test_order_management.py`·`test_day.py`, `.sys_env.example`, `settings.toml`(주석), `README.md`, `docs/features.md`, `docs/glossary.md`, `NOTE.md`, 이 문서.
- 프로그램 구조 또는 실행 흐름: `mytrader`는 주문 DB 연결 풀 하나로 장부·잠금을 쓰고, 시세는 시세 DB URI 로 polars 가 읽는다. 같은 서버·계정이라 연결 수는 그대로다.
- 검증 결과: 테스트 185개 OK(`uv run python -m unittest discover -s tests`). 실제 DB: 주문 DB 에 `mytrader_` 테이블 3개, 시세 DB 에 시세 테이블 4개가 보임,
  `require_mytrader_stopped()` 통과. `uv run stock`(2~5단계)이 시세 DB 로 끝까지 돌아 후보 40종목을 저장했다.
- 미완료 항목: `uv run mytrader`와 `uv run account`(키움에 붙는다)는 돌려 보지 않았다. 1146 이 없어졌는지는 사용자가 다시 실행해 본다.
- 알려진 위험: 이제 MyTrader 와 같은 주문 장부(`trader_test_db`의 `mytrader_주문계좌상태`)를 쓴다. 같은 계좌로 두 프로그램을 함께 돌릴 수 없고(계좌 잠금), 번갈아 돌리면 같은 장부를 이어 쓴다.

## 2026-12-21 공용 라이브러리 수정 규칙 추가(`main`)

- 완료 범위: 사용자 요청. 공용 라이브러리(`MyDB`·`MyWebApp`·`MyBrokers`·`MyZeroMQ`)는 GitHub 주소로 추가하고 이 프로젝트에서 고치지 않는다는 규칙을 적었다(MyBackend·MyCollector·MyScalpingTrader 와 같은 규칙). `PROJECT-RULES.md` 1절의 옛 "옆 폴더 editable" 설명도 고쳤다.
- 변경 파일: `PYTHON-RULES.md`(4절), `PROJECT-RULES.md`(1절), `NOTE.md`, 이 문서.
- 프로그램 구조 또는 실행 흐름: 변화 없음(문서만).
- 검증 결과: 문서만 바뀌어 테스트는 돌리지 않았다.
- 미완료 항목: 없음.
- 알려진 위험: 규칙은 문서일 뿐 강제는 아니다. Claude 설정(`~/.claude/settings.json`)의 `Edit(**/.venv/**)` 금지 규칙은 Bash 명령으로 고치는 것까지는 막지 못한다.

## 2026-12-21 MyBrokers·MyDB 의존성을 옆 폴더(editable)에서 GitHub 저장소로 바꿈(`develop`)

- 기준일: 2026-12-21.
- 완료 범위: 사용자 요청. `pyproject.toml`의 `[tool.uv.sources]`에서 `mybrokers`·`mydb`를 `path = "../…", editable = true` 대신
  `git = "ssh://git@github.com/namacin/<저장소>", branch = "main"`으로 바꾸고 `uv lock`·`uv sync`를 했다. 두 저장소에 태그가 없어 브랜치를 적었다.
  MyDB 는 GitHub 기본 브랜치가 `develop`(15d062e)이라 `branch = "main"`이 없으면 다른 코드를 받는다. 사용자가 함께 준 `MyWebApp`은 이 프로젝트가 쓰지 않아 넣지 않았다.
- 변경 파일: `pyproject.toml`, `uv.lock`, `README.md`, `docs/features.md`, `docs/glossary.md`, `NOTE.md`, 이 문서.
- 프로그램 구조 또는 실행 흐름: 코드는 그대로다. 라이브러리가 `.venv/…/site-packages`에 복사돼 설치된다(옆 폴더를 고쳐도 반영되지 않는다).
- 검증 결과: `uv.lock`이 MyBrokers 9437c09·MyDB c9b763f(각 저장소 `main` 최신, 옆 폴더 HEAD 와 같음)를 가리킴. `import mybrokers, mydb`가 `site-packages`에서 읽힘. 테스트 185개 OK.
- 미완료 항목: `PROJECT-RULES.md` 1절의 "`../MyBrokers`·`../MyDB` 폴더가 옆에 있어야 한다"는 규칙 문서라 `main`에서 고친다.
- 알려진 위험: 라이브러리를 고치고 GitHub 에 push 한 뒤 `uv lock --upgrade-package <이름>`을 해야 이 프로젝트에 반영된다. SSH 키가 없는 PC 에서는 `uv sync`가 안 된다.

## 2026-12-21 MyOrganizer "포지션"·"거래 내역" 메뉴(빈 카드)(`develop`)

- 기준일: 2026-12-21.
- 완료 범위: 사용자 요청(초단타 매매와 같은 두 메뉴, "데이터가 없어도 카드는 그려줘"). `dashboard.toml`에 페이지 `positions`·`history`(탭 주문·체결·취소), `dashlink.py`의 `data()`가 빈 값을 보낸다.
- 변경 파일: `dashboard.toml`, `src/mydaytrader/dashlink.py`, `tests/test_dashlink.py`, `docs/features.md`, `docs/glossary.md`, `NOTE.md`, 이 문서.
- 검증 결과: 테스트 전부 OK, `uvx pyflakes` 출력 없음. MyOrganizer `load_module`이 페이지 넷을 읽음. 시험용 MyOrganizer(127.0.0.1)에 가짜 발행으로 두 페이지를 헤드리스 크롬으로 찍어 카드·열 제목·"빈 목록이에요."를 확인.
- 미완료 항목: 실제 값. 주문은 `mytrader`가 DB 에 쓰고 이 프로그램에는 없다.
- 알려진 위험: 화면이 비어 있어 매매가 없는 것처럼 보일 수 있다(`mytrader`가 돌아도 여기 표는 비어 있다).

## 2026-12-20 MyOrganizer "모듈별 증권사 고르기"에 붙임(`develop`)

- 기준일: 2026-12-20.
- 완료 범위: 규격(`../MyOrganizer/docs/module-guide.md` 2.5절)대로 이 프로그램이 키움을 골라 둘 수 있게 했다.
  `dashboard.toml` 맨 위 표에 `brokers = ["kiwoom"]`. `dashlink.py`의 `handle`이 `set_broker` 명령을 받는다:
  `"kiwoom"`이면 `settings.toml`의 `[broker] name`을 확인하고(없으면 파일 끝에 더한다) `ok: true`, 그 밖이면 "키움만 쓸 수 있어요"로 `ok: false`.
  `settings.toml`에는 `[broker] name = "kiwoom"`을 미리 적어 두었다(화면에서 고를 때 Git 이 추적하는 파일이 바뀌지 않게).
- 변경 파일: `dashboard.toml`, `settings.toml`, `src/mydaytrader/dashlink.py`, `src/mydaytrader/settings.py`(`save_broker`), `tests/test_dashlink.py`, `tests/test_settings.py`, `README.md`, `docs/features.md`, `docs/glossary.md`, `NOTE.md`, 이 문서.
- 프로그램 구조 또는 실행 흐름: 대시보드 설정 화면에서 키움 버튼 → `{"cmd": "set_broker", "args": {"broker": "kiwoom"}}` → `handle` → `settings.save_broker` → 응답 → 대시보드가 `runtime/brokers.json`에 기록.
  접속은 바뀌지 않는다(키움 고정, `broker.py`). C의 상태(`paused`·`stopping`)와 상관없이 받는다.
- 검증 결과: 테스트 185개 OK(전 183 + `test_set_broker` + `test_save_broker`), `uvx pyflakes src tests` 출력 없음. `dashboard.toml`을 읽어 `brokers`가 맨 위 표에 있고 `[link]`에 들어가지 않은 것을 확인했다.
- 미완료 항목: 대시보드 화면에서는 눌러 보지 않았다. 떠 있는 `mydaytrader`는 다시 띄우지 않았다(옛 코드라 `set_broker`에 "모르는 명령"으로 답한다).
- 알려진 위험: `handle`은 `--settings`로 준 파일이 아니라 저장소 루트의 `settings.toml`에 기록한다. 손으로 `[broker]` 절을 다른 내용으로 고쳐 두면 고쳐 쓰지 않고 `ok: false`로 답한다.

## 2026-12-19 용어 정리 문서 `docs/glossary.md` 추가(`develop`)

- 기준일: 2026-12-19.
- 완료 범위: 이 저장소의 문서·설정 파일·로그·코드에서 쓰는 낱말의 뜻을 `docs/glossary.md` 한 문서에 모았다.
  맨 앞에 "헷갈리기 쉬운 짝" 표(11개), 그 뒤에 묶음 9개(프로그램과 저장소, 통신 규격, 소비자의 동작, 대시보드 모듈 연결, 설정과 비밀값, 매매 명령과 단계, 시장 상태와 종목 선정, 매수·매도와 주문, 작업 문서에서 쓰는 말).
  `README.md`의 "문서" 목록에 이 문서를 가리키는 줄을 더했다. 코드는 고치지 않았다.
- 변경 파일: `docs/glossary.md`(새 파일), `README.md`, `NOTE.md`, 이 문서.
- 프로그램 구조 또는 실행 흐름: 바뀐 것 없음(문서만).
- 검증 결과: 표에 적은 함수·클래스·파일·옵션 이름이 실제로 있는지 `grep`으로 확인했다. 코드 변경이 없어 테스트는 돌리지 않았다.
- 미완료 항목: 갱신 규칙("커밋하기 전에 용어 문서 확인")은 규칙 문서라 `main`의 `PROJECT-RULES.md` 2절에 따로 적는다.
- 알려진 위험: `strategy.toml`의 주석은 단기 목표 익절이 "상대강도 매수에만 적용"된다고 하지만 코드(`EXIT_BY_ENTRY`)는 단기 반등 매수에도 잇는다. 용어 문서는 코드대로 적었다(주석과 코드 가운데 어느 쪽이 맞는지는 확인하지 않았다).
  지표(RSI·ADX 등)의 뜻은 일반적인 설명이고 계산식은 `strategy/indicators.py`를 본다.

## 2026-12-19 README 에 `uv add --editable` 사용 사실을 적음(`main`)

- 완료 범위: 사용자 요청. `README.md`의 "설치와 실행" 절에 `../MyBrokers`, `../MyDB` 를 `uv add --editable`로 추가했다는 것과 editable 의 뜻을 적었다. 문서만 고쳤다.
- 변경 파일: `README.md`, 이 문서.
- 프로그램 구조 또는 실행 흐름: 변화 없음(코드·`pyproject.toml`은 고치지 않았다).
- 검증 결과: `pyproject.toml`의 `[tool.uv.sources]`에 `editable = true`로 적힌 경로와 문서의 경로가 같은 것을 확인했다. 테스트는 돌리지 않았다(문서만 바뀜).
- 미완료 항목: 없음.
- 알려진 위험: 없음.

## 2026-12-19 MyTrader 의 mytrader(2~6단계 + 하루 자동매매)를 옮김(`develop`)

- 기준일: 2026-12-19(토, 휴장일). 직전 거래일 2026-12-18, DB 일봉은 2026-12-17까지 저장돼 있었다.
- 완료 범위: `../MyTrader_devel`의 `mytrader`에서 `collect`·`realtime`·`dashboard`·`rebuild-adjustments`를 뺀 나머지를 이 프로젝트에 맞게 옮겼다.
  - 그대로 복사: `strategy/` 6개 파일, `trading/`의 `budget`·`intraday`·`stock_management`, `time_utils.py`, `strategy.toml`.
  - 복사한 뒤 고침: `stages.py`(1단계 삭제, 2~6단계), `backtest_cli.py`, `trading/`의 `app`(웹 대시보드 삭제)·`day`·`account`·`order_management`·`order_store`·`preparation`·`schedule`.
  - 새로 씀: `db.py`(MyDB 로 접속, 마지막 저장일 조회, mytrader 실행 중 확인), `broker.py`(MyBrokers 키움 접속, 주문 시간 검사 `TradingRest`), `settings.py`의 `SETTINGS`·`flat`·`load_dotenv`.
  - DB: `asyncmy`를 직접 쓰던 곳(주문 장부, 계좌 잠금, 저장일 조회)을 MyDB 의 `Database`·전용 연결 `Connection`으로 바꿨다. 일봉 읽기(polars + ConnectorX)는 `Database.uri()`를 쓴다.
  - 키움: MyTrader 의 `kiwoom/` 대신 `mybrokers.brokers.kiwoom`의 OAuth·REST·TR·실시간 세션을 쓴다. 두 쪽의 TR 응답 모델과 실시간 이벤트의 칸 이름·별칭이 같은 것을 스크립트로 비교해 확인했다.
    바뀐 것은 호출 이름(`trs.request` → `rest.run`), 계좌번호 응답 칸(`acctNo` → `계좌번호`), KT00009 의 거래소 인자 이름(`국내거래소구분` → `거래소`), 환경 이름(`production` → `real`)이다.
  - 명령 등록(`pyproject.toml`): `calc-indicator`·`market-trend`·`select`·`stock`·`account`·`stages`·`mytrader`·`backtest`.
  - 의존성: `mydb[mariadb]`(`../MyDB`, editable), `polars`, `connectorx`, `pyarrow`, `exchange-calendars`. `settings.toml`에 `[market]`·`[trading]` 절 추가.
- 변경 파일: `pyproject.toml`·`uv.lock`, `settings.toml`, `strategy.toml`(새 파일), `src/mydaytrader/`의 `settings.py`·`db.py`·`broker.py`·`time_utils.py`·`stages.py`·`backtest_cli.py`·`strategy/`·`trading/`,
  `tests/`의 `test_trade_glue.py`(새로 씀)와 MyTrader 에서 옮긴 7개(`test_critical_fixes`·`test_order_management`·`test_day`·`test_exit_signals`·`test_market_trend`·`test_schedule`·`test_backtest`),
  `README.md`, `docs/features.md`, `NOTE.md`, 이 문서.
- 프로그램 구조 또는 실행 흐름: 기존 소비자(C, `uv run mydaytrader`)는 그대로다. 매매 쪽은 따로 도는 명령이다.
  `mytrader`: 08:01 접속(DB·키움) → 계좌 잠금·주문 장부 열기 → 장전 준비(2~6단계) → 09:00 키움 실시간 구독 → 분봉 신호로 매수·청산 주문 → 15:00 전량 청산 → 15:30 계좌·장부 대조 후 종료.
  시세와 주문 통보는 게이트웨이가 아니라 MyBrokers 의 키움 실시간 세션에서 직접 받는다(게이트웨이는 주문 통보를 주지 않는다).
- 검증 결과:
  - `uv run python -X utf8 -m unittest discover -s tests -q` 183개 OK(기존 14 + 새 11 + 옮긴 158), `uvx pyflakes src tests` 출력 없음.
  - 실제 DB(읽기만, 접속 값은 `../MyTrader_devel/.sys_env`를 환경변수로 넘김): `uv run stock`이 `일별주가정보가 2026-12-17까지만 저장돼 있습니다`로 멈추는 것을 확인(1단계가 없을 때의 정상 동작).
    매매일을 2026-12-18로 주고 2~5단계를 돌려(`run_until("stock", date(2026,12,18))`) 28초에 후보 37종목과 `stocks.json`이 나오는 것, `--result` 표가 나오는 것을 확인했다.
  - `uv run stages` 출력 확인.
- 미완료 항목(직접 확인하지 못한 것):
  - 키움 서버에 붙는 것은 하나도 돌려 보지 않았다: 6단계 `uv run account`, `uv run mytrader`(토큰 발급, TR, 실시간 접속, 주문). 토큰을 새로 받으면 같은 앱키를 쓰는 다른 프로그램의 토큰이 끊길 수 있어 묻지 않고 실행하지 않았다.
  - MariaDB 에서 주문 장부 저장·계좌 잠금은 돌려 보지 않았다(테스트는 SQLite 대역). `backtest`는 테스트만 통과했다.
  - MyTrader 테스트 가운데 옮기지 않은 것: `test_stages`·`test_app`·`test_high_fixes`·`test_medium_fixes`·`test_low_fixes`·`test_review_low`·`test_return_code`·`test_main_errors`·`test_config_*`·`test_telegram_send`·`test_trade_log`·`test_day_logs`
    (없앤 모듈(`kiwoom/`·`collector/`·대시보드)의 내부를 직접 만지는 테스트라 그대로는 돌지 않는다).
  - 이 프로젝트 폴더에 `.sys_env`가 없다(사용자가 만든다). 없으면 단계 명령이 `데이터베이스 접속 정보가 없습니다`로 멈춘다.
  - `PROJECT-RULES.md`(저장소 구성·코드 구조 그림)는 규칙 문서라 `develop`에서 고치지 않았다. `../MyDB`가 옆에 있어야 한다는 것과 새 폴더를 `main`에서 적어야 한다.
- 알려진 위험:
  - MyBrokers 는 README 에 "실서버 확인은 아직 하지 않았다"고 적혀 있다. 키움 실시간 주소의 경로가 MyTrader(`/api/websocket`, 2026-12-09까지 모의투자에서 동작)와 다르다(`/api/dostk/websocket`). 접속이 안 되면 `trading/day.py`의 `start_session`에서 `RealtimeSession(url=...)`을 준다.
  - `mytrader`는 실제 주문을 낸다. 첫 실행은 모의투자로 하고 `runtime/mytrader/<날짜>-mock.log`를 확인한다.
  - 계좌 잠금 이름과 주문 장부 테이블이 MyTrader 와 같다. 같은 계좌로 두 프로그램을 번갈아 돌리면 같은 장부(`주문계좌상태`)를 이어 쓴다.
  - `trading/app.py`의 텔레그램 전송이 `httpx`를 직접 import 한다. `httpx`는 MyBrokers 를 따라 설치될 뿐 이 프로젝트의 의존성 목록에는 없다.

## 2026-12-18 ZeroMQ 도우미 코드를 MyZeroMQ 라이브러리로 교체(`develop`)

- 완료 범위: 따로 적어 둔 도우미 코드를 MyZeroMQ 라이브러리(GitHub 태그 `v0.2.0`) 것으로 바꿨다. 동작과 통신 규격은 그대로다.
  - `consumer.py`: `ipc_dir`·`make`·`decode`·`send` 함수와 `Consumer._dealer`를 지우고 `myzeromq.protocol`의 `dealer`·`decode`·`make`·`send`를 쓴다.
    `make()`에 답할 요청 id 를 넘기는 2곳(`send_status`, ack)을 `re=`로 맞췄다. 바꾸기 전에 비교했고 소켓 옵션(`IDENTITY`·`IMMEDIATE`·`LINGER 200`)과 오류 처리가 같았다.
  - `Consumer`의 구조(상태 보고·제어 수신·요청 반복)는 그대로다. `myzeromq.Node`를 상속하지 않는다.
  - `dashlink.py`: `serve()`의 PUB·REP 소켓 다루기를 `myzeromq.pubrep.serve` 호출로 바꿨다. `handle()`은 바이트 대신 JSON 으로 푼 값(깨진 JSON 이면 `None`)을 받는다.
  - `pyzmq`는 `consumer.py`가 `zmq.asyncio.Context`를 직접 만들어서 의존성에 남겼다.
- 변경 파일: `pyproject.toml`·`uv.lock`(`myzeromq` 추가), `src/mydaytrader/consumer.py`·`dashlink.py`, `tests/test_consumer.py`(`decode`·`make`를 라이브러리에서 가져오고 `re=`로), `NOTE.md`, 이 문서.
- 프로그램 구조 또는 실행 흐름: 흐름은 같다. 달라진 것은 도우미 코드의 위치뿐이다.
- 검증 결과: `uv run python -X utf8 -m unittest discover -s tests -q` 14개 OK, `uvx pyflakes src tests` 출력 없음.
  임시 ipc 폴더에 MyZeroMQ 의 샘플 D·P(`myzeromq d`·`myzeromq p`)를 띄우고 이 프로그램을 임시 `dashboard.toml`(주소도 임시)로 붙였다:
  `myzeromq status`에 노드가 online 으로 보이고, 구독 요청에 P의 답(샘플 P는 `subscribe`를 몰라 `unknown_topic` 오류로 답한다)이 로그에 찍힌다.
  pub 주소에서 `status`·`data.summary`·`data.quotes`가 나오고, `stop`·`start`는 ok, 모르는 명령·딕셔너리가 아닌 요청은 `모르는 명령이에요`로 답한다. `myzeromq ctl ... pause`·`stop`도 듣고 `stop` 뒤 프로세스가 끝난다.
- 미완료 항목: 실제 게이트웨이에서 시세를 받는 것은 새 코드로 보지 않았다(돌고 있는 프로그램은 옛 코드 그대로 뒀다. 대시보드 설정 화면의 사용 스위치로 껐다 켜야 새 코드가 돈다).
- 알려진 위험: `uv sync`에 GitHub 의 MyZeroMQ 저장소를 읽는 SSH 키가 필요하다. 상태 보고·제어 수신 코드는 여기에 따로 남아 있어, 규격의 그 부분이 바뀌면 이 저장소도 고쳐야 한다.

## 2026-12-18 비밀값 파일 이름 바꾸기: `.key_env`, `.db_env`(`develop`)

- 완료 범위: 읽어 올 파일의 기본 이름을 바꿨다. 증권사 키 파일 `../.env` → `../.key_env`, 데이터베이스 설정 파일 `.env` → `.db_env`. 위치(한 단계 위 / 프로젝트 폴더)와 설정 항목 이름(`env_file`, `db_env_file`)은 그대로다.
  아래 같은 날의 두 절에 적힌 `../.env`·`.env`·`.env.example`은 이 이름으로 바뀌었다.
- 변경 파일: `settings.toml`, `src/mydaytrader/settings.py`(`ENV_FILE`, `DB_ENV_FILE`), `src/mydaytrader/consumer.py`(도움말), `.env.example` → `.db_env.example`,
  `.gitignore`(`.key_env`, `.db_env` 추가: 전에는 `.env`만 막혀 있었다), `tests/test_settings.py`, `docs/features.md`, `README.md`, `PROJECT-RULES.md`, `NOTE.md`, 이 문서.
- 검증 결과: 테스트 14개 OK, pyflakes 출력 없음. 실제 프로세스로 `증권사 키 파일 ../.key_env (파일이 없다)`, `데이터베이스 설정 없음, 설정 파일 .db_env (파일이 없다)`를 확인했다.
  `git check-ignore`로 `.key_env`·`.db_env`가 Git 에서 빠지는 것을 확인했다.
- 다시 바꿈(같은 날): 데이터베이스 설정 파일의 이름을 `.db_env` → `.sys_env`로 한 번 더 바꿨다(견본 `.sys_env.example`, `.gitignore`도 같이). 이 절과 아래 절들의 `.db_env`는 `.sys_env`로 읽는다.
  테스트 14개 OK, pyflakes 출력 없음, 실제 프로세스로 `설정 파일 .sys_env (파일이 없다)` 확인, `git check-ignore`로 `.sys_env` 확인.
- 설정 항목 이름도 바꿈(같은 날): `settings.toml`의 `env_file` → `broker_env_file`, `db_env_file` → `sys_env_file`. 코드의 이름도 맞췄다(`Settings.broker_env_file`·`sys_env_file`, `BROKER_ENV_FILE`·`SYS_ENV_FILE`).
  옛 이름은 읽지 않는다. 이 절과 아래 절들의 `env_file`·`db_env_file`은 새 이름으로 읽는다. 테스트 14개 OK, pyflakes 출력 없음, 실제 프로세스로 시작 로그 확인.
- 절로 묶음(같은 날): 두 항목을 `settings.toml`의 `[env_files]` 절 아래 `broker`·`sys`로 옮겼다(`settings.env_path`·`load`). 맨 위에 적은 `broker_env_file`·`sys_env_file`은 읽지 않는다.
  코드 안의 필드 이름(`Settings.broker_env_file`·`sys_env_file`)은 그대로다. `env_files`가 절이 아니면 종료 코드 1. 테스트 14개 OK, pyflakes 출력 없음, 실제 프로세스로 시작 로그 확인.
- 미완료 항목: `../.key_env`와 `.db_env` 파일은 만들지 않았다(비밀값 파일이라 사용자가 만든다). 지금은 둘 다 없어 "파일이 없다"로 뜬다.
- 알려진 위험: `../.env`는 MyGateway 등 다른 프로젝트가 읽으므로 이름을 바꾸지 말고 복사해야 한다.

## 2026-12-18 데이터베이스 설정 파일을 증권사 키 파일과 나누기(`develop`)

- 완료 범위: 비밀값을 파일 두 개로 나누고 `settings.toml`에 각각의 위치를 적는다.
  증권사 키 파일은 전과 같이 `env_file`(기본 `../.env`), 데이터베이스 설정 파일은 `db_env_file`(기본 프로젝트 폴더의 `.env`)이다.
  데이터베이스 설정 파일의 키는 `DB_HOST`·`DB_PORT`·`DB_USER`·`DB_PASSWORD`·`DB_NAME`이다(MyOrganizer 와 같은 이름).
- 없앤 것: 같은 날 먼저 만든 `settings.toml`의 `[database]` 절(커밋하지 않은 채 이 방식으로 바꿨다). 이제 그 절은 읽지 않는다.
- 변경 파일: `settings.toml`(`db_env_file` 줄), `.env.example`(새로 만듦: 데이터베이스 설정 파일 견본), `src/mydaytrader/settings.py`(`Settings`·`env_path`·`load`·`database`),
  `src/mydaytrader/consumer.py`(`main`: 시작 로그), `tests/test_settings.py`, `docs/features.md`(4.1절), `README.md`, `PROJECT-RULES.md`, `NOTE.md`, 이 문서.
- 실행 흐름: `main` → `settings.load(--settings 파일)` → 두 경로를 `env_path`로 구해 각각 읽음 → `Settings(env_file, env, db_env_file, database)`.
  데이터베이스 값은 `db_env_file`과 환경변수에서만 읽는다(증권사 키 파일의 `DB_` 값은 읽지 않는다). `DB_` 값이 하나도 없으면 `database`는 `None`.
  시작 로그: `증권사 키 파일 …`, `데이터베이스 사용자@호스트:포트/이름, 설정 파일 …`.
- 검증 결과: 테스트 14개 OK(데이터베이스: 파일 없음, 증권사 키 파일의 `DB_` 값을 읽지 않음, 기본 포트 3306, `repr`에 비밀번호 없음, 위치 바꾸기, 잘못된 포트 3가지), pyflakes 출력 없음.
  실제 프로세스로 확인: 기본 설정 → `데이터베이스 설정 없음, 설정 파일 .env (파일이 없다)`, 값을 채운 파일 → `me@db.test:3306/trade`(로그 파일에 비밀번호 없음), `DB_PORT=abc` → "시작하지 못했다".
- 미완료 항목: 프로젝트 폴더의 `.env`를 만들지 않았다(사용자가 `.env.example`을 복사해 채운다). 데이터베이스에 접속하는 코드와 드라이버 의존성이 없다.
- 알려진 위험: 지금 `../.env`에 있는 `DB_` 값은 더 이상 읽히지 않는다. 프로젝트 폴더의 `.env`로 옮겨야 한다.
  `DB_HOST` 등이 비어 있어도 뜬다. 접속 코드를 붙일 때 빈 값을 검사해야 한다.

## 2026-12-18 설정 파일로 .env 위치 지정(`develop`)

- 완료 범위: 증권사 키를 담은 `.env` 파일의 위치를 설정 파일 `settings.toml`의 `env_file`로 지정할 수 있다. 기본 위치는 `../.env`(프로젝트 폴더의 한 단계 위)다.
  MyGateway 의 `settings.py`에서 `.env`를 찾고 읽는 부분만 옮겼다(같은 `env_file` 이름, 같은 기본값).
- 변경 파일: `settings.toml`(새로 만듦), `src/mydaytrader/settings.py`(새로 만듦: `read_env`, `load_env`), `src/mydaytrader/consumer.py`(`main`: `--settings` 옵션, 시작 로그),
  `tests/test_settings.py`(새로 만듦), `docs/features.md`(4.1절), `README.md`, `PROJECT-RULES.md`, `NOTE.md`, 이 문서.
- 실행 흐름: `main`이 `settings.load_env(--settings 파일)`을 불러 `.env` 경로와 키(파일 값 + 환경변수, 환경변수가 이긴다)를 받고, 시작할 때 `.env 위치 …`를 로그에 한 줄 남긴다.
  상대 경로는 `settings.toml`이 있는 폴더 기준이다. `settings.toml`이나 `.env`가 없어도 뜬다. `env_file`이 문자열이 아니거나 TOML 문법이 틀리면 종료 코드 1.
- 검증 결과: 테스트 13개 OK(새 2개: 기본 위치·상대 경로·절대 경로, `.env` 없음·잘못된 `env_file`), pyflakes 출력 없음.
  임시 ipc 폴더로 실제 프로세스를 띄워 확인: 기본 `settings.toml` → `.env 위치 ../.env`, 없는 설정 파일 → 기본 위치와 `(파일이 없다)`, `env_file = 3` → "시작하지 못했다".
- 미완료 항목: 읽은 키를 쓰는 코드가 없다(증권사 연동을 붙일 때 `main`의 `env`를 넘긴다). 대시보드 설정 화면에서 고치는 기능은 만들지 않았다.
- 알려진 위험: `.env`가 없어도 조용히 뜬다(로그의 `(파일이 없다)`로만 안다). 키가 필요한 기능을 붙일 때 빠진 키를 검사해야 한다.

## 2026-12-17 MyDashboard → MyOrganizer 이름 정리(`develop`)

- 완료 범위: 프로젝트 전체에서 대시보드 프로그램의 이름 `MyDashboard2`·`MyDashboard`를 `MyOrganizer`로 바꿨다. 동작은 소켓 주소만 달라졌다.
  - 이름: `dashboard.toml`의 주석, `README.md`, `docs/features.md`, `NOTE.md`, `consumer.py`·`dashlink.py`의 주석과 `--dashboard` 도움말.
  - 설정 파일 이름 언급: `mydashboard2.toml` → `myorganizer.toml`.
  - 소켓 주소: `/tmp/mydashboard-mydaytrader-*.sock` → `/tmp/myorganizer-mydaytrader-*.sock`.
- 바꾸지 않은 것: 등록 파일 이름 `dashboard.toml`, `--dashboard` 옵션, `dashlink.py` 파일 이름(대시보드 프로그램이 `dashboard.toml`이라는 이름으로 찾는다).
  이 문서의 지난 기록(아래 절들)은 그때의 이름 그대로 둔다. "대시보드"라는 일반 낱말도 그대로다.
- 변경 파일: `dashboard.toml`, `src/mydaytrader/consumer.py`, `src/mydaytrader/dashlink.py`, `README.md`, `docs/features.md`, `NOTE.md`, 이 문서.
- 검증 결과: 테스트 11개 OK, pyflakes 출력 없음. 대시보드의 실제 로더로 `dashboard.toml`을 읽어 새 주소가 읽히는 것을 확인했다.
  기록 문서 밖에 `mydashboard`라는 글자가 남지 않은 것을 `grep`으로 확인했다(`NOTE.md`의 옛 이름·옛 소켓 파일 설명은 일부러 남겼다).
- 미완료 항목: 대시보드 프로젝트 자체는 아직 `MyDashboard` 폴더·`mydashboard` 패키지·`mydashboard.toml`이다(이 저장소 밖). 떠 있는 대시보드에는 "설정 다시 읽기"가 필요하다.
- 알려진 위험: 없음(주소는 이 파일의 `[link]`를 양쪽이 읽으므로 이름이 무엇이든 붙는다).

## 2026-12-17 대시보드 소켓 주소 변경과 소켓 파일 새로 만들기(`develop`)

- 완료 범위: `dashboard.toml`의 ZeroMQ 주소를 `mydashboard2-…`에서 `mydashboard-…`로 바꿨다. `--dashboard`로 뜰 때마다 그 주소의 소켓 파일을 지우고 새로 만든다.
- 변경 파일: `dashboard.toml`(`[link]`의 `pub`·`control`), `src/mydaytrader/dashlink.py`(`serve`: bind 전에 ipc 소켓 파일 삭제),
  `tests/test_dashlink.py`(남은 파일 위에 띄우기), `docs/features.md`(3절), `NOTE.md`, 이 문서.
- 실행 흐름: `dashlink.serve`가 `pub`·`control` 주소가 `ipc://`면 그 경로의 파일을 지운 뒤 bind 한다. `tcp://` 주소는 건드리지 않는다.
- 검증 결과: 테스트 11개 OK(소켓 자리에 일반 파일을 미리 둔 채로 뜨는지 포함), pyflakes 출력 없음.
  임시 경로로 실제 프로세스를 띄워 확인: 일반 파일이 있던 자리에 소켓이 생김 → `kill -9` 뒤 파일이 남음 → 다시 띄우면 새 파일(inode 가 바뀜)로 뜸.
- 미완료 항목: 떠 있는 대시보드에는 "설정 다시 읽기"를 눌러야 새 주소가 반영된다. 화면으로는 보지 못했다.
- 알려진 위험: 같은 주소로 하나가 떠 있는데 또 띄우면, 나중 것이 소켓 파일을 지우고 새로 만들어 먼저 뜬 것은 대시보드에서 끊긴다(전에도 나중 것이 주소를 빼앗았다).
  정상 종료해도 소켓 파일은 남는다(다음 실행 때 지워진다). 옛 주소의 파일 `/tmp/mydashboard2-mydaytrader-*.sock`은 지우지 않았다.

## 2026-12-17 프로젝트 규칙과 develop 브랜치

- 완료 범위: `PROJECT-RULES.md`를 만들었다(저장소 구성, 함께 갱신할 문서, 브랜치 표, 폴더 구조, 테스트·검증 명령). `develop` 브랜치를 만들었다.
  코드 작업은 `develop`, 단순한 문서 작업과 규칙 문서는 `main`에서 한다. 코드는 바꾸지 않았다.
- 변경 파일: `PROJECT-RULES.md`(새로 만듦), `README.md`, `NOTE.md`, 이 문서.
- 미완료 항목: 없음.

## 2026-12-17 MyGateway 샘플 C 기능 구현

- 완료 범위: MyGateway 의 확인용 샘플 C(`src/mygateway/sample.py`)가 하는 일을 이 프로그램의 소비자에 그대로 구현했다.
  종목 5개 구독, 10초마다 가장 오래된 하나 교체, 종목별 시세 수와 잘못 온 시세 수 집계, 주기마다 시세 표, 요청·응답 로그와 로그 파일, 끝날 때 전부 해지.
  전의 "topic 하나를 1초마다 요청" 동작과 `--topic`은 없앴다(게이트웨이가 샘플 topic 을 지워 쓸 데가 없다).
  대시보드 연결도 맞췄다: 숫자(구독 종목·받은 시세·잘못 온 시세), 페이지 "시세"(숫자 카드, 시세 표), `standard_commands = true`.
- 변경 파일: `src/mydaytrader/consumer.py`(`CODES`, `_ask`·`quotes`·`_table`·`_rotate`·`_receive`, 명령줄 옵션, 로그 파일),
  `src/mydaytrader/dashlink.py`(`STATES`·`COMMANDS` 문구, `status`의 숫자, `data()`), `dashboard.toml`(페이지 `quotes`, `standard_commands`),
  `tests/test_consumer.py`(다시 씀, 7개), `tests/test_dashlink.py`(4개), `docs/features.md`, `README.md`, `NOTE.md`.
- 샘플과 다른 점: 기본 id 가 `c.daytrader`(샘플은 `c.sample.<pid>`), 로그 파일 이름이 `mydaytrader-<id>.log`,
  `payload`·`topic`의 틀이 다른 메시지를 버리고 `bad`로 센다(샘플은 그런 메시지에 죽을 수 있다), `--dashboard` 연결이 있다.
- 실행 흐름: `Consumer.run()`이 `_rotate`(구독·교체), `_receive`(답과 시세 받기), `_heartbeat`·`_control_loop`(D), 옵션으로 `dashlink.serve`를 함께 돌린다.
  `_ask`가 요청을 보내고 `_receive`가 `re`로 그 답을 찾아 넘긴다. `re`가 없는 `data`는 시세로 센다.
- 검증 결과:
  - `uv run python -X utf8 -m unittest discover -s tests`: 11개 OK(세 번 되풀이). `uvx pyflakes src tests`: 출력 없음.
  - MyGateway 의 실제 `Producer`를 가짜 증권사(`tests/fakefeed.py`)로 임시 ipc 폴더에 띄우고 `uv run mydaytrader` 둘(`c.t1`·`c.t2`, 2개 구독, 1초 교체)을 6초 붙였다:
    게이트웨이 구독표에 두 C가 종목마다 따로 잡혔고, 겹친 종목에서 `구독자 2명` 응답, 표에 체결가·체결수가 찼고, `잘못 온 시세` 0,
    하나를 끝내면 그 C의 구독만 사라졌고 둘 다 끝내면 구독표가 비었다.
  - 대시보드의 실제 로더(`mydashboard.module.load_module`)로 이 폴더의 `dashboard.toml`을 읽었다: 명령 `start`·`stop`, 페이지 `quotes`와 부품 셋.
- 미완료 항목: 실제 증권사(토스) 시세로는 붙여 보지 않았다(호가 칸은 테스트의 가짜 데이터로만 확인). 브라우저 화면도 보지 못했다.
- 알려진 위험: 여러 개를 띄우면 구독 종목이 최대 12개까지 늘어 증권사 동시 구독 한도를 넘을 수 있다(그러면 `bad_params`로 실패하고 로그에 남는다).
  문서의 "MyDashboard2"는 옛 이름이다(대시보드 폴더·패키지가 `MyDashboard`·`mydashboard`로 바뀌었다). 소켓 파일 이름과 동작에는 영향이 없다.

## 2026-12-17 MyDashboard2 페이지와 부품

- 완료 범위: MyDashboard2 모듈에 서브메뉴 "수신 현황"(`/m/mydaytrader/data`)과 부품 셋(숫자 카드, 마지막으로 받은 데이터 표, 안내 문구)을 넣었다.
  실행 명령에 `--no-active`를 더했다(대시보드가 띄울 때마다 로그에 찍히던 uv 의 `VIRTUAL_ENV` 경고를 없앤다).
- 변경 파일: `dashboard.toml`(`[[pages]]`·`[[pages.parts]]`, `command`), `src/mydaytrader/dashlink.py`(`data()`, `serve`의 발행),
  `tests/test_dashlink.py`(`test_page_data`), `docs/features.md`(3.1절), `README.md`, `NOTE.md`. `consumer.py`는 바꾸지 않았다.
- 실행 흐름: `dashlink.serve`가 1초마다(그리고 명령 직후) `status`에 이어 `data()`의 주제마다 `data.<주제>`를 발행한다.
  `summary`는 `Consumer.counters`에서, `last`는 `Consumer.last`에서 만든다. 받은 데이터가 없으면 `last`는 발행하지 않는다.
- 검증 결과:
  - `uv run python -X utf8 -m unittest discover -s tests`: 9개 OK. `uvx pyflakes src tests`: 출력 없음.
  - MyDashboard2 의 실제 코드(`load_module`·`ZmqLink`·`parts.as_rows`)로 확인: 이 폴더의 `dashboard.toml`에서 페이지 `data`와 부품 셋이 읽힌다.
    임시 경로 복사본과 시험용 샘플 P로 실행 → `summary`·`last` 수신, `last`가 이름-값 표 4줄로 읽힘, 로그에 `VIRTUAL_ENV` 경고 없음.
- 미완료 항목: 브라우저 화면(모양, 서브메뉴)은 보지 못했다. 떠 있는 대시보드(8810)에는 "설정 다시 읽기"를 눌러야 반영된다.
- 알려진 위험: 없음(대시보드로 가는 발행이 1초에 메시지 1개에서 3개로 늘었다).

## 2026-12-17 기능 목록 문서

- 완료 범위: 지금 구현된 기능을 `docs/features.md`에 정리했다. `CLAUDE.md` 4절에 이 문서를 함께 갱신할 문서로 더했다. 코드는 바꾸지 않았다.
- 변경 파일: `docs/features.md`(새로 만듦), `CLAUDE.md`, `README.md`, `NOTE.md`.
- 검증 결과: 문서의 값(옵션 기본값, `counters` 이름, 상태값, 명령)을 `consumer.py`·`dashlink.py`·`dashboard.toml`과 대조했다.

## 2026-12-17 MyDashboard2 모듈 연결

- 완료 범위: MyDashboard2 의 모듈 규격(`docs/module-guide.md` 4.1절, ZeroMQ)대로 붙는다. 대시보드가 프로세스를 띄우고 끄며, 상태를 보고 `start`·`stop`을 보낸다.
- 변경 파일: `dashboard.toml`(새로 만듦), `src/mydaytrader/dashlink.py`(새로 만듦), `src/mydaytrader/consumer.py`(`link` 인자, `--dashboard` 옵션),
  `tests/test_dashlink.py`(새로 만듦), `README.md`, `NOTE.md`. 코드는 MyScalpingTrader 의 같은 파일을 이름만 바꿔 옮겼다.
- 실행 흐름: `--dashboard dashboard.toml`을 주면 `[link]`의 `pub`(PUB)·`control`(REP) 주소를 bind 한다.
  1초마다 `status`(C의 `running` → `running`, `paused` → `idle`, 숫자: 요청·수신·오류)를 발행한다.
  `stop` 명령은 C를 `paused`로, `start`는 `running`으로 바꾼다. 옵션이 없으면 전과 똑같이 C로만 돈다.
- 검증 결과:
  - `uv run python -X utf8 -m unittest discover -s tests`: 8개 OK. `uvx pyflakes src tests`: 출력 없음.
  - MyDashboard2 의 실제 코드(`load_module`·`ProgramProcess`·`ZmqLink`)로 확인: 이 폴더의 `dashboard.toml`이 오류 없이 읽힌다.
    소켓·ipc 폴더만 임시 경로로 바꾼 복사본으로 실행 → `running` 수신 → `stop`(`idle`) → `start`(`running`) → 모르는 명령 `ok: false` → 종료(`SIGTERM`으로 스스로 끝남).
- 미완료 항목: 떠 있는 대시보드(8810)를 다시 시작하지 않아 화면에서는 보지 못했다.
- 알려진 위험: 소켓 파일이 `/tmp/mydashboard2-mydaytrader-*.sock`으로 고정이라 같은 PC에서 둘을 띄우면 나중 것이 주소를 빼앗는다.

## 2026-12-17 초기 구성과 소비자(C)

기준일: 2026-12-17

### 완료 범위

- 프로젝트 초기화(`uv init --package .`, Python 3.13). 규칙 문서는 ScalpingTrader_devel 에서 가져왔다.
- MyZeroMQ 통신 규격(버전 1)의 소비자(C) 구현. `docs/guide-c.md` 8절 점검표의 8개 항목을 모두 채웠다.
- `uv add --editable ../MyBrokers`: 증권사 연동 패키지 `mybrokers`를 editable 의존성으로 추가. `import mybrokers` 확인, 테스트 5개 OK. 코드에서는 아직 쓰지 않는다.

### 변경 파일

- `src/mydaytrader/consumer.py`(새로 만듦), `src/mydaytrader/__init__.py`(진입점을 `consumer.main`으로)
- `tests/test_consumer.py`(새로 만듦)
- `docs/guide-c.md`(MyZeroMQ 에서 복사), `README.md`, `NOTE.md`, `pyproject.toml`·`uv.lock`(`pyzmq` 추가)

### 프로그램 구조와 실행 흐름

`uv run mydaytrader` → `Consumer.run()`이 작업 네 개를 함께 돌린다.

1. 요청: `interval`마다 P로 `data_req`를 보낸다(`paused`면 보내지 않는다). 보낸 `id`를 기억한다.
2. 수신: P의 `data`·`error`를 받아 `re`로 요청과 짝을 맞춘다. 짝이 없으면 버린다.
3. 상태 보고: `heartbeat`(1초)마다 D로 `status`를 보낸다.
4. 제어: D의 `status_req`에는 `status`로, `ctl`에는 `ack`와 `status`로 답한다. `stop`이면 끝낸다.

종료(`stop` 명령, `SIGINT`, `SIGTERM`)할 때는 `state`가 `stopped`인 `status`를 보내고 소켓을 닫는다.

### 검증 결과

- `uv run python -X utf8 -m unittest discover -s tests`: 5개 OK.
- `uvx pyflakes src tests`: 출력 없음.
- MyZeroMQ 의 샘플 P·D와 붙여 확인(임시 ipc 폴더): D에 `c.daytrader` 모듈이 `C`·온라인으로 나타나고 데이터 건수가 P와 같다.
  `pause`·`resume` 동작, 모르는 명령에 `ok: false`, P를 `pause`하면 `error paused` 수신,
  P를 껐다 켜도 C가 살아서 다시 받음, `stop` 뒤 프로세스 종료와 D의 `stopped`·오프라인 표시.

### 미완료 항목

- 매매 로직이 없다. 받은 데이터는 로그로 찍고 `Consumer.last`에 넣어 둘 뿐이다.
- 실제 P가 정해지지 않아 topic 은 샘플 P의 `time`이 기본값이다.
- `PROJECT-RULES.md`(브랜치 표 등)가 없다. 첫 커밋(`febf721`)은 `main`에 있고 push 했다.
- D를 끈 상태에서의 동작과 `SIGINT` 종료는 실제 프로세스로는 확인하지 않았다(P·D가 없는 경우는 테스트에 있다).

### 알려진 위험

- ipc 폴더에 쓸 수 있는 프로세스는 누구나 제어 명령을 보낼 수 있다(규격에 인증이 없다).
- 유실을 허용하는 규격이다. 답이 꼭 필요한 요청은 `timeout` 집계만 되고 다시 보내지 않는다.
