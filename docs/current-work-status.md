# 작업 상태

## 2026-12-17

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
- `PROJECT-RULES.md`(브랜치 표 등)가 없다. 첫 커밋은 `main`에 있고 push 는 하지 않았다.
- D를 끈 상태에서의 동작과 `SIGINT` 종료는 실제 프로세스로는 확인하지 않았다(P·D가 없는 경우는 테스트에 있다).

### 알려진 위험

- ipc 폴더에 쓸 수 있는 프로세스는 누구나 제어 명령을 보낼 수 있다(규격에 인증이 없다).
- 유실을 허용하는 규격이다. 답이 꼭 필요한 요청은 `timeout` 집계만 되고 다시 보내지 않는다.
