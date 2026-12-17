# 작업 상태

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
