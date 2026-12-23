# 작업 노트
마지막 업데이트: 2026-12-23 / 작업한 컴퓨터: lifeiseggs

## 현재 목표
- 게이트웨이에서 시세를 받는 소비자(C) 위에 데이트레이딩 로직을 올린다.

## 완료한 것
- 공용 라이브러리를 이 프로젝트에서 고치지 않는다는 규칙을 `PYTHON-RULES.md` 4절에 적음(2026-12-21, `main`, 사용자 요청).
- 프로젝트 초기화(`uv init --package .`), 규칙 문서를 ScalpingTrader_devel 에서 가져옴.
- 소비자 C 구현(`src/mydaytrader/consumer.py`), 테스트 5개 OK(`tests/test_consumer.py`), MyZeroMQ 샘플 P·D와 붙여 확인.
- `uv add --editable ../MyBrokers`로 `mybrokers` 패키지를 쓸 수 있게 함(`import mybrokers` 확인). 아직 코드에서 쓰지는 않는다.
- MyOrganizer(옛 이름 MyDashboard2) 모듈 연결: `dashboard.toml`, `src/mydaytrader/dashlink.py`, `--dashboard` 옵션. MyScalpingTrader 의 같은 코드를 옮겼다. 테스트 8개 OK.
- 기능 목록 문서 `docs/features.md`.
- MyOrganizer 페이지와 부품: `dashboard.toml`의 `[[pages]]`(수신 현황), `dashlink.py`의 `data()`. 테스트 9개 OK.
- MyGateway 샘플 C의 기능을 `consumer.py`에 옮김: 종목 구독·교체(`_ask`·`_rotate`), 시세 집계(`_receive`), 시세 표(`quotes`·`_table`), 로그 파일. 테스트 11개 OK.
  전의 "topic 을 1초마다 요청" 동작과 `--topic`은 없앴다(게이트웨이에 그 topic 이 없다).
- 대시보드 소켓 주소를 `myorganizer-mydaytrader-*.sock`으로 바꾸고(처음에는 `mydashboard2-`, 그다음 `mydashboard-`였다), 실행할 때마다 소켓 파일을 지우고 새로 만들게 함(`dashlink.serve`).
- 이름 정리: 코드 주석·문서·소켓 주소의 MyDashboard(2) 를 MyOrganizer 로 바꿈.
- 설정 파일 `settings.toml`의 `[env_files]`의 `broker`로 증권사 키 파일 위치 지정(기본 `../.key_env`): `src/mydaytrader/settings.py`의 `load`, `--settings` 옵션.
- 데이터베이스 접속 정보를 증권사 키와 다른 파일에서 읽음: `settings.toml`의 `[env_files]`의 `sys`(기본 이 폴더의 `.sys_env`, 키는 `DB_HOST` 등, 견본 `.sys_env.example`). 테스트 14개 OK.
- ZeroMQ 도우미를 MyZeroMQ 라이브러리로 교체(`develop`, 2026-12-18): `consumer.py`의 `ipc_dir`·`make`·`decode`·`send`·`_dealer` 삭제 → `myzeromq.protocol`,
  `dashlink.py`의 `serve()` → `myzeromq.pubrep.serve`(`handle()`은 JSON 으로 푼 값을 받는다). 테스트 14개 OK, 임시 폴더에서 샘플 D·P에 붙여 확인. 돌고 있는 프로그램은 다시 띄우지 않았다.

- MyTrader 의 `mytrader`를 옮김(`develop`, 2026-12-19): 2~6단계 명령(`stages.py`)·`strategy/`·`trading/`(하루 자동매매)·`backtest_cli.py`. `collect`·`realtime`·`dashboard`·`rebuild-adjustments`는 뺐다(사용자 지시).
  DB 는 MyDB(`db.py`), 키움은 MyBrokers(`broker.py`). 테스트 183개 OK. 2~5단계는 실제 DB 로 확인(후보 37종목), 키움에 붙는 6단계와 `mytrader`는 돌려 보지 않았다.
- 용어 정리 문서 `docs/glossary.md`(`develop`, 2026-12-19): 헷갈리기 쉬운 짝 표와 묶음 9개. `README.md` 문서 목록에 한 줄. 코드 변경 없음.
- MyOrganizer "모듈별 증권사 고르기"에 붙임(`develop`, 2026-12-20): `dashboard.toml`의 `brokers = ["kiwoom"]`, `dashlink.py` `handle`의 `set_broker`, `settings.py`의 `save_broker`, `settings.toml`의 `[broker] name`. 테스트 185개 OK. 대시보드 화면에서는 눌러 보지 않았다.

- MyOrganizer 메뉴 "포지션"·"거래 내역"(탭 주문·체결·취소)(`develop`, 사용자 요청, 2026-12-21): `dashboard.toml`, `dashlink.py`의 `data()`. **늘 빈 값**(카드·열 제목만). 채우려면 `data()`가 `mytrader`의 주문 DB(`mytrader_주문계좌상태`·`mytrader_주문일지`·`mytrader_주문체결`)를 읽거나 `mytrader`가 직접 발행한다(사용자 결정 대기). 칸은 MyScalpingTrader `enginelink.py`의 `order_rows`와 같게.

- `mybrokers`·`mydb` 의존성을 옆 폴더(editable)에서 GitHub 저장소(`main` 브랜치)로 바꿈(`develop`, 사용자 요청, 2026-12-21). 테스트 185개 OK.

- 시세 DB·주문 DB 분리(`develop`, 사용자 요청, 2026-12-23): `uv run mytrader`의 `DbError 1146` 해결. `.sys_env`의 `DB_OHLCV_NAME`(시세, `collectorapp`)과 `DB_NAME`(주문, `trader_test_db`),
  `db.py`의 `database(ohlcv=True)`, 주문 장부 테이블 이름에 `mytrader_` 접두사(MyTrader 와 같다). 테스트 185개 OK, `uv run stock` 실제 DB 로 OK(후보 40종목).

## 진행 중 (중간에 멈춘 곳)
- 하다 만 코드는 없다. DB 분리 작업은 `develop`에 커밋만 했다(`main` 머지·push 는 사용자가 요청하면 한다).

## 다음에 할 일 (우선순위 순)
- (매매) `uv run mytrader`를 다시 돌려 1146 이 없어졌는지 본다. `uv run account`(키움 토큰을 새로 받는다. 같은 앱키를 쓰는 프로그램이 떠 있지 않을 때)로 6단계를 확인한다.
- (매매) 거래일 아침에 모의투자로 `uv run mytrader`를 돌려 `runtime/mytrader/<날짜>-mock.log`를 본다. 실시간 접속이 안 되면 `trading/day.py` `start_session`의 `RealtimeSession`에 `url="wss://mockapi.kiwoom.com:10000/api/websocket"`을 준다.
- (대시보드) `mydaytrader`를 껐다 켠 뒤(새 코드) 대시보드 설정 화면(`/settings`)의 "증권사" 구역에서 키움을 고른다. "키움을 골랐어요"가 나오고 다른 모듈에서 키움이 "데이트레이딩 사용 중"으로 막히는지 본다.
- (매매) 소비자(C)가 받는 게이트웨이 시세와 `mytrader`를 이을지 정한다. 지금 `mytrader`는 키움 실시간을 직접 받는다(게이트웨이는 주문 통보를 주지 않는다).
0. 대시보드 설정 화면의 사용 스위치로 이 프로그램을 껐다 켜서 새 코드(라이브러리 사용)로 띄우고, 게이트웨이에서 시세를 받는지·현황과 모듈 화면이 전과 같은지 본다.
1. 장중에 실제 게이트웨이(토스)에 붙여 시세 표의 칸과 `잘못 온 시세 0`을 확인.
2. 대시보드(8810) 설정 화면의 "설정 다시 읽기"를 누르고(소켓 주소가 바뀌었다. 떠 있는 `mydaytrader`도 껐다 켠다) "데이트레이딩" 모듈과 서브메뉴 "시세"가 나오는지, 시작·정지가 듣는지 확인.
3. 비밀값 파일 두 개 만들기(사용자가 한다): 프로젝트 폴더에 `.sys_env`(`.sys_env.example` 복사), 한 단계 위에 `.key_env`(증권사 키).
   지금 있는 `../.env`는 이 프로그램이 읽지 않는다(MyGateway 등은 계속 `../.env`를 읽는다).
4. 받은 시세로 무엇을 할지(매매 로직) 정하기. 시세가 들어오는 곳은 `Consumer._receive()`다.

## 결정한 것 (왜 그렇게 했는지)
- MyZeroMQ 패키지를 의존성으로 걸지 않고 C에 필요한 부분만 `consumer.py` 한 파일에 적었다 → 안내서(`docs/guide-c.md`)가 문서 하나만 들고 가서 만들라고 한다.
- MyGateway 샘플 C의 동작을 따로 두지 않고 `Consumer`의 동작으로 바꿨다 → 게이트웨이가 샘플 topic 을 없애 전 동작은 쓸 데가 없다.
- 기본 id 는 샘플의 `c.sample.<pid>` 대신 `c.daytrader`로 뒀다 → 대시보드 모듈과 D의 노드가 같은 이름으로 이어 보인다. 여러 개는 `--id`로 띄운다.
- 시세 표는 값 목록(`quotes()`) 하나로 만들고 로그 글자 표(`_table()`)와 대시보드 표가 같이 쓴다 → 같은 계산을 두 번 적지 않는다.
- MyOrganizer 모듈 연결은 MyScalpingTrader 의 `dashlink.py`를 이름만 바꿔 옮겼다 → 같은 C이고 그쪽이 이미 이 방식으로 붙어 있다.
- 코드 작업은 `develop`, 단순한 문서 작업과 규칙 문서는 `main`에서 한다(사용자 지시, `PROJECT-RULES.md` 3절).

## 주의할 점 / 알려진 문제
- `set_broker`는 `--settings`로 준 파일이 아니라 저장소 루트의 `settings.toml`(`settings.SETTINGS_PATH`)에 기록한다. `[broker]` 절이 다른 내용으로 있으면 고쳐 쓰지 않고 `ok: false`로 답한다(손으로 고친다).
  `settings.toml`의 `[broker] name`은 기록일 뿐이다. 접속은 `broker.py`가 늘 키움으로 한다.
- 커밋하기 전에 `docs/glossary.md`(용어 정리)를 확인한다. 새 낱말을 더하고, 뜻이 바뀐 낱말을 고치고, 없어진 낱말은 지운다.
- `strategy/`·`trading/`·`stages.py`·`backtest_cli.py`·`time_utils.py`와 `tests/`의 7개 파일은 MyTrader(`../MyTrader_devel`)에서 옮긴 것이다. 로직 설명은 그쪽 `docs/`에 있다. 그쪽에서 로직을 고치면 여기도 맞춘다.
  환경 이름은 `real`이다(MyTrader 는 `production`). TR 은 `rest.run(TR(), 한글이름=값)`으로 부른다. KT00009 의 거래소 인자는 `거래소`다.
- 계좌 잠금 이름(`mytrader-<계좌>`)과 주문 장부 테이블이 MyTrader 와 같다. 같은 계좌로 두 프로그램을 함께 돌릴 수 없다.
- 단계 명령·`mytrader`는 실행한 폴더가 아니라 저장소 루트의 `settings.toml`·`strategy.toml`을 읽는다. 결과 파일(`.trading-state/`)·로그(`runtime/`)는 실행한 폴더에 생긴다.
- 규약의 도우미(`make`·`decode`·`send`·`dealer`)와 대시보드 연결의 소켓 코드는 MyZeroMQ 라이브러리(GitHub 태그 `v0.2.0`)에 있다. API 는 `/home/namacin/MyProjects/MyZeroMQ/README.md`의 "라이브러리로 쓰기".
  `make()`에 답할 요청 id 는 키워드 `re=`로 준다(넷째 자리에 그냥 주면 오류가 난다). `uv sync`에 GitHub 의 MyZeroMQ 저장소를 읽는 SSH 키가 필요하다.
  시험 실행은 임시 `dashboard.toml`로 한다: `pubrep.serve`가 bind 전에 소켓 파일을 지우므로, 진짜 `dashboard.toml`로 하나 더 띄우면 떠 있는 프로그램의 소켓 파일이 지워진다.
- ipc 폴더는 P·D와 같아야 한다(`MYZEROMQ_IPC_DIR` 또는 `--ipc-dir`, 기본 `/tmp/myzeromq-<uid>`).
- 노드 id(기본 `c.daytrader`)가 다른 C와 겹치면 먼저 붙은 쪽이 답을 받지 못한다.
- `dashlink.py`의 `status`·`handle`·`serve`는 MyScalpingTrader 것과 같은 코드다(`STATES`·`COMMANDS`의 문구, `data()`, 페이지는 이쪽 것이다). 공통 부분을 고치면 다른 쪽도 맞춘다.
- `dashboard.toml`의 부품 `topic`과 `dashlink.py` `data()`의 키는 이름이 같아야 한다. 다르면 화면에 "아직 받은 데이터가 없어요"만 나온다.
- 게이트웨이를 다시 띄우면 그쪽 구독표가 비는데 이쪽은 모른다. 종목이 한 바퀴 바뀌는 동안(기본 50초) 저절로 맞는다.
- 시세 표의 칸은 토스 `payload` 기준이다. 다른 증권사면 빈 칸이 나온다.
- 로그 파일(`runtime/mydaytrader-<id>.log`)은 계속 이어 쓰고 지우지 않는다.
- 대시보드 프로그램의 이름은 MyOrganizer 로 적는다(사용자 지시). 2026-12-17 현재 그 프로젝트의 폴더·패키지·설정 파일은 아직 `MyDashboard`·`mydashboard`·`mydashboard.toml`이다.
  등록 파일 이름 `dashboard.toml`과 `--dashboard` 옵션은 그 프로그램이 찾는 이름이라 바꾸지 않았다.
- 옛 소켓 파일 `/tmp/mydashboard2-mydaytrader-*.sock`, `/tmp/mydashboard-mydaytrader-*.sock`은 지우지 않았다. 옛 프로세스가 없으면 지워도 된다.
- 손으로 `uv run mydaytrader --dashboard dashboard.toml`을 띄운 채 대시보드에서 또 실행하면 같은 소켓 주소·노드 id 로 둘이 뜬다. 하나만 띄운다.
- 기능을 추가·수정·삭제하면 `docs/features.md`를 같은 작업에서 고친다(사용자 지시, `CLAUDE.md` 4절에 적어 둠).
- `docs/guide-c.md`는 복사본이다. 원본(MyZeroMQ 의 `docs/protocol.md`)이 바뀌면 다시 가져온다.
- 소비자(`consumer.py` `main`)는 설정에서 읽은 값(`conf.env`·`conf.database`)을 쓰지 않는다. 그 값은 매매 쪽(`db.py`·`broker.py`)이 쓴다. 소비자는 두 파일이 없어도 뜬다(로그에 `(파일이 없다)`).
  `settings.py`의 `read_env`는 MyGateway 것과 같은 코드다. `.env` 읽는 규칙을 고치면 그쪽도 맞춘다.
- `mybrokers`·`mydb`는 GitHub 저장소의 `main` 브랜치를 받는다(`pyproject.toml`의 `[tool.uv.sources]`, 2026-12-21 전에는 옆 폴더 editable).
  옆 폴더(`../MyBrokers`·`../MyDB`)를 고쳐도 여기 반영되지 않는다. GitHub 에 push 한 뒤 `uv lock --upgrade-package mybrokers`(또는 `mydb`)와 `uv sync`를 한다.
  MyDB 의 GitHub 기본 브랜치는 `develop`이라 `branch = "main"`을 지우면 다른 코드를 받는다.
- DB 는 둘이다: 시세 DB(`DB_OHLCV_NAME`=`collectorapp`, 수집 프로그램이 쓴다)와 주문 DB(`DB_NAME`=`trader_test_db`, 주문 장부). 시세를 읽는 코드는 `database(ohlcv=True)`를 쓴다.
  주문 장부가 MyTrader 와 같은 `trader_test_db`의 `mytrader_` 테이블이다. MyTrader 에서 테이블·DB 이름을 바꾸면 여기도 맞춘다.
- `PYTHON-RULES.md`의 도구 표(MariaDB·httpx·polars)와 PowerShell 명령은 참고 프로젝트 것 그대로다.
