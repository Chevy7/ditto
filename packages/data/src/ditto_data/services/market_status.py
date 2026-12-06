"""Join dated stock facts and retain explicit, non-trading suspension marks."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date

import polars as pl

BSE_EXCHANGE_OPEN_DATE = "2021-11-15"
"""北交所开市日: 此前精选层/新三板行不是交易所挂牌事实(票 local-043 第六层)."""


def attach_native_price_limits(
    bars: pl.DataFrame, limits: pl.DataFrame
) -> pl.DataFrame:
    """Attach the original values and source identity to the exact security day."""
    keys = ["instrument_id", "trade_date"]
    return bars.join(
        limits.select(
            *keys,
            pl.col("up_limit").alias("limit_up"),
            pl.col("down_limit").alias("limit_down"),
            pl.col("source_snapshot_id").alias("limit_source_snapshot_id"),
        ),
        on=keys,
        how="left",
        validate="1:1",
    )


def is_full_day_suspension(suspended: object, timing: object) -> bool:
    """Interpret explicit full-day suspension in normalized provider status."""
    return suspended is True and timing in (None, "", "09:30-15:00")


def effective_list_bound(list_date: str, exchange: str) -> str:
    """交易所挂牌事实下界: BJ 标的钳到北交所开市日(精选层史不要求)."""
    if exchange == "BSE":
        return max(list_date, BSE_EXCHANGE_OPEN_DATE)
    return list_date


def reconcile_bse_status_events(
    raw: pl.LazyFrame, selected: pl.LazyFrame
) -> pl.LazyFrame:
    """Recover native events split across two codes in the same Tushare snapshot."""
    keys = ["instrument_id", "trade_date", "source_snapshot_id", "list_status"]
    native = raw.filter(
        pl.col("source_ticker").str.ends_with(".BJ"),
        pl.col("source_snapshot_id").str.strip_chars() != "",
    )
    # StatusMerger defaults an absent halt or ST event to false for that code.
    # A positive event for the other code is evidence only in the same snapshot.
    for flag, detail, origin in (
        ("is_suspended", "suspend_timing", "suspension_alias_ticker"),
        ("is_st", "st_type", "risk_warning_alias_ticker"),
    ):
        events = (
            native.filter(pl.col(flag))
            .select(*keys, "source_ticker", detail)
            .unique()
            .group_by(keys)
            .agg(
                pl.col("source_ticker").first().alias("_event_ticker"),
                pl.col(detail).first().alias("_event_detail"),
                pl.len().alias("_event_count"),
            )
        )
        selected = selected.join(events, on=keys, how="left", maintain_order="left")
        defaulted = (
            ~pl.col(flag) & pl.col("source_ticker").str.ends_with(".BJ")
        ).fill_null(False)
        ambiguous = defaulted & (pl.col("_event_count") > 1)
        recovered = (
            defaulted
            & (pl.col("_event_count") == 1)
            & (pl.col("source_ticker") != pl.col("_event_ticker"))
        ).fill_null(False)
        selected = selected.with_columns(
            pl.when(recovered).then(pl.col("_event_ticker")).alias(origin),
            pl.when(recovered)
            .then(pl.col("_event_detail"))
            .when(ambiguous)
            .then(None)
            .otherwise(pl.col(detail))
            .alias(detail),
            pl.when(recovered)
            .then(True)
            .when(ambiguous)
            .then(None)
            .otherwise(pl.col(flag))
            .alias(flag),
        ).drop("_event_ticker", "_event_detail", "_event_count")
    return selected


def invalid_quote() -> pl.Expr:
    """Identify invalid OHLC, volume or turnover in a price bar."""
    return (
        pl.any_horizontal(
            pl.col(column).is_null()
            | ~pl.col(column).is_finite()
            | (pl.col(column) <= 0)
            for column in ("open", "high", "low", "close")
        )
        | (pl.col("high") < pl.max_horizontal("open", "low", "close"))
        | (pl.col("low") > pl.min_horizontal("open", "high", "close"))
        | pl.any_horizontal(
            pl.col(column).is_null()
            | ~pl.col(column).is_finite()
            | (pl.col(column) < 0)
            for column in ("volume", "amount")
        )
    )


def etf_quote_history(bars: pl.DataFrame) -> pl.DataFrame:
    """Exclude fund_daily carried closes with zero activity and no OHLC quote."""
    missing_prices = ("open", "high", "low", "volume", "amount")
    if not {*missing_prices, "close", "pre_close"}.issubset(bars.columns):
        return bars
    close = pl.col("close")
    marker = (
        pl.all_horizontal(pl.col(*missing_prices) == 0)
        & close.is_finite()
        & (close > 0)
        & (close == pl.col("pre_close"))
    )
    return bars.filter(~marker.fill_null(False))


def stock_halt_placeholder(bars: pl.LazyFrame) -> pl.Expr | None:
    """Match a possible placeholder. Removal requires retained halt status."""
    fields = ("open", "high", "low", "close", "volume", "amount")
    names = bars.collect_schema().names()
    if not set(fields).issubset(names):
        return None
    all_zero = pl.all_horizontal(pl.col(*fields) == 0)
    if "pre_close" not in names:
        return all_zero.fill_null(False)
    close = pl.col("close")
    carried_close = (
        pl.all_horizontal(pl.col("open", "volume", "amount") == 0)
        & close.is_finite()
        & (close > 0)
        & (close == pl.col("pre_close"))
        & (
            pl.all_horizontal(pl.col("high", "low") == 0)
            | pl.all_horizontal(pl.col("high", "low") == close)
        )
    )
    return (all_zero | carried_close).fill_null(False)


def stock_quote_history(bars: pl.LazyFrame, status: pl.LazyFrame) -> pl.LazyFrame:
    """Remove zero-activity placeholders only with independent dated halt evidence."""
    placeholder = stock_halt_placeholder(bars)
    if placeholder is None:
        return bars
    keys = ["instrument_id", "trade_date"]
    placeholders = (
        bars.filter(placeholder)
        .select(keys)
        .join(
            status.filter(
                pl.col("is_suspended")
                & pl.col("source_snapshot_id").is_not_null()
                & (pl.col("source_snapshot_id").str.strip_chars() != "")
            ).select(keys),
            on=keys,
            how="semi",
        )
    )
    conflicts = (
        bars.join(placeholders, on=keys, how="semi")
        .group_by(keys)
        .len()
        .filter(pl.col("len") > 1)
        .head(10)
        .collect()
    )
    if conflicts.height:
        raise ValueError(
            f"duplicate stock quotes at suspension print: {conflicts.to_dicts()}"
        )
    return bars.join(placeholders, on=keys, how="anti")


def issuer_valuation_mark() -> pl.Expr:
    """Identify non-trading marks backed by an issuer suspension disclosure."""
    return (
        pl.col("is_valuation_only")
        & pl.col("is_suspended")
        & pl.col("status_source_snapshot_id").str.starts_with(
            "cninfo:issuer-disclosure:sha256:"
        )
        & (pl.col("volume") == 0)
        & (pl.col("amount") == 0)
    ).fill_null(False)


@dataclass(frozen=True)
class StockExecutionCoverage:
    """Frozen listing dates, status coverage rulings and the active limits window."""

    limits_required_from: str | None = None
    list_dates: pl.DataFrame | None = None
    status_coverage: pl.DataFrame | None = None


def _missing_anchor(
    rows: pl.DataFrame, on_unanchored: Callable[[pl.DataFrame], None] | None
) -> None:
    if on_unanchored is None:
        raise ValueError("missing prior suspension valuation: " + str(_locations(rows)))
    on_unanchored(rows)


def stock_execution_bars(
    bars: pl.DataFrame,
    status: pl.DataFrame,
    limits: pl.DataFrame,
    *,
    valuation_history: pl.DataFrame | None = None,
    coverage: StockExecutionCoverage = StockExecutionCoverage(),
    on_unanchored: Callable[[pl.DataFrame], None] | None = None,
) -> pl.DataFrame:
    """
    Carry only a verified past close for a confirmed full-day suspension.

    The original quote date/source remain visible. These valuation rows belong
    only to the execution channel; adjusted signal history reads raw bars.
    """
    keys = ["instrument_id", "trade_date"]
    # 对抗轴 F1（票 local-040）：下方 join validate="1:1" 对重复键抛裸
    # ComputeError（调用方 except ValueError 接不住）；冻结管线 covered 按
    # 日收敛保证单行，守卫把任何上游漂移变成命名错误+格清单。
    for name, frame in (("stock status", status), ("bars", bars), ("limits", limits)):
        duplicated = (
            frame.group_by(keys).len().filter(pl.col("len") > 1)
            if frame.height
            else pl.DataFrame()
        )
        if not duplicated.is_empty():
            raise ValueError(
                f"duplicate {name} rows: "
                + str(duplicated.select(keys).head(10).to_dicts())
            )
    if not bars.columns:
        # 零列空帧（ServiceBacked 空窗）归一为带估值依赖列的空帧：无锚停牌
        # 格由此落到命名 fail-closed，而非裸列缺失（票 local-040）。
        history_schema = (
            valuation_history.schema if valuation_history is not None else pl.Schema()
        )
        bars = pl.DataFrame(
            schema={
                "instrument_id": pl.Int64,
                "trade_date": pl.Date,
                "close": pl.Float64,
                "pct_change": history_schema.get("pct_change", pl.Float64),
                "source_snapshot_id": pl.String,
            }
        )
    bars = (
        stock_quote_history(bars.lazy(), status.lazy())
        .collect()
        .with_columns(
            pl.col("trade_date").alias("valuation_date"),
            pl.lit(False).alias("is_valuation_only"),
        )
    )
    quotes = (
        pl.concat([bars, valuation_history], how="diagonal_relaxed").with_columns(
            pl.col("trade_date").alias("valuation_date")
        )
        if valuation_history is not None
        else bars
    )
    missing = _drop_pre_listing_suspensions(
        status.filter(pl.col("is_suspended")).join(
            bars.select(keys), on=keys, how="anti"
        ),
        coverage.list_dates,
    )
    if missing.height and quotes.is_empty():
        _missing_anchor(missing.select(keys), on_unanchored)
        missing = missing.clear()
    if not missing.is_empty():
        # 票 local-040：suspended ∧ 当日无 bar 一律按事实全天停牌估值。
        # Tushare suspend_timing 官方无词表（doc_id=214 仅「日内停牌时间段」）
        # 且社区实证自矛盾值（如 13:00-9:30）与 BSE 无前导零变体，不可作
        # 判据；「当日无 bar」本身即全天无成交的最强事实。无前值（上市首日
        # 等）由下方 prior-suspension valuation 校验 fail-closed 兜底；bar
        # 缺口冒充全天停牌的静默风险由全池横扫探针监控（票面复扫要求）。
        marks = (
            missing.select(keys)
            .sort("trade_date")
            .join_asof(
                quotes.rename({"trade_date": "_quote_date"}).sort("_quote_date"),
                left_on="trade_date",
                right_on="_quote_date",
                by="instrument_id",
                strategy="backward",
                allow_exact_matches=False,
                check_sortedness=False,
            )
        )
        invalid = marks.filter(
            pl.col("close").is_null()
            | ~pl.col("close").is_finite()
            | (pl.col("close") <= 0)
            | pl.col("source_snapshot_id").is_null()
        )
        if not invalid.is_empty():
            missing_keys = invalid.select(keys)
            _missing_anchor(missing_keys, on_unanchored)
            marks = marks.join(missing_keys, on=keys, how="anti")
        marks = marks.with_columns(
            *[
                pl.col("close").alias(column)
                for column in ("open", "high", "low", "pre_close")
            ],
            pl.lit(None, dtype=marks.schema.get("pct_change", pl.Float64)).alias(
                "pct_change"
            ),
            pl.lit(0.0).alias("volume"),
            pl.lit(0.0).alias("amount"),
            pl.lit(True).alias("is_valuation_only"),
        ).drop("_quote_date")
        bars = pl.concat([bars, marks], how="diagonal_relaxed")
    joined = bars.join(
        status.select(
            *keys,
            "is_suspended",
            "is_st",
            "list_status",
            pl.col("source_snapshot_id").alias("status_source_snapshot_id"),
            *(
                ["vendor_status_snapshot_id"]
                if "vendor_status_snapshot_id" in status.columns
                else []
            ),
            *(
                [
                    "suspension_alias_ticker",
                    "risk_warning_alias_ticker",
                    "suspend_timing",
                ]
                if "suspension_alias_ticker" in status.columns
                else []
            ),
        ),
        on=keys,
        how="left",
        validate="1:1",
    )
    joined = attach_native_price_limits(joined, limits)
    joined = _fill_declared_status_gaps(joined, coverage.status_coverage)
    joined = _with_pre_listing(joined, coverage.list_dates)
    issuer_mark = issuer_valuation_mark() if not missing.is_empty() else pl.lit(False)
    unknown = joined.filter(
        ~pl.col("_pre_listing")
        & (
            pl.col("is_suspended").is_null()
            | pl.col("status_source_snapshot_id").is_null()
            | (
                ~issuer_mark
                & pl.any_horizontal(pl.col("is_st", "list_status").is_null())
            )
        )
    )
    if not unknown.is_empty():
        raise ValueError(f"unknown stock status: {_locations(unknown)}")
    invalid_limits = joined.filter(
        ~pl.col("_pre_listing")
        & _limit_required_scope(coverage.limits_required_from)
        # 票 local-043：注册制新股前 5 交易日无涨跌幅——该段缺 limit 行
        # 是制度事实（源端可不发行），null 不拒单是 precheck 既有正确行为。
        & (
            pl.col("no_limit_until").is_null()
            | (pl.col("trade_date") > pl.col("no_limit_until"))
        )
        & ~pl.col("is_suspended")
        & pl.any_horizontal(
            pl.col(column).is_null()
            for column in ("limit_up", "limit_down", "limit_source_snapshot_id")
        )
    )
    if not invalid_limits.is_empty():
        raise ValueError(
            "missing stock price limits: " + str(_locations(invalid_limits))
        )
    if joined.filter(~pl.col("_pre_listing") & (pl.col("list_status") != "L")).height:
        raise ValueError("unsupported stock lifecycle state")
    return joined.sort(keys).drop(
        "_pre_listing", "list_date", "no_limit_until", strict=False
    )


def _fill_declared_status_gaps(
    joined: pl.DataFrame, status_coverage: pl.DataFrame | None
) -> pl.DataFrame:
    """
    票 local-043 第七层: 清单内覆盖前缺口段按「有 bar=有成交」合成非停牌.

    合成行携带 synthesized:status-coverage-ruling 快照标识（证据身份可辨）；
    清单外/coverage_from 起保持 unknown fail-closed。
    """
    if status_coverage is None or joined.is_empty():
        return joined
    marker = "synthesized:status-coverage-ruling"
    gap = pl.col("is_suspended").is_null() & (
        pl.col("trade_date") < pl.col("coverage_from").cast(pl.Date)
    )
    return (
        joined.join(
            status_coverage.unique(subset=["instrument_id"]),
            on="instrument_id",
            how="left",
        )
        .with_columns(
            pl.when(gap)
            .then(pl.lit(False))
            .otherwise(pl.col("is_suspended"))
            .alias("is_suspended"),
            pl.when(gap).then(pl.lit(False)).otherwise(pl.col("is_st")).alias("is_st"),
            pl.when(gap)
            .then(pl.lit("L"))
            .otherwise(pl.col("list_status"))
            .alias("list_status"),
            pl.when(gap)
            .then(pl.lit(marker))
            .otherwise(pl.col("status_source_snapshot_id"))
            .alias("status_source_snapshot_id"),
        )
        .drop("coverage_from")
    )


def _drop_pre_listing_suspensions(
    missing: pl.DataFrame, list_dates: pl.DataFrame | None
) -> pl.DataFrame:
    """对抗轴 F3: 停牌估值锚门与 joined 检查同一 list_date 下界豁免."""
    if list_dates is None or missing.is_empty():
        return missing
    return _with_pre_listing(missing, list_dates).filter(~pl.col("_pre_listing"))


def _with_pre_listing(
    joined: pl.DataFrame, list_dates: pl.DataFrame | None
) -> pl.DataFrame:
    """
    票 local-043 第六层: 上市前行按 roster list_date 豁免检查.

    上市前行(NEEQ 史)不是交易所挂牌事实(源端无 status/limits);
    无 list_date 的标的保持全窗 fail-closed.
    """
    if list_dates is None:
        return joined.with_columns(
            pl.lit(False).alias("_pre_listing"),
            pl.lit(None, dtype=pl.Date).alias("no_limit_until"),
        )
    merged = joined.join(
        list_dates.unique(subset=["instrument_id"]), on="instrument_id", how="left"
    )
    if "no_limit_until" not in merged.columns:
        merged = merged.with_columns(
            pl.lit(None, dtype=pl.Date).alias("no_limit_until")
        )
    return merged.with_columns(
        (
            pl.col("list_date").is_not_null()
            & (pl.col("trade_date") < pl.col("list_date"))
        ).alias("_pre_listing")
    )


def _limit_required_scope(limits_required_from: str | None) -> pl.Expr:
    """票 local-043: 涨跌停是执行日事实, lookback 段(迁码史/NEEQ 史源端无行)不要求."""
    if limits_required_from is None:
        return pl.lit(True)
    return pl.col("trade_date") >= date.fromisoformat(limits_required_from)


def _locations(frame: pl.DataFrame) -> list[dict[str, object]]:
    return (
        frame.select("instrument_id", pl.col("trade_date").cast(pl.String))
        .head(10)
        .to_dicts()
    )
