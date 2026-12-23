"""단계별 실행 명령. 뒤 단계는 앞 단계를 모두 포함한다(주문은 내지 않는다).

MyTrader 의 stages.py 를 옮겼다. 1단계(collect: 일봉·지수·종목마스터 수집)는 이 프로젝트에 없다.
수집은 다른 프로그램이 같은 DB 에 해 두고, 여기서는 기준일까지 저장돼 있는지만 확인한다(require_collected).
단계 번호는 MyTrader 와 문서가 맞도록 2~6을 그대로 쓴다.

    2단계 uv run calc-indicator : DB 일봉으로 코스피·코스닥 시장 동향 지표 계산(지수 + 종목 집계)
    3단계 uv run market-trend : 2단계 + 지표로 시장동향(방향_변동성) 판정
    4단계 uv run select   : 3단계 + 종목(후보) 선정·파일 저장
    5단계 uv run stock    : 4단계 + 후보를 Stock으로 바꾸며 빈 칸(종목명·시장상태·매수/매도 전략) 채우기
    6단계 uv run account  : 5단계 + 계좌 예수금·보유·미체결 조회, 보유 중인 후보는 수량·평균단가 채우기

realtime(실시간 시세 확인)과 mytrader(하루 자동매매 본 프로그램)는 단계가 아닌 별도 명령이다.

단계 사이의 자료 전달(결과 파일은 .trading-state/select/<매매일>/ 아래):

    --only 없음: 항상 2단계부터 실행한다. 각 단계는 결과를 파일로 저장하지만 다음 단계는 파일을 읽지 않고
                 앞 단계 결과를 그대로(변수로) 넘겨받는다. realtime·mytrader도 6단계 결과를 넘겨받는다.
    --only     : 그 단계만 실행한다(예: uv run select --only). 1·2단계는 파일을 읽지 않고(2단계는 DB 일봉),
                 3단계부터는 바로 앞 단계가 저장한 파일을 읽는다. 파일이 없으면 메시지를 출력하고 멈춘다.
                 realtime --only·mytrader --only는 6단계 파일(account.json)을 읽는다.

    단계  읽는 파일(--only)   저장하는 파일
    2     -                   indicators.json    시장별 지표 행(종목·지수 묶음)
    3     indicators.json     market-trend.json  시장별 상태 행(2단계의 종목·지수 묶음 + 3단계의 판정 묶음)
    4     market-trend.json   candidates.json    후보(CandidateBatch). 일봉은 DB에서 다시 읽는다
    5     candidates.json     stocks.json        후보(4단계 값 그대로) + 채운 Stock 목록
    6     stocks.json         account.json       후보 + 보유 수량까지 채운 Stock 목록 + 계좌 조회 내역

    4~6단계 파일도 값을 구한 곳별 묶음으로 나눠 저장한다. 후보 행은 판정(3단계)·지수(2단계)·선정·종목(4단계)
    묶음(stock_selection.CANDIDATE_GROUPS), Stock 행은 판정(3단계)·종목정보(5단계)·계좌(6단계)·주문(장중 칸, 기본값)
    묶음(preparation.STOCK_GROUPS)이다. 읽는 함수(CandidateBatch.load·load_stage_stocks)가 묶음을 풀어 원래 값으로 되돌린다.

calc-indicator·market-trend는 --start/--end로 2단계의 DB 읽기 시작일과 기준일을 바꾼다(판정은 기준일 하루).
--end로 과거 날짜를 주면 오늘 매매용 indicators.json·market-trend.json은 덮어쓰지 않고 화면에만 출력한다.
market-trend --only는 DB를 읽지 않으므로(indicators.json만 읽는다) --start/--end와 함께 쓸 수 없다.

--result: 단계를 실행하지 않고 그 단계가 저장한 결과 파일을 표로 보여 준다(show_result). 파일이 없으면
그 단계를 실행해(--only를 함께 주면 그 단계만) 만든 뒤 보여 준다.

--df(calc-indicator·market-trend 전용): 그 단계 결과인 polars DataFrame을 열 전체·자료형과 함께 출력한다(frame_text).
실행할 때는 저장 직전의 DataFrame을, --result와 함께 주면 저장된 파일을 DataFrame으로 읽어 요약 표 대신 보여 준다.
"""

import argparse
import asyncio
import json
import os
import shutil
import sys
import time
from contextlib import AsyncExitStack
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal

import polars as pl
from .broker import connect, credential_prefix, kiwoom_environment
from .db import DbError as DatabaseError, database, db_error_summary, latest_saved_date, require_mytrader_stopped
from .time_utils import KST, xkrx_calendar
from .strategy.settings import STRATEGY_SETTINGS
from .strategy.stock_selection import MARKET_INDEX, CandidateBatch, StockSelector, selection_columns
from .trading.account import TradingAccount
from .trading.app import max_trading_stocks
from .trading.budget import COST_MARGIN, LIMIT_UP, affordable_candidates
from .trading.preparation import (INDICATOR_GROUPS, SELECT_DIR, candidate_stocks, load_indicators,
                                  load_market, load_stage_stocks, market_indicators, save_indicators,
                                  save_stage_stocks, stock_names)

STAGES = ("calc-indicator", "market-trend", "select", "stock", "account")
# --start·--end를 받는 단계. 값은 2단계(DB 읽기)가 쓰고 3단계는 그 결과를 이어받는다.
PERIOD_STAGES = ("calc-indicator", "market-trend")
# --result가 읽는 단계별 결과 파일(run_until이 저장하는 이름과 같다).
RESULT_FILES = {"calc-indicator": "indicators.json", "market-trend": "market-trend.json", "select": "candidates.json",
                "stock": "stocks.json", "account": "account.json"}
# 6단계가 account.json의 "account"에 저장하는 보유·미체결 행의 칸(키움 응답 행의 속성 이름).
HOLDING_FIELDS = ("종목명", "보유수량", "매매가능수량", "평균매입가")
ORDER_FIELDS = ("종목코드", "종목명", "주문구분", "주문수량", "주문가격", "미체결수량")
# 위 칸 중 천 단위 쉼표로 보일 숫자 칸. 종목코드·주문번호도 숫자로 읽히지만 앞자리 0을 지켜야 해 넣지 않는다.
AMOUNT_FIELDS = {"보유수량", "매매가능수량", "평균매입가", "주문수량", "주문가격", "미체결수량"}
# 선정에 쓰는 일봉 기간(strategy.toml [selection]). 지수 ROC 열 이름과 표 제목·로그 문구의 숫자(ROC20, 20일)가 이 값을 따른다.
_PERIODS = STRATEGY_SETTINGS["selection"]
INDEX_ROC = selection_columns()["index_roc"]
# indicators.json·market-trend.json에서 --result 표에 보일 열 → 표 제목. 파일에는 판정 근거 열이 40개쯤 있어 요약만 보인다.
# 2단계 파일에는 판정 열(시장상태·동향·종합점수)이 없어 있는 열만 보인다.
# 두 파일은 이 열들이 "종목"·"지수"·"판정" 묶음 안에 있다(preparation.save_indicators). result_text가 묶음을 풀어 찾는다.
TREND_COLUMNS = {"기준일자": "기준일", "MARKET_REGIME": "시장상태", "MARKET_TREND": "동향", "TOTAL_SCORE": "종합점수",
                 "INDEX_SCORE": "지수점수", "BREADTH_SCORE": "종목점수", "BREADTH_COUNT": "집계종목수",
                 "INDEX_BBW_RANK": "밴드폭위치", INDEX_ROC: f"지수ROC{_PERIODS['roc_long']}(%)"}
# 단계별 (하는 일, --only일 때 동작). 각 단계의 --help와 단계 목록 명령(uv run stages)이 같은 문구를 쓴다.
STAGE_HELP = {
    "calc-indicator": ("지표 계산: DB 일봉으로 코스피·코스닥 시장 동향 지표(지수 + 종목 집계 점수, 밴드 폭 위치, "
                       f"ROC{_PERIODS['roc_long']}) 계산·출력, "
                       ".trading-state/select/<매매일>/indicators.json 저장",
                       "2단계는 앞 단계가 없어 그대로 실행한다. 기준일까지 일봉·지수가 DB에 없으면 멈춘다"),
    "market-trend": ("시장동향: 지표로 코스피·코스닥 시장 상태(방향_변동성) 판정·출력, market-trend.json 저장",
                     "2단계가 저장한 indicators.json을 읽는다(DB를 읽지 않는다). 파일이 없으면 멈춘다"),
    "select": ("종목선정: 시장 상태별 전략으로 후보를 골라 순위·선정 사유 출력, candidates.json 저장",
               "3단계가 저장한 market-trend.json을 읽는다(일봉은 DB). 파일이나 기준일까지 일봉·지수가 없으면 멈춘다"),
    "stock": ("후보 종목 정보: 후보에 종목명·시장상태·매수/매도 전략을 채워 출력, stocks.json 저장",
              "4단계가 저장한 candidates.json을 읽는다. 파일이 없으면 멈춘다"),
    "account": ("계좌 내역: 주문가능금액·추정예탁자산·보유·미체결 출력, 보유 중인 후보는 수량·평균단가 채움, "
                "account.json 저장",
                "5단계가 저장한 stocks.json을 읽는다. 파일이 없으면 멈춘다"),
}


def stage_days(today: date) -> tuple[date, date]:
    """(기준일, 매매일). 매매일은 오늘이 거래일이면 오늘, 아니면 다음 거래일이고 기준일은 그 직전 거래일이다.

    mytrader와 같은 기준이다. 장 마감 뒤에 실행해도 당일 일봉은 쓰지 않는다(KRX 게시 전일 수 있다).
    """
    calendar = xkrx_calendar(start=today - timedelta(days=30), end=today + timedelta(days=30))
    day = calendar.date_to_session(today.isoformat(), direction="next")
    return calendar.previous_session(day).date(), day.date()


async def require_collected(db, as_of: date):
    """DB 일봉을 읽는 단계(2·4단계) 앞에서, 일봉·지수가 기준일까지 저장돼 있는지 확인한다.

    이 프로젝트는 수집하지 않으므로 항상 확인한다. 시장별 마지막 저장일 중 이른 날이 기준일보다 앞이면 멈춘다.
    """
    for table, column, markets in (("일별주가정보", "시장구분", tuple(MARKET_INDEX)),
                                   ("일별지수정보", "지수구분", tuple(MARKET_INDEX))):
        latest = await latest_saved_date(db, table, column, markets)
        if latest < as_of:
            raise RuntimeError(f"앞 단계 자료 준비 안 됨: {table}가 {latest}까지만 저장돼 있습니다. "
                               f"기준일 {as_of}까지 수집 프로그램으로 먼저 저장하세요")


async def run_until(last: str, today: date | None = None, only: bool = False, broker=None,
                    *, start: date | None = None, end: date | None = None, df: bool = False):
    """2단계부터 last 단계까지 차례로 실행한다. only면 last 단계만 실행한다.

    (후보 CandidateBatch, 채운 Stock 목록)을 돌려준다. 해당 단계를 실행하지 않았으면 각각 None, 빈 목록이다.
    realtime·mytrader는 이 반환값(6단계 결과)을 받아 파일을 다시 읽지 않고 쓴다.

    only가 아니면 각 단계 결과를 파일로 저장만 하고 다음 단계에는 변수로 넘긴다.
    only면 3단계부터 바로 앞 단계가 저장한 파일을 읽는다(모듈 설명의 표). 없으면 RuntimeError로 멈춘다.
    2·4단계(DB 일봉을 읽는 단계)는 일봉이 기준일까지 있는지 먼저 확인한다(require_collected).

    키움 인증은 6단계(계좌)가 실행될 때만 한다.
    broker(TradingAccount)를 주면 새로 인증하지 않고 그 접속을 쓴다(mytrader가 자기 접속을 넘긴다).

    start·end는 calc-indicator·market-trend 전용이다. end는 기준일(기본: 직전 거래일), start는 DB 읽기 시작일(기본: 기준일-600일)이다.
    둘 다 2단계(DB 읽기)의 값이라 market-trend --only(파일만 읽는다)에는 줄 수 없다.
    end가 직전 거래일이 아니면 indicators.json·market-trend.json을 저장하지 않는다(뒤 단계가 과거 날짜의 시장 상태로 선정하지 않게).
    df면 last 단계(2·3단계)의 결과 DataFrame을 저장 여부와 관계없이 화면에 출력한다(--df).
    """
    started = time.monotonic()

    def log(message):
        # 어느 단계에서 시간이 걸리는지 보이도록 시작 후 경과 초를 앞에 붙인다.
        print(f"[{time.monotonic() - started:6.1f}s] {message}", flush=True)

    position = STAGES.index(last)
    steps = STAGES[position:position + 1] if only else STAGES[:position + 1]
    latest, day = stage_days(today or datetime.now(KST).date())
    as_of = end or latest
    if (start or end) and last not in PERIOD_STAGES:
        raise ValueError("--start·--end는 calc-indicator·market-trend 단계에서만 씁니다")
    if (start or end) and "calc-indicator" not in steps:
        raise ValueError("--start·--end는 DB를 읽는 2단계(calc-indicator)의 값이라 market-trend --only와 함께 쓸 수 없습니다")
    if as_of > latest:  # 직전 거래일 뒤의 일봉은 확정되지 않았다(KRX 게시 전일 수 있다)
        raise ValueError(f"--end는 직전 거래일 {latest}보다 늦을 수 없습니다")
    if start and start >= as_of:
        raise ValueError(f"--start는 기준일 {as_of}보다 앞이어야 합니다")
    folder = SELECT_DIR / day.isoformat()
    batch = None
    ledger = []  # 5단계가 채운 후보 Stock. 6단계가 보유 수량을 덧붙인다.

    def saved(name, command):
        # --only: 앞 단계가 저장한 파일. 없으면 어느 명령을 먼저 실행할지 알려 주고 멈춘다.
        if not (folder / name).exists():
            raise RuntimeError(f"앞 단계 자료 준비 안 됨: {folder / name} 파일이 없습니다. "
                               f"먼저 `uv run {command}`를 실행하세요")
        return folder / name

    log(f"기준일({'--end 지정' if as_of != latest else '직전 거래일'}) {as_of}, 매매일 {day}")
    async with AsyncExitStack() as stack:
        if broker is None and "account" in steps:
            await require_mytrader_stopped()  # 새 토큰이 실행 중인 mytrader의 토큰을 끊지 않게 먼저 확인한다
            log("키움 인증 중...")
            environment = kiwoom_environment(None)
            # 단계 명령은 주문하지 않으므로 TradingRest의 주문 시간 검사(trading_date)는 쓰이지 않는다.
            _, rest = await stack.enter_async_context(connect(environment))
            broker = TradingAccount(rest, os.environ.get(credential_prefix(environment) + "ACCOUNT_NUMBER") or None)
        db = None
        if "calc-indicator" in steps or "select" in steps or "stock" in steps:
            db = await stack.enter_async_context(database(ohlcv=True))  # 시세 DB만 읽는다

        if last in ("calc-indicator", "select") or "calc-indicator" in steps:
            log("일봉·지수 저장 상태 확인 중...")
            await require_collected(db, as_of)
            log(f"일봉·지수가 {as_of}까지 저장돼 있음")

        if "calc-indicator" in steps or "select" in steps:
            log("[2단계] 지표 계산" if "calc-indicator" in steps else "[4단계] 종목선정")
            if "calc-indicator" not in steps:  # select --only: 3단계가 저장한 시장 상태를 읽는다(DB를 읽기 전에 확인)
                regimes = load_indicators(saved("market-trend.json", "market-trend"))
            log(f"DB에서 종목 일봉({f'{start}부터' if start else '600일'})·지수·종목마스터 읽는 중...")
            stocks, index = await load_market(as_of, db.uri(), start)
            log(f"DB 읽기 완료: 종목 일봉 {stocks.height:,}행, 지수 {index.height:,}행")
            selector = StockSelector()

        if "calc-indicator" in steps:
            log("시장 동향 지표 계산 중(지수 + 종목 집계)...")
            indicators = await asyncio.to_thread(market_indicators, selector, stocks, index, as_of)
            for r in indicators.iter_rows(named=True):
                log(f"{MARKET_INDEX[r['시장구분']]}: 지수 점수 {_score(r['INDEX_SCORE'])}, 종목 점수 {_score(r['BREADTH_SCORE'])}, "
                    f"집계 종목 {r['BREADTH_COUNT'] or 0}개, 밴드 폭 위치 {r['INDEX_BBW_RANK']:.2f}, "
                    f"지수 ROC{_PERIODS['roc_long']} {r[INDEX_ROC]:.2f}%")
            if df and last == "calc-indicator":  # market-trend --df는 3단계 결과만 보인다(2단계 열을 모두 담고 있다)
                print(frame_text(indicators, "2단계 지표"))
            if as_of == latest:
                folder.mkdir(parents=True, exist_ok=True)
                save_indicators(indicators, folder / "indicators.json")
                log(f"지표 계산 완료, 저장: {folder / 'indicators.json'}")
            else:
                log("지표 계산 완료. 과거 기준일(--end)이라 indicators.json은 저장하지 않습니다")

        if "market-trend" in steps:
            log("[3단계] 시장동향")
            if "calc-indicator" not in steps:  # --only: 2단계가 저장한 지표 행을 읽는다(DB를 읽지 않는다)
                indicators = load_indicators(saved("indicators.json", "calc-indicator"))
                selector = StockSelector()
            regimes = selector.judge_regimes(indicators)
            for r in regimes.iter_rows(named=True):
                log(f"{MARKET_INDEX[r['시장구분']]}: {r['MARKET_REGIME']} (동향 {r['MARKET_TREND']}, "
                    f"종합 {r['TOTAL_SCORE']:.2f}, 지수 {_score(r['INDEX_SCORE'])}, 종목 {_score(r['BREADTH_SCORE'])}, "
                    f"집계 종목 {r['BREADTH_COUNT'] or 0}개, 밴드 폭 위치 {r['INDEX_BBW_RANK']:.2f}, "
                    f"지수 ROC{_PERIODS['roc_long']} {r[INDEX_ROC]:.2f}%)")
            if df and last == "market-trend":
                print(frame_text(regimes, "3단계 시장동향"))
            if as_of == latest:
                folder.mkdir(parents=True, exist_ok=True)
                save_indicators(regimes, folder / "market-trend.json")
                log(f"시장동향 판정 완료, 저장: {folder / 'market-trend.json'}")
            else:
                log("시장동향 판정 완료. 과거 기준일(--end)이라 market-trend.json은 저장하지 않습니다")

        if "select" in steps:
            if "calc-indicator" in steps:
                log("[4단계] 종목선정")
            batch = await asyncio.to_thread(selector.select, stocks, index, as_of=as_of,
                                          trading_date=day, regimes=regimes, log=log)
            batch.save(folder / "candidates.json")
            # 후보별 순위·선정 사유는 selector.select가 log로 이미 남긴다.
            log(f"후보 {len(batch.candidates)}종목 저장: {folder / 'candidates.json'}")

        if "stock" in steps:
            log("[5단계] 후보 종목 정보")
            if batch is None:  # --only: 4단계가 저장한 후보 파일을 읽는다
                batch = CandidateBatch.load(saved("candidates.json", "select"))
            names = await stock_names([c.stock_code for c in batch.candidates], db.uri())
            ledger = candidate_stocks(batch, names)
            for rank, s in enumerate(ledger, 1):
                log(f"  {rank}. {s.stock_code} {s.stock_name or '(종목명 없음)'} {s.market_regime} "
                    f"매수 {s.buy_strategy} / 매도 {s.sell_strategy}")
            save_stage_stocks(folder / "stocks.json", batch, ledger)
            log(f"후보 {len(ledger)}종목 정보 채움, 저장: {folder / 'stocks.json'}")

        if "account" in steps:
            log("[6단계] 계좌 내역")
            if batch is None:  # --only: 5단계가 저장한 후보·Stock 파일을 읽는다
                batch, ledger = load_stage_stocks(saved("stocks.json", "stock"))
            await broker.identify()
            view = await broker.view()
            log(f"계좌 {broker.account}: 주문가능금액 {view.cash:,.0f}원, 추정예탁자산 {view.equity:,.0f}원")
            for code, row in view.holdings.items():
                log(f"[보유] {code} {row.종목명} {row.보유수량}주(매매가능 {row.매매가능수량}) "
                    f"평균 {row.평균매입가:,}원")
            for number, row in view.orders.items():
                log(f"[미체결] {number} {row.종목코드} {row.종목명} {row.주문구분} "
                    f"{row.주문수량}주 @{row.주문가격} 잔량 {row.미체결수량}")
            if not view.holdings and not view.orders:
                log("보유 종목·미체결 주문 없음")
            # 이미 보유 중인 후보는 계좌 값으로 수량·평균단가를 채운다(mytrader recover와 같은 방식).
            for i, s in enumerate(ledger):
                if (row := view.holdings.get(s.stock_code)) is not None:
                    price = Decimal(row.평균매입가)
                    ledger[i] = replace(s, quantity=row.보유수량, average_price=price, highest_price=price)
                    log(f"[보유 후보] {s.stock_code} {s.stock_name} {row.보유수량}주 평균 {price:,.0f}원")
            # 종목당 예산(주문가능금액 ÷ trading.max_stocks)으로 상한가에 1주도 못 사는 후보는 뺀다. 계좌 금액은
            # 이 단계에서 처음 알 수 있어 4단계(선정)가 아니라 여기서 확인한다. 보유 중인 후보는 남긴다.
            limit = max_trading_stocks()
            if view.cash > 0:
                batch, dropped = affordable_candidates(batch, view.cash, limit, view.holdings)
            else:
                # 리뷰 2026-12-06 Q6: 입금 전 등으로 0원이 조회되면 후보가 전부 빠지고, mytrader는 그 빈 결과를
                # 당일 내내 복구해 쓴다. 0원으로는 살 수 있는지 판단할 수 없으므로 후보를 그대로 둔다.
                # 실제 주문 수량은 장중 예산(buy_quantity)으로 다시 계산하므로 돈이 없으면 주문은 나가지 않는다.
                dropped = []
                log("주문가능금액이 0원이라 예산 확인을 건너뜁니다(후보를 빼지 않습니다)")
            for c in dropped:
                log(f"[예산 제외] {c.stock_code} 상한가 추정 {c.close * float(LIMIT_UP):,.0f}원(종가 {c.close:,.0f}원 × {LIMIT_UP}) "
                    f"+ 비용 {COST_MARGIN - 1:.1%} > "
                    f"종목당 예산 {view.cash / limit:,.0f}원(주문가능금액 ÷ {limit})")
            codes = {c.stock_code for c in batch.candidates}
            ledger = [s for s in ledger if s.stock_code in codes]
            # 조회한 계좌 내역도 함께 저장한다(account --result가 보여 준다). 계좌번호는 넣지 않는다.
            # 키움 응답 값의 형식(숫자·문자열)에 기대지 않도록 문자열로 저장하고 표시할 때 숫자로 바꾼다.
            save_stage_stocks(folder / "account.json", batch, ledger, {
                "cash": str(view.cash), "equity": str(view.equity),
                "holdings": [{"종목코드": code, **{k: str(getattr(row, k)) for k in HOLDING_FIELDS}}
                             for code, row in view.holdings.items()],
                "orders": [{"주문번호": number, **{k: str(getattr(row, k)) for k in ORDER_FIELDS}}
                           for number, row in view.orders.items()]})
            log(f"계좌 반영 후보 {len(ledger)}종목 저장: {folder / 'account.json'}")
    return batch, ledger


def _score(value) -> str:
    """한쪽 관점(지수·종목 집계)이 없는 날은 None이다."""
    return "-" if value is None else f"{value:.2f}"


def _table(rows: list[dict]) -> str:
    """사전 목록을 표 문자열로 만든다. polars 표 출력이 한글 폭을 맞춰 주므로 그대로 쓴다.

    테두리는 ASCII만 쓴다(polars 기본 테두리 문자는 Windows 콘솔 cp949에서 UnicodeEncodeError가 난다).
    """
    if not rows:
        return "(없음)"
    with pl.Config(tbl_formatting="ASCII_MARKDOWN", tbl_rows=-1, tbl_cols=-1, tbl_width_chars=250,
                   fmt_str_lengths=100, tbl_hide_dataframe_shape=True, tbl_hide_column_data_types=True,
                   float_precision=2, thousands_separator=","):
        return str(pl.DataFrame(rows, infer_schema_length=None))


def frame_text(frame: pl.DataFrame, title: str) -> str:
    """DataFrame을 열 전체·자료형과 함께 표 문자열로 만든다(--df).

    2·3단계 결과는 2행 × 40열쯤이라 한 표로 찍으면 polars가 열 폭을 3글자로 줄여 읽을 수 없다.
    그래서 화면 폭에 들어가는 만큼씩 열을 나눠 여러 표로 찍고, 어느 행인지 알도록 기준일자·시장구분은 표마다 앞에 둔다.
    테두리는 _table과 같은 이유로 ASCII만 쓴다.
    """
    keys = [c for c in ("기준일자", "시장구분") if c in frame.columns]
    width = shutil.get_terminal_size((120, 24)).columns
    # 열 하나의 폭: 이름과 값(소수 6자리 실수·날짜가 10글자 안팎) 중 긴 쪽 + 칸막이. 한글은 글자당 2칸을 차지한다.
    size = lambda name: max(sum(2 if ord(ch) > 0x2E7F else 1 for ch in name), 10) + 3
    room = width - sum(map(size, keys)) - 1
    chunks = [[]]
    for name in (c for c in frame.columns if c not in keys):
        if chunks[-1] and sum(map(size, chunks[-1])) + size(name) > room:
            chunks.append([])
        chunks[-1].append(name)
    with pl.Config(tbl_formatting="ASCII_FULL_CONDENSED", tbl_rows=-1, tbl_cols=-1, tbl_width_chars=width,
                   fmt_str_lengths=100, tbl_hide_dataframe_shape=True):
        tables = [str(frame.select(keys + chunk)) for chunk in chunks]
    return f"[{title} DataFrame] shape {frame.shape}\n" + "\n".join(tables)


def _amount(value: str) -> str:
    """저장된 숫자 문자열을 천 단위 쉼표로 보인다. 숫자로 읽히지 않으면 그대로 둔다."""
    try:
        return f"{Decimal(value):,.0f}"
    except ArithmeticError:
        return value


def account_text(path) -> str:
    """account.json의 "account"(6단계가 조회한 주문가능금액·보유·미체결)를 표로 바꾼다."""
    account = json.loads(path.read_text(encoding="utf-8")).get("account")
    if account is None:  # 2026-12-07 이전에 저장한 파일
        return "계좌 내역 없음(이전 형식 파일). `uv run account`를 다시 실행하면 저장됩니다"

    def section(title, rows):
        rows = [{k: _amount(v) if k in AMOUNT_FIELDS else v for k, v in r.items()} for r in rows]
        return f"[{title}] {len(rows)}건\n{_table(rows)}"
    return (f"주문가능금액 {_amount(account['cash'])}원, 추정예탁자산 {_amount(account['equity'])}원\n"
            f"{section('보유', account['holdings'])}\n{section('미체결', account['orders'])}")


def result_text(last: str, path) -> str:
    """2~6단계 결과 파일을 사람이 읽기 쉬운 표로 바꾼다(--result). 금액은 원 단위로 반올림해 보인다."""
    number = STAGES.index(last) + 2
    if last in ("calc-indicator", "market-trend"):
        # 값이 "종목"·"지수"·"판정" 묶음 안에 있다. 묶음을 풀어 한 줄로 읽는다(묶음 없는 옛 파일은 그대로 읽힌다).
        flat = [{**r, **{k: v for group in INDICATOR_GROUPS for k, v in (r.get(group) or {}).items()}}
                for r in json.loads(path.read_text(encoding="utf-8"))]
        rows = [{"시장": MARKET_INDEX[r["시장구분"]], **{label: r[key] for key, label in TREND_COLUMNS.items() if key in r}}
                for r in flat]
        return f"[{number}단계 결과] {'지표' if last == 'calc-indicator' else '시장동향'}: {path}\n{_table(rows)}"
    batch, ledger = load_stage_stocks(path)  # 4단계 후보 파일도 같은 틀이라 읽힌다(Stock 목록만 비어 있다)
    if last == "select":
        rows = [{"순위": c.priority, "종목코드": c.stock_code, "시장": c.market, "시장상태": c.regime.value,
                 "선정전략": ",".join(c.strategies), "종가": round(c.close),
                 f"{_PERIODS['range_window']}일고가": round(c.range_high),
                 f"{_PERIODS['range_window']}일저가": round(c.range_low),
                 f"{_PERIODS['ma_short']}일평균": round(c.ma_short)}
                for c in sorted(batch.candidates, key=lambda c: c.priority)]
    else:
        rows = [{"순위": rank, "종목코드": s.stock_code, "종목명": s.stock_name, "시장상태": s.market_regime,
                 "매수전략": s.buy_strategy, "매도전략": s.sell_strategy,
                 **({"보유수량": s.quantity, "평균단가": round(s.average_price)} if last == "account" else {})}
                for rank, s in enumerate(ledger, 1)]
    text = (f"[{number}단계 결과] 기준일 {batch.as_of}, 매매일 {batch.trading_date}, "
            f"후보 {len(batch.candidates)}종목: {path}\n{_table(rows)}")
    return f"{text}\n{account_text(path)}" if last == "account" else text


def show_result(last: str, only: bool = False, today: date | None = None, df: bool = False):
    """--result: last 단계의 결과를 표로 출력한다. 결과가 없으면 그 단계를 실행해 만든 뒤 출력한다.

    2~6단계는 매매일 폴더의 결과 파일이 있으면 단계를 실행하지 않고(DB·키움 접속 없음) 파일만 읽는다.
    실행할 때 only는 run_until에 그대로 넘긴다(--only면 그 단계만, 아니면 2단계부터).
    df(2·3단계 전용)면 요약 표 대신 파일을 DataFrame으로 읽어 열 전체를 출력한다(--result --df).
    """
    as_of, day = stage_days(today or datetime.now(KST).date())
    path = SELECT_DIR / day.isoformat() / RESULT_FILES[last]
    if not path.exists():
        print(f"결과 파일이 없어 {last} 단계를 실행합니다: {path}")
        asyncio.run(run_until(last, today, only))
    if df:
        print(frame_text(load_indicators(path), f"{STAGES.index(last) + 2}단계 {path.name}"))
    else:
        print(result_text(last, path))


def stage_lines(last: str = STAGES[-1]) -> str:
    """2단계부터 last 단계까지 "N단계  uv run 명령  하는 일" 줄 목록."""
    return "\n".join(f"  {number}단계  uv run {name:<15}{STAGE_HELP[name][0]}"
                     for number, name in enumerate(STAGES[:STAGES.index(last) + 1], 2))


def show_stages():
    """uv run stages: 실행할 수 있는 단계 명령과 별도 명령 목록을 보여 준다(접속·조회·주문 없음)."""
    text = ("단계 명령(주문 없음). 뒤 단계는 앞 단계를 모두 포함하고, --only를 붙이면 앞 단계가 저장한 파일을 읽어 "
            "그 단계만 실행한다.\n"
            f"{stage_lines()}\n\n"
            "별도 명령\n"
            "  uv run mytrader            하루 자동매매(모의투자 기본, 실전은 --confirm-real 필요)\n"
            "  (mytrader도 2~6단계를 먼저 실행하고, --only를 붙이면 6단계가 저장한 account.json을 읽는다)\n"
            "  uv run backtest            과거 일봉으로 종목 선정 결과의 비용 차감 수익률 계산(주문·DB 쓰기 없음)\n"
            "  uv run mydaytrader         게이트웨이 시세 소비자(C)\n\n"
            "일봉·지수·종목마스터 수집은 이 프로젝트에 없다. 수집 프로그램이 같은 DB에 저장해 둔 것을 읽는다.\n"
            "단계 명령에 --result를 붙이면 저장된 결과를 표로 보여 준다(결과가 없으면 단계를 실행해 만든다).\n"
            "calc-indicator·market-trend는 --start/--end로 읽는 기간·기준일을 바꾸고, --df로 결과 DataFrame 전체를 보여 준다.\n"
            "각 명령의 인자와 설명: uv run <명령> --help")
    # --help도 같은 내용을 보여 주도록 설명으로 넣는다. 인자는 없다.
    argparse.ArgumentParser(prog="stages", formatter_class=argparse.RawDescriptionHelpFormatter,
                            description=text).parse_args()
    print(text)


def _main(last: str):
    number = STAGES.index(last) + 2
    summary, only_help = STAGE_HELP[last]
    parser = argparse.ArgumentParser(
        prog=last, formatter_class=argparse.RawDescriptionHelpFormatter,  # 단계 목록 줄바꿈을 그대로 보여 준다
        description=(
            f"{number}단계 {summary} (주문 없음)\n\n"
            f"uv run {last}         아래 2~{number}단계를 차례로 실행한다\n"
            f"uv run {last} --only  {number}단계만 실행한다. {only_help}\n"
            f"uv run {last} --result  {number}단계 결과 파일을 표로 보여 준다. "
            f"결과가 없으면 단계를 실행해 만든다\n\n"
            f"{stage_lines(last)}"),
        epilog="기준일은 직전 거래일, 매매일은 오늘(휴장일이면 다음 거래일)이다. 6단계는 키움 인증 정보(증권사 키 파일)가 필요하다.\n"
               "전체 단계와 별도 명령 목록: uv run stages")
    parser.add_argument("--only", action="store_true", help=f"앞 단계 없이 {number}단계만 실행한다. {only_help}")
    parser.add_argument("--result", action="store_true",
                        help="단계를 실행하지 않고 저장된 결과를 표로 보여 준다. 결과가 없으면 단계를 실행해 만든다"
                             "(--only를 함께 주면 그 단계만 실행)")
    if last in PERIOD_STAGES:
        parser.add_argument("--start", type=date.fromisoformat,
                            help="DB 일봉 읽기 시작일 YYYY-MM-DD (기본: 기준일 600일 전). 기간이 짧으면 지표 이력 부족으로 멈춘다")
        parser.add_argument("--end", type=date.fromisoformat,
                            help="판정할 기준일 YYYY-MM-DD (기본: 직전 거래일). 과거 날짜면 화면에만 출력하고 파일은 저장하지 않는다")
        parser.add_argument("--df", action="store_true",
                            help=f"{number}단계 결과 DataFrame을 열 전체·자료형과 함께 출력한다. "
                                 "--result와 함께 주면 저장된 파일을 DataFrame으로 보여 준다")
    args = parser.parse_args()
    period = {"start": args.start, "end": args.end} if last in PERIOD_STAGES else {}
    frame = {"df": True} if getattr(args, "df", False) else {}  # --df가 없는 단계·실행은 호출 인자를 그대로 둔다
    if args.result and any(period.values()):
        # 결과 파일은 기본 기준일(직전 거래일) 판정만 저장하므로 기간을 바꾼 결과는 보여 줄 수 없다.
        parser.error("--result는 --start·--end와 함께 쓸 수 없습니다")
    try:
        if args.result:
            show_result(last, args.only, **frame)
        else:
            asyncio.run(run_until(last, only=args.only, **period, **frame))
    except DatabaseError as error:
        # DB 예외 문자열에는 접속 정보가 섞일 수 있어 종류와 오류 코드만 보인다.
        sys.exit(f"{last} 단계 DB 오류 ({db_error_summary(error)})")
    except (ValueError, RuntimeError, OSError) as error:
        sys.exit(f"{last} 단계 실패: {error}")


def calc_indicator():
    _main("calc-indicator")


def market_trend():
    _main("market-trend")


def select():
    _main("select")


def stock():
    _main("stock")


def account():
    _main("account")
