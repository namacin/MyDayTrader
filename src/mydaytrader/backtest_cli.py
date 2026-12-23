"""과거 일봉으로 종목 선정 결과를 그대로 사고팔았다고 가정해 수익률을 계산하는 명령(uv run backtest). 주문·DB 쓰기는 없다.

    uv run backtest --start 2026-06-01                      # 오늘까지, 보유 1·3·5일, runtime/backtest.csv
    uv run backtest --start 2026-06-01 --end 2026-11-30 --hold 1 3
    uv run backtest --start 2026-06-01 --out runtime/bt.csv

처리 순서
1. 입력: DB의 종목 일봉(수정주가 적용)·대표 지수 일봉·종목마스터. 신호일은 --start~--end의 거래일이다.
2. 신호: 신호일마다 장전 선정(uv run select)과 같은 필터·같은 StockSelector로 후보를 뽑는다.
3. 매매 가정: 후보 전부를 다음 거래일 시가에 사서 N번째 봉 종가에 판다(N=1이면 산 날 종가, 15시 청산에 가장 가깝다).
   그 전에 저가가 매수가 × stop_loss_ratio 이하로 내려가면 손절가에, 시가부터 그 아래면 시가에 판다.
4. 출력: 수수료·세금을 뺀 수익률을 전체·시장별·선정 전략별로 화면에 보이고 거래 목록을 CSV로 저장한다.
5. 건너뛰는 거래: 매수일 봉이 없거나, 보유 기간 봉이 모자라거나(자료 끝), 가격이 0인 봉(거래정지)이 낀 경우.

한계(결과를 실제보다 좋게 또는 다르게 만든다)
- 장중 규칙(분봉 매수 신호·트레일링·익절·자금 한도·동시 종목 수)은 반영하지 않는다. 실제 매매는 신호가 난 후보만 산다.
- 일봉으로는 고가와 저가의 순서를 알 수 없어 손절이 먼저라고 가정한다.
- 종목마스터가 오늘 스냅샷이라 그사이 상장폐지·관리 지정된 종목이 빠진다(생존 편향).
- 수정주가는 오늘까지의 이벤트를 반영한다. 매수·매도 가격은 같은 기준이라 수익률은 맞지만 당시 지표와는 다를 수 있다.
"""

import argparse
import asyncio
import sys
import time
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path

import polars as pl

from .db import DbError as DatabaseError, database, db_error_summary
from .strategy.loaddata import DataLoader, QueryConfig
from .strategy.market_trend import MARKET_INDEX, MarketTrendConfig
from .strategy.settings import STRATEGY_SETTINGS
from .strategy.stock_selection import StockSelector, selection_warmup_days
from .time_utils import KST
from .trading.app import cost_ratios
from .trading.preparation import normal_stocks, usable_history

# runtime/은 .gitignore 대상이라 결과 파일이 커밋되지 않는다.
DEFAULT_OUTPUT = Path("runtime") / "backtest.csv"
DEFAULT_HOLDS = [1, 3, 5]


def trade(bars, stop_ratio: float, fee_ratio: float, tax_ratio: float):
    """한 거래의 (매도일, 매도가, 사유, 비용 차감 수익률).

    bars는 매수일부터 매도 예정일까지의 (기준일자, 시가, 저가, 종가)다. 첫 봉 시가에 사서 마지막 봉 종가에 판다.
    사유는 close(예정일 종가), stop(장중 손절가 도달), stop_gap(시가부터 손절가 아래라 시가에 매도)이다.
    """
    entry = bars[0][1]
    stop = entry * stop_ratio
    for i, (day, open_price, low, close) in enumerate(bars):
        if i and open_price <= stop:  # 매수일 시가는 매수가 자체라 둘째 봉부터 본다
            price, reason = open_price, "stop_gap"
            break
        if low <= stop:
            price, reason = stop, "stop"
            break
    else:
        price, reason = close, "close"
    # 매수·매도 양쪽에 수수료, 매도에만 세금(trading.app.cost_ratios와 같은 뜻).
    return day, price, reason, price * (1 - fee_ratio - tax_ratio) / (entry * (1 + fee_ratio)) - 1


def simulate(batches, bars: dict, holds, stop_ratio: float, fee_ratio: float, tax_ratio: float):
    """(거래 dict 목록, 건너뛴 사유별 건수). batches는 신호일별 CandidateBatch, bars는 종목코드 → 날짜순 봉 목록이다."""
    trades, skipped = [], Counter()
    for batch in batches:
        for c in batch.candidates:
            rows = bars.get(c.stock_code, [])
            start = next((i for i, row in enumerate(rows) if row[0] == batch.trading_date), None)
            for hold in holds:
                if start is None:
                    skipped["매수일 봉 없음"] += 1
                    continue
                window = rows[start:start + hold]
                if len(window) < hold:
                    skipped["보유 기간 봉 부족(자료 끝)"] += 1
                    continue
                # 거래정지 봉은 가격이 0이나 NULL이다. 그대로 두면 저가 0이 손절로 계산된다.
                if not all(value is not None and value > 0 for row in window for value in row[1:]):
                    skipped["가격 없는 봉(거래정지 등)"] += 1
                    continue
                sold, price, reason, net = trade(window, stop_ratio, fee_ratio, tax_ratio)
                trades.append({
                    "신호일": batch.as_of, "매수일": batch.trading_date, "시장": c.market, "종목코드": c.stock_code,
                    "시장상태": c.regime.value, "선정전략": "+".join(c.strategies), "순위": c.priority,
                    "보유일": hold, "매수가": window[0][1], "매도일": sold, "매도가": price, "사유": reason,
                    "수익률": net,
                })
    return trades, skipped


def summarize(trades: pl.DataFrame, by: list[str]) -> pl.DataFrame:
    """by별 거래수·평균%·승률%·손절%·날짜별평균%.

    날짜별평균%는 매수일마다 평균을 낸 뒤 다시 평균한 값이다. 신호가 며칠에 몰리면 건별 평균과 크게 달라진다.
    """
    daily = (trades.group_by(by + ["매수일"]).agg(pl.col("수익률").mean())
             .group_by(by).agg((pl.col("수익률").mean() * 100).alias("날짜별평균%")))
    return trades.group_by(by).agg(
        pl.len().alias("거래수"),
        (pl.col("수익률").mean() * 100).alias("평균%"),
        ((pl.col("수익률") > 0).mean() * 100).alias("승률%"),
        ((pl.col("사유") != "close").mean() * 100).alias("손절%"),
    ).join(daily, on=by).sort(by)


def max_drawdown(returns) -> float:
    """수익률을 차례로 복리로 이었을 때 고점 대비 최대 하락률(0 이하)."""
    equity = peak = 1.0
    worst = 0.0
    for value in returns:
        equity *= 1 + value
        peak = max(peak, equity)
        worst = min(worst, equity / peak - 1)
    return worst


async def load_bars(start: date, days: int, uri: str):
    """(종목 일봉, 지수 일봉, 종목마스터). trading.preparation.load_market과 같은 조회에 시가를 더하고 종료일을 두지 않는다.

    load_market은 기준일 하루치 선정용이라 종료일이 기준일이고 시가가 없다. 여기서는 매수·매도 가격이 필요하다.
    """
    options = dict(uri=uri, date_column="기준일자", start_date=start - timedelta(days=days))
    prices, indices, master = await DataLoader.load_many([
        QueryConfig(**options, table="일별주가정보", columns=["기준일자", "시장구분", "종목코드"],
                    float_columns=["시가", "고가", "저가", "종가", "거래량", "거래대금"]),
        QueryConfig(**options, table="일별지수정보", columns=["기준일자", "지수구분", "지수명"],
                    float_columns=["고가", "저가", "종가"], filters={"지수명": list(MARKET_INDEX.values())}),
        QueryConfig(uri=uri, table="종목마스터", columns=["종목코드", "종목명", "감리구분", "투자유의종목여부"]),
    ])
    return prices.collect(), indices.collect(), master.collect()


def select_batches(prices, index, master, start: date, end: date, days: int, log):
    """신호일(start~end 중 다음 거래일이 자료에 있는 날)마다 장전 선정과 같은 방식으로 뽑은 CandidateBatch 목록."""
    sessions = sorted(index["기준일자"].unique())
    selector = StockSelector()
    # shortcut: 신호일마다 전 종목 지표를 처음부터 다시 계산해 하루 약 12초(2026-12-06 실측)가 걸린다.
    # 기준값 탐색처럼 수십 번 반복해야 하면 지표를 한 번만 계산하도록 바꾼다(그때는 select와 결과가 같은지 대조 필요).
    batches = []
    for as_of, trading_date in zip(sessions, sessions[1:]):
        if not start <= as_of <= end:
            continue
        # load_market과 같게 기준일까지 days일만 보고 그 구간으로 필터한다. 미래 봉이 필터·지표에 섞이지 않는다.
        window = pl.col("기준일자").is_between(as_of - timedelta(days=days), as_of)
        stocks = normal_stocks(usable_history(prices.filter(window)), master)
        try:
            batch = selector.select(stocks, index.filter(window), as_of=as_of, trading_date=trading_date)
        except ValueError as error:
            raise ValueError(f"{as_of} 선정 실패: {error}") from error
        regimes = sorted({f"{c.market} {c.regime.value}" for c in batch.candidates})
        log(f"{as_of} 후보 {len(batch.candidates)}종목" + (f" ({', '.join(regimes)})" if regimes else ""))
        batches.append(batch)
    return batches


def report(trades: pl.DataFrame, index: pl.DataFrame, batches) -> list[str]:
    """화면에 보일 줄 목록. polars 표는 Windows cp949 콘솔에서 깨질 수 있어 한 줄씩 만든다."""
    lines = []
    for hold in sorted(trades["보유일"].unique()):
        part = trades.filter(pl.col("보유일") == hold)
        lines.append(f"[보유 {hold}일] 매수일 시가 → {hold}번째 봉 종가")
        for label, by in (("전체", ["보유일"]), ("시장", ["시장"]), ("전략", ["선정전략"])):
            for row in summarize(part, by).iter_rows(named=True):
                name = "전체" if label == "전체" else f"{label} {row[by[0]]}"
                lines.append(f"  {name}: 거래 {row['거래수']}건, 평균 {row['평균%']:+.2f}%, 승률 {row['승률%']:.1f}%, "
                             f"날짜별 평균 {row['날짜별평균%']:+.2f}%, 손절 {row['손절%']:.1f}%")
        if hold == 1:
            # 보유 1일만 거래가 겹치지 않아 날짜별 평균을 이어 붙일 수 있다. 종목 수와 무관하게 같은 비중으로 샀다고 본다.
            daily = part.group_by("매수일").agg(pl.col("수익률").mean()).sort("매수일")["수익률"]
            lines.append(f"  날짜별 평균을 매일 이어 붙인 누적 {((1 + daily).product() - 1) * 100:+.2f}%, "
                         f"최대 낙폭 {max_drawdown(daily) * 100:.2f}%")
    # 기준선: 같은 기간 지수를 그냥 들고 있었을 때(첫 신호일 종가 → 마지막 매수일 종가, 비용 없음).
    first, last = batches[0].as_of, batches[-1].trading_date
    for market, name in MARKET_INDEX.items():
        closes = index.filter((pl.col("지수명") == name) & pl.col("기준일자").is_in([first, last])).sort("기준일자")["종가"]
        if len(closes) == 2:
            lines.append(f"[기준선] {market} 지수 {first} → {last}: {(closes[1] / closes[0] - 1) * 100:+.2f}%")
    return lines


def main(argv: list[str] | None = None):
    parser = argparse.ArgumentParser(
        prog="backtest", formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "과거 일봉으로 종목 선정(uv run select와 같은 계산) 결과를 다음 거래일 시가에 사서 N번째 봉 종가에\n"
            "팔았다고 가정해 비용 차감 수익률을 계산한다(주문·DB 쓰기 없음).\n"
            "손절은 strategy.toml [exit] stop_loss_ratio, 비용은 settings.toml의 trading.fee_ratio·trading.sell_tax_ratio를 쓴다.\n"
            "장중 규칙(분봉 매수 신호·트레일링·익절·자금 한도)은 반영하지 않는 근사다."),
        epilog="신호일 하루마다 전 종목 지표를 다시 계산하므로 기간이 길면 오래 걸린다. 거래 목록은 --out CSV에 남는다.")
    parser.add_argument("--start", required=True, type=date.fromisoformat, help="첫 신호일 (YYYY-MM-DD)")
    parser.add_argument("--end", type=date.fromisoformat, default=datetime.now(KST).date(),
                        help="마지막 신호일 (기본: 오늘)")
    parser.add_argument("--hold", type=int, nargs="+", default=DEFAULT_HOLDS,
                        help="보유 봉 수. 1이면 산 날 종가에 판다 (기본: 1 3 5)")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUTPUT, help="거래 목록 저장 경로(.csv)")
    args = parser.parse_args(argv)
    if args.start > args.end:
        parser.error("--start가 --end보다 늦습니다")
    if min(args.hold) < 1:
        parser.error("--hold는 1 이상의 정수여야 합니다")
    if args.out.suffix.lower() != ".csv":
        parser.error("--out은 .csv 파일이어야 합니다")
    started = time.monotonic()

    def log(message):
        print(f"[{time.monotonic() - started:6.1f}s] {message}", flush=True)

    try:
        fee_ratio, tax_ratio = cost_ratios()
        stop_ratio = STRATEGY_SETTINGS["exit"]["stop_loss_ratio"]
        days = max(600, MarketTrendConfig().warmup_days(), selection_warmup_days())  # load_market과 같은 준비 기간
        log("DB에서 종목 일봉·지수·종목마스터 읽는 중...")
        prices, index, master = asyncio.run(load_bars(args.start, days, database(ohlcv=True).uri()))
        log(f"DB 읽기 완료: 종목 일봉 {prices.height:,}행, 지수 {index.height:,}행, 종목마스터 {master.height:,}행")
        if master.is_empty():
            # 종목마스터가 없으면 normal_stocks가 전 종목을 빼서 모든 날 후보가 0개로 나온다. 조용히 0건을 내지 않는다.
            raise ValueError("종목마스터가 비어 있습니다. 먼저 수집 프로그램으로 종목마스터를 저장하세요")
        batches = select_batches(prices, index, master, args.start, args.end, days, log)
        if not batches:
            sys.exit("backtest 실패: 기간 안에 다음 거래일 자료까지 있는 신호일이 없습니다")
        codes = {c.stock_code for batch in batches for c in batch.candidates}
        bars = {key[0]: frame.rows() for key, frame in prices.filter(pl.col("종목코드").is_in(codes)).sort("기준일자")
                .select("종목코드", "기준일자", "시가", "저가", "종가").partition_by("종목코드", as_dict=True, include_key=False).items()}
        rows, skipped = simulate(batches, bars, sorted(set(args.hold)), stop_ratio, fee_ratio, tax_ratio)
        print(f"신호일 {len(batches)}일({batches[0].as_of}~{batches[-1].as_of}), 후보 {sum(len(b.candidates) for b in batches)}건, "
              f"손절 {stop_ratio:g}, 수수료 {fee_ratio:g}·매도세 {tax_ratio:g}")
        for reason, count in skipped.items():
            print(f"건너뜀: {reason} {count}건")
        if not rows:
            print("거래가 없습니다(후보가 없었거나 모두 건너뛰었습니다).")
            return
        trades = pl.DataFrame(rows)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        trades.write_csv(args.out)
    except DatabaseError as error:
        # DB 예외 문자열에는 접속 정보가 섞일 수 있어 종류와 오류 코드만 보인다(다른 명령과 같은 처리).
        sys.exit(f"backtest DB 오류 ({db_error_summary(error)})")
    except (ValueError, RuntimeError, OSError) as error:
        sys.exit(f"backtest 실패: {error}")
    for line in report(trades, index, batches):
        print(line)
    print(f"저장: {args.out} ({trades.height}행)")
