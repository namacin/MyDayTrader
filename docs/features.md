# 기능 목록

기준일: 2026-12-17. 지금 구현되어 있는 기능을 적는다. 기능을 추가·수정·삭제하면 같은 작업에서 이 문서를 고친다.
바뀐 이력과 검증 결과는 `docs/current-work-status.md`, 실행 방법은 `README.md`에 있다.

## 1. 한눈에 보기

| 번호 | 기능 | 상태 | 코드 |
| --- | --- | --- | --- |
| 2 | MyZeroMQ 규격(버전 1)의 소비자(C) | 구현됨 | `src/mydaytrader/consumer.py` |
| 3 | MyDashboard2 모듈 연결 | 구현됨(대시보드 화면으로는 미확인) | `src/mydaytrader/dashlink.py`, `dashboard.toml` |
| 4 | 명령줄 실행 | 구현됨 | `src/mydaytrader/consumer.py`의 `main` |
| 5 | 증권사 연동(`mybrokers`) | 의존성만 추가, 코드에서 쓰지 않음 | `pyproject.toml` |
| - | 매매 로직 | 없음 | - |

## 2. 소비자(C)

MyZeroMQ 규격에서 C가 지킬 내용은 `docs/guide-c.md`에 있다. `DEALER` 소켓 두 개로 P(`p.ipc`)와 D(`d.ipc`)에 붙는다.

### 2.1 데이터 요청과 수신

| 항목 | 동작 |
| --- | --- |
| 요청 | `interval`(기본 1초)마다 P로 `data_req`를 보낸다. `body`는 `{"topic": <topic>, "params": {}}` |
| 짝 맞추기 | 보낸 요청의 `id`를 기억하고, 답의 `re`가 그 `id`와 같을 때만 받는다. 아니면 버리고 `unmatched`로 센다 |
| `data` 수신 | 로그로 찍고 `Consumer.last`에 넣는다. 그 밖의 처리는 없다 |
| `error` 수신 | `code`가 무엇이든 실패로 세고 로그로 찍는다 |
| 시간 초과 | 3초(`REPLY_TIMEOUT`) 안에 답이 없으면 `timeout`으로 센다. 다시 보내지 않는다 |
| 일시정지 중 | `state`가 `paused`면 요청을 보내지 않는다 |

### 2.2 상태 보고

`heartbeat`(1초)마다, `ctl`을 처리한 직후, `status_req`를 받았을 때, 종료 직전(`stopped`)에 D로 `status`를 보낸다.

| `status`의 `body` | 값 |
| --- | --- |
| `role` / `kind` | `"C"` / `"daytrader"` |
| `state` | `running`, `paused`, `stopping`, `stopped` |
| `commands` | `["pause", "resume", "stop"]` |
| `detail` | `{"topic": ..., "interval": ...}` |
| `counters` | 아래 표 |

| `counters` | 뜻 |
| --- | --- |
| `sent` / `dropped` | 보낸 요청 / P가 꺼져 있어 버린 요청 |
| `received` / `errors` | 받은 `data` / 받은 `error` |
| `timeout` | 3초 안에 답이 없던 요청 |
| `unmatched` / `bad` | 내 요청의 답이 아닌 메시지 / 규격에 맞지 않는 메시지 |

### 2.3 제어(D → C)

| `cmd` | 동작 |
| --- | --- |
| `pause` | `state`를 `paused`로. 요청을 멈춘다 |
| `resume` | `state`를 `running`으로 |
| `stop` | `state`를 `stopping`으로 하고 `ack`·`status`를 보낸 뒤 프로세스를 끝낸다 |
| 그 밖 | `ok: false`로 답한다(문자열이 아닌 `cmd`도 같다) |

모든 `ctl`에 `ack`로 답하고 이어서 `status`를 한 번 보낸다. MyZeroMQ 샘플 C에 있는 `set`(요청 주기 변경)은 없다.

### 2.4 실패했을 때

| 상황 | 동작 |
| --- | --- |
| P가 꺼져 있음 | 요청을 버리고(`dropped`) 다음 주기에 다시 요청한다. 죽지 않는다 |
| D가 꺼져 있음 | `status`를 버리고 0.2초 뒤 다시 시도한다. 데이터 흐름은 그대로다 |
| 규격에 맞지 않는 메시지 | 버리고 `bad`로 센다 |
| 쓸 수 없는 노드 id(`p`, `d`, `cli.`으로 시작, 허용 밖 글자, 65바이트 이상) | 시작하지 않고 한 줄로 알린 뒤 종료 코드 1 |
| 기본 ipc 폴더가 다른 사용자 소유 | 시작하지 않고 종료 코드 1 |
| `SIGINT`·`SIGTERM` | `stop` 명령과 같은 순서로 끝난다(`stopped` 보고 → 소켓 닫기) |

## 3. MyDashboard2 모듈 연결

규격은 MyDashboard2 저장소의 `docs/module-guide.md` 4.1절(ZeroMQ)이다. `--dashboard dashboard.toml`을 줄 때만 켜진다.
2절의 D 연결(`d.ipc`)과는 별개의 통로다.

| 항목 | 동작 |
| --- | --- |
| 등록 | `dashboard.toml`: id `mydaytrader`, 이름 "데이트레이딩", 실행 명령 `uv run --no-active mydaytrader --dashboard dashboard.toml` |
| 소켓 | `[link]`의 `pub`(PUB)와 `control`(REP)을 bind 한다. 주소는 `/tmp/mydashboard2-mydaytrader-{pub,control}.sock` |
| 상태 발행 | 1초마다, 그리고 명령을 처리한 직후 `status`와 페이지 데이터(3.1절)를 발행한다 |
| 상태값 | C의 `running` → `running`("데이터를 요청하고 있어요"), `paused` → `idle`("요청을 멈췄어요"), 그 밖 → `idle` |
| 숫자(`metrics`) | 요청(`sent`), 수신(`received`), 오류(`errors` + `timeout`) |
| `start` 명령 | C의 `state`를 `running`으로 |
| `stop` 명령 | C의 `state`를 `paused`로. 프로세스는 남는다 |
| 그 밖의 명령, 깨진 JSON | `ok: false`로 답한다 |
| 끝나는 중(`stopping`)일 때의 명령 | 거절한다(끝나는 노드를 다시 살리지 않는다) |

### 3.1 페이지와 부품

`dashboard.toml`의 `[[pages]]`로 서브메뉴 "수신 현황"(`/m/mydaytrader/data`)을 만든다. 부품은 적은 순서대로 위에서 아래로 나온다.
데이터는 `dashlink.py`의 `data()`가 만들고, 주제 이름이 `[[pages.parts]]`의 `topic`과 같아야 한다.

| 순서 | 부품(`kind`) | 주제 | 보이는 것 |
| --- | --- | --- | --- |
| 1 | `cards` | `summary` | 큰 숫자 넷: 보낸 요청(`sent`), 받은 데이터(`received`), 오류 응답(`errors`), 시간 초과(`timeout`) |
| 2 | `table` | `last` | "마지막으로 받은 데이터". 이름-값 표: `topic`, `seq`, P가 보낸 시각(시:분:초), 내용(`payload`를 JSON 글자로) |
| 3 | `text` | 없음 | 안내 문구: "지금은 P에 데이터를 요청해 받기만 해요. 매매는 아직 하지 않아요." |

- `last`는 받은 `data`가 하나도 없으면 발행하지 않는다. 그동안 화면에는 "아직 받은 데이터가 없어요"로 나온다.
- 페이지에 명령 폼·버튼·줄 버튼은 없다. `start`·`stop`은 개요(`/m/mydaytrader`)에 있다.

## 4. 명령줄

`uv run mydaytrader [옵션]`

| 옵션 | 기본값 | 뜻 |
| --- | --- | --- |
| `--id` | `c.daytrader` | 노드 id |
| `--topic` | `time` | P에 요청할 데이터 이름(샘플 P의 topic. 실제 P는 정해지지 않았다) |
| `--interval` | `1.0` | 요청 주기(초) |
| `--dashboard` | 없음 | MyDashboard2 등록 파일. 주면 3절의 연결을 켠다. 파일을 못 읽으면 종료 코드 1 |
| `--ipc-dir` | `$MYZEROMQ_IPC_DIR` 또는 `/tmp/myzeromq-<uid>` | ipc 소켓 폴더. P·D와 같아야 한다 |

## 5. 의존성

| 패키지 | 쓰는 곳 |
| --- | --- |
| `pyzmq` | 2절, 3절의 소켓 |
| `mybrokers`(`../MyBrokers`, editable) | 아직 쓰지 않는다 |

## 6. 테스트

| 파일 | 확인하는 것 | 개수 |
| --- | --- | --- |
| `tests/test_consumer.py` | 2절: 메시지 검사, 노드 id 검사, 데이터·상태·제어 흐름, P·D 없이 살아 있기 | 5 |
| `tests/test_dashlink.py` | 3절: 상태 발행, 페이지 데이터(`summary`·`last`), `start`·`stop`, 잘못된 명령에도 답하기, 끝나는 노드를 살리지 않기 | 4 |
