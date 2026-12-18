# 작업 노트
마지막 업데이트: 2026-12-18 / 작업한 컴퓨터: lifeiseggs

## 현재 목표
- 게이트웨이에서 시세를 받는 소비자(C) 위에 데이트레이딩 로직을 올린다.

## 완료한 것
- 프로젝트 초기화(`uv init --package .`), 규칙 문서를 ScalpingTrader_devel 에서 가져옴.
- 소비자 C 구현(`src/mydaytrader/consumer.py`), 테스트 5개 OK(`tests/test_consumer.py`), MyZeroMQ 샘플 P·D와 붙여 확인.
- `uv add --editable ../MyBrokers`로 `mybrokers` 패키지를 쓸 수 있게 함(`import mybrokers` 확인). 아직 코드에서 쓰지는 않는다.
- MyOrganizer(옛 이름 MyDashboard2) 모듈 연결: `dashboard.toml`, `src/mydaytrader/dashlink.py`, `--dashboard` 옵션. MyScalpingTrader 의 같은 코드를 옮겼다. 테스트 8개 OK.
- 기능 목록 문서 `docs/features.md`.
- MyOrganizer 페이지와 부품: `dashboard.toml`의 `[[pages]]`(수신 현황), `dashlink.py`의 `data()`. 테스트 9개 OK.
- MyGateway 샘플 C의 기능을 `consumer.py`에 옮김: 종목 구독·교체(`_ask`·`_rotate`), 시세 집계(`_receive`), 시세 표(`quotes`·`_table`), 로그 파일. 테스트 11개 OK.
  전의 "topic 을 1초마다 요청" 동작과 `--topic`은 없앴다(게이트웨이에 그 topic 이 없다).
- 대시보드 소켓 주소를 `myorganizer-mydaytrader-*.sock`으로 바꾸고(처음에는 `mydashboard2-`, 그다음 `mydashboard-`였다), 실행할 때마다 소켓 파일을 지우고 새로 만들게 함(`dashlink.serve`).
- 이름 정리: 코드 주석·문서·소켓 주소의 MyDashboard(2) 를 MyOrganizer 로 바꿈.
- 설정 파일 `settings.toml`의 `[env_files]`의 `broker`로 증권사 키 파일 위치 지정(기본 `../.key_env`): `src/mydaytrader/settings.py`의 `load`, `--settings` 옵션.
- 데이터베이스 접속 정보를 증권사 키와 다른 파일에서 읽음: `settings.toml`의 `[env_files]`의 `sys`(기본 이 폴더의 `.sys_env`, 키는 `DB_HOST` 등, 견본 `.sys_env.example`). 테스트 14개 OK.
- ZeroMQ 도우미를 MyZeroMQ 라이브러리로 교체(`develop`, 2026-12-18): `consumer.py`의 `ipc_dir`·`make`·`decode`·`send`·`_dealer` 삭제 → `myzeromq.protocol`,
  `dashlink.py`의 `serve()` → `myzeromq.pubrep.serve`(`handle()`은 JSON 으로 푼 값을 받는다). 테스트 14개 OK, 임시 폴더에서 샘플 D·P에 붙여 확인. 돌고 있는 프로그램은 다시 띄우지 않았다.

## 진행 중 (중간에 멈춘 곳)
- 없음. 설정 파일(`settings.toml`의 `[env_files]`) 작업(`develop`)까지 `main`에 머지하고 `develop`·`main`을 GitHub(`origin`)로 push 했다.

## 다음에 할 일 (우선순위 순)
0. 대시보드 설정 화면의 사용 스위치로 이 프로그램을 껐다 켜서 새 코드(라이브러리 사용)로 띄우고, 게이트웨이에서 시세를 받는지·현황과 모듈 화면이 전과 같은지 본다.
1. 장중에 실제 게이트웨이(토스)에 붙여 시세 표의 칸과 `잘못 온 시세 0`을 확인.
2. 대시보드(8810) 설정 화면의 "설정 다시 읽기"를 누르고(소켓 주소가 바뀌었다. 떠 있는 `mydaytrader`도 껐다 켠다) "데이트레이딩" 모듈과 서브메뉴 "시세"가 나오는지, 시작·정지가 듣는지 확인.
3. 비밀값 파일 두 개 만들기(사용자가 한다): 프로젝트 폴더에 `.sys_env`(`.sys_env.example` 복사), 한 단계 위에 `.key_env`(증권사 키).
   지금 있는 `../.env`는 이 프로그램이 읽지 않는다(MyGateway 등은 계속 `../.env`를 읽는다).
4. 받은 시세로 무엇을 할지(매매 로직) 정하기. 시세가 들어오는 곳은 `Consumer._receive()`다.

## 결정한 것 (왜 그렇게 했는지)
- MyZeroMQ 패키지를 의존성으로 걸지 않고 C에 필요한 부분만 `consumer.py` 한 파일에 적었다 → 안내서(`docs/guide-c.md`)가 문서 하나만 들고 가서 만들라고 한다.
- MyGateway 샘플 C의 동작을 따로 두지 않고 `Consumer`의 동작으로 바꿨다 → 게이트웨이가 샘플 topic 을 없애 전 동작은 쓸 데가 없다.
- 기본 id 는 샘플의 `c.sample.<pid>` 대신 `c.daytrader`로 뒀다 → 대시보드 모듈과 D의 노드가 같은 이름으로 이어 보인다. 여러 개는 `--id`로 띄운다.
- 시세 표는 값 목록(`quotes()`) 하나로 만들고 로그 글자 표(`_table()`)와 대시보드 표가 같이 쓴다 → 같은 계산을 두 번 적지 않는다.
- MyOrganizer 모듈 연결은 MyScalpingTrader 의 `dashlink.py`를 이름만 바꿔 옮겼다 → 같은 C이고 그쪽이 이미 이 방식으로 붙어 있다.
- 코드 작업은 `develop`, 단순한 문서 작업과 규칙 문서는 `main`에서 한다(사용자 지시, `PROJECT-RULES.md` 3절).

## 주의할 점 / 알려진 문제
- 규약의 도우미(`make`·`decode`·`send`·`dealer`)와 대시보드 연결의 소켓 코드는 MyZeroMQ 라이브러리(GitHub 태그 `v0.2.0`)에 있다. API 는 `/home/namacin/MyProjects/MyZeroMQ/README.md`의 "라이브러리로 쓰기".
  `make()`에 답할 요청 id 는 키워드 `re=`로 준다(넷째 자리에 그냥 주면 오류가 난다). `uv sync`에 GitHub 의 MyZeroMQ 저장소를 읽는 SSH 키가 필요하다.
  시험 실행은 임시 `dashboard.toml`로 한다: `pubrep.serve`가 bind 전에 소켓 파일을 지우므로, 진짜 `dashboard.toml`로 하나 더 띄우면 떠 있는 프로그램의 소켓 파일이 지워진다.
- ipc 폴더는 P·D와 같아야 한다(`MYZEROMQ_IPC_DIR` 또는 `--ipc-dir`, 기본 `/tmp/myzeromq-<uid>`).
- 노드 id(기본 `c.daytrader`)가 다른 C와 겹치면 먼저 붙은 쪽이 답을 받지 못한다.
- `dashlink.py`의 `status`·`handle`·`serve`는 MyScalpingTrader 것과 같은 코드다(`STATES`·`COMMANDS`의 문구, `data()`, 페이지는 이쪽 것이다). 공통 부분을 고치면 다른 쪽도 맞춘다.
- `dashboard.toml`의 부품 `topic`과 `dashlink.py` `data()`의 키는 이름이 같아야 한다. 다르면 화면에 "아직 받은 데이터가 없어요"만 나온다.
- 게이트웨이를 다시 띄우면 그쪽 구독표가 비는데 이쪽은 모른다. 종목이 한 바퀴 바뀌는 동안(기본 50초) 저절로 맞는다.
- 시세 표의 칸은 토스 `payload` 기준이다. 다른 증권사면 빈 칸이 나온다.
- 로그 파일(`runtime/mydaytrader-<id>.log`)은 계속 이어 쓰고 지우지 않는다.
- 대시보드 프로그램의 이름은 MyOrganizer 로 적는다(사용자 지시). 2026-12-17 현재 그 프로젝트의 폴더·패키지·설정 파일은 아직 `MyDashboard`·`mydashboard`·`mydashboard.toml`이다.
  등록 파일 이름 `dashboard.toml`과 `--dashboard` 옵션은 그 프로그램이 찾는 이름이라 바꾸지 않았다.
- 옛 소켓 파일 `/tmp/mydashboard2-mydaytrader-*.sock`, `/tmp/mydashboard-mydaytrader-*.sock`은 지우지 않았다. 옛 프로세스가 없으면 지워도 된다.
- 손으로 `uv run mydaytrader --dashboard dashboard.toml`을 띄운 채 대시보드에서 또 실행하면 같은 소켓 주소·노드 id 로 둘이 뜬다. 하나만 띄운다.
- 기능을 추가·수정·삭제하면 `docs/features.md`를 같은 작업에서 고친다(사용자 지시, `CLAUDE.md` 4절에 적어 둠).
- `docs/guide-c.md`는 복사본이다. 원본(MyZeroMQ 의 `docs/protocol.md`)이 바뀌면 다시 가져온다.
- 설정에서 읽은 값(`consumer.py` `main`의 `conf.env`·`conf.database`)은 아직 쓰는 곳이 없다. 데이터베이스에 접속하는 코드도 없다. 두 파일이 없어도 뜬다(로그에 `(파일이 없다)`).
  `settings.py`의 `read_env`는 MyGateway 것과 같은 코드다. `.env` 읽는 규칙을 고치면 그쪽도 맞춘다.
- `mybrokers`는 `../MyBrokers` 경로를 editable 로 가리킨다(`pyproject.toml`의 `[tool.uv.sources]`). 다른 PC에서도 MyBrokers 가 이 프로젝트 옆 폴더에 있어야 `uv sync`가 된다.
- `PYTHON-RULES.md`의 도구 표(MariaDB·httpx·polars)와 PowerShell 명령은 참고 프로젝트 것 그대로다.
