import asyncio
import math
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal

import polars as pl


# ---------------------------------------------------------------
# 1. 설정 (인자 구조화)
# ---------------------------------------------------------------
@dataclass
class QueryConfig:
    """DB 조회 설정. 종목 일봉은 기본적으로 개별 이벤트를 적용해 반환한다."""

    uri: str
    table: str

    # SELECT 대상
    columns: list[str] = field(default_factory=list)  # 그대로 조회할 컬럼
    float_columns: list[str] = field(default_factory=list)  # DOUBLE로 캐스팅할 컬럼

    # 기간 조건 (date_column을 지정했을 때만 적용)
    date_column: str | None = None
    start_date: date | None = None
    end_date: date | None = None
    date_format: str = "%Y-%m-%d"  # DB가 20240101 형태면 "%Y%m%d"

    # 추가 조건
    filters: dict[str, list] = field(default_factory=dict)  # {"종목코드": ["005930"]} -> IN
    # 직접 쓰는 조건식(AND로 연결). 개발자가 코드에 적는 신뢰된 SQL 전용이다.
    # 사용자 입력·외부 문자열을 넣지 않는다. 값 비교는 filters를 쓴다(값 이스케이프 적용).
    where: list[str] = field(default_factory=list)

    # 기타
    order_by: list[str] = field(default_factory=list)  # 기본은 정렬 안 함
    limit: int | None = None

    engine: str = "connectorx"
    # 원본 점검 때만 False로 읽는다. 기본값은 개별 이벤트를 Polars에서 적용한다.
    adjusted_prices: bool = True


# ---------------------------------------------------------------
# 2. 데이터 조회 (비동기)
# ---------------------------------------------------------------
class DataLoader:
    """DB에서 테이블 데이터를 비동기로 조회해 LazyFrame으로 돌려준다. 보간은 하지 않는다."""

    @staticmethod
    def quote_name(name: str) -> str:
        """테이블/컬럼명을 백틱으로 감싼다."""
        return "`" + name.replace("`", "``") + "`"

    @staticmethod
    def quote_value(value) -> str:
        """SQL 값으로 변환한다. 숫자는 그대로, 문자열·날짜·Decimal은 따옴표로 이스케이프한다.

        ConnectorX는 매개변수 바인딩이 없어 값을 SQL에 직접 넣는다. 그래서 허용 타입을
        제한한다. 임의 객체의 str() 결과나 NaN·무한대가 SQL 문장에 들어가지 않게 한다.
        """
        if isinstance(value, bool):
            return "1" if value else "0"
        if isinstance(value, int):
            return str(value)
        if isinstance(value, float):
            if not math.isfinite(value):
                raise ValueError("SQL 값에 NaN·무한대는 쓸 수 없습니다.")
            return str(value)
        if not isinstance(value, (str, date, Decimal)):
            raise TypeError(f"SQL 값으로 쓸 수 없는 타입입니다: {type(value).__name__}")
        text = str(value).replace("\\", "\\\\").replace("'", "''")
        return f"'{text}'"

    @classmethod
    def build_select(cls, config: QueryConfig) -> str:
        parts = [cls.quote_name(col) for col in config.columns]
        parts += [
            f"CAST({cls.quote_name(col)} AS DOUBLE) AS {cls.quote_name(col)}"
            for col in config.float_columns
        ]
        return ", ".join(parts) or "*"

    @classmethod
    def build_where(cls, config: QueryConfig) -> str:
        conditions = []

        if config.date_column is not None:
            date_col = cls.quote_name(config.date_column)
            if config.start_date is not None:
                value = config.start_date.strftime(config.date_format)
                conditions.append(f"{date_col} >= {cls.quote_value(value)}")
            if config.end_date is not None:
                value = config.end_date.strftime(config.date_format)
                conditions.append(f"{date_col} <= {cls.quote_value(value)}")

        for column, values in config.filters.items():
            joined = ", ".join(cls.quote_value(v) for v in values)
            conditions.append(f"{cls.quote_name(column)} IN ({joined})")

        conditions += config.where

        if not conditions:
            return ""
        return "WHERE " + " AND ".join(conditions)

    @classmethod
    def build_query(cls, config: QueryConfig) -> str:
        # 이전 수정 뷰 이름도 논리적 별칭으로만 허용한다. DB 뷰는 조회하지 않는다.
        table = "일별주가정보" if config.table == "수정일별주가정보" else config.table
        sql = f"SELECT {cls.build_select(config)} FROM {cls.quote_name(table)}"

        where = cls.build_where(config)
        if where:
            sql += f" {where}"

        if config.order_by:
            order = ", ".join(cls.quote_name(col) for col in config.order_by)
            sql += f" ORDER BY {order}"

        if config.limit is not None:
            sql += f" LIMIT {int(config.limit)}"

        return sql

    @classmethod
    def _read(cls, config: QueryConfig) -> pl.DataFrame:
        """동기 DB 조회 (스레드에서 실행됨)"""
        return pl.read_database_uri(query=cls.build_query(config), uri=config.uri, engine=config.engine)

    @classmethod
    async def load(cls, config: QueryConfig) -> pl.LazyFrame:
        """원본을 DataFrame으로 읽고 수정주가는 Polars 지연 연산으로 계산한다.

        일봉 SQL 조건/정렬/limit은 원본 행 선택 기준이다. 이벤트 조회에는
        일봉 limit/종료일을 적용하지 않아 이후 기업행동도 빠짐없이 반영한다.
        """
        if config.table == "수정일별주가정보" and not config.adjusted_prices:
            raise ValueError("수정일별주가정보는 수정주가 별칭입니다. 원본은 table='일별주가정보'로 읽으세요.")
        if config.adjusted_prices and config.table in {"일별주가정보", "수정일별주가정보"}:
            return await asyncio.to_thread(cls._read_adjusted, config)
        df = await asyncio.to_thread(cls._read, config)
        return df.lazy()

    @classmethod
    def _read_adjusted(cls, config: QueryConfig) -> pl.LazyFrame:
        """원본/이벤트 두 테이블만 읽는다. 이벤트 곱·조인은 PriceAdjuster가 담당한다."""
        selected = config.columns + config.float_columns
        # 사용자가 종가만 선택해도 조인에 필요한 키는 내부적으로 확보한다.
        helpers = [name for name in ("종목코드", "기준일자") if name not in selected] if selected else []
        raw_config = replace(config, table="일별주가정보", adjusted_prices=False,
                             columns=config.columns + helpers)
        prices = cls._read(raw_config).with_columns(
            pl.col("기준일자").cast(pl.String).str.to_date("%Y-%m-%d"),
            pl.col("종목코드").cast(pl.String),
        )
        if prices.is_empty():
            # 빈 결과도 같은 가격 타입과 컬럼 계약을 갖는다. 이벤트 조회는 불필요하다.
            return cls._adjust_frames(prices, None, helpers)
        codes = prices["종목코드"].unique().to_list()
        events = cls._read(QueryConfig(
            uri=config.uri, table="수정주가이벤트", engine=config.engine,
            columns=["종목코드", "수정비율", "적용일"],
            filters={"종목코드": codes},
            # 가장 오래된 조회일 이후 이벤트만 필요하다. 종료일은 제한하지 않는다.
            where=[f"`적용일` > {cls.quote_value(prices['기준일자'].min())}"],
        ))
        return cls._adjust_frames(prices, events, helpers)

    @staticmethod
    def _adjust_frames(prices: pl.DataFrame, events: pl.DataFrame | None,
                       helpers: list[str]) -> pl.LazyFrame:
        """선택된 가격 열만 보정하고 내부 조인 키를 제거해 원래 컬럼 순서를 유지한다."""
        columns = [name for name in prices.columns if name not in helpers]
        price_columns = [name for name in ("시가", "고가", "저가", "종가", "전일대비")
                         if name in prices.columns]
        volumes = ["거래량"] if "거래량" in prices.columns else []
        if events is None:
            events = pl.DataFrame(schema={"종목코드": pl.String, "적용일": pl.Date,
                                          "수정비율": pl.Float64})
        # asof 조인은 날짜 정렬이 필요하지만 반환 행은 원본 SQL의 정렬/limit을 유지한다.
        row_order = "__adjustment_row_order"
        while row_order in prices.columns:
            row_order += "_"
        return PriceAdjuster(
            prices.with_columns(pl.col("기준일자").cast(pl.Date)).with_row_index(row_order).lazy(),
            events.with_columns(pl.col("적용일").cast(pl.String).str.to_date("%Y-%m-%d"),
                                pl.col("종목코드").cast(pl.String)).lazy(),
            price_columns=price_columns, volume_columns=volumes,
        ).run().sort(row_order).select(columns)

    @classmethod
    async def load_many(cls, configs: list[QueryConfig]) -> list[pl.LazyFrame]:
        """여러 조회를 동시에 실행한다."""
        return await asyncio.gather(*[cls.load(c) for c in configs])


# ---------------------------------------------------------------
# 수정주가 계산
# ---------------------------------------------------------------

class PriceAdjuster:
    """원본 일봉에 개별 이벤트를 적용해 수정 LazyFrame을 반환한다."""

    def __init__(
        self,
        prices,
        factors,
        price_columns=("시가", "고가", "저가", "종가"),
        volume_columns=("거래량",),
    ):
        self.prices = prices      # LazyFrame: 기준일자, 종목코드, 시가, 고가, 저가, 종가, 거래량, ...
        self.factors = factors    # LazyFrame: 종목코드, 수정비율, 적용일
        self.price_columns = list(price_columns)
        self.volume_columns = list(volume_columns)

    def _cast_float(self, lf):
        # UInt64/Decimal을 Float64로 통일 (언더플로 방지, concat dtype 일치)
        return lf.with_columns(
            pl.col(self.price_columns + self.volume_columns).cast(pl.Float64)
        )

    def run(self):
        """원본에 개별 이벤트의 역순 누적곱을 적용한다. 이벤트 당일은 제외한다.

        조회 기간 뒤의 이벤트도 필요하므로 factors는 기간으로 자르지 않는다.
        """
        # 가격은 반올림하지 않고(2026-11-30 변경) 거래량만 정수로 반올림한다. 전일대비가 있으면 함께 보정한다.
        prices = self.price_columns + (["전일대비"] if "전일대비" in self.prices.collect_schema().names()
                                     and "전일대비" not in self.price_columns else [])
        factors = (
            self.factors.sort("적용일", descending=True)
            .with_columns(
                pl.col("수정비율").cast(pl.Float64).cum_prod().over("종목코드").alias("비율")
            )
            .select("종목코드", "적용일", "비율").sort("적용일")
        )
        return (
            self._cast_float(self.prices).sort("기준일자")
            # check_sortedness=False: polars는 by(종목별) 조인의 정렬 여부를 확인하지 못해 실행마다 UserWarning을 낸다.
            # 양쪽을 바로 위에서 날짜순으로 정렬하므로(종목 안에서도 날짜순) 확인 없이도 조건을 만족한다.
            .join_asof(factors, left_on="기준일자", right_on="적용일", by="종목코드",
                       strategy="forward", allow_exact_matches=False, check_sortedness=False)
            .with_columns(pl.col("비율").fill_null(1.0))
            .with_columns(
                # 가격은 반올림하지 않는다. 원 단위로 반올림하면 저가주(예: 7원 × 0.1 → 1원)에서
                # 오차가 크고, 종가와 전일대비가 따로 반올림되어 서로 맞지 않게 된다.
                # 거래량은 주식 수 의미를 유지하도록 기존처럼 정수 단위로 반올림한다.
                [(pl.col(c).cast(pl.Float64) * pl.col("비율")) for c in prices]
                + [(pl.col(c) / pl.col("비율")).round(0, mode="half_away_from_zero") for c in self.volume_columns]
            )
            .drop("적용일", "비율").sort("종목코드", "기준일자")
        )
