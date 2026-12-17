# MyDayTrader

MyZeroMQ 통신 규격(버전 1)의 소비자(C)로 동작하는 프로그램. 지금은 규격대로 붙는 뼈대만 있고 매매 로직은 없다.

- P(생산자)에 데이터를 주기적으로 요청해 받는다.
- D(대시보드)에 상태를 1초마다 보고하고, D가 보내는 제어(`pause`·`resume`·`stop`)를 처리한다.
- P나 D가 꺼져 있어도 죽지 않고, 다시 뜨면 알아서 이어진다.

## 설치와 실행

```sh
uv sync                                               # ../MyBrokers 폴더가 옆에 있어야 한다(editable 의존성)
uv run mydaytrader                                    # 노드 id c.daytrader, topic time, 1초 주기
uv run mydaytrader --id c.day2 --topic random --interval 0.5
```

| 옵션 | 기본값 | 뜻 |
| --- | --- | --- |
| `--id` | `c.daytrader` | 노드 id. 다른 C와 겹치면 안 된다(`p`, `d`, `cli.`으로 시작하는 id 는 쓸 수 없다). |
| `--topic` | `time` | P에 요청할 데이터 이름. 어떤 topic 이 있는지는 P가 정한다. |
| `--interval` | `1.0` | 요청 주기(초). |
| `--dashboard` | 없음 | MyDashboard2 등록 파일(`dashboard.toml`). 주면 그 `[link]` 주소로 상태·명령 소켓을 연다. |
| `--ipc-dir` | `$MYZEROMQ_IPC_DIR` 또는 `/tmp/myzeromq-<uid>` | ipc 소켓 폴더. P·D와 같아야 한다. |

P와 D는 따로 띄운다(예: MyZeroMQ 저장소의 `uv run myzeromq d`, `uv run myzeromq p`). 띄우는 순서는 상관없다.
상태 확인과 제어는 D를 거친다(`uv run myzeromq status c.daytrader`, `uv run myzeromq ctl c.daytrader pause`).

## MyDashboard2 모듈

이 폴더의 `dashboard.toml`이 MyDashboard2 등록 파일이다. 대시보드의 `mydashboard2.toml` `[modules] paths`에 이 폴더를 적고
대시보드를 다시 시작하면 "데이트레이딩" 모듈로 나타난다(규격: MyDashboard2 저장소의 `docs/module-guide.md`).

| 대시보드에서 | 일어나는 일 |
| --- | --- |
| 실행 | `uv run --no-active mydaytrader --dashboard dashboard.toml`을 띄운다 |
| 정지 / 시작 | 프로세스는 그대로 두고 P로 보내는 요청만 멈춘다 / 다시 보낸다(C의 `paused` / `running`) |
| 종료 | `SIGTERM`. D에 `stopped`를 보고하고 끝난다 |
| 상태 표시 | 1초마다 상태와 숫자 셋(요청·수신·오류)을 발행한다 |
| 서브메뉴 "수신 현황" | 숫자 카드 넷(보낸 요청·받은 데이터·오류 응답·시간 초과)과 마지막으로 받은 데이터 표 |

MyZeroMQ 의 D 연결(`d.ipc`)과는 별개의 통로다. 대시보드에는 모듈(`mydaytrader`)과 노드(`c.daytrader`) 양쪽으로 보인다.

## 구조

```text
src/mydaytrader/
├─ __init__.py    진입점(main)
├─ consumer.py    C: 소켓 두 개(P용·D용), 데이터 요청·수신, 상태 보고, 제어 처리, 명령줄
└─ dashlink.py    MyDashboard2 모듈 연결: 상태·페이지 데이터 발행(PUB), start·stop 명령(REP)
dashboard.toml           MyDashboard2 등록 파일(id, 실행 명령, 소켓 주소, 페이지와 부품)
tests/test_consumer.py   가짜 P·D를 임시 ipc 폴더에 띄워 데이터·상태·제어 확인
tests/test_dashlink.py   대시보드 쪽 소켓(SUB·REQ)으로 상태 발행과 명령 확인
docs/guide-c.md          C 구현 안내서(MyZeroMQ 저장소에서 복사. 원본은 그쪽 docs/protocol.md)
```

흐름: `DEALER` 두 개(identity = 노드 id)로 `p.ipc`와 `d.ipc`에 붙는다. 메시지는 프레임 하나짜리 JSON 이다.
요청(`data_req`)을 보내면 그 `id`를 기억해 두고, 답(`data`·`error`)의 `re`가 그 `id`와 맞을 때만 받는다.
3초 안에 답이 없으면 실패(`timeout`)로 센다(재전송은 없다). 집계는 `status`의 `counters`로 D에 보인다.

| `counters` | 뜻 |
| --- | --- |
| `sent` / `dropped` | 보낸 요청 / P가 꺼져 있어 버린 요청 |
| `received` / `errors` | 받은 `data` / 받은 `error` |
| `timeout` | 3초 안에 답이 없던 요청 |
| `unmatched` / `bad` | 내 요청의 답이 아닌 메시지 / 규격에 맞지 않는 메시지 |

## 문서

- `docs/features.md` 지금 구현되어 있는 기능 목록
- `docs/guide-c.md` 소비자(C) 구현 안내서, `docs/current-work-status.md` 작업 상태, `NOTE.md` 작업 노트

## 테스트

```sh
uv run python -X utf8 -m unittest discover -s tests -q
uvx pyflakes src tests
```
