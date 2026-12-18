# MyDayTrader

MyZeroMQ 통신 규격(버전 1)의 소비자(C)로 동작하는 프로그램. 시세 게이트웨이(MyGateway)에 종목을 구독해 시세를 받는다. 매매 로직은 아직 없다.

- 종목 5개를 구독하고, 10초마다 가장 오래된 하나를 해지하고 새 종목 하나를 구독한다(MyGateway 의 샘플 C `mygateway-sample`과 같은 동작).
- 받은 시세를 종목별로 세고, 주기마다 시세 표(마지막 체결·1호가·받은 수)를 로그에 남긴다. 구독하지 않은 종목의 시세는 "잘못 온 시세"로 센다.
- D(대시보드)에 상태를 1초마다 보고하고, D가 보내는 제어(`pause`·`resume`·`stop`)를 처리한다.
- 게이트웨이나 D가 꺼져 있어도 죽지 않고, 다시 뜨면 알아서 이어진다.

## 설치와 실행

```sh
uv sync                                               # ../MyBrokers 폴더가 옆에 있어야 한다(editable 의존성)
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
| 서브메뉴 "시세" | 숫자 카드 넷(구독 종목·받은 시세·잘못 온 시세·교체 횟수)과 구독 중인 종목의 시세 표 |

MyZeroMQ 의 D 연결(`d.ipc`)과는 별개의 통로다. 대시보드에는 모듈(`mydaytrader`)과 노드(`c.daytrader`) 양쪽으로 보인다.

## 구조

```text
src/mydaytrader/
├─ __init__.py    진입점(main)
├─ consumer.py    C: 소켓 두 개(P용·D용), 종목 구독·교체, 시세 집계와 표, 상태 보고, 제어 처리, 명령줄
├─ dashlink.py    MyOrganizer 모듈 연결: 상태·페이지 데이터 발행(PUB), start·stop 명령(REP)
└─ settings.py    설정 읽기: settings.toml 이 가리키는 파일 두 개(.key_env, .sys_env)(증권사 키, 데이터베이스 접속 정보)를 읽는다
settings.toml            설정 파일(두 파일의 위치). 비밀값은 적지 않는다
.sys_env.example          데이터베이스 설정 파일 견본(.sys_env 로 복사해 채운다. .sys_env 는 Git 에 넣지 않는다)
dashboard.toml           MyOrganizer 등록 파일(id, 실행 명령, 소켓 주소, 페이지와 부품)
tests/test_consumer.py   가짜 게이트웨이·D를 임시 ipc 폴더에 띄워 구독·교체·시세 집계·상태·제어 확인
tests/test_dashlink.py   대시보드 쪽 소켓(SUB·REQ)으로 상태 발행과 명령 확인
tests/test_settings.py   임시 폴더의 settings.toml·.env 로 두 파일의 위치와 읽기 확인
docs/guide-c.md          C 구현 안내서(MyZeroMQ 저장소에서 복사. 원본은 그쪽 docs/protocol.md)
```

규약의 도우미(메시지 만들기·검사, 기다리지 않고 보내기, DEALER 소켓 만들기)와 대시보드 연결의 PUB·REP 소켓 다루기는 이 저장소에 없다.
MyZeroMQ 라이브러리(`myzeromq.protocol`·`myzeromq.pubrep`, `pyproject.toml`에 GitHub 태그 `v0.2.0`)를 불러 쓴다. `uv sync`에 그 저장소를 읽는 SSH 키가 필요하다.

흐름: `DEALER` 두 개(identity = 노드 id)로 `p.ipc`와 `d.ipc`에 붙는다. 메시지는 프레임 하나짜리 JSON 이다.
`subscribe`·`unsubscribe` 요청(`data_req`)을 보내고 `re`가 그 요청의 `id`인 답을 10초 기다린다.
`re`가 없는 `data`는 게이트웨이가 밀어 준 시세(`trade`·`orderbook`)다. 자세한 동작은 `docs/features.md`.

## 문서

- `docs/features.md` 지금 구현되어 있는 기능 목록
- `CLAUDE.md` 작업 절차, `PROJECT-RULES.md` 프로젝트 규칙(브랜치 표, 테스트 명령), `PYTHON-RULES.md` 파이썬 규칙
- `docs/guide-c.md` 소비자(C) 구현 안내서, `docs/current-work-status.md` 작업 상태, `NOTE.md` 작업 노트

## 테스트

```sh
uv run python -X utf8 -m unittest discover -s tests -q
uvx pyflakes src tests
```
