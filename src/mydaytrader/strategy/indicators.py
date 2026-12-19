import polars as pl

# ============================================================
# 기본 설정 (바꾸고 싶은 것만 TechnicalIndicators() 생성 시 덮어쓰기)
# ============================================================
DEFAULT_COLS = {
    "group": "종목코드",
    # DB 테이블의 날짜 컬럼은 "기준일자"다. DB 자료에는 cols={"date": "기준일자"}를 지정한다
    # (StockSelector는 이미 지정한다). 기본값은 기존 사용 코드와의
    # 호환을 위해 "일자"로 둔다.
    "date": "일자",
    "high": "고가",
    "low": "저가",
    "close": "종가",
    "volume": "거래량",
    "amount": "거래대금",
}

DEFAULT_PARAMS = {
    "sma": {"windows": (5, 20, 60, 120)},
    "ema": {"windows": (5, 20, 60, 120)},
    "bollinger": {"window": 20, "k": 2.0},
    "bbw": {"window": 20, "k": 2.0},
    "macd": {"fast": 12, "slow": 26, "signal": 9},
    "rsi": {"periods": (14,)},            # 여러 개 가능: (9, 14)
    "roc": {"periods": (5, 10, 20)},
    "rvol": {"window": 20},
    "stochastic": {"k": 14, "slow_k": 3, "slow_d": 3},
    "vwap": {"window": 20},
    "atr_adx": {"periods": (14,)},        # ATR, NATR, DI, ADX. 여러 개 가능: (10, 14)
    "sma_slope": {"window": 20, "lag": 1},
    "natr_percentile": {"window": 252},
    "bbw_percentile": {"window": 252},
    "realized_volatility": {"window": 20, "annualization": 252},
}

INPUT_COLS = {
    "sma": ["close"],
    "ema": ["close"],
    "bollinger": ["close"],
    "bbw": ["close"],
    "macd": ["close"],
    "rsi": ["close"],
    "roc": ["close"],
    "rvol": ["volume"],
    "stochastic": ["high", "low", "close"],
    "vwap": ["volume", "amount"],
    "atr_adx": ["high", "low", "close"],
    "sma_slope": ["close"],
    "natr_percentile": ["high", "low", "close"],
    "bbw_percentile": ["close"],
    "realized_volatility": ["close"],
}

class TechnicalIndicators:
    def __init__(self, cols=None, **params):
        """
        cols:   컬럼명 덮어쓰기      예) cols={"close": "수정종가"}
        params: 지표별 파라미터 덮어쓰기 예) rsi={"periods": (9, 14)}, sma={"windows": (10, 30)}
        """
        # 컬럼명 설정
        cols = cols or {}
        self._check_keys(cols, DEFAULT_COLS, "컬럼")
        self.cols = {**DEFAULT_COLS, **cols}

        # 지표 파라미터 설정 (지표별로 기본값 위에 덮어쓰기)
        self._check_keys(params, DEFAULT_PARAMS, "지표")
        self.params = {}
        for name, default in DEFAULT_PARAMS.items():
            override = params.get(name, {})
            self._check_keys(override, default, f"{name} 파라미터")
            self.params[name] = {**default, **override}

        for name in ("sma_slope", "natr_percentile", "bbw_percentile", "realized_volatility"):
            for key, value in self.params[name].items():
                minimum = 2 if name == "realized_volatility" and key == "window" else 1
                if type(value) is not int or value < minimum:
                    raise ValueError(f"{name}.{key}는 {minimum} 이상의 정수여야 합니다.")

    @staticmethod
    def _check_keys(given, allowed, label):
        unknown = [k for k in given if k not in allowed]
        if unknown:
            raise ValueError(f"알 수 없는 {label}: {unknown} (가능: {list(allowed)})")

    # ========================================================
    # 지표 정의
    #   각 메서드는 "지표 리스트"를 반환
    #   지표 하나 = 단계 리스트, 단계 하나 = 독립적인 컬럼 식들의 리스트
    # ========================================================
    def _sma(self):
        c, p = self.cols, self.params["sma"]
        exprs = [
            pl.col(c["close"]).rolling_mean(window_size=n).over(c["group"]).alias(f"MA{n}")
            for n in p["windows"]
        ]
        return [[exprs]]

    def _ema(self):
        c, p = self.cols, self.params["ema"]
        exprs = [
            pl.col(c["close"]).ewm_mean(span=n, adjust=False).over(c["group"]).alias(f"EMA{n}")
            for n in p["windows"]
        ]
        return [[exprs]]

    def _sma_slope(self):
        # 가격 단위에 덜 의존하도록 기울기를 lag개 관측 간 MA 변화율(%)로 정의한다.
        c, p = self.cols, self.params["sma_slope"]
        w, lag = p["window"], p["lag"]
        ma = f"_slope_ma{w}"
        previous = pl.col(ma).shift(lag).over(c["group"])
        return [[
            [pl.col(c["close"]).cast(pl.Float64).rolling_mean(w)
             .over(c["group"]).alias(ma)],
            [pl.when(previous > 0).then((pl.col(ma) / previous - 1) * 100)
             .alias(f"MA{w}_SLOPE{lag}")],
        ]]

    def _percentile(self, columns, window, source_stage):
        # 현재값 이하의 관측 비율(0~100). 동률은 모두 포함하고 미래값은 사용하지 않는다.
        # rolling_map은 정확한 경험 백분위를 위해 사용하며 큰 데이터에서는 비용이 든다.
        exprs = [
            pl.col(name).rolling_map(
                lambda values: float((values <= values[-1]).sum()) / len(values) * 100,
                window_size=window,
            ).over(self.cols["group"]).alias(f"{name}_PCT{window}")
            for name in columns
        ]
        return [[*([[]] * (source_stage + 1)), exprs]]

    def _natr_percentile(self):
        return self._percentile(
            [f"NATR{n}" for n in self.params["atr_adx"]["periods"]],
            self.params["natr_percentile"]["window"], 2,
        )

    def _bbw_percentile(self):
        return self._percentile(
            [f"BBW{self.params['bbw']['window']}"],
            self.params["bbw_percentile"]["window"], 0,
        )

    def _realized_volatility(self):
        c, p = self.cols, self.params["realized_volatility"]
        close = pl.col(c["close"]).cast(pl.Float64)
        # 행을 삭제하지 않아 잘못된 가격의 앞뒤를 하루 수익률로 연결하지 않는다.
        close = pl.when(close.is_finite() & (close > 0)).then(close)
        previous = close.shift(1)
        log_return = (close / previous).log()
        # 유효한 두 가격의 비율도 극단적인 크기에서는 overflow/underflow할 수 있다.
        log_return = pl.when(log_return.is_finite()).then(log_return)
        # N개 로그수익률에는 N+1개 종가가 필요하다. 표본 표준편차(ddof=1)를 연율화한다.
        volatility = (log_return.rolling_std(p["window"], ddof=1)
                      * p["annualization"] ** 0.5 * 100)
        return [[[
            pl.when(volatility.is_finite()).then(volatility)
            .over(c["group"]).alias(f"REALIZED_VOL{p['window']}")
        ]]]

    def _bollinger(self):
        c, p = self.cols, self.params["bollinger"]
        mid = pl.col(c["close"]).rolling_mean(window_size=p["window"])
        std = pl.col(c["close"]).rolling_std(window_size=p["window"])
        k = p["k"]
        return [[[
            (mid + k * std).over(c["group"]).alias("BB_UPPER"),
            mid.over(c["group"]).alias("BB_MID"),
            (mid - k * std).over(c["group"]).alias("BB_LOWER"),
        ]]]

    def _bbw(self):
        # 볼린저 밴드 폭(%) = (상단 - 하단) / 중심선 * 100 = 2k * std / mid * 100
        c, p = self.cols, self.params["bbw"]
        mid = pl.col(c["close"]).rolling_mean(window_size=p["window"])
        std = pl.col(c["close"]).rolling_std(window_size=p["window"])
        bbw = pl.when(mid > 0).then(2 * p["k"] * std / mid * 100.0)
        return [[[bbw.over(c["group"]).alias(f"BBW{p['window']}")]]]

    def _macd(self):
        c, p = self.cols, self.params["macd"]
        close = pl.col(c["close"])
        line = (
            close.ewm_mean(span=p["fast"], adjust=False)
            - close.ewm_mean(span=p["slow"], adjust=False)
        )
        return [[
            [line.over(c["group"]).alias("MACD")],
            [pl.col("MACD").ewm_mean(span=p["signal"], adjust=False).over(c["group"]).alias("MACD_SIGNAL")],
            [(pl.col("MACD") - pl.col("MACD_SIGNAL")).alias("MACD_HIST")],
        ]]

    def _rsi(self):
        c, p = self.cols, self.params["rsi"]
        result = []
        for period in p["periods"]:
            alpha = 1 / period
            gain_col = f"_gain{period}"
            loss_col = f"_loss{period}"

            delta = pl.col(c["close"]).diff().over(c["group"])
            # 첫 행의 diff는 null로 둔다. 0으로 채우면 변화량이 period-1개일 때 RSI가 한 봉 일찍 나왔다(리뷰 L14).
            gain = delta.clip(lower_bound=0)
            loss = (-delta).clip(lower_bound=0)

            avg_gain = pl.col(gain_col)
            avg_loss = pl.col(loss_col)

            result.append([
                [
                    # min_samples: 기간만큼 쌓이기 전에는 null이다. 이전에는 두 번째 행부터
                    # RSI 100이 나와 신규 상장 종목이 지표 필터를 통과했다.
                    gain.ewm_mean(alpha=alpha, adjust=False, min_samples=period).over(c["group"]).alias(gain_col),
                    loss.ewm_mean(alpha=alpha, adjust=False, min_samples=period).over(c["group"]).alias(loss_col),
                ],
                # 100 - 100/(1+RS) 와 같은 식. 분모가 0이면 null
                [pl.when(avg_gain + avg_loss > 0)
                   .then(100.0 * avg_gain / (avg_gain + avg_loss))
                   .alias(f"RSI{period}")],
            ])
        return result

    def _roc(self):
        # ROC(%) = (오늘 종가 / n일 전 종가 - 1) * 100
        c, p = self.cols, self.params["roc"]
        close = pl.col(c["close"])
        exprs = [
            ((close / close.shift(n) - 1) * 100.0).over(c["group"]).alias(f"ROC{n}")
            for n in p["periods"]
        ]
        return [[exprs]]

    def _rvol(self):
        # RVOL = 오늘 거래량 / 직전 N일 평균 거래량 (오늘은 평균에서 제외)
        c, p = self.cols, self.params["rvol"]
        w = p["window"]
        volume = pl.col(c["volume"])
        avg_volume = volume.shift(1).rolling_mean(window_size=w).over(c["group"])
        return [[[
            pl.when(avg_volume > 0).then(volume / avg_volume).alias(f"RVOL{w}")
        ]]]

    def _stochastic(self):
        c, p = self.cols, self.params["stochastic"]
        low_n = pl.col(c["low"]).rolling_min(window_size=p["k"])
        high_n = pl.col(c["high"]).rolling_max(window_size=p["k"])
        rng = high_n - low_n
        fast_k = pl.when(rng > 0).then((pl.col(c["close"]) - low_n) / rng * 100.0)

        return [[
            [fast_k.over(c["group"]).alias("STOCH_FAST_K")],
            [pl.col("STOCH_FAST_K").rolling_mean(window_size=p["slow_k"]).over(c["group"]).alias("STOCH_SLOW_K")],
            [pl.col("STOCH_SLOW_K").rolling_mean(window_size=p["slow_d"]).over(c["group"]).alias("STOCH_SLOW_D")],
        ]]

    def _vwap(self):
        c, p = self.cols, self.params["vwap"]
        w = p["window"]
        amount = pl.col(c["amount"])
        volume = pl.col(c["volume"])
        roll_amount = amount.rolling_sum(window_size=w).over(c["group"])
        roll_volume = volume.rolling_sum(window_size=w).over(c["group"])

        return [[[
            pl.when(volume > 0).then(amount / volume).alias("DAILY_VWAP"),
            pl.when(roll_volume > 0).then(roll_amount / roll_volume).alias(f"VWAP{w}"),
        ]]]

    def _atr_adx(self):
        c, p = self.cols, self.params["atr_adx"]
        g = c["group"]
        result = []
        for n in p["periods"]:
            alpha = 1 / n

            prev_close = pl.col(c["close"]).shift(1).over(g)
            up_move = pl.col(c["high"]) - pl.col(c["high"]).shift(1).over(g)
            down_move = pl.col(c["low"]).shift(1).over(g) - pl.col(c["low"])

            tr = pl.max_horizontal(
                pl.col(c["high"]) - pl.col(c["low"]),
                (pl.col(c["high"]) - prev_close).abs(),
                (pl.col(c["low"]) - prev_close).abs(),
            )
            plus_dm = pl.when((up_move > down_move) & (up_move > 0)).then(up_move).otherwise(0.0)
            minus_dm = pl.when((down_move > up_move) & (down_move > 0)).then(down_move).otherwise(0.0)

            atr = pl.col(f"ATR{n}")
            plus_di = pl.col(f"PLUS_DI{n}")
            minus_di = pl.col(f"MINUS_DI{n}")

            result.append([
                [tr.alias(f"_tr{n}"), plus_dm.alias(f"_pdm{n}"), minus_dm.alias(f"_mdm{n}")],
                [
                    pl.col(f"_tr{n}").ewm_mean(alpha=alpha, adjust=False, min_samples=n).over(g).alias(f"ATR{n}"),
                    pl.col(f"_pdm{n}").ewm_mean(alpha=alpha, adjust=False, min_samples=n).over(g).alias(f"_sp{n}"),
                    pl.col(f"_mdm{n}").ewm_mean(alpha=alpha, adjust=False, min_samples=n).over(g).alias(f"_sm{n}"),
                ],
                [
                    pl.when(atr > 0).then(100.0 * pl.col(f"_sp{n}") / atr).alias(f"PLUS_DI{n}"),
                    pl.when(atr > 0).then(100.0 * pl.col(f"_sm{n}") / atr).alias(f"MINUS_DI{n}"),
                    # NATR = ATR / 종가 * 100
                    pl.when(pl.col(c["close"]) > 0)
                      .then(100.0 * atr / pl.col(c["close"]))
                      .alias(f"NATR{n}"),
                ],
                [pl.when(plus_di + minus_di > 0)
                   .then(100.0 * (plus_di - minus_di).abs() / (plus_di + minus_di))
                   .alias(f"_dx{n}")],
                [pl.col(f"_dx{n}").ewm_mean(alpha=alpha, adjust=False, min_samples=n).over(g).alias(f"ADX{n}")],
            ])
        return result

    # ========================================================
    # 실행
    # ========================================================
    def apply(self, data, only=None, sort=True):
        """
        data: DataFrame 또는 LazyFrame
        only: 계산할 지표 이름 리스트. None이면 전부   예) only=["sma", "rsi"]
        반환: 입력과 같은 타입 (LazyFrame이면 collect하지 않음)
        """
        if not isinstance(data, (pl.DataFrame, pl.LazyFrame)):
            raise TypeError(f"polars DataFrame 또는 LazyFrame만 가능합니다: {type(data)}")

        is_eager = isinstance(data, pl.DataFrame)
        lf = data.lazy()

        # 선택한 지표 확인
        only = only or list(DEFAULT_PARAMS)
        self._check_keys(only, DEFAULT_PARAMS, "지표")
        only = list(only)
        # 백분위만 요청해도 원 지표를 먼저 계산한다. 기존 단계 병합 방식은 유지한다.
        for name, dependency in (("natr_percentile", "atr_adx"), ("bbw_percentile", "bbw")):
            if name in only and dependency not in only:
                only.append(dependency)

        # 필요한 컬럼이 있는지 미리 검사 (LazyFrame도 스키마만 보므로 데이터는 읽지 않음)
        need = [self.cols["group"], self.cols["date"]]
        for name in only:
            need += [self.cols[key] for key in INPUT_COLS[name]]
        have = lf.collect_schema().names()
        missing = sorted({n for n in need if n not in have})
        if missing:
            raise ValueError(f"입력 데이터에 없는 컬럼: {missing} (현재 컬럼: {have})")

        # rolling / ewm / shift는 행 순서에 의존하므로 정렬
        if sort:
            lf = lf.sort(self.cols["group"], self.cols["date"])

        # 선택한 지표들의 단계 리스트 모으기
        indicators = []
        for name in only:
            indicators += getattr(self, f"_{name}")()

        # 출력 컬럼명 중복 검사
        names = [e.meta.output_name() for stages in indicators for st in stages for e in st]
        dup = sorted({n for n in names if names.count(n) > 1})
        if dup:
            raise ValueError(f"중복된 출력 컬럼명: {dup}")

        # RSI 등의 임시 열과 이름이 같은 사용자 열은 계산 중에만 따로 보관한다.
        # 기존 지표 출력은 재계산해 덮어쓰되 입력의 추가 열은 손실시키지 않는다.
        backups = {}
        for name in names:
            if name.startswith("_") and name in have:
                backup = f"__input{name}"
                while backup in have or backup in names or backup in backups.values():
                    backup += "_"
                backups[name] = backup
        if backups:
            lf = lf.with_columns(pl.col(name).alias(backup) for name, backup in backups.items())

        # 같은 단계끼리 묶어서 with_columns 한 번에 실행
        max_stage = max(len(stages) for stages in indicators)
        for i in range(max_stage):
            exprs = []
            for stages in indicators:
                if i < len(stages):
                    exprs += stages[i]
            lf = lf.with_columns(exprs)

        # 임시 컬럼('_'로 시작) 제거
        lf = lf.drop([n for n in names if n.startswith("_") and n not in backups])
        if backups:
            lf = lf.with_columns(pl.col(backup).alias(name) for name, backup in backups.items()).drop(list(backups.values()))

        return lf.collect() if is_eager else lf


# 전체 실행 예시·출력 목록·계산식·준비 기간은 docs/modules/03-data-indicators.md를 참고한다.
