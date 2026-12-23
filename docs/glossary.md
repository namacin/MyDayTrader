# 용어 정리

기준일: 2026-12-19. 이 저장소의 문서·설정 파일·로그·코드에서 쓰는 낱말의 뜻을 한곳에 모았다.
뜻만 적고 자세한 동작은 가리키기만 한다(되는 기능은 `docs/features.md`, 통신 규격은 `docs/guide-c.md`, 매매 로직은 MyTrader 저장소의 `docs/`).
커밋하기 전에 이 문서를 확인해 새 낱말을 더하고 바뀐 뜻을 고친다(`PROJECT-RULES.md` 2절).

## 1. 헷갈리기 쉬운 짝

먼저 읽는다. 이름이 비슷하지만 서로 다른 것이다.

| 짝 | 차이 | 예시 |
| --- | --- | --- |
| 소비자(C) / `mytrader` | 소비자는 게이트웨이에서 **시세를 받기만** 하는 프로그램(`uv run mydaytrader`), `mytrader`는 키움 계좌로 **실제 주문을 내는** 하루 자동매매(`uv run mytrader`). 둘은 아직 이어져 있지 않다 | 대시보드에 "데이트레이딩" 모듈로 보이는 것은 소비자다. `mytrader`는 게이트웨이 시세를 쓰지 않고 키움 실시간을 직접 받는다 |
| 모듈 / 노드 | 모듈은 `dashboard.toml`로 대시보드에 **등록한** 것(id `mydaytrader`), 노드는 MyZeroMQ 규격으로 D에 **등록 없이 붙은** 것(id `c.daytrader`). 통로가 서로 다르다 | 소비자 하나가 대시보드에 모듈과 노드 양쪽으로 보인다 |
| 정지(`stop` 명령) / 종료 | 모듈의 `stop`은 프로세스를 그대로 두고 **종목 교체만** 멈춘다. 종료(`SIGTERM`, 노드 제어 `stop`)는 구독을 모두 해지하고 **프로세스가 끝난다** | 모듈 `stop` 뒤에도 구독 중인 종목의 시세는 계속 받는다 |
| 모듈 명령 `start`·`stop` / 노드 제어 `pause`·`resume`·`stop` | 앞은 대시보드가 모듈 통로(REP 소켓)로 보내는 것, 뒤는 D가 노드 통로(`d.ipc`)로 보내는 것 | 모듈 `stop`과 노드 `pause`는 둘 다 상태를 `paused`로 만든다. 노드 `stop`은 프로세스를 끝낸다 |
| `settings.toml` / `strategy.toml` / `dashboard.toml` | `settings.toml`은 비밀값 파일의 위치·장 시각·매매 설정, `strategy.toml`은 전략 기준값(숫자), `dashboard.toml`은 대시보드 등록 파일 | 동시에 매매할 종목 수는 `settings.toml`의 `max_stocks`, 손절 비율은 `strategy.toml`의 `stop_loss_ratio` |
| `.key_env` / `.sys_env` | `.key_env`는 증권사 키(한 단계 위 폴더, 여러 프로젝트가 같이 쓴다), `.sys_env`는 데이터베이스 접속 정보(이 폴더) | 증권사 키 파일에 `DB_` 값이 있어도 읽지 않는다 |
| 선정 전략 / 매수 전략 / 매도 전략 | 선정 전략은 장전에 **일봉**으로 후보를 고르는 조건, 매수 전략은 장중에 **분봉 신호**로 사는 기법, 매도 전략은 파는 조건. 이름이 비슷해도 다른 것이다 | 선정 전략 "눌림목"과 매수 전략 "눌림목 매수"는 서로 다른 enum 이다 |
| 기준일 / 매매일 | 매매일은 매매하는 날(오늘이 거래일이면 오늘, 아니면 다음 거래일), 기준일은 그 **직전 거래일**(지표를 계산하는 마지막 일봉 날짜) | 토요일에 돌리면 매매일은 월요일, 기준일은 금요일 |
| 모의투자(`mock`) / 실전(`real`) | 키움 환경 두 가지. 기본은 모의투자. 실전은 키 파일의 `KIWOOM_ENVIRONMENT=real`과 `--confirm-real`이 둘 다 있어야 한다 | 로그 파일 이름이 `<날짜>-mock.log` / `<날짜>-real.log`로 갈린다 |
| 손절 / 트레일링 스탑 / 익절 | 손절은 본전가보다 정한 비율만큼 **내리면** 매도, 트레일링 스탑은 오른 뒤 **최고가에서** 정한 비율만큼 내리면 매도, 익절은 목표만큼 **오르면** 매도 | 초기값: 손절 -3%, 트레일링 고점 대비 -2%, 단기 목표 익절 +3% |
| 구독(게이트웨이) / 구독(키움 실시간) | 소비자의 구독은 게이트웨이에 `subscribe` 요청을 보내는 것, `mytrader`의 구독은 키움 실시간 세션에 종목을 거는 것 | 소비자는 기본 5종목, `mytrader`는 `max_stocks` 종목까지 |

## 2. 프로그램과 저장소

| 용어 | 뜻 | 코드·문서 |
| --- | --- | --- |
| MyDayTrader | 이 프로그램. 시세를 받는 소비자(C)와 옮겨 온 매매 명령 두 부분으로 되어 있다 | `README.md` |
| MyGateway(게이트웨이) | 증권사 시세를 받아 나눠 주는 프로그램. MyZeroMQ 규격의 P다. 소비자가 여기에 종목을 구독한다 | 다른 저장소 |
| MyOrganizer(대시보드) | 여러 프로그램의 상태를 한 화면에 모으는 프로그램. MyZeroMQ 규격의 D이기도 하다. 옛 이름은 MyDashboard·MyDashboard2 | 다른 저장소 |
| MyZeroMQ | 여러 프로그램이 같이 쓰는 통신 규격이자 라이브러리. 이 저장소는 GitHub 태그 `v0.2.0`을 쓴다 | `pyproject.toml`, `docs/guide-c.md` |
| MyBrokers | 증권사 접속 라이브러리. 여기서는 키움의 OAuth·TR·실시간 세션을 쓴다. GitHub 저장소의 `main` 브랜치를 받는다 | `broker.py` |
| MyDB | DB 접속 라이브러리. GitHub 저장소의 `main` 브랜치를 받는다(그 저장소의 기본 브랜치는 `develop`이다) | `db.py` |
| MyTrader | 매매 명령의 원본 저장소(`../MyTrader_devel`). 로직 설명 문서가 그쪽 `docs/`에 있다 | `NOTE.md` |
| git 의존성 | 패키지를 GitHub 저장소에서 받아 설치하는 방식. 받은 커밋은 `uv.lock`에 고정되고, 새 커밋은 `uv lock --upgrade-package <이름>`으로 받는다 | `pyproject.toml`의 `[tool.uv.sources]` |
| `runtime/` | 로그 파일을 두는 폴더. Git 에 넣지 않는다 | `--log-dir` |
| `.trading-state/` | 단계 명령의 결과 파일과 `mytrader`의 하루 상태를 두는 폴더. 실행한 폴더에 생긴다 | `stages.py` |

## 3. 통신 규격(MyZeroMQ)

| 용어 | 뜻 | 코드·문서 |
| --- | --- | --- |
| P·C·D | 규격의 세 역할. P(생산자)는 데이터를 내보내고, C(소비자)는 받아 쓰고, D(대시보드)는 상태를 모으고 제어를 보낸다. 이 프로그램은 C다 | `docs/guide-c.md` |
| 노드 | D에 붙은 P·C 하나 | |
| 노드 id | 노드를 가리키는 이름. 기본 `c.daytrader`. 다른 C와 겹치면 먼저 붙은 쪽이 답을 못 받는다. `p`·`d`·`cli.`으로 시작하면 쓸 수 없다 | `--id` |
| ipc 폴더 | 소켓 파일(`p.ipc`·`d.ipc`)을 두는 폴더. P·D와 같아야 한다. 기본 `/tmp/myzeromq-<uid>` | `--ipc-dir`, `MYZEROMQ_IPC_DIR` |
| `p.ipc` / `d.ipc` | C가 붙는 두 소켓. `p.ipc`는 게이트웨이(P), `d.ipc`는 대시보드(D) | |
| `DEALER` | C가 쓰는 ZeroMQ 소켓 종류. 두 개를 만들어 P와 D에 하나씩 붙는다 | `consumer.py`의 `Consumer` |
| `data_req` | C가 P에 보내는 요청 메시지. 여기서는 `subscribe`·`unsubscribe`에 쓴다 | `docs/features.md` 2.1절 |
| `data` | P가 보내는 메시지. `re`가 있으면 요청의 답, 없으면 P가 밀어 준 시세다 | |
| `re` | 답 메시지에 적는 "어느 요청의 답인지"(요청의 `id`). `make()`에 키워드 `re=`로 준다 | |
| `topic` | 메시지 내용의 종류 이름. 요청은 `subscribe`·`unsubscribe`, 시세는 `trade`(체결)·`orderbook`(호가) | |
| `status` | C가 D에 보내는 상태 보고. `heartbeat`마다, 제어를 처리한 직후, `status_req`를 받았을 때, 종료 직전에 보낸다 | `docs/features.md` 2.3절 |
| `heartbeat` | 상태를 보내는 주기. 이 프로그램은 1초 | |
| `state` | 노드의 상태값: `running`(동작 중)·`paused`(일시정지)·`stopping`(끝나는 중)·`stopped`(끝남) | |
| `ctl` / `ack` | `ctl`은 D가 노드에 보내는 제어 메시지, `ack`는 그 답. 모든 `ctl`에 `ack`로 답하고 `status`를 한 번 보낸다 | `docs/features.md` 2.4절 |
| 제어(`pause`·`resume`·`stop`) | D가 보내는 명령 셋. 일시정지(종목 교체 멈춤)·재개·종료 | |
| `kind` | 노드가 어떤 프로그램인지 알리는 값. 이 프로그램은 `daytrader` | `status`의 `body` |

## 4. 소비자(C)의 동작

| 용어 | 뜻 | 코드·문서 |
| --- | --- | --- |
| 구독 / 해지 | 게이트웨이에 종목의 시세를 보내 달라고(`subscribe`) / 그만 보내 달라고(`unsubscribe`) 요청하는 것 | `consumer.py`의 `_ask` |
| 교체 | `interval`(기본 10초)마다 가장 오래 구독한 종목 하나를 해지하고 묶음의 다음 종목을 구독하는 것 | `consumer.py`의 `_rotate` |
| 종목 묶음 | 돌려 가며 구독할 종목코드 목록. 기본 12개. `--count`보다 많아야 한다 | `consumer.py`의 `CODES`, `--codes` |
| 구독 중(`held`) | 지금 구독하고 있는 종목 목록. 구독은 요청을 보내기 전부터, 해지는 답을 받을 때까지 구독 중으로 친다 | |
| 받은 시세(`got`) | 구독 중인 종목 앞으로 정상으로 온 시세의 수 | `consumer.py`의 `_receive` |
| 잘못 온 시세(`stray`) | 구독하지 않은 종목의 시세이거나 받는 쪽(`dst`)이 내가 아닌 시세. **0이어야 정상이다** | 로그 `잘못 온 시세: 종목 …` |
| 버린 메시지(`bad`) | 규격에 안 맞아 버린 메시지의 수 | `status`의 `counters` |
| 교체 횟수(`rounds`) | 종목을 맞춘 횟수. 대시보드 숫자 카드에 "교체 횟수"로 나온다 | |
| 시세 표 | 구독 중인 종목마다 한 줄(체결가·수량·체결시각·매도/매수 1호가와 잔량·체결수·호가수). 로그와 대시보드 표가 같이 쓴다 | `consumer.py`의 `quotes`·`_table` |
| 체결 / 호가 | 체결은 실제로 거래된 가격·수량(`trade`), 호가는 사겠다·팔겠다고 내놓은 가격과 잔량(`orderbook`) | |
| 1호가 | 가장 유리한 호가. 매도1호가는 가장 싼 팔자, 매수1호가는 가장 비싼 사자 | 시세 표의 칸 |
| `payload` | 시세 메시지에 든 증권사 원본 내용. 시세 표의 칸은 토스 `payload` 기준이라 다른 증권사면 빈 칸이 나온다 | |
| 구독자 | 게이트웨이의 답에 든 숫자. 그 종목을 구독 중인 프로그램 수 | 로그 `응답 subscribe 005930 구독자 2명` |
| 구독표 | 게이트웨이가 든 "누가 어느 종목을 구독하는지" 표. 게이트웨이를 다시 띄우면 비고, 종목이 한 바퀴 바뀌는 동안 저절로 맞는다 | |

## 5. 대시보드 모듈 연결

| 용어 | 뜻 | 코드·문서 |
| --- | --- | --- |
| 모듈 | `dashboard.toml`로 대시보드에 등록한 프로그램. 이 프로그램은 id `mydaytrader`, 이름 "데이트레이딩" | `dashboard.toml` |
| 등록 파일(`dashboard.toml`) | 대시보드가 읽는 파일. id·이름·실행 명령·소켓 주소·페이지와 부품을 적는다. `--dashboard`로 줄 때만 연결이 켜진다 | `dashlink.py`의 `serve` |
| `[link]`의 `pub` / `control` | 모듈 통로의 두 소켓 주소. `pub`은 상태·데이터를 내보내고(PUB), `control`은 명령을 받아 답한다(REP) | `/tmp/myorganizer-mydaytrader-{pub,control}.sock` |
| `standard_commands` | `true`로 적으면 대시보드 개요에 시작·정지 버튼이 나온다 | `dashboard.toml` |
| 시작·정지(`start`·`stop`) | 모듈 명령. 종목 교체를 다시 하게 / 멈추게 한다. 프로세스는 그대로다 | `dashlink.py`의 `COMMANDS` |
| 상태값(모듈) | 모듈 규격의 상태. C의 `running`은 `running`, `paused`와 그 밖은 `idle`로 바꿔 보낸다 | `dashlink.py`의 `STATES` |
| `metrics` | 상태에 실어 보내는 숫자 셋: 구독 종목, 받은 시세, 잘못 온 시세 | `dashlink.py`의 `status` |
| 페이지 | 모듈이 `[[pages]]`로 등록한 화면. 서브메뉴 "시세"(`/m/mydaytrader/quotes`), "포지션"(`positions`), "거래 내역"(`history`, 탭 주문·체결·취소. 아직 늘 비어 있다) | |
| 부품 | 페이지 안에 놓는 조각(`[[pages.parts]]`). `cards`(숫자 카드)·`table`(표)·`text`(안내 문구)를 쓴다 | |
| 주제(`topic`, 부품) | 부품이 보여 줄 데이터의 이름(`summary`·`quotes`). `dashboard.toml`의 `topic`과 `data()`의 키가 같아야 한다. 다르면 "아직 받은 데이터가 없어요"만 나온다 | `dashlink.py`의 `data` |

## 6. 설정과 비밀값

| 용어 | 뜻 | 코드·문서 |
| --- | --- | --- |
| `settings.toml` | 설정 파일. 비밀값 파일 두 개의 위치(`[env_files]`), 장 시각(`[market]`), 매매 설정(`[trading]`). 비밀값은 적지 않는다 | `settings.py`의 `load`, `--settings` |
| `[broker]`의 `name` | 고른 증권사. 키움(`"kiwoom"`)만 된다. 대시보드 설정 화면의 "증권사"에서 고르면 오는 `set_broker` 명령이 확인하고, 절이 없으면 더한다. 기록일 뿐이고 접속은 늘 키움이다. `[env_files]`의 `broker`(키 파일 위치)와 다른 것이다 | `settings.py`의 `save_broker`, `dashlink.py`의 `handle` |
| `[env_files]`의 `broker` / `sys` | 증권사 키 파일 / 데이터베이스 설정 파일의 위치. 상대 경로는 `settings.toml`이 있는 폴더 기준이다 | 기본 `../.key_env`, `.sys_env` |
| `.key_env` | 증권사 키 파일(`KIWOOM_ENVIRONMENT`, `KIWOOM_MOCK_APP_KEY` 등, 텔레그램 값). Git 에 넣지 않는다 | |
| `.sys_env` | 데이터베이스(MariaDB) 접속 정보 파일(`DB_HOST`·`DB_PORT`·`DB_USER`·`DB_PASSWORD`·`DB_NAME`(주문 DB)·`DB_OHLCV_NAME`(시세 DB)). 견본은 `.sys_env.example` | `settings.py`의 `database` |
| `.env` 형식 | 한 줄에 `키=값` 하나씩 적는 파일 형식. 같은 이름이 환경변수에도 있으면 환경변수가 이긴다 | `settings.py`의 `read_env` |
| 장 시각(`[market]`) | `open`(장중 관찰 시작)·`entry_start`~`entry_end`(신규 매수 허용)·`closing_auction_start`(장 마감 동시호가 시작)·`close`(이후 주문 차단) | `time_utils.py`의 `MARKET_TIME_DEFAULTS` |
| `max_stocks` | 한 번에 매매할 종목 수. 구독 종목 수, 동시 보유·미체결 한도, 종목당 예산이 함께 바뀐다 | `settings.toml`의 `[trading]` |
| `fee_ratio` / `sell_tax_ratio` | 수수료율 / 매도 세율(증권거래세 + 농어촌특별세). 본전가 계산에 쓴다 | `settings.toml`의 `[trading]` |
| `strategy.toml` | 전략 기준값 파일. 모든 항목이 있어야 하고 코드 기본값은 없다. 빠진 항목이 있으면 실행 시작 때 오류로 멈춘다 | `strategy/settings.py`의 `STRATEGY_SETTINGS` |

## 7. 매매 명령과 단계

| 용어 | 뜻 | 코드·문서 |
| --- | --- | --- |
| 단계 명령(2~6단계) | 장전에 차례로 하는 준비: 2 지표 계산(`calc-indicator`) → 3 시장 상태 판정(`market-trend`) → 4 종목 선정(`select`) → 5 종목명·전략 채우기(`stock`) → 6 계좌 조회(`account`). 뒤 단계는 앞 단계를 포함한다. 주문하지 않는다 | `stages.py` |
| 1단계(수집) | 일봉을 DB 에 저장하는 단계. 이 저장소에는 없다(다른 수집 프로그램이 미리 저장해 둬야 한다) | `docs/features.md` 5.1절 |
| 장전 준비 | `mytrader`가 08:01에 2~6단계를 돌려 후보를 준비하는 것 | `trading/day.py`의 `prepare` |
| `mytrader` | 하루 자동매매 명령. 장전 준비 → 09:00 관찰 → 매수·청산 → 15:00 전량 청산 → 15:30 대조 후 종료 | `trading/app.py`, `trading/schedule.py`의 `run_day` |
| 관찰 | 09:00부터 키움 실시간을 구독해 후보·보유 종목의 시세를 보기 시작하는 것 | `trading/day.py`의 `observe` |
| 백테스트 | 과거 일봉으로 선정 결과의 비용 차감 수익률을 계산하는 것. 주문·DB 쓰기는 없다 | `backtest_cli.py`, `uv run backtest` |
| 거래일 / 휴장일 | 거래소가 여는 날 / 쉬는 날. 휴장일에는 `mytrader`가 시작하지 않고 끝난다 | `time_utils.py`의 `xkrx_calendar` |
| KST | 한국 시각. PC 시간대와 무관하게 장 시각을 이 시각으로 비교한다 | `time_utils.py`의 `KST` |
| 일봉 / 분봉 | 하루 / 1분 동안의 시가·고가·저가·종가·거래량 한 묶음. 선정은 일봉, 장중 신호는 완료된 1분봉 최근 20개를 쓴다 | `strategy/loaddata.py`, `trading/intraday.py`의 `IntradayBars` |
| 종목마스터 | DB 에 저장된 종목 목록(종목명 등) | `trading/preparation.py`의 `stock_names` |
| TR | 키움 REST API 의 요청 하나하나를 부르는 이름. `rest.run(TR(), 한글이름=값)`으로 부른다 | 예: kt10000(매수)·kt10001(매도)·kt10003(취소) |
| 실시간 세션 | 키움 웹소켓 연결. 시세와 주문 통보를 받는다 | MyBrokers 의 `RealtimeSession` |
| `--confirm-real` | 실전 계좌로 돌리겠다는 확인 옵션. 키 파일의 `KIWOOM_ENVIRONMENT=real`과 함께 있어야 실전으로 돈다 | `uv run mytrader --help` |

## 8. 시장 상태와 종목 선정

| 용어 | 뜻 | 코드·문서 |
| --- | --- | --- |
| 시장 동향 | 대표지수와 종목 집계로 본 시장의 방향과 변동성 | `strategy/market_trend.py` |
| 시장 상태(레짐) | 방향(상승·횡보·하락)과 변동성(고·저)을 합친 여섯 가지. 예: `상승_저변동` | `strategy/regime_cross_strategy.py`의 `Regime` |
| 종합 점수 | 지수 점수와 종목 집계 점수를 `index_weight`로 섞은 값(-1~+1). `up_threshold` 이상이면 상승, `down_threshold` 이하면 하락, 그 사이는 횡보 | `strategy.toml`의 `[market_trend]` |
| 고변동 / 저변동 | 대표지수 볼린저 밴드 폭의 최근 위치가 `volatility_threshold` 이상이면 고변동, 아니면 저변동 | `strategy.toml`의 `[market_trend]` |
| 선정 대상(`[universe]`) | 계산·선정에서 뺄 종목 종류(우선주·홀딩스). 감리구분이 정상이 아닌 종목·투자유의종목·스팩은 설정과 무관하게 항상 뺀다 | `trading/preparation.py`의 `normal_stocks` |
| 후보 | 4단계에서 선정 전략을 통과해 그날 매매 대상으로 남긴 종목. 시장(코스피·코스닥)마다 `max_candidates`개까지 | `strategy/stock_selection.py`의 `Candidate`·`CandidateBatch` |
| 선정 전략 | 후보를 고르는 조건 일곱 가지: 눌림목, 거래대금 상위, 고점 근접, 거래량 급증, 변동성 수축, 과매도, 상대강도 | `strategy/stock_selection.py`의 `SelectionStrategy` |
| 눌림목 | 오르던 종목이 잠깐 내려온 자리. 선정에서는 종가가 단기 이동평균의 ±`pullback_ma_band` 이내인 것 | `strategy.toml`의 `[selection]` |
| 상대강도 | 종목의 상승률(ROC)이 대표지수의 상승률보다 높은 것 | `strategy.toml`의 `roc_long` |
| 거래대금 | 거래된 금액(가격 × 거래량). 평균 거래대금이 `min_amount`보다 작은 종목은 후보에서 뺀다 | `strategy.toml`의 `[selection]` |
| RVOL | 상대 거래량. 오늘 거래량 ÷ 직전 `rvol_window`일 평균 거래량 | `strategy.toml`의 `[selection]` |
| 이동평균(MA) | 최근 N일 종가의 평균. MA20 은 20일 | `strategy/indicators.py` |
| ROC | N일 전 대비 가격 변화율 | `strategy.toml`의 `roc_short`·`roc_long` |
| RSI | 최근 오름폭과 내림폭의 비율로 과열·과매도를 보는 지표(0~100). 낮을수록 과매도 | `strategy.toml`의 `rsi_period` |
| ADX | 추세의 세기를 보는 지표. `adx_trend` 이상이면 추세장, `adx_range` 이하면 횡보장 | `strategy.toml`의 `[market_trend]` |
| 볼린저 밴드 폭(BBW) | 이동평균 위아래로 표준편차만큼 벌린 띠의 폭. 좁으면 변동성이 줄어든 것이다 | `strategy.toml`의 `bbw_window` |
| VWAP | 당일 거래량 가중 평균가격(누적거래대금 ÷ 누적거래량) | `trading/intraday.py`의 `FLAG_RULES` |

## 9. 매수·매도와 주문

| 용어 | 뜻 | 코드·문서 |
| --- | --- | --- |
| 진입 / 청산 | 진입은 매수해서 보유를 시작하는 것, 청산은 보유한 것을 파는 것 | |
| 매수 전략(진입 전략) | 장중에 사는 기법 열네 가지(눌림목 매수, 추세추종 매수 등). 시장 상태마다 쓸 수 있는 기법이 정해져 있고, `하락_고변동`에는 없다 | `strategy/regime_cross_strategy.py`의 `EntryStrategy`·`ENTRY_BY_REGIME` |
| 매도 전략(청산 전략) | 파는 조건 열한 가지. 매수 전략마다 이어진 청산 조건이 있고, 손절·트레일링 스탑·장마감 시간 청산은 공통이다 | `ExitStrategy`·`EXIT_BY_ENTRY` |
| 분봉 신호 | 완료된 1분봉으로 계산하는 참·거짓 조건(`uptrend`·`high_break`·`vwap_reclaim` 등). 매수·매도 전략이 이 신호들을 묶어 판단한다 | `trading/intraday.py`의 `FLAG_RULES` |
| 본전가 | 수수료·세금을 넣은 본전 매도가. 이 가격에 팔아야 순손익이 0이다. 손절·트레일링·익절을 이 값 기준으로 판단한다 | `regime_cross_strategy.py`의 `break_even_price` |
| 손절(기본 손절) | 현재가가 본전가 × `stop_loss_ratio` 이하로 내리면 매도 | `strategy.toml`의 `[exit]` |
| 트레일링 스탑 | 최고가가 본전가보다 오른 뒤, 현재가가 최고가 × `trailing_stop_ratio` 이하로 내리면 매도 | `strategy.toml`의 `[exit]` |
| 단기 목표 익절 | 현재가가 본전가 × `short_target_ratio` 이상 오르면 매도. 상대강도 매수·단기 반등 매수에 이어져 있다 | `EXIT_BY_ENTRY` |
| 전량 청산(장마감 시간 청산) | `entry_end`(15:00) 이후 보유 종목을 모두 파는 것. 프로그램 밖에서 산 종목에도 적용된다 | `trading/day.py`의 `liquidate` |
| 일일 손실 차단 | 계좌 평가액이 장 시작 평가액 × `daily_loss_ratio` 이하면 그날 신규 매수를 막는 것. 청산은 계속한다 | `stock_selection.py`의 `RiskManager` |
| 종목당 예산 | 장 시작 주문가능금액의 1/`max_stocks`. 한 종목에 이만큼까지만 산다 | `trading/budget.py`의 `buy_quantity` |
| 예약단가 | 주문 수량을 계산할 때 쓰는 단가. 당일 상한가에 비용 여유 0.5%를 더한 값이다 | `trading/budget.py`의 `COST_MARGIN` |
| 주문가능금액 | 계좌에서 지금 주문에 쓸 수 있는 돈 | 6단계 `account.json` |
| 미체결 | 주문을 냈지만 아직 다 체결되지 않은 것 | |
| 시장가 | 가격을 정하지 않고 지금 체결되는 가격에 사고파는 주문. `mytrader`의 주문은 모두 시장가다 | `docs/features.md` 5.2절 |
| 주문 장부 | 주문·체결 상태를 DB 에 저장한 것(주문 DB 의 `mytrader_주문계좌상태`·`mytrader_주문일지`·`mytrader_주문체결`). 프로그램을 다시 띄워도 이어 간다 | `trading/order_store.py`의 `OrderStore` |
| 주문일지 | 주문 요청·결과·취소·체결을 사건마다 남긴 기록 | `trading/order_management.py`의 `SHOWN_KINDS` |
| 대조 | 주문 장부와 키움 계좌의 실제 상태(보유·미체결)를 맞춰 보는 것. 15:30에 마지막으로 한다 | `order_management.py`의 `reconcile_order`, `day.py`의 `final_account_check` |
| 계좌 잠금 | 같은 계좌로 프로그램이 둘 뜨지 못하게 DB 에 거는 잠금(`mytrader-<계좌>`). MyTrader 와 이름이 같아 둘을 함께 못 돌린다 | `db.py`의 `require_mytrader_stopped` |
| 주문 시간 검사 | 주문 TR 을 보내기 직전에 주문 가능 시간인지 다시 보는 것. 아니면 보내지 않는다 | `broker.py`의 `TradingRest`·`OrderNotSentError` |
| 외부 주문 | 이 프로그램이 내지 않은 미체결 주문. 15시 청산 때 옵션(`--cancel-external-orders`)을 주면 취소한다 | `trading/day.py`의 `external_cancels` |

## 10. 작업 문서에서 쓰는 말

| 용어 | 뜻 |
| --- | --- |
| 실서버 | 실제 증권사·게이트웨이 서버. 테스트는 실서버 없이 돈다. "실서버 미확인"은 테스트만 통과하고 실제로 붙여 보지 않았다는 뜻이다 |
| 샘플 P·C·D | MyZeroMQ·MyGateway 저장소에 있는 확인용 예시 프로그램. 임시 ipc 폴더에 띄워 붙여 본다 |
| 옮김 | 다른 저장소(MyTrader·MyScalpingTrader·MyGateway)의 코드를 가져와 이 프로젝트에 맞게 고친 것. 원본을 고치면 여기도 맞춘다 |
| shortcut 주석 | 일부러 간단히 만든 곳에 적는 주석(`shortcut: <한계>, <언제 고칠지>`). 알려진 한계가 있다는 표시다 |
