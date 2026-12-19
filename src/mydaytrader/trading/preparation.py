"""장전 자료 준비: 일봉 조회, 후보 → Stock 변환, 단계 결과 파일 읽기·쓰기.

단계 명령(stages.py)과 mytrader 장전 준비(TradingDay.prepare)가 함께 쓴다.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import polars as pl

from ..strategy.loaddata import DataLoader, QueryConfig
from ..strategy.market_trend import MarketTrendConfig
from ..strategy.regime_cross_strategy import EXIT_BY_ENTRY
from ..strategy.settings import STRATEGY_SETTINGS
from ..strategy.stock_selection import (ENTRY_BY_SELECTION, MARKET_INDEX, CandidateBatch, StockSelector, group_values,
                                        selection_warmup_days, ungroup_values, write_json)
from .stock_management import Stock

# 단계 명령의 결과 파일 폴더(<매매일>/indicators.json·market-trend.json·candidates.json·stocks.json·account.json).
# mytrader의 당일 복구 파일(.trading-state/<환경>/<계좌>/<날짜>/candidates.json)과 겹치지 않게 따로 둔다.
# mytrader·realtime은 --only를 줄 때만 이 폴더의 6단계 파일(account.json)을 읽는다.
SELECT_DIR = Path(".trading-state") / "select"


def usable_history(stocks: pl.DataFrame) -> pl.DataFrame:
    """후보 선정에 쓸 수 있는 종목별 연속 일봉만 남긴다.

    거래정지·신규상장 등으로 OHLC가 없는 종목에서 중간 행만 삭제하면
    불연속 이력을 연속 거래일처럼 계산한다. 그래서 마지막 비정상 행 이후의 연속 이력만 쓴다.
    (이전에는 600일 중 하루라도 비정상이면 종목 전체를 뺐다. 액면분할 정지 종목이 1.6년간 빠졌다.)
    남은 이력이 지표 기간(252거래일 등)보다 짧으면 선정기의 준비 검사에서 자연히 제외된다.
    시장이 바뀐 종목, 6자리 숫자가 아닌 코드, 대상 시장 밖 종목은 기존처럼 제외한다.
    """
    valid = (pl.col("저가") > 0) & (pl.col("고가") >= pl.col("종가")) & (pl.col("종가") >= pl.col("저가"))
    valid &= (pl.col("거래량") >= 0) & (pl.col("거래대금") >= 0)
    last_invalid = pl.when(~valid.fill_null(False)).then(pl.col("기준일자")).max().over("종목코드")
    return stocks.filter((last_invalid.is_null() | (pl.col("기준일자") > last_invalid))
                         & (pl.col("시장구분").n_unique().over("종목코드") == 1)
                         & pl.col("종목코드").str.contains(r"^[0-9]{6}$")
                         & pl.col("시장구분").is_in(list(MARKET_INDEX)))


def normal_stocks(stocks: pl.DataFrame, master: pl.DataFrame, universe: dict | None = None) -> pl.DataFrame:
    """종목마스터에서 감리구분 '정상'·투자유의종목여부 '0'·종목명에 '스팩'이 없는 종목만 남긴다.

    universe(기본은 strategy.toml [universe])의 exclude_preferred가 1이면 종목코드 끝자리가 0이 아닌 종목(우선주로 보는
    근사 규칙)을, exclude_holdings가 1이면 종목명에 '홀딩스'가 든 종목도 뺀다.
    종목마스터는 오늘 스냅샷이라 과거 일봉 전체에 같은 판정을 적용한다.
    마스터에 없는 종목(신규·폐지 직후 등)은 판정할 수 없어 제외한다.
    """
    universe = STRATEGY_SETTINGS["universe"] if universe is None else universe
    keep = ((pl.col("감리구분") == "정상") & (pl.col("투자유의종목여부") == "0")
            & ~pl.col("종목명").str.contains("스팩", literal=True))
    if universe["exclude_holdings"]:
        keep &= ~pl.col("종목명").str.contains("홀딩스", literal=True)
    if universe["exclude_preferred"]:
        keep &= pl.col("종목코드").str.ends_with("0")
    codes = master.filter(keep)
    return stocks.join(codes.select("종목코드"), on="종목코드", how="semi")


async def load_market(as_of: date, uri: str, start: date | None = None):
    """DB에서 후보 대상 종목 일봉과 대표 지수 일봉을 읽는다. 기준일 두 시장 자료가 없으면 실패한다.

    start(uv run calc-indicator --start)를 주면 600일 대신 start~as_of만 읽는다. 기간이 지표 준비 기간보다
    짧으면 뒤의 market_indicators가 "지표 이력이 부족합니다"로 멈춘다.
    """
    # 252거래일 지표와 그 선행 지표의 준비 기간을 포함한다. strategy.toml [market_trend]·[selection]의 기간을 늘려
    # 시장 동향·선정 지표의 준비 기간이 600일을 넘으면 그만큼 더 읽는다(모자라면 "지표 준비 안 됨"으로 선정이 0개가 된다).
    days = max(600, MarketTrendConfig().warmup_days(), selection_warmup_days())
    options = dict(uri=uri, date_column="기준일자", start_date=start or as_of - timedelta(days=days),
                   end_date=as_of, float_columns=["고가", "저가", "종가"])
    prices, indices, master = await DataLoader.load_many([
        QueryConfig(**{**options, "float_columns": options["float_columns"] + ["거래량", "거래대금"]},
                    table="일별주가정보", columns=["기준일자", "시장구분", "종목코드"]),
        QueryConfig(**options, table="일별지수정보", columns=["기준일자", "지수구분", "지수명"],
                    filters={"지수명": list(MARKET_INDEX.values())}),
        QueryConfig(uri=uri, table="종목마스터", columns=["종목코드", "종목명", "감리구분", "투자유의종목여부"]),
    ])
    # 시장 상태는 대표 지수로 판정하므로 이 필터는 후보·거래대금 순위 대상 종목에만 적용된다.
    stocks = normal_stocks(usable_history(prices.collect()), master.collect())
    index = indices.collect()
    if set(stocks.filter(pl.col("기준일자") == as_of)["시장구분"]) != set(MARKET_INDEX):
        raise ValueError("두 시장의 기준일 종목 자료 확인 필요")
    return stocks, index


def market_indicators(selector: StockSelector, stocks: pl.DataFrame, index: pl.DataFrame,
                      as_of: date) -> pl.DataFrame:
    """2단계(지표 계산): 기준일 코스피·코스닥 시장 동향 지표 행. 둘 다 준비돼야 한다.

    3단계(시장동향)는 이 행만으로 selector.judge_regimes가 방향·변동성을 판정한다.
    종목 집계(breadth)는 load_market이 거른 종목(정상·연속 이력)으로 계산한다.
    """
    ready = selector.market_indicators(stocks.filter(pl.col("기준일자") <= as_of),
                                       index.filter(pl.col("기준일자") <= as_of), as_of)
    if not set(MARKET_INDEX) <= set(ready["시장구분"]):
        raise ValueError("두 시장의 기준일 시장 동향 지표 이력이 부족합니다")
    return ready


# indicators.json·market-trend.json 안에서 값을 나누는 묶음 이름.
# "종목"·"지수"는 2단계(calc-indicator)가 종목 일봉·지수 일봉에서 구한 값, "판정"은 3단계(market-trend)가 그 값으로 구한 값이다.
INDICATOR_GROUPS = ("종목", "지수", "판정")
# 3단계(StockSelector.judge_regimes)가 지표 행에 붙이는 열. 판정 열이 늘면 여기에도 넣는다(tests/test_stages.py가 확인한다).
JUDGED_COLUMNS = ("TOTAL_SCORE", "MARKET_TREND", "MARKET_REGIME")


def save_indicators(indicators: pl.DataFrame, path: Path):
    """2·3단계 결과 파일(indicators.json·market-trend.json): 값을 어디서 구했는지에 따라 묶음으로 나눠 저장한다.

    "지수"에는 대표 지수 일봉으로 계산한 열(INDEX_로 시작), "종목"에는 종목 일봉을 집계한 열이 들어간다(둘 다 2단계 값).
    "판정"에는 3단계가 두 묶음의 값으로 구한 열(JUDGED_COLUMNS)이 들어간다. 2단계 지표 행에는 이 열이 없어 묶음도 없다.
    기준일자·시장구분은 묶음 밖에 둔다. 값과 열 이름은 바꾸지 않으므로 load_indicators가 원래 행으로 되돌린다.
    묶음 순서를 종목 → 지수 → 판정으로 둔 것은 원래 행의 열 순서와 같게 해 되돌린 행의 열 순서가 달라지지 않게 하기 위해서다.
    """
    keys = [c for c in indicators.columns if c in ("기준일자", "시장구분")]
    judged = [c for c in indicators.columns if c in JUDGED_COLUMNS]
    index = [c for c in indicators.columns if c.startswith("INDEX_")]
    stock = [c for c in indicators.columns if c not in keys + index + judged]
    # 열이 없는 묶음은 만들지 않는다(빈 struct는 만들 수 없다).
    groups = [pl.struct(columns).alias(name) for name, columns in zip(INDICATOR_GROUPS, (stock, index, judged)) if columns]
    indicators.select(*keys, *groups).write_json(path)


def load_indicators(path: Path) -> pl.DataFrame:
    """save_indicators가 쓴 파일을 묶음을 푼 행(market_indicators·judge_regimes 결과와 같은 열)으로 읽는다.

    2026-12-08 이전에 저장한 파일은 묶음 없이 열이 나열돼 있다. 있는 묶음만 풀어 그런 파일도 그대로 읽는다.
    """
    frame = pl.read_json(path)
    return frame.unnest([c for c in INDICATOR_GROUPS if c in frame.columns])


def candidate_stocks(batch: CandidateBatch, names: dict[str, str]) -> list[Stock]:
    """후보를 우선순위 순 Stock으로 바꾸며 비어 있던 종목명·시장상태·매수/매도 전략을 채운다.

    stock 단계(stages.run_until)가 쓴다. mytrader도 장전 준비에서 run_until을 거쳐 같은 결과를 받는다.
    매수 전략은 선정 전략에 연결된 진입 전략(ENTRY_BY_SELECTION), 매도 전략은 그 진입 전략의
    청산 조건(EXIT_BY_ENTRY)이다. Stock 칸은 문자열 하나라 여러 개면 순서를 지켜 쉼표로 잇는다.
    """
    result = []
    for c in sorted(batch.candidates, key=lambda c: c.priority):
        entries = list(dict.fromkeys(e for s in c.strategies for e in ENTRY_BY_SELECTION[s]))
        exits = dict.fromkeys(x for e in entries for x in EXIT_BY_ENTRY[e])
        result.append(Stock(c.stock_code, stock_name=names.get(c.stock_code, ""), market_regime=c.regime.value,
                            buy_strategy=",".join(entries), sell_strategy=",".join(exits)))
    return result


async def stock_names(codes: list[str], uri: str) -> dict[str, str]:
    """종목마스터에서 종목코드 → 종목명. 마스터에 없는 종목은 빠진다(호출자가 빈 이름으로 둔다)."""
    if not codes:
        return {}
    frame = await DataLoader.load(QueryConfig(uri=uri, table="종목마스터", columns=["종목코드", "종목명"],
                                              filters={"종목코드": codes}))
    return dict(frame.collect().iter_rows())


# stocks.json·account.json의 "stocks"에서 Stock 행의 값을 나누는 묶음(값을 채우는 단계별).
# "판정"은 3단계가 정한 시장 상태(후보에서 옮긴 값), "종목정보"는 5단계가 채운 값, "계좌"는 6단계가 계좌 조회로 채우는 값이다.
# 나머지("주문": 구독·주문 상태)는 장중에 mytrader가 채우는 칸이라 단계 파일에서는 늘 기본값이다.
STOCK_GROUPS = {"판정": ("market_regime",), "종목정보": ("stock_name", "buy_strategy", "sell_strategy"),
                "계좌": ("quantity", "average_price", "highest_price")}
STOCK_REST_GROUP = "주문"


def save_stage_stocks(path: Path, batch: CandidateBatch, stocks: list[Stock], account: dict | None = None):
    """5·6단계 결과 파일: 4단계 후보 파일 내용에 채운 Stock 목록("stocks")을 더해 저장한다.

    파일의 큰 칸이 단계별이다. "candidates"는 4단계 값 그대로, "stocks"는 5단계가 만든 목록, "account"는 6단계 조회 내역.
    Stock 행 안의 값도 채운 단계별 묶음(STOCK_GROUPS)으로 나눈다. 5단계 파일의 "계좌" 묶음은 아직 0이다.

    후보 파일과 같은 틀이라 CandidateBatch.load로도 읽힌다(realtime --only). mytrader는 매매 판단에
    후보(전일 기준값·선정 전략)가 필요하므로 Stock만 저장하지 않고 후보를 함께 둔다.
    account(6단계가 조회한 주문가능금액·보유·미체결)를 주면 "account"로 함께 저장한다. account --result의
    표시용이며 읽는 쪽(load_stage_stocks·CandidateBatch.load)은 이 값을 쓰지 않는다.
    """
    batch.save(path)
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["stocks"] = [group_values({**asdict(s), "average_price": str(s.average_price),
                                       "highest_price": str(s.highest_price)},
                                      ("stock_code",), STOCK_GROUPS, STOCK_REST_GROUP) for s in stocks]
    if account is not None:
        payload["account"] = account
    write_json(path, payload)


def load_stage_stocks(path: Path) -> tuple[CandidateBatch, list[Stock]]:
    """save_stage_stocks가 쓴 파일에서 (후보, Stock 목록)을 읽는다. "stocks"가 없는 후보 파일(4단계)은 빈 목록이다.

    2026-12-08 이전에 저장한 파일은 Stock 행이 묶음 없이 나열돼 있다. 있는 묶음만 풀어 그런 파일도 그대로 읽는다.
    """
    rows = [ungroup_values(r, (*STOCK_GROUPS, STOCK_REST_GROUP))
            for r in json.loads(path.read_text(encoding="utf-8")).get("stocks", [])]
    return CandidateBatch.load(path), [
        Stock(**{**r, "average_price": Decimal(r["average_price"]), "highest_price": Decimal(r["highest_price"])})
        for r in rows]
