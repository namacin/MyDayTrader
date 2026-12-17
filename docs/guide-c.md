# C(소비자) 구현 안내서

규격 버전 1 기준. 원본은 MyZeroMQ 저장소의 `docs/protocol.md`이고, 이 문서와 어긋나면 원본이 맞다.

C를 별도 프로젝트에서 만들 때 이 문서 하나만 들고 가도 되게, 규격에서 C가 지켜야 할 부분만 모았다.
P를 만드는 쪽은 `guide-p.md`, D를 만드는 쪽은 `guide-d.md`를 본다.
필요한 것은 ZeroMQ 라이브러리와 JSON 뿐이다(언어는 상관없다).

## 1. C가 하는 일

- **여러 개**, 여러 종류가 뜬다. C마다 겹치지 않는 노드 id 를 가진다.
- P(생산자, 하나)에 데이터를 요청(`data_req`)하고 답(`data` 또는 `error`)을 받는다.
- D(대시보드, 하나)에 자기 상태(`status`)를 주기적으로 보고하고, D가 보내는 제어(`ctl`)를 처리한다.
- P나 D가 꺼져 있어도 죽지 않고, 다시 뜨면 알아서 이어진다.
- C를 P나 D에 미리 등록할 필요는 없다. 붙어서 `status`를 보내면 D에 나타난다.

### 노드 id

- `c.<이름>`을 권장한다(예: `c.clock`).
- ASCII 영문·숫자·`.`·`-`·`_`만 쓰고 1~64바이트.
- `p`, `d`, 그리고 `cli.`으로 시작하는 id 는 예약되어 있어 쓸 수 없다.
- 다른 C와 겹치면 안 된다. 겹치면 나중에 붙은 쪽이 연결을 이어받아 먼저 붙은 쪽은 답을 받지 못한다.

## 2. 소켓

C는 `DEALER` 두 개를 가진다. **둘 다 identity 를 자기 노드 id 로** 설정한다.

| 소켓 | 주소 | 하는 일 |
| --- | --- | --- |
| P용 `DEALER`, connect | `ipc://<폴더>/p.ipc` | `data_req`를 보내고 `data`·`error`를 받는다 |
| D용 `DEALER`, connect | `ipc://<폴더>/d.ipc` | `status`·`ack`를 보내고 `ctl`·`status_req`를 받는다 |

`<폴더>`는 환경변수 `MYZEROMQ_IPC_DIR`, 없으면 `/tmp/myzeromq-<uid>`. P·D와 같은 폴더여야 한다.

| 옵션 | 이유 |
| --- | --- |
| `IDENTITY` = 노드 id (connect 전에) | P와 D는 이 값으로 C를 알아보고 답을 돌려준다. 메시지의 `src`가 아니다. |
| `IMMEDIATE` = 1, 보낼 때 `DONTWAIT` | 상대가 꺼져 있으면 쌓지 않고 버린다. 안 그러면 상대가 켜지는 순간 묵은 요청이 쏟아진다. |
| `LINGER` = 200(ms) | 마지막 상태 보고가 나갈 시간만 주고 종료는 멈추지 않게. |

P와 D 어느 쪽이 먼저 떠 있든 상관없다. connect 만 해 두면 ZeroMQ 가 알아서 붙는다.
`DONTWAIT` 송신이 실패하면(상대가 꺼져 있다) 그 메시지는 버린다.

## 3. 메시지 틀

메시지 하나는 **프레임 하나**, 내용은 UTF-8 JSON 객체다(`DEALER`라서 identity 프레임을 직접 다룰 일은 없다).

```json
{"v": 1, "type": "data_req", "id": "a1b2c3d4e5f60718293a4b5c6d7e8f90", "src": "c.clock", "ts": 1797397878.08, "body": {}}
```

| 필드 | 형 | 뜻 |
| --- | --- | --- |
| `v` | 정수 | 규격 버전. `1`. |
| `type` | 문자열 | 메시지 종류. |
| `id` | 문자열 | 메시지마다 새로 만드는 고유값(UUID 권장). |
| `src` | 문자열 | 보낸 노드 id. C가 보내는 것은 전부 자기 id. |
| `ts` | 숫자 | 보낸 시각(유닉스 초). |
| `body` | 객체 | 종류별 내용. 없으면 `{}`. |
| `dst` | 문자열 | 받는 `data`·`error`에 있다: 요청한 C(자기)의 id. C가 보내는 메시지에는 넣지 않는다. |
| `re` | 문자열 | 답일 때만: 답하는 요청의 `id`. |

받을 때의 의무: JSON 이 아니거나, `v`가 `1`이 아니거나, `type`·`id`가 문자열이 아니거나, `body`가 객체가 아니면
**버리고 계속 돈다**(죽지 않는다). 모르는 `type`도 버리고, 모르는 필드는 무시한다.

## 4. C가 주고받는 것

| 소켓 | 방향 | `type` | 뜻 |
| --- | --- | --- | --- |
| P용 | 보냄 | `data_req` | 데이터 요청(5절) |
| P용 | 받음 | `data` | 요청에 대한 데이터 |
| P용 | 받음 | `error` | 요청을 처리하지 못함 |
| D용 | 보냄 | `status` | 현재 상태(6절) |
| D용 | 받음 | `status_req` | 지금 상태를 달라 → `re`를 채운 `status`로 답한다 |
| D용 | 받음 | `ctl` | 제어 명령 → `ack`, 이어서 `status`로 답한다(7절) |
| D용 | 보냄 | `ack` | 제어 명령의 결과 |

## 5. 데이터 요청

보내는 요청:

```json
{"v": 1, "type": "data_req", "id": "R1", "src": "c.clock", "ts": 0, "body": {"topic": "time", "params": {}}}
```

`topic`은 요청하는 데이터의 이름, `params`는 topic 별 인자(객체, 없으면 `{}`)다.
어떤 topic 이 있고 `params`·`payload`가 어떤 모양인지는 **P가 정한다**. P 프로젝트의 문서에서 확인한다
(떠 있는 P의 topic 목록은 `uv run myzeromq status p`의 `body.detail.topics`로도 볼 수 있다).

받는 답:

```json
{"v": 1, "type": "data", "id": "…", "src": "p", "dst": "c.clock", "re": "R1", "ts": 0,
 "body": {"topic": "time", "seq": 17, "payload": {"now": "2026-12-16 14:11:18"}}}
```

```json
{"v": 1, "type": "error", "id": "…", "src": "p", "dst": "c.clock", "re": "R1", "ts": 0,
 "body": {"code": "paused", "message": "P state: paused", "topic": "time"}}
```

| `error`의 `code` | 뜻 |
| --- | --- |
| `paused` | P가 `running` 상태가 아니다. |
| `unknown_topic` | 그런 topic 이 없다. |
| 그 밖 | P가 더한 것. **모르는 `code`도 실패로 처리한다.** |

지킬 것:

- 답은 `re`로 요청과 짝을 맞춘다(`re` = 내가 보낸 요청의 `id`).
- **유실을 허용하는 규격이다. 재전송은 없다.** P가 꺼져 있으면 요청은 보내지지 않고 버려지고, 답도 오지 않는다.
  주기적으로 받는 C는 다음 주기에 다시 요청하면 되고, 답이 반드시 필요한 C는 정한 시간 안에 답이 없으면 실패로 처리한다.
- `seq`는 P 전체에서 하나인 번호라, C가 여럿이면 내 눈에는 번호가 건너뛰어 보이는 것이 정상이다.
  C 하나가 `seq`만으로 유실을 판단할 수는 없다(D는 전부 받으므로 판단할 수 있다). C는 `re`와 시간 초과로 판단한다.
- 같은 답을 P가 D에도 보낸다. C가 D로 데이터를 따로 보낼 필요는 없다.
- `state`가 `paused`면 요청을 보내지 않는다.

## 6. 상태 보고(`status`)

```json
{"v": 1, "type": "status", "id": "…", "src": "c.clock", "ts": 0,
 "body": {"role": "C", "kind": "time", "state": "running", "pid": 1234, "started": 1797397870.1,
          "heartbeat": 1.0, "commands": ["pause", "resume", "stop", "set"],
          "counters": {"sent": 10, "received": 10}, "detail": {"topic": "time", "interval": 1.0}}}
```

| `body` 필드 | 필수 | 뜻 |
| --- | --- | --- |
| `role` | 예 | `"C"`. |
| `kind` | 예 | 이 C의 종류 이름(어떤 일을 하는 C인지). D가 화면에 보여 준다. |
| `state` | 예 | `running`, `paused`, `stopping`, `stopped` 중 하나. |
| `heartbeat` | 예 | `status`를 보내는 주기(초). D는 이 값의 3배 동안 소식이 없으면 오프라인으로 본다. |
| `commands` | 예 | 받는 `ctl` 명령 이름 목록. D가 이것으로 버튼을 만든다. |
| `pid`, `started` | 아니오 | 프로세스 id, 시작 시각(유닉스 초). |
| `counters` | 아니오 | 이름 → 누적 횟수(객체). 내용은 C가 정한다. |
| `detail` | 아니오 | C 고유 정보(객체). D가 그대로 보여 준다. |

보내는 때(네 경우 모두):

1. `heartbeat` 주기마다(권장 1초).
2. `ctl`을 처리한 직후.
3. `status_req`를 받았을 때(`re`에 그 요청의 `id`).
4. 종료 직전에 `state`를 `stopped`로 한 번.

| `state` | 뜻 |
| --- | --- |
| `running` | 일하는 중. |
| `paused` | 살아 있지만 요청을 보내지 않는다. `status`는 계속 보낸다. |
| `stopping` | 종료 명령을 받아 끝나는 중. |
| `stopped` | 끝났다(마지막 보고). |

## 7. 제어(`ctl`)

```json
{"v": 1, "type": "ctl", "id": "K2", "src": "d", "dst": "c.clock", "ts": 0, "body": {"cmd": "set", "args": {"interval": 0.5}}}
```

| `cmd` | 동작 |
| --- | --- |
| `pause` (필수) | `state`를 `paused`로. |
| `resume` (필수) | `state`를 `running`으로. |
| `stop` (필수) | `state`를 `stopping`으로 하고, `ack`와 `status`를 보낸 뒤 프로세스를 끝낸다. |
| 그 밖 (선택) | C 고유 명령. `status.commands`에 이름을 적어 알린다. `args`(객체)로 인자를 받는다. 샘플 C의 `set`은 `args.interval`(초)로 요청 주기를 바꾼다. |

`ctl`을 받으면 **반드시** `ack`로 답하고, 이어서 `status`를 한 번 보낸다.
모르는 명령이거나 인자가 틀리면 `ok`를 `false`로 답한다(답을 안 하면 D가 2초 뒤 `timeout`으로 처리한다).

```json
{"v": 1, "type": "ack", "id": "…", "src": "c.clock", "re": "K2", "ts": 0, "body": {"ok": true, "message": "", "state": "running"}}
```

| `ack`의 `body` | 뜻 |
| --- | --- |
| `ok` | 명령을 적용했으면 `true`. |
| `message` | 실패한 이유(사람이 읽는 글). 성공이면 `""`. |
| `state` | 명령을 처리한 뒤의 상태. |

종료 순서(`stop` 명령, `SIGINT`·`SIGTERM` 모두 같게): `state`를 `stopped`로 한 `status`를 보낸다 → 소켓을 닫는다(`LINGER` 200ms).

## 8. 구현 점검표

- [ ] 겹치지 않는 id 를 정하고, 그 id 를 identity 로 하는 `DEALER` 두 개를 `p.ipc`와 `d.ipc`에 connect 한다.
- [ ] 소켓 옵션(2절)을 설정하고 모든 송신을 `DONTWAIT`로 한다.
- [ ] `data_req`를 보내고 `data`·`error`를 받는다. 답은 `re`로 요청과 짝을 맞춘다.
- [ ] 모르는 `error` `code`도 실패로 처리한다.
- [ ] `status`를 6절의 네 경우에 보낸다. `kind`에 자기 종류를 적는다.
- [ ] `ctl`의 `pause`·`resume`·`stop`을 처리하고 `ack`와 `status`로 답한다. `paused`면 요청을 보내지 않는다.
- [ ] 규격에 맞지 않는 메시지를 받아도 죽지 않는다.
- [ ] P나 D가 꺼져 있어도 죽지 않는다.

## 9. 만든 C 확인하기

MyZeroMQ 저장소의 샘플 P·D를 상대로 붙여 본다(같은 PC, 같은 사용자, 같은 `MYZEROMQ_IPC_DIR`).

```sh
uv run myzeromq d                        # 터미널 1: 2초마다 모듈 표를 찍는다
uv run myzeromq p                        # 터미널 2: 샘플 P
(새 C 실행)                               # 터미널 3
uv run myzeromq status c.내이름           # 내 status 가 그대로 나오는지
uv run myzeromq ctl c.내이름 pause        # 요청이 멈추고 표의 STATE 가 paused 가 되는지
uv run myzeromq ctl c.내이름 resume
uv run myzeromq ctl p pause              # error paused 를 받는지 (ctl p resume 으로 되돌린다)
uv run myzeromq ctl c.내이름 stop         # C가 끝나고 표의 ON 이 N 이 되는지
```

샘플 P의 topic: `time` → `{"now": "2026-12-16 14:11:18"}`, `random` → `{"value": 1~100}`, `echo` → 보낸 `params` 그대로.

| 볼 것 | 맞는 모습 |
| --- | --- |
| D의 표 | 내 id 줄이 `ROLE` C, `KIND`는 내가 적은 값, `ON` Y. `DATA`가 늘고 `LAST`가 내가 받은 것과 같다. |
| 모르는 명령 | `uv run myzeromq ctl c.내이름 nope`의 답이 `ok: false`(`timeout`이 아니다). |
| P를 끈 상태 | C가 죽지 않는다. P를 다시 띄우면 데이터가 다시 온다. |
| D를 끈 상태 | 데이터는 계속 온다. D를 다시 띄우면 표에 내 id 가 다시 나타난다. |

## 10. 실패와 복구

| 상황 | 일어나는 일 | C가 할 일 |
| --- | --- | --- |
| P가 꺼져 있음 | 요청이 버려지고 답이 없다. | 다음 주기에 다시 요청한다. 답이 꼭 필요하면 시간 초과로 실패 처리. |
| P가 다시 뜸 | 알아서 다시 붙는다. `seq`는 1부터 다시 시작한다. | 없음. |
| D가 꺼져 있음 | `status`가 버려진다. 데이터 흐름은 그대로다. | 없음. 계속 보고한다. |
| 같은 id 의 C가 둘 | 먼저 붙은 쪽이 답을 받지 못한다. | id 를 겹치지 않게 정한다. |
| 규격에 맞지 않는 메시지 | — | 버리고 계속 돈다. |

## 11. 참고 구현

MyZeroMQ 저장소(파이썬, `pyzmq`):

- `samples/standalone_consumer.py`: 규격만 보고 만든 최소 C(90줄 남짓, 패키지를 쓰지 않는다). **새 C의 출발점으로 복사해 쓴다.**
- `src/myzeromq/consumer.py`, `node.py`: 고유 명령(`set`), 집계(`counters`)까지 갖춘 C.
