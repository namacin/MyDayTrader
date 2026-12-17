# 작업 노트
마지막 업데이트: 2026-12-17 / 작업한 컴퓨터: lifeiseggs

## 현재 목표
- MyZeroMQ 규격의 소비자(C)로 붙는 뼈대 위에 데이트레이딩 로직을 올린다.

## 완료한 것
- 프로젝트 초기화(`uv init --package .`), 규칙 문서를 ScalpingTrader_devel 에서 가져옴.
- 소비자 C 구현(`src/mydaytrader/consumer.py`), 테스트 5개 OK(`tests/test_consumer.py`), MyZeroMQ 샘플 P·D와 붙여 확인.
- `uv add --editable ../MyBrokers`로 `mybrokers` 패키지를 쓸 수 있게 함(`import mybrokers` 확인). 아직 코드에서 쓰지는 않는다.
- MyDashboard2 모듈 연결: `dashboard.toml`, `src/mydaytrader/dashlink.py`, `--dashboard` 옵션. MyScalpingTrader 의 같은 코드를 옮겼다. 테스트 8개 OK.
- 기능 목록 문서 `docs/features.md`.
- MyDashboard2 페이지와 부품: `dashboard.toml`의 `[[pages]]`(수신 현황), `dashlink.py`의 `data()`. 테스트 9개 OK.

## 진행 중 (중간에 멈춘 곳)
- 없음. 페이지와 부품까지 `main`에 커밋했다. 이 커밋은 아직 push 하지 않았다(`67a5785`까지 push 됨).

## 다음에 할 일 (우선순위 순)
1. `PROJECT-RULES.md`를 만든다(브랜치 표, 테스트·검증 명령). `CLAUDE.md`가 이 문서를 가리킨다.
2. 실제 P가 정해지면 `--topic` 기본값과 `Consumer._receive_loop()`의 data 처리(지금은 로그만)를 그 topic 에 맞춘다.
3. MyDashboard2(8810) 설정 화면의 "설정 다시 읽기"를 누르고 "데이트레이딩" 모듈과 서브메뉴 "수신 현황"이 나오는지, 실행·정지·시작·종료 버튼이 듣는지 확인.
4. `main`을 GitHub(`origin`)로 push.

## 결정한 것 (왜 그렇게 했는지)
- MyZeroMQ 패키지를 의존성으로 걸지 않고 C에 필요한 부분만 `consumer.py` 한 파일에 적었다 → 안내서(`docs/guide-c.md`)가 문서 하나만 들고 가서 만들라고 한다.
- 고유 명령 `set`(요청 주기 변경)은 넣지 않았다 → 규격에서 선택 사항이고 요청받지 않았다.
- 답은 `re`로 짝을 맞추고 3초(`REPLY_TIMEOUT`) 안에 없으면 `timeout`으로 센다 → 안내서 5절·8절.
- MyDashboard2 모듈 연결은 MyScalpingTrader 의 `dashlink.py`를 이름만 바꿔 옮겼다 → 같은 C이고 그쪽이 이미 이 방식으로 붙어 있다.
- 페이지의 표는 최근 목록이 아니라 마지막 한 건만 보여 준다 → `Consumer.last`를 그대로 써서 소비자 코드를 바꾸지 않아도 된다. 목록이 필요하면 그때 쌓는다.

## 주의할 점 / 알려진 문제
- ipc 폴더는 P·D와 같아야 한다(`MYZEROMQ_IPC_DIR` 또는 `--ipc-dir`, 기본 `/tmp/myzeromq-<uid>`).
- 노드 id(기본 `c.daytrader`)가 다른 C와 겹치면 먼저 붙은 쪽이 답을 받지 못한다.
- `dashlink.py`의 `status`·`handle`·`serve`는 MyScalpingTrader 것과 같은 코드다(`data()`와 페이지는 이쪽에만 있다). 공통 부분을 고치면 다른 쪽도 맞춘다.
- `dashboard.toml`의 부품 `topic`과 `dashlink.py` `data()`의 키는 이름이 같아야 한다. 다르면 화면에 "아직 받은 데이터가 없어요"만 나온다.
- 손으로 `uv run mydaytrader --dashboard dashboard.toml`을 띄운 채 대시보드에서 또 실행하면 같은 소켓 주소·노드 id 로 둘이 뜬다. 하나만 띄운다.
- 기능을 추가·수정·삭제하면 `docs/features.md`를 같은 작업에서 고친다(사용자 지시, `CLAUDE.md` 4절에 적어 둠).
- `docs/guide-c.md`는 복사본이다. 원본(MyZeroMQ 의 `docs/protocol.md`)이 바뀌면 다시 가져온다.
- `mybrokers`는 `../MyBrokers` 경로를 editable 로 가리킨다(`pyproject.toml`의 `[tool.uv.sources]`). 다른 PC에서도 MyBrokers 가 이 프로젝트 옆 폴더에 있어야 `uv sync`가 된다.
- `PYTHON-RULES.md`의 도구 표(MariaDB·httpx·polars)와 PowerShell 명령은 참고 프로젝트 것 그대로다.
