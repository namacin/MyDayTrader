# MyDayTrader

MyZeroMQ 통신 규격(버전 1)의 소비자(C)로 동작하는 프로그램. 시세 게이트웨이(MyGateway)에 종목을 구독해 시세를 받는다.
여기에 MyTrader 의 하루 자동매매(`mytrader`)와 장전 단계 명령(2~6단계)을 옮겨 넣었다(아래 "매매 명령"). 두 부분은 아직 서로 이어져 있지 않다.

- 종목 5개를 구독하고, 10초마다 가장 오래된 하나를 해지하고 새 종목 하나를 구독한다(MyGateway 의 샘플 C `mygateway-sample`과 같은 동작).
- 받은 시세를 종목별로 세고, 주기마다 시세 표(마지막 체결·1호가·받은 수)를 로그에 남긴다. 구독하지 않은 종목의 시세는 "잘못 온 시세"로 센다.
- D(대시보드)에 상태를 1초마다 보고하고, D가 보내는 제어(`pause`·`resume`·`stop`)를 처리한다.
- 게이트웨이나 D가 꺼져 있어도 죽지 않고, 다시 뜨면 알아서 이어진다.

## 설치와 실행

증권사 API 라이브러리 `MyBrokers`, DB 라이브러리 `MyDB`, 통신 라이브러리 `MyZeroMQ`는 GitHub 저장소에서 받는다(`pyproject.toml`의 `[tool.uv.sources]`).
`MyBrokers`·`MyDB`는 `main` 브랜치, `MyZeroMQ`는 태그 `v0.2.0`이다. 받은 커밋은 `uv.lock`에 고정된다.
`uv sync`에는 GitHub 의 `namacin` 저장소를 읽는 SSH 키가 필요하다. 옆 폴더(`../MyBrokers` 등)는 없어도 된다.
라이브러리의 새 커밋을 받으려면 `uv lock --upgrade-package mybrokers`(또는 `mydb`)를 한 뒤 `uv sync`한다.

```sh
uv sync                                               # GitHub 에서 MyBrokers·MyDB·MyZeroMQ 를 받는다(SSH 키 필요)
uv run mydaytrader                                    # 노드 id c.daytrader, 종목 5개 구독, 10초마다 하나 교체
uv run mydaytrader --id c.day2 --count 7 --interval 5 # 하나 더 띄울 때는 id 를 다르게 준다
uv run mydaytrader --codes 005930 000660 035420 005380 000270 051910   # 종목 묶음을 직접 준다(--count 보다 많아야 한다)
```

| 옵션 | 기본값 | 뜻 |
| --- | --- | --- |
| `--id` | `c.daytrader` | 노드 id. 다른 C와 겹치면 안 된다(`p`, `d`, `cli.`으로 시작하는 id 는 쓸 수 없다). |
| `--codes` | 기본 묶음 12개 | 돌려 가며 구독할 종목코드 묶음. 실행할 때마다 순서를 섞는다. |
| `--count` | `5` | 동시에 구독할 종목 수. |
| `--interval` | `10.0` | 종목 하나를 바꾸는 주기(초). |
| `--log-dir` | `runtime` | 로그 폴더. 화면과 `mydaytrader-<id>.log`에 함께 남는다. |
| `--dashboard` | 없음 | MyOrganizer 등록 파일(`dashboard.toml`). 주면 그 `[link]` 주소로 상태·명령 소켓을 연다. |
| `--settings` | `settings.toml` | 설정 파일. `[env_files]` 절에 증권사 키 파일의 위치(`broker`, 기본 `../.key_env`)와 데이터베이스 설정 파일의 위치(`sys`, 기본 이 폴더의 `.sys_env`)를 적는다. |
| `--ipc-dir` | `$MYZEROMQ_IPC_DIR` 또는 `/tmp/myzeromq-<uid>` | ipc 소켓 폴더. 게이트웨이·D와 같아야 한다. |

게이트웨이(MyGateway 의 `uv run mygateway`)와 D는 따로 띄운다. 띄우는 순서는 상관없다.

```text
  종목       체결가     수량  체결시각   매도1호가(잔량)   매수1호가(잔량)  체결수  호가수
  105560    137,200        6  17:22:41        137,200(9)      137,100(106)       2       2
```

로그에 `잘못 온 시세: 종목 …`이 한 번도 나오지 않아야 정상이다. `실패 subscribe …: 게이트웨이에 붙지 못했다`면 게이트웨이가 떠 있지 않다.

## MyOrganizer 모듈

이 폴더의 `dashboard.toml`이 MyOrganizer 등록 파일이다. 대시보드의 `myorganizer.toml` `[modules] paths`에 이 폴더를 적고
대시보드를 다시 시작하면 "데이트레이딩" 모듈로 나타난다(규격: MyOrganizer 저장소의 `docs/module-guide.md`).

| 대시보드에서 | 일어나는 일 |
| --- | --- |
| 실행 | `uv run --no-active mydaytrader --dashboard dashboard.toml`을 띄운다 |
| 정지 / 시작 | 프로세스는 그대로 두고 종목 교체만 멈춘다 / 다시 한다(C의 `paused` / `running`). 구독 중인 종목의 시세는 계속 받는다 |
| 종료 | `SIGTERM`. 구독을 모두 해지하고 D에 `stopped`를 보고한 뒤 끝난다 |
| 상태 표시 | 1초마다 상태와 숫자 셋(구독 종목·받은 시세·잘못 온 시세)을 발행한다 |
| 설정 화면의 "증권사" | 키움만 고를 수 있다(`dashboard.toml`의 `brokers = ["kiwoom"]`). 고르면 `settings.toml`의 `[broker] name`을 확인하고(없으면 더한다) 대시보드가 "데이트레이딩 사용 중"으로 기록해 다른 모듈이 키움을 고르지 못한다 |
| 서브메뉴 "시세" | 숫자 카드 넷(구독 종목·받은 시세·잘못 온 시세·교체 횟수)과 구독 중인 종목의 시세 표 |

MyZeroMQ 의 D 연결(`d.ipc`)과는 별개의 통로다. 대시보드에는 모듈(`mydaytrader`)과 노드(`c.daytrader`) 양쪽으로 보인다.

## 매매 명령

MyTrader 의 `mytrader`에서 수집(`collect`)·실시간 확인(`realtime`)·웹 대시보드(`dashboard`)·수정주가 재계산(`rebuild-adjustments`)을 빼고 옮겼다.
DB 는 MyDB, 키움 접속(TR·실시간)은 MyBrokers 를 쓴다. DB 는 둘로 나눠 쓴다(MyTrader 와 같다): 일봉·지수·종목마스터는 수집 프로그램(collector)이 시세 DB(`.sys_env`의 `DB_OHLCV_NAME`, 예 `collectorapp`)에 미리 저장해 둬야 하고,
주문 장부(`mytrader_주문계좌상태` 등)는 주문 DB(`DB_NAME`, 예 `trader_test_db`)에 쓴다.

| 명령 | 하는 일 |
| --- | --- |
| `uv run calc-indicator` | 2단계: DB 일봉으로 코스피·코스닥 시장 동향 지표 계산, `indicators.json` 저장 |
| `uv run market-trend` | 3단계: 2 + 시장 상태(방향_변동성) 판정, `market-trend.json` 저장 |
| `uv run select` | 4단계: 3 + 종목(후보) 선정, `candidates.json` 저장 |
| `uv run stock` | 5단계: 4 + 후보에 종목명·매수/매도 전략 채우기, `stocks.json` 저장 |
| `uv run account` | 6단계: 5 + 키움 계좌(주문가능금액·보유·미체결) 조회, `account.json` 저장 |
| `uv run stages` | 위 명령 목록만 보여 준다(접속 없음) |
| `uv run mytrader` | 하루 자동매매. 2~6단계로 후보를 준비하고 장중에 **키움 계좌로 실제 주문을 낸다**(기본 모의투자, 실전은 `--confirm-real`) |
| `uv run backtest --start 2026-06-01` | 과거 일봉으로 선정 결과의 비용 차감 수익률 계산(주문·DB 쓰기 없음) |

- 단계 명령은 주문하지 않는다. 뒤 단계는 앞 단계를 포함하고, `--only`는 그 단계만, `--result`는 저장된 결과를 표로 보여 준다. 결과 파일은 `.trading-state/select/<매매일>/`에 둔다.
- 필요한 파일: 프로젝트 폴더의 `.sys_env`(DB 접속 정보), 한 단계 위의 `.key_env`(`KIWOOM_ENVIRONMENT`, `KIWOOM_MOCK_APP_KEY`·`SECRET_KEY`·`ACCOUNT_NUMBER` 등).
- 장 시각·동시 매매 종목 수·수수료율은 `settings.toml`의 `[market]`·`[trading]`, 전략 기준값은 `strategy.toml`에서 바꾼다.
- 단계·전략·주문의 자세한 설명은 MyTrader 저장소의 `docs/`(`program-flow.md`, `strategy-thresholds.md`, `modules/`)에 있다. 그 문서의 1단계와 `realtime`·`dashboard`는 여기에 없다.
- `mytrader`는 계좌의 모든 보유 종목에 손절·15시 전량 청산을 적용한다. 자동매매 전용 계좌에서만 실행한다(`uv run mytrader --help`).

## 구조

```text
src/mydaytrader/
├─ __init__.py    진입점(main)
├─ consumer.py    C: 소켓 두 개(P용·D용), 종목 구독·교체, 시세 집계와 표, 상태 보고, 제어 처리, 명령줄
├─ dashlink.py    MyOrganizer 모듈 연결: 상태·페이지 데이터 발행(PUB), start·stop·set_broker 명령(REP)
├─ settings.py    설정 읽기: settings.toml 이 가리키는 파일 두 개(.key_env, .sys_env)와 매매 설정([market]·[trading])을 읽는다
├─ db.py          MyDB 로 DB 접속 만들기, 마지막 저장일 조회, mytrader 실행 중 확인
├─ broker.py      MyBrokers 로 키움 접속 만들기, 주문 TR 을 보내기 직전의 주문 시간 검사
├─ time_utils.py  한국 시각, 장 시각, 거래일 달력
├─ stages.py      2~6단계 명령
├─ backtest_cli.py 백테스트 명령
├─ strategy/      지표 계산, DB 일봉 읽기, 시장 동향, 종목 선정, 진입·청산 판단, strategy.toml 읽기
└─ trading/       mytrader: 진입점(app), 하루 일정(schedule), 하루 매매(day), 주문 관리·장부(order_*), 계좌 조회(account)
strategy.toml            전략 기준값(시장 상태·후보 선정·매수 신호·손절/익절). 모든 항목이 있어야 한다
settings.toml            설정 파일(두 파일의 위치, 장 시각, 매매 설정). 비밀값은 적지 않는다
.sys_env.example          데이터베이스 설정 파일 견본(.sys_env 로 복사해 채운다. .sys_env 는 Git 에 넣지 않는다)
dashboard.toml           MyOrganizer 등록 파일(id, 실행 명령, 소켓 주소, 페이지와 부품)
tests/test_consumer.py   가짜 게이트웨이·D를 임시 ipc 폴더에 띄워 구독·교체·시세 집계·상태·제어 확인
tests/test_dashlink.py   대시보드 쪽 소켓(SUB·REQ)으로 상태 발행과 명령 확인
tests/test_settings.py   임시 폴더의 settings.toml·.env 로 두 파일의 위치와 읽기, 고른 증권사 기록 확인
tests/test_trade_glue.py 매매 코드를 MyDB·MyBrokers·설정에 잇는 부분 확인. 나머지 매매 테스트(test_day 등)는 MyTrader 에서 옮겼다
docs/guide-c.md          C 구현 안내서(MyZeroMQ 저장소에서 복사. 원본은 그쪽 docs/protocol.md)
```

규약의 도우미(메시지 만들기·검사, 기다리지 않고 보내기, DEALER 소켓 만들기)와 대시보드 연결의 PUB·REP 소켓 다루기는 이 저장소에 없다.
MyZeroMQ 라이브러리(`myzeromq.protocol`·`myzeromq.pubrep`, `pyproject.toml`에 GitHub 태그 `v0.2.0`)를 불러 쓴다. `uv sync`에 그 저장소를 읽는 SSH 키가 필요하다.

흐름: `DEALER` 두 개(identity = 노드 id)로 `p.ipc`와 `d.ipc`에 붙는다. 메시지는 프레임 하나짜리 JSON 이다.
`subscribe`·`unsubscribe` 요청(`data_req`)을 보내고 `re`가 그 요청의 `id`인 답을 10초 기다린다.
`re`가 없는 `data`는 게이트웨이가 밀어 준 시세(`trade`·`orderbook`)다. 자세한 동작은 `docs/features.md`.

## 문서

- `docs/features.md` 지금 구현되어 있는 기능 목록
- `docs/glossary.md` 용어 정리(문서·설정·로그·코드에서 쓰는 낱말의 뜻)
- `CLAUDE.md` 작업 절차, `PROJECT-RULES.md` 프로젝트 규칙(브랜치 표, 테스트 명령), `PYTHON-RULES.md` 파이썬 규칙
- `docs/guide-c.md` 소비자(C) 구현 안내서, `docs/current-work-status.md` 작업 상태, `NOTE.md` 작업 노트

## 테스트

```sh
uv run python -X utf8 -m unittest discover -s tests -q
uvx pyflakes src tests
```
