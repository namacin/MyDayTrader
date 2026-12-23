# 기능 목록

기준일: 2026-12-19. 지금 구현되어 있는 기능을 적는다. 기능을 추가·수정·삭제하면 같은 작업에서 이 문서를 고친다.
바뀐 이력과 검증 결과는 `docs/current-work-status.md`, 실행 방법은 `README.md`에 있다.

## 1. 한눈에 보기

| 번호 | 기능 | 상태 | 코드 |
| --- | --- | --- | --- |
| 2 | MyZeroMQ 규격(버전 1)의 소비자(C): 종목 구독·교체, 시세 집계 | 구현됨(실제 증권사 시세로는 미확인) | `src/mydaytrader/consumer.py` |
| 3 | MyOrganizer 모듈 연결, 페이지와 부품 | 구현됨(대시보드 화면으로는 미확인) | `src/mydaytrader/dashlink.py`, `dashboard.toml` |
| 4 | 명령줄 실행, 로그 파일 | 구현됨 | `src/mydaytrader/consumer.py`의 `main` |
| 4.1 | 설정 파일(`settings.toml`): 증권사 키 파일과 데이터베이스 설정 파일의 위치 | 구현됨(읽은 값을 쓰는 곳은 아직 없음) | `src/mydaytrader/settings.py`, `settings.toml`, `.sys_env.example` |
| 5 | 증권사 연동(`mybrokers`): 키움 TR·실시간 | 구현됨(실서버로는 미확인) | `src/mydaytrader/broker.py` |
| 5.1 | 장전 단계 명령(2~6단계)과 백테스트 | 2~5단계는 실제 DB 로 확인, 6단계(계좌)는 실서버 미확인 | `src/mydaytrader/stages.py`, `strategy/`, `backtest_cli.py` |
| 5.2 | 하루 자동매매 `mytrader` | 구현됨(테스트만 통과, 실서버·장중 미확인) | `src/mydaytrader/trading/` |

## 2. 소비자(C)

MyZeroMQ 규격에서 C가 지킬 내용은 `docs/guide-c.md`에 있다. `DEALER` 소켓 두 개로 P(`p.ipc`)와 D(`d.ipc`)에 붙는다.
P는 MyGateway(시세 게이트웨이)다. 하는 일은 MyGateway 의 확인용 샘플 C(`mygateway-sample`)와 같다.

### 2.1 종목 구독과 교체

| 항목 | 동작 |
| --- | --- |
| 구독 | 종목 `count`개(기본 5)를 구독한다. 요청은 `data_req`, `body`는 `{"topic": "subscribe", "params": {"code": "005930"}}` |
| 교체 | `interval`(기본 10초)마다 가장 오래 구독한 종목 하나를 `unsubscribe` 하고, 묶음의 다음 종목을 `subscribe` 한다 |
| 종목 묶음 | 기본 12개(`CODES`). 명령줄로 띄우면 실행할 때마다 순서를 섞는다. 묶음이 `count`개 이하면 시작하지 않는다 |
| 답 기다리기 | 요청마다 답(`re`가 요청의 `id`)을 10초(`REPLY_TIMEOUT`) 기다린다. `data`로 오면 성공, `error`거나 답이 없으면 실패 |
| 구독 실패 | 그 종목을 구독 목록에서 되돌리고, 그 주기에는 더 요청하지 않는다. 다음 주기에 다시 한다 |
| 해지 실패 | 구독 목록에 그대로 두고 다음 주기에 다시 해지한다 |
| 일시정지 중 | `state`가 `paused`면 종목을 바꾸지 않는다. 구독 중인 종목의 시세는 계속 받는다 |
| 끝날 때 | 구독 중인 종목을 모두 `unsubscribe` 한다(답은 기다리지 않는다) |

구독은 요청을 보내기 전부터, 해지는 답을 받을 때까지 "구독 중"으로 친다(그 사이에 온 시세는 정상이다).

### 2.2 시세 받기와 집계

P가 밀어 주는 시세는 `re`가 없는 `data`다. `body.topic`은 `trade`(체결) 또는 `orderbook`(호가)다.

| 항목 | 동작 |
| --- | --- |
| 정상 시세 | `payload.code`가 구독 중인 종목이고 `dst`가 내 id 면 종목별로 센다(`got`). 종목·topic 마다 받은 수와 마지막 `payload`를 든다(`last`) |
| 잘못 온 시세 | 구독하지 않은 종목이거나 `dst`가 내가 아니면 `stray`로 세고 경고를 남긴다. **0이어야 정상이다** |
| 시세 표 | 구독 중인 종목마다 한 줄(`quotes()`): 종목, 체결가, 수량, 체결시각, 매도1호가, 매도잔량, 매수1호가, 매수잔량, 체결수, 호가수 |
| 표의 칸 | 토스 `payload` 기준이다(`price`, `volume`, `exchange_time`, `asks`, `bids`). 다른 증권사라 칸이 없으면 빈 칸(로그에서는 `-`) |
| 틀이 다른 메시지 | 규격에 안 맞거나, `payload`가 객체가 아니거나, `topic`이 문자열이 아니면 버리고 `bad`로 센다 |

### 2.3 상태 보고

`heartbeat`(1초)마다, `ctl`을 처리한 직후, `status_req`를 받았을 때, 종료 직전(`stopped`)에 D로 `status`를 보낸다.

| `status`의 `body` | 값 |
| --- | --- |
| `role` / `kind` | `"C"` / `"daytrader"` |
| `state` | `running`, `paused`, `stopping`, `stopped` |
| `commands` | `["pause", "resume", "stop"]` |
| `detail` | `{"held": 구독 중인 종목 목록, "received": 받은 시세 수, "stray": 잘못 온 시세 수}` |
| `counters` | `rounds`(종목을 맞춘 횟수), `bad`(버린 메시지 수) |

### 2.4 제어(D → C)

| `cmd` | 동작 |
| --- | --- |
| `pause` | `state`를 `paused`로. 종목 교체를 멈춘다 |
| `resume` | `state`를 `running`으로 |
| `stop` | `state`를 `stopping`으로 하고 `ack`·`status`를 보낸 뒤, 구독을 모두 해지하고 프로세스를 끝낸다 |
| 그 밖 | `ok: false`로 답한다(문자열이 아닌 `cmd`도 같다) |

모든 `ctl`에 `ack`로 답하고 이어서 `status`를 한 번 보낸다.

### 2.5 실패했을 때

| 상황 | 동작 |
| --- | --- |
| P(게이트웨이)가 꺼져 있음 | 구독 요청이 실패하고("게이트웨이에 붙지 못했다") 다음 주기에 다시 한다. 죽지 않는다 |
| P가 다시 뜸 | 그쪽 구독표가 비는데 이쪽은 모른다. 종목이 한 바퀴 바뀌는 동안(`count` 주기) 저절로 맞는다 |
| D가 꺼져 있음 | `status`를 버리고 0.2초 뒤 다시 시도한다. 시세 흐름은 그대로다 |
| 쓸 수 없는 노드 id(`p`, `d`, `cli.`으로 시작, 허용 밖 글자, 65바이트 이상) | 시작하지 않고 한 줄로 알린 뒤 종료 코드 1 |
| 기본 ipc 폴더가 다른 사용자 소유 | 시작하지 않고 종료 코드 1 |
| `SIGINT`·`SIGTERM` | `stop` 명령과 같은 순서로 끝난다(구독 해지 → `stopped` 보고 → 소켓 닫기) |

## 3. MyOrganizer 모듈 연결

규격은 대시보드 저장소의 `docs/module-guide.md` 4.1절(ZeroMQ)이다. `--dashboard dashboard.toml`을 줄 때만 켜진다.
2절의 D 연결(`d.ipc`)과는 별개의 통로다.

| 항목 | 동작 |
| --- | --- |
| 등록 | `dashboard.toml`: id `mydaytrader`, 이름 "데이트레이딩", 실행 명령 `uv run --no-active mydaytrader --dashboard dashboard.toml`, `standard_commands = true`(시작·정지 버튼) |
| 소켓 | `[link]`의 `pub`(PUB)와 `control`(REP)을 bind 한다. 주소는 `/tmp/myorganizer-mydaytrader-{pub,control}.sock`. 실행할 때마다 남아 있던 소켓 파일을 지우고 새로 만든다 |
| 상태 발행 | 1초마다, 그리고 명령을 처리한 직후 `status`와 페이지 데이터(3.1절)를 발행한다 |
| 상태값 | C의 `running` → `running`("종목을 구독해 시세를 받고 있어요"), `paused` → `idle`("종목 교체를 멈췄어요"), 그 밖 → `idle` |
| 숫자(`metrics`) | 구독 종목, 받은 시세, 잘못 온 시세 |
| `start` 명령 | C의 `state`를 `running`으로(종목 교체를 다시 한다) |
| `stop` 명령 | C의 `state`를 `paused`로(종목 교체만 멈춘다). 프로세스는 남는다 |
| 증권사 고르기 | `dashboard.toml` 맨 위 표의 `brokers = ["kiwoom"]`(규격 2.5절). 대시보드 설정 화면의 "증권사" 구역에서 키움만 고를 수 있다 |
| `set_broker` 명령 | `args`의 `broker`가 `"kiwoom"`이면 `settings.toml`의 `[broker] name = "kiwoom"`을 확인하고(절이 없으면 파일 끝에 더한다) `ok: true`("키움을 골랐어요"). 그 밖의 값·`args` 없음은 `ok: false`("키움만 쓸 수 있어요"). 파일에 쓰지 못하거나 다른 내용의 `[broker]` 절이 있으면 `ok: false`. C의 상태와 상관없이 받는다. 기록일 뿐이라 이 값으로 접속이 바뀌지는 않는다(키움 고정, `broker.py`) |
| 그 밖의 명령, 깨진 JSON | `ok: false`로 답한다 |
| 끝나는 중(`stopping`)일 때의 명령 | 거절한다(끝나는 노드를 다시 살리지 않는다) |

### 3.1 페이지와 부품

`dashboard.toml`의 `[[pages]]`로 서브메뉴 "시세"(`/m/mydaytrader/quotes`)를 만든다. 부품은 적은 순서대로 위에서 아래로 나온다.
데이터는 `dashlink.py`의 `data()`가 만들고, 주제 이름이 `[[pages.parts]]`의 `topic`과 같아야 한다.

| 순서 | 부품(`kind`) | 주제 | 보이는 것 |
| --- | --- | --- | --- |
| 1 | `cards` | `summary` | 큰 숫자 넷: 구독 종목, 받은 시세, 잘못 온 시세, 교체 횟수 |
| 2 | `table` | `quotes` | "구독 중인 종목의 시세". 2.2절의 시세 표(종목마다 한 줄, 열 10개). 바뀐 칸 강조, 열 제목으로 정렬 |
| 3 | `text` | 없음 | 안내 문구 |

- 페이지에 명령 폼·줄 버튼은 없다. 시작·정지는 개요(`/m/mydaytrader`)에 있다.
- 구독 중인 종목이 없으면(게이트웨이가 꺼져 있을 때 등) `quotes`는 빈 목록이다.

서브메뉴 "포지션"(`/m/mydaytrader/positions`)과 "거래 내역"(`/m/mydaytrader/history`, 탭 주문·체결·취소)도 있다(2026-12-21, 사용자 요청).
칸은 MyScalpingTrader 의 같은 이름 메뉴와 같다(8803 의 보유 포지션·미체결 주문·오늘 거래 내역 카드). 주제 `position_summary`·`positions`·`orders`·`order_log`·`fills`·`trades`·`cancels`.
**지금은 늘 비어 있다**: 주문은 `mytrader`(`trading/app.py`)가 주문 DB(`mytrader_주문계좌상태`·`mytrader_주문일지`·`mytrader_주문체결`)에 쓰고, 대시보드가 띄우는 이 프로그램에는 없다. 화면에는 카드와 열 제목만 나온다(사용자 지시 "데이터가 없어도 카드는 그려줘").

## 4. 명령줄과 로그

`uv run mydaytrader [옵션]`

| 옵션 | 기본값 | 뜻 |
| --- | --- | --- |
| `--id` | `c.daytrader` | 노드 id. 여러 개를 동시에 띄우려면 서로 다르게 준다 |
| `--codes` | 기본 묶음 12개 | 돌려 가며 구독할 종목코드 묶음(`--count`보다 많아야 한다) |
| `--count` | `5` | 동시에 구독할 종목 수 |
| `--interval` | `10.0` | 종목 하나를 바꾸는 주기(초) |
| `--ipc-dir` | `$MYZEROMQ_IPC_DIR` 또는 `/tmp/myzeromq-<uid>` | ipc 소켓 폴더. 게이트웨이·D와 같아야 한다 |
| `--log-dir` | `runtime` | 로그 폴더. 파일 이름은 `mydaytrader-<id>.log` |
| `--dashboard` | 없음 | MyOrganizer 등록 파일. 주면 3절의 연결을 켠다. 파일을 못 읽으면 종료 코드 1 |
| `--settings` | `settings.toml` | 설정 파일(4.1절). 문법이나 값의 틀이 틀리면 종료 코드 1 |

로그는 화면과 로그 파일에 함께 남는다(`runtime/`은 Git 에 넣지 않는다).

| 로그 | 뜻 |
| --- | --- |
| `요청 subscribe 005930` / `응답 subscribe 005930 구독자 2명` | 보낸 요청과 게이트웨이의 답. `구독자`는 그 종목을 구독 중인 프로그램 수 |
| `구독 중 [...] / 잘못 온 시세 0`과 그 아래 표 | 주기마다 한 번. 시세는 종목당 초당 여러 건이라 하나하나 찍지 않는다 |
| `잘못 온 시세: 종목 …` | 구독하지 않은 종목이나 남 앞으로 된 시세가 왔다. 한 번도 나오지 않아야 정상이다 |
| `실패 subscribe …: …` | 게이트웨이의 오류 답(`feed_down`, `bad_params` 등), 10초 안에 답 없음, 게이트웨이에 붙지 못함 중 하나 |
| `종료: 해지 요청 … / 받은 시세 … / 잘못 온 시세 …` | 끝날 때 한 번 |
| `증권사 키 파일 ../.key_env` | 시작할 때 한 번. 파일이 없으면 뒤에 `(파일이 없다)`가 붙는다. 키 값은 찍지 않는다 |
| `데이터베이스 사용자@호스트:포트/이름, 설정 파일 .sys_env` | 시작할 때 한 번. `DB_` 값이 하나도 없으면 `데이터베이스 설정 없음`. 비밀번호는 찍지 않는다 |

### 4.1 설정 파일: 증권사 키 파일과 데이터베이스 설정 파일의 위치

비밀값은 `.env` 형식(`키=값`)의 파일 두 개(`.key_env`, `.sys_env`)에 나눠 두고, `settings.toml`에는 그 두 파일의 위치만 적는다. 시작할 때 `settings.load()`가 읽는다.
읽은 값을 쓰는 코드는 아직 없다(증권사 연동, 데이터베이스 접속을 붙일 때 쓴다).

| `settings.toml`의 `[env_files]` 절 항목 | 담는 것 | 지금 값 = 줄이 없을 때의 기본 위치 |
| --- | --- | --- |
| `broker` | 증권사 키 | `../.key_env`(프로젝트 폴더의 한 단계 위. 여러 프로젝트가 같이 쓴다) |
| `sys` | 데이터베이스(MariaDB) 접속 정보: `DB_HOST`, `DB_PORT`, `DB_USER`, `DB_PASSWORD`, `DB_NAME`(주문 DB), `DB_OHLCV_NAME`(시세 DB, 비우면 `DB_NAME`) | `.sys_env`(프로젝트 폴더. Git 에 넣지 않는다. 견본은 `.sys_env.example`) |

두 항목에 똑같이 적용되는 규칙:

| 경우 | 동작 |
| --- | --- |
| `settings.toml`이나 `[env_files]` 절이 없다 | 두 파일 모두 기본 위치를 읽는다 |
| 상대 경로 | 실행한 폴더가 아니라 `settings.toml`이 있는 폴더 기준 |
| 절대 경로, `~` | 그대로 쓴다 |
| 가리킨 파일이 없다 | 죽지 않고 운영체제 환경변수만 쓴다. 로그에 `(파일이 없다)` |
| 같은 이름이 파일과 환경변수에 다 있다 | 환경변수가 이긴다 |
| 경로가 문자열이 아니거나 비었다, `env_files`가 절이 아니다, TOML 문법 오류 | "시작하지 못했다", 종료 코드 1 |

파일은 한 줄에 `키=값` 하나로 읽는다. 빈 줄과 `#`으로 시작하는 줄은 넘기고, 값을 감싼 따옴표는 뗀다.
값 뒤의 주석(`키=값 # 설명`), `export 키=값`, 여러 줄 값은 다루지 않는다.

데이터베이스 접속 정보는 `[env_files]`의 `sys`가 가리키는 파일(과 환경변수)에서만 읽는다. 증권사 키 파일에 `DB_` 값이 있어도 읽지 않는다.

| 경우 | 결과 |
| --- | --- |
| `DB_` 값이 하나도 없다 | 데이터베이스 설정 없음(`None`) |
| `DB_PORT`가 없다 | `3306` |
| `DB_PORT`가 1~65535 정수가 아니다 | "시작하지 못했다", 종료 코드 1 |
| 그 밖의 값이 비었다 | 빈 문자열로 둔다(접속하는 코드가 생기면 그쪽에서 검사한다) |

## 5. 의존성

| 패키지 | 쓰는 곳 |
| --- | --- |
| `pyzmq` | 2절, 3절의 소켓 |
| `myzeromq`(MyZeroMQ 라이브러리, GitHub 태그 `v0.2.0`) | 2절의 규약 도우미(`make`·`decode`·`send`·`dealer`), 3절의 PUB·REP 소켓 다루기(`pubrep.serve`) |
| `mybrokers`(MyBrokers 라이브러리, GitHub `main` 브랜치) | 키움 OAuth·REST(TR)·실시간 세션(`broker.py`, `trading/`) |
| `mydb[mariadb]`(MyDB 라이브러리, GitHub `main` 브랜치) | DB 접속·주문 장부(`db.py`, `trading/order_store.py`) |
| `polars`·`connectorx`·`pyarrow`·`exchange-calendars` | 일봉 읽기·지표 계산, 거래일 달력 |

## 5.1 장전 단계 명령과 백테스트

MyTrader 의 `stages.py`·`strategy/`·`backtest_cli.py`를 옮겼다. 계산 로직은 그대로이고 DB 읽기는 MyDB 의 접속 정보(`db.database().uri()`)를 쓴다.

| 명령 | 단계 | 읽는 것 | 저장하는 파일(`.trading-state/select/<매매일>/`) |
| --- | --- | --- | --- |
| `calc-indicator` | 2 | DB 일봉·지수·종목마스터 | `indicators.json` |
| `market-trend` | 3 | 2단계 결과 | `market-trend.json` |
| `select` | 4 | 3단계 결과, DB 일봉 | `candidates.json` |
| `stock` | 5 | 4단계 결과, DB 종목마스터 | `stocks.json` |
| `account` | 6 | 5단계 결과, 키움 계좌(kt00001·kt00018·ka10075) | `account.json` |
| `stages` | - | 없음 | 없음(명령 목록 출력) |
| `backtest` | - | DB 일봉 | `runtime/backtest.csv` |

- 옵션 `--only`·`--result`·`--start`·`--end`·`--df`는 MyTrader 와 같다.
- 일봉·지수·종목마스터는 시세 DB(`DB_OHLCV_NAME`)에서, 주문 장부는 주문 DB(`DB_NAME`)에서 읽고 쓴다(`db.py`의 `database(ohlcv=True)`).
- 1단계(수집)가 없다. DB 일봉을 읽는 2·4단계는 항상 일별주가정보·일별지수정보가 기준일(직전 거래일)까지 저장돼 있는지 확인하고, 모자라면 `앞 단계 자료 준비 안 됨`으로 멈춘다.
- 6단계는 키움 토큰을 받기 전에 `mytrader`가 실행 중인지(DB 의 계좌 잠금) 확인한다. 실행 중이면 시작하지 않는다.

## 5.2 하루 자동매매 `mytrader`

MyTrader 의 `trading/`(웹 대시보드 3개 파일 제외)을 옮겼다. 일정·신호·주문·대조 로직은 그대로다.

| 항목 | 동작 |
| --- | --- |
| 일정 | 08:01 장전 준비(2~6단계) → 09:00 실시간 구독 → 09:05 신규 매수 → 15:00 매수 마감·보유 전량 청산 → 15:30 계좌·장부 대조 후 종료 |
| 시세·주문 통보 | MyBrokers 의 키움 실시간 세션(`RealtimeSession`)으로 직접 받는다. 게이트웨이(소비자 C)의 시세는 쓰지 않는다 |
| 주문 | MyBrokers 의 키움 TR(kt10000 매수·kt10001 매도·kt10003 취소, 시장가). 보내기 직전에 주문 가능 시간을 다시 본다(`broker.TradingRest`) |
| 주문 장부 | 주문 DB(`DB_NAME`)의 `mytrader_주문계좌상태`·`mytrader_주문일지`·`mytrader_주문체결`에 저장(MyDB 전용 연결). 실행 내내 계좌 잠금 `mytrader-<계좌>`를 쥔다(MyTrader 와 같은 이름이라 둘을 같은 계좌로 함께 못 돌린다) |
| 환경 | 기본 모의투자. 실전은 키 파일의 `KIWOOM_ENVIRONMENT=real`과 `--confirm-real`이 둘 다 필요하다 |
| 휴장일 | 시작하지 않고 끝난다 |
| 알림 | 키 파일에 `TELEGRAM_BOT_TOKEN`·`TELEGRAM_CHAT_ID`가 있으면 주문·체결을 텔레그램으로 보낸다 |
| 로그 | `runtime/mytrader/<날짜>-<환경>.log` |

MyTrader 와 다른 점: 환경 이름이 `production` 대신 `real`이다(상태 폴더 `.trading-state/real/...`). 웹 대시보드가 없다. 장전 준비에서 수집하지 않는다.

## 6. 테스트

| 파일 | 확인하는 것 | 개수 |
| --- | --- | --- |
| `tests/test_consumer.py` | 2절: 메시지·인자 검사, 구독과 시세 표, 잘못 온 시세, 교체 뒤 게이트웨이 구독표와 일치, 구독 실패, 상태·제어, P·D 없이 살아 있기 | 7 |
| `tests/test_dashlink.py` | 3절: 상태 발행, 페이지 데이터(`summary`·`quotes`·빈 `fills`), `start`·`stop`, 잘못된 명령에도 답하기, 증권사 고르기(`set_broker`), 끝나는 노드를 살리지 않기 | 5 |
| `tests/test_trade_glue.py` | 5절: 설정 절 읽기, 마지막 저장일, 단계 목록, 환경 이름, 주문 시간 검사, 계좌 잠금 연결 | 11 |
| `tests/test_critical_fixes.py`·`test_order_management.py`·`test_day.py`·`test_exit_signals.py`·`test_market_trend.py`·`test_schedule.py`·`test_backtest.py` | 5.1·5.2절: MyTrader 에서 옮긴 테스트(계좌 대조, 주문 장부, 하루 매매, 청산 신호, 시장 동향, 일정, 백테스트) | 158 |
| `tests/test_settings.py` | 4.1절: 기본 위치(`../.key_env`), 상대·절대 경로, 파일이 없을 때, 잘못된 경로, 데이터베이스 설정 파일 읽기·기본 포트·위치 바꾸기·잘못된 포트, 고른 증권사 기록(`save_broker`: 새로 만들기·끝에 더하기·다시 쓰지 않기·다른 절이 있을 때) | 4 |

## 7. 없앤 기능

- (2026-12-17) `topic` 하나를 1초마다 요청하는 동작과 `--topic` 옵션, 그 집계(`sent`·`received`·`errors`·`timeout`·`unmatched`·`dropped`), 대시보드의 "수신 현황" 페이지.
  게이트웨이가 샘플 topic(`time` 등)을 없애고 구독 방식으로 바뀌어서 2.1절의 동작으로 바꿨다.
