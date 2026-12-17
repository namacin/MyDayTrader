# 기능 목록

기준일: 2026-12-17. 지금 구현되어 있는 기능을 적는다. 기능을 추가·수정·삭제하면 같은 작업에서 이 문서를 고친다.
바뀐 이력과 검증 결과는 `docs/current-work-status.md`, 실행 방법은 `README.md`에 있다.

## 1. 한눈에 보기

| 번호 | 기능 | 상태 | 코드 |
| --- | --- | --- | --- |
| 2 | MyZeroMQ 규격(버전 1)의 소비자(C): 종목 구독·교체, 시세 집계 | 구현됨(실제 증권사 시세로는 미확인) | `src/mydaytrader/consumer.py` |
| 3 | MyDashboard2 모듈 연결, 페이지와 부품 | 구현됨(대시보드 화면으로는 미확인) | `src/mydaytrader/dashlink.py`, `dashboard.toml` |
| 4 | 명령줄 실행, 로그 파일 | 구현됨 | `src/mydaytrader/consumer.py`의 `main` |
| 5 | 증권사 연동(`mybrokers`) | 의존성만 추가, 코드에서 쓰지 않음 | `pyproject.toml` |
| - | 매매 로직 | 없음 | - |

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

## 3. MyDashboard2 모듈 연결

규격은 대시보드 저장소의 `docs/module-guide.md` 4.1절(ZeroMQ)이다. `--dashboard dashboard.toml`을 줄 때만 켜진다.
2절의 D 연결(`d.ipc`)과는 별개의 통로다.

| 항목 | 동작 |
| --- | --- |
| 등록 | `dashboard.toml`: id `mydaytrader`, 이름 "데이트레이딩", 실행 명령 `uv run --no-active mydaytrader --dashboard dashboard.toml`, `standard_commands = true`(시작·정지 버튼) |
| 소켓 | `[link]`의 `pub`(PUB)와 `control`(REP)을 bind 한다. 주소는 `/tmp/mydashboard-mydaytrader-{pub,control}.sock`. 실행할 때마다 남아 있던 소켓 파일을 지우고 새로 만든다 |
| 상태 발행 | 1초마다, 그리고 명령을 처리한 직후 `status`와 페이지 데이터(3.1절)를 발행한다 |
| 상태값 | C의 `running` → `running`("종목을 구독해 시세를 받고 있어요"), `paused` → `idle`("종목 교체를 멈췄어요"), 그 밖 → `idle` |
| 숫자(`metrics`) | 구독 종목, 받은 시세, 잘못 온 시세 |
| `start` 명령 | C의 `state`를 `running`으로(종목 교체를 다시 한다) |
| `stop` 명령 | C의 `state`를 `paused`로(종목 교체만 멈춘다). 프로세스는 남는다 |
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
| `--dashboard` | 없음 | MyDashboard2 등록 파일. 주면 3절의 연결을 켠다. 파일을 못 읽으면 종료 코드 1 |

로그는 화면과 로그 파일에 함께 남는다(`runtime/`은 Git 에 넣지 않는다).

| 로그 | 뜻 |
| --- | --- |
| `요청 subscribe 005930` / `응답 subscribe 005930 구독자 2명` | 보낸 요청과 게이트웨이의 답. `구독자`는 그 종목을 구독 중인 프로그램 수 |
| `구독 중 [...] / 잘못 온 시세 0`과 그 아래 표 | 주기마다 한 번. 시세는 종목당 초당 여러 건이라 하나하나 찍지 않는다 |
| `잘못 온 시세: 종목 …` | 구독하지 않은 종목이나 남 앞으로 된 시세가 왔다. 한 번도 나오지 않아야 정상이다 |
| `실패 subscribe …: …` | 게이트웨이의 오류 답(`feed_down`, `bad_params` 등), 10초 안에 답 없음, 게이트웨이에 붙지 못함 중 하나 |
| `종료: 해지 요청 … / 받은 시세 … / 잘못 온 시세 …` | 끝날 때 한 번 |

## 5. 의존성

| 패키지 | 쓰는 곳 |
| --- | --- |
| `pyzmq` | 2절, 3절의 소켓 |
| `mybrokers`(`../MyBrokers`, editable) | 아직 쓰지 않는다 |

## 6. 테스트

| 파일 | 확인하는 것 | 개수 |
| --- | --- | --- |
| `tests/test_consumer.py` | 2절: 메시지·인자 검사, 구독과 시세 표, 잘못 온 시세, 교체 뒤 게이트웨이 구독표와 일치, 구독 실패, 상태·제어, P·D 없이 살아 있기 | 7 |
| `tests/test_dashlink.py` | 3절: 상태 발행, 페이지 데이터(`summary`·`quotes`), `start`·`stop`, 잘못된 명령에도 답하기, 끝나는 노드를 살리지 않기 | 4 |

## 7. 없앤 기능

- (2026-12-17) `topic` 하나를 1초마다 요청하는 동작과 `--topic` 옵션, 그 집계(`sent`·`received`·`errors`·`timeout`·`unmatched`·`dropped`), 대시보드의 "수신 현황" 페이지.
  게이트웨이가 샘플 topic(`time` 등)을 없애고 구독 방식으로 바뀌어서 2.1절의 동작으로 바꿨다.
