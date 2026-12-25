"""
DataFeed — 市场数据切片协议 + 数据容器.

MarketSnapshot 是 kernel trading 类型，仅用于数据容器字段。
Slice 是某日所有标的的聚合视图, 由 DataFeed 提供.
ProviderBackedDataFeed 通过消费者拥有的 BacktestMarketPort 获取数据.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from hashlib import sha256
from re import fullmatch
from typing import Protocol, overload, runtime_checkable

import polars as pl
from ditto_kernel.identity import InstrumentId
from ditto_kernel.trading import MarketSnapshot as _MarketSnapshot
from ditto_kernel.trading import SizingReference

from ditto_backtest._json_codec import backtest_json_dumps_bytes
from ditto_backtest.manifest_types import InputRef
from ditto_backtest.market_port import BacktestMarketPort, BarQuery
from ditto_backtest.provenance import aggregate_source_snapshot_id

__all__ = [
    "QUOTE_PRICE_COLUMNS",
    "BenchmarkGap",
    "ClassificationSnapshotFn",
    "DataFeed",
    "ExecutionCalendarFeed",
    "FeedInputRequirements",
    "FundamentalSnapshotFn",
    "ProviderBackedDataFeed",
    "Slice",
    "SnapshotProviders",
    "row_to_snapshot",
    "validate_quote_prices",
]

QUOTE_PRICE_COLUMNS = ("open", "high", "low", "close")

_SOURCE_SNAPSHOT_ID_COLUMN = "source_snapshot_id"

# 基本面快照函数类型 — backtest 只委托；PIT 查询/因子计算由数据湖 provider 提供。
FundamentalSnapshotFn = Callable[[Sequence[InstrumentId], date], pl.DataFrame]

# 分类快照函数类型 — backtest 只委托；PIT 行业查询由数据湖 provider 提供。
ClassificationSnapshotFn = Callable[[Sequence[InstrumentId], date], pl.DataFrame]


@runtime_checkable
class _PublishedBars(Protocol):
    @property
    def data_version_id(self) -> str | None: ...

    def recent_bars(self, query: BarQuery, lookback: int) -> pl.DataFrame: ...

    def published_execution_view(
        self, benchmark_ticker: str | None, start: str
    ) -> pl.LazyFrame: ...


@dataclass(frozen=True)
class SnapshotProviders:
    """
    ProviderBackedDataFeed 的截面快照数据通道集合.

    backtest 只做数据通道委托;PIT 查询与因子/分类列预计算由 application 层
    注入的闭包负责。各快照语义独立(基本面 vs 行业分类),分别命名。
    """

    fundamental: FundamentalSnapshotFn | None = None
    classification: ClassificationSnapshotFn | None = None
    require_source_snapshot_lineage: bool = False
    market: Callable[[pl.DataFrame], pl.DataFrame] | None = None
    requirements: FeedInputRequirements | None = None
    participation: pl.DataFrame | pl.LazyFrame | None = None
    disputed_cash_records: dict[str, set[tuple[InstrumentId, str]]] = field(
        default_factory=dict
    )
    monthly_execution: bool = False
    execution_calendar_end: str | None = None
    restored_benchmark_closes: Callable[[Sequence[str]], dict[str, float]] | None = None
    report_only_benchmark_ticker: str | None = None
    fast_mode: bool = False


@dataclass(frozen=True)
class BenchmarkGap:
    """Comparison index closes missing from the frozen report window."""

    benchmark_id: InstrumentId
    benchmark_ticker: str
    missing_dates: tuple[str, ...]
    reason: str = "missing_benchmark_close"


@dataclass(frozen=True)
class FeedInputRequirements:
    """Complete frozen-pool inputs for an ordinary catalog run."""

    start_date: str
    warmup_days: int
    knowledge_lag_days: int = 1
    benchmark_ticker: str | None = None
    rank_available: bool = False
    report_only_benchmark: bool = False


# get_fundamental_snapshot 无注入 fn 或无数据时返回的空 schema。
_EMPTY_FUNDAMENTAL_SCHEMA: dict[str, type[pl.DataType]] = {
    "instrument_id": pl.Int64,
    "roe": pl.Float64,
    "net_margin": pl.Float64,
    "eps": pl.Float64,
}

# get_classification_snapshot 无注入 fn 或无数据时返回的空 schema。
# sector_id 是行业分类代码（如申万 "801010"），供 stock_sector_rotation 结构列
# 校验与因子中性化（neutralize_by="sector_id"）使用。
_EMPTY_CLASSIFICATION_SCHEMA: dict[str, type[pl.DataType]] = {
    "instrument_id": pl.Int64,
    "sector_id": pl.Utf8,
}


# ---------------------------------------------------------------------------
# Slice
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Slice:
    """
    某日所有标的的聚合视图.

    Attributes:
        trade_date: 交易日期 (YYYY-MM-DD)
        step_time: 回测步骤时间
        bars: instrument_id → MarketSnapshot
        benchmark_close: 基准收盘价 (None = 无基准)
        source_snapshot_ids: instrument_id → 上游数据快照 ID

    """

    trade_date: str
    step_time: datetime
    bars: dict[InstrumentId, _MarketSnapshot]
    benchmark_close: float | None = None
    source_snapshot_ids: dict[InstrumentId, str] = field(default_factory=dict)
    eligible_ids: frozenset[InstrumentId] | None = None
    data_version_id: str | None = None
    unavailable_marks: dict[InstrumentId, str] = field(default_factory=dict)

    @property
    def strategy_bars(self) -> dict[InstrumentId, _MarketSnapshot]:
        """Decision candidates; all actual bars remain available for held assets."""
        if self.eligible_ids is None:
            return self.bars
        return {iid: bar for iid, bar in self.bars.items() if iid in self.eligible_ids}


# ---------------------------------------------------------------------------
# DataFeed Protocol
# ---------------------------------------------------------------------------


class DataFeed(Protocol):
    """市场数据源协议 — 提供交易日历和逐日切片。"""

    def trading_days(self) -> list[str]:
        """返回回测区间内的交易日列表 (YYYY-MM-DD)。"""
        ...

    def get_slice(self, date: str) -> Slice:
        """获取指定日期的市场数据切片。"""
        ...

    def get_history(
        self,
        instrument_ids: list[InstrumentId],
        as_of_date: str,
        lookback_days: int,
    ) -> pl.DataFrame:
        """
        获取指定标的历史行情窗口。

        返回 as_of_date 之前 lookback_days 个交易日的 OHLCV 数据，
        包含 trade_date 和 instrument_id 列用于分组和排序。
        """
        ...

    def get_fundamental_snapshot(
        self,
        instrument_ids: Sequence[InstrumentId],
        as_of_date: date,
    ) -> pl.DataFrame:
        """
        获取指定标的在 as_of_date 的基本面截面快照（PIT）。

        返回 schema: instrument_id, roe, net_margin, eps。
        无数据返回空 schema DataFrame。backtest 只委托注入的 fn，
        不含 PIT 查询/因子计算业务逻辑（由 application 层闭包提供）。
        """
        ...

    def get_classification_snapshot(
        self,
        instrument_ids: Sequence[InstrumentId],
        as_of_date: date,
    ) -> pl.DataFrame:
        """
        获取指定标的在 as_of_date 的行业分类截面快照（PIT）。

        返回 schema: instrument_id, sector_id。
        无数据返回空 schema DataFrame。backtest 只委托注入的 fn，
        PIT 行业查询（industry_mapping）由 application 层闭包提供。
        sector_id 供 stock_sector_rotation 结构列校验与因子中性化使用。
        """
        ...


@runtime_checkable
class ExecutionCalendarFeed(Protocol):
    """Attested open sessions may extend beyond the priced execution window."""

    def execution_calendar(self) -> tuple[str, ...]:
        """Return ordered open sessions from the bound input calendar."""
        ...


# ---------------------------------------------------------------------------
# Shared helper
# ---------------------------------------------------------------------------


def _opt_float(value: object) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


def _extract_day_snapshots(
    day_df: pl.DataFrame,
    date: str,
    benchmark_id: InstrumentId | None,
) -> tuple[dict[InstrumentId, _MarketSnapshot], float | None]:
    """Build MarketSnapshot mapping column-wise without allocating per-row dicts."""
    n = day_df.height
    if n == 0 or "instrument_id" not in day_df.columns or "close" not in day_df.columns:
        return {}, None

    cols = set(day_df.columns)
    iids = day_df["instrument_id"].to_list()
    closes = day_df["close"].to_list()
    opens = day_df["open"].to_list() if "open" in cols else closes
    highs = day_df["high"].to_list() if "high" in cols else closes
    lows = day_df["low"].to_list() if "low" in cols else closes
    prev_closes = day_df["prev_close"].to_list() if "prev_close" in cols else closes
    volumes = day_df["volume"].to_list() if "volume" in cols else [0.0] * n
    amounts = day_df["amount"].to_list() if "amount" in cols else [None] * n
    exec_gaps = (
        day_df["execution_gap"].to_list() if "execution_gap" in cols else [None] * n
    )
    suspended = (
        day_df["is_suspended"].to_list() if "is_suspended" in cols else [False] * n
    )
    lim_ups = day_df["limit_up"].to_list() if "limit_up" in cols else [None] * n
    lim_downs = day_df["limit_down"].to_list() if "limit_down" in cols else [None] * n
    avg_vols = (
        day_df["avg_volume_20d"].to_list() if "avg_volume_20d" in cols else [None] * n
    )
    vwaps = day_df["vwap"].to_list() if "vwap" in cols else [None] * n
    vols_20 = (
        day_df["volatility_20d"].to_list() if "volatility_20d" in cols else [None] * n
    )
    advs_20 = day_df["adv_20d"].to_list() if "adv_20d" in cols else [None] * n
    one_words = (
        day_df["is_one_word_limit"].to_list()
        if "is_one_word_limit" in cols
        else [False] * n
    )
    pre_closes = day_df["pre_close"].to_list() if "pre_close" in cols else [None] * n

    bars: dict[InstrumentId, _MarketSnapshot] = {}
    benchmark_close: float | None = None
    for idx in range(n):
        iid_raw = iids[idx]
        if iid_raw is None:
            continue
        iid = InstrumentId(int(iid_raw))
        close_val = float(closes[idx])
        if benchmark_id is not None and iid == benchmark_id:
            benchmark_close = close_val
            continue
        vol_opt = _opt_float(volumes[idx])
        vol_val = vol_opt if vol_opt is not None else 0.0
        amt_opt = _opt_float(amounts[idx])
        amt_val = amt_opt if amt_opt is not None else close_val * vol_val
        open_opt = _opt_float(opens[idx])
        high_opt = _opt_float(highs[idx])
        low_opt = _opt_float(lows[idx])
        prev_opt = _opt_float(prev_closes[idx])
        bars[iid] = _MarketSnapshot(
            trade_date=date,
            instrument_id=iid,
            open=open_opt if open_opt is not None else close_val,
            high=high_opt if high_opt is not None else close_val,
            low=low_opt if low_opt is not None else close_val,
            close=close_val,
            prev_close=prev_opt if prev_opt is not None else close_val,
            volume=vol_val,
            amount=amt_val,
            execution_gap=exec_gaps[idx],
            is_suspended=bool(suspended[idx]),
            limit_up=_opt_float(lim_ups[idx]),
            limit_down=_opt_float(lim_downs[idx]),
            avg_volume_20d=_opt_float(avg_vols[idx]),
            vwap=_opt_float(vwaps[idx]),
            volatility_20d=_opt_float(vols_20[idx]),
            adv_20d=_opt_float(advs_20[idx]),
            is_one_word_limit=bool(one_words[idx]),
            sizing_reference=_sizing_reference(pre_closes[idx], date),
        )
    return bars, benchmark_close


def row_to_snapshot(
    date: str,
    iid: InstrumentId,
    row: Mapping[str, object],
) -> _MarketSnapshot:
    """Convert one bar dict row into a MarketSnapshot with microstructure fields."""
    close_opt = _opt_float(row.get("close"))
    close_val = close_opt if close_opt is not None else 0.0
    vol_opt = _opt_float(row.get("volume"))
    vol_val = vol_opt if vol_opt is not None else 0.0
    amt_opt = _opt_float(row.get("amount"))
    amt_val = amt_opt if amt_opt is not None else close_val * vol_val
    open_opt = _opt_float(row.get("open"))
    high_opt = _opt_float(row.get("high"))
    low_opt = _opt_float(row.get("low"))
    prev_opt = _opt_float(row.get("prev_close"))
    raw_gap = row.get("execution_gap")
    return _MarketSnapshot(
        trade_date=date,
        instrument_id=iid,
        open=open_opt if open_opt is not None else close_val,
        high=high_opt if high_opt is not None else close_val,
        low=low_opt if low_opt is not None else close_val,
        close=close_val,
        prev_close=prev_opt if prev_opt is not None else close_val,
        volume=vol_val,
        amount=amt_val,
        execution_gap=str(raw_gap) if raw_gap is not None else None,
        is_suspended=bool(row.get("is_suspended", False)),
        limit_up=_opt_float(row.get("limit_up")),
        limit_down=_opt_float(row.get("limit_down")),
        avg_volume_20d=_opt_float(row.get("avg_volume_20d")),
        vwap=_opt_float(row.get("vwap")),
        volatility_20d=_opt_float(row.get("volatility_20d")),
        adv_20d=_opt_float(row.get("adv_20d")),
        is_one_word_limit=bool(row.get("is_one_word_limit", False)),
        sizing_reference=_sizing_reference(row.get("pre_close"), date),
    )


_row_to_snapshot = row_to_snapshot


def _sizing_reference(pre_close: object, known_on: str) -> SizingReference | None:
    """把交易所参考昨收转成事前参考价；数值是否可用由 MarketSnapshot 判定。"""
    if isinstance(pre_close, bool) or not isinstance(pre_close, (int, float)):
        return None
    return SizingReference(price=float(pre_close), known_on=known_on)


def _source_snapshot_sets_by_instrument(
    df: pl.DataFrame,
    *,
    exclude_instrument_id: InstrumentId | None = None,
) -> dict[InstrumentId, set[str]]:
    """Collect exact source snapshot IDs from a bars DataFrame."""
    if df.is_empty() or _SOURCE_SNAPSHOT_ID_COLUMN not in df.columns:
        return {}

    snapshot_sets: dict[InstrumentId, set[str]] = {}
    source_columns = [
        column
        for column in df.columns
        if column == _SOURCE_SNAPSHOT_ID_COLUMN
        or column.endswith("_source_snapshot_id")
    ]
    for row in df.select(["instrument_id", *source_columns]).iter_rows(named=True):
        iid_raw = row.get("instrument_id")
        if iid_raw is None:
            continue
        iid = InstrumentId(int(iid_raw))
        if exclude_instrument_id is not None and iid == exclude_instrument_id:
            continue

        for column in source_columns:
            snapshot_raw = row.get(column)
            if snapshot_raw is not None and (snapshot_id := str(snapshot_raw).strip()):
                snapshot_sets.setdefault(iid, set()).add(snapshot_id)
    return snapshot_sets


def _aggregate_source_snapshot_ids_by_instrument(
    df: pl.DataFrame,
    *,
    exclude_instrument_id: InstrumentId | None = None,
) -> dict[InstrumentId, str]:
    """Return one stable snapshot ID per instrument from exact source IDs."""
    result: dict[InstrumentId, str] = {}
    snapshot_sets = _source_snapshot_sets_by_instrument(
        df,
        exclude_instrument_id=exclude_instrument_id,
    )
    for iid, snapshot_ids in snapshot_sets.items():
        aggregate = aggregate_source_snapshot_id(snapshot_ids)
        if aggregate is not None:
            result[iid] = aggregate
    return result


def validate_quote_prices(frame: pl.DataFrame) -> None:
    """Reject non-positive or non-finite quotes in execution and real warmup."""
    bad = frame.filter(
        pl.any_horizontal(
            [
                pl.col(column).is_null()
                | ~pl.col(column).is_finite()
                | (pl.col(column) <= 0)
                for column in QUOTE_PRICE_COLUMNS
            ]
        )
    )
    if not bad.is_empty():
        raise ValueError(
            "invalid OHLC: "
            + str(bad.select("instrument_id", "trade_date").head(10).to_dicts())
        )


def _validate_input_rows(
    frame: pl.DataFrame,
    expected_frame: pl.DataFrame,
    *,
    optional_index: InstrumentId | None = None,
) -> None:
    """Check required actual quotes without inventing missing trading prices."""
    if frame.is_empty():
        if (
            optional_index is not None
            and not expected_frame.is_empty()
            and expected_frame["instrument_id"].eq(int(optional_index)).all()
        ):
            return
        raise ValueError(f"missing backtest inputs: {expected_frame.head(10).rows()}")
    actual = frame.with_columns(pl.col("trade_date").cast(pl.String))
    missing = expected_frame.join(
        actual.select("instrument_id", "trade_date"),
        on=["instrument_id", "trade_date"],
        how="anti",
    )
    if optional_index is not None:
        missing = missing.filter(pl.col("instrument_id") != int(optional_index))
    if not missing.is_empty():
        raise ValueError(
            f"missing backtest member/date inputs ({missing.height}): "
            + f"{missing.head(10).to_dicts()}"
        )
    if actual.select("instrument_id", "trade_date").is_duplicated().any():
        raise ValueError("duplicate backtest member/date inputs")
    relevant = actual.join(
        expected_frame, on=["instrument_id", "trade_date"], how="inner"
    )
    observed_gap = (
        pl.col("execution_gap") if "execution_gap" in relevant.columns else pl.lit(None)
    )
    allowed_gap = (
        pl.col("allowed_gap") if "allowed_gap" in relevant.columns else pl.lit(None)
    )
    if relevant.select((~observed_gap.eq_missing(allowed_gap)).any()).item():
        raise ValueError(
            "required backtest inputs have an unresolved execution conflict"
        )
    validate_quote_prices(relevant)
    if (
        _SOURCE_SNAPSHOT_ID_COLUMN not in relevant.columns
        or relevant[_SOURCE_SNAPSHOT_ID_COLUMN]
        .cast(pl.String)
        .str.strip_chars()
        .fill_null("")
        .eq("")
        .any()
    ):
        raise ValueError(
            "source snapshot lineage is incomplete for required backtest inputs"
        )


# ---------------------------------------------------------------------------
# ProviderBackedDataFeed
# ---------------------------------------------------------------------------


class ProviderBackedDataFeed:
    """
    DataFeed backed by consumer-owned ``BacktestMarketPort``.

    通过 ``BacktestMarketPort.get_bars()`` 加载全量行情数据，
    通过 ``BacktestMarketPort.get_schedule()`` 获取交易日历。

    构造参数由外层适配与编排层注入。
    """

    def __init__(
        self,
        provider: BacktestMarketPort,
        *,
        tickers: tuple[str, ...],
        start_date: str,
        end_date: str,
        id_map: dict[str, InstrumentId],
        benchmark_id: InstrumentId | None = None,
        snapshot_providers: SnapshotProviders | None = None,
    ) -> None:
        self._consumed_inputs: dict[tuple[int, str, str], InputRef] = {}
        self._bound_uses: dict[InstrumentId, dict[str, int]] = {}
        self._bound_ranges: dict[InstrumentId, tuple[str, str]] = {}
        self._provider = provider
        self._tickers = tickers
        self._start_date = start_date
        self._end_date = end_date
        self._id_map = id_map
        self._benchmark_id = benchmark_id
        self._snapshots = snapshot_providers or SnapshotProviders()
        self._requirements = self._snapshots.requirements
        self._published = (
            provider
            if isinstance(provider, _PublishedBars) and self._snapshots.market is None
            else None
        )
        self._version = (
            self._published.data_version_id if self._published is not None else None
        )
        if self._version is not None and not fullmatch(r"[0-9a-f]{64}", self._version):
            raise ValueError("invalid bound publication identity")
        participation = self._snapshots.participation
        self.participation = participation.lazy() if participation is not None else None
        self._history_gaps = (
            self.participation.filter(
                pl.col("execution_gap").is_in(
                    [
                        "missing_quote",
                        "invalid_quote",
                        "missing_quote_factor",
                        "unverified_corporate_action",
                    ]
                )
            )
            .select("instrument_id", "trade_date", "execution_gap")
            .collect()
            if self.participation is not None
            and "execution_gap" in self.participation.collect_schema()
            else None
        )
        self._factor_counts: dict[str, tuple[int, int]] = {}
        self._factor_exclusions: list[tuple[str, int, str]] = []
        self.restored_benchmark_closes = self._snapshots.restored_benchmark_closes
        self._benchmark_ticker = (
            self._requirements.benchmark_ticker if self._requirements else None
        ) or self._snapshots.report_only_benchmark_ticker
        self._require_source_snapshot_lineage = (
            self._snapshots.require_source_snapshot_lineage
        )
        # Lazy-loaded caches
        self._bars_df: pl.DataFrame | None = None
        self._bars_by_date: dict[str, pl.DataFrame] | None = None
        self._bars_month: str | None = None
        self._execution: pl.LazyFrame | None = None
        if self._snapshots.monthly_execution:
            if (
                self._published is None
                or self._version is None
                or self._requirements is None
            ):
                raise ValueError("monthly execution requires a bound publication")
            self._execution = self._ensure_prev_close(
                self._published.published_execution_view(
                    self._benchmark_ticker, self._requirements.start_date
                )
            )
        self._trading_days_cache: list[str] | None = None
        self._source_snapshot_ids_cache: dict[InstrumentId, str] | None = None

    def disputed_cash_records(self, day: str) -> set[tuple[InstrumentId, str]]:
        """Return past registrations whose cash terms became disputed today."""
        return self._snapshots.disputed_cash_records.get(day, set())

    def incomplete_history(
        self, history: pl.DataFrame, cutoff: str, candidates: list[InstrumentId]
    ) -> dict[int, str]:
        """Explain each excluded window using only sessions preceding the cutoff."""
        unavailable: dict[int, str] = (
            dict.fromkeys(
                set(candidates).difference(history["instrument_id"].unique()),
                "回看窗口缺报价",
            )
            if self.rank_available
            else {}
        )
        if self._history_gaps is None:
            return unavailable
        windows = history.group_by("instrument_id").agg(
            pl.col("trade_date").min().cast(pl.String).alias("first")
        )
        affected = (
            self._history_gaps.filter(pl.col("trade_date") < cutoff)
            .join(windows, on="instrument_id", how="inner")
            .filter(pl.col("trade_date") >= pl.col("first"))
            .group_by("instrument_id")
            .agg(
                (pl.col("execution_gap") == "unverified_corporate_action")
                .any()
                .alias("action")
            )
        )
        return unavailable | {
            iid: "回看窗口公司行为未核实" if action else "回看窗口缺报价"
            for iid, action in affected.iter_rows()
        }

    @property
    def records_input_refs(self) -> bool:
        """Whether actual feed reads already cover the engine's close fingerprints."""
        return self._requirements is not None

    @property
    def report_only_benchmark(self) -> str | None:
        """Only an attested ordinary strategy can run across a comparison-index gap."""
        if self._requirements is not None and self._requirements.report_only_benchmark:
            return self._requirements.benchmark_ticker
        return self._snapshots.report_only_benchmark_ticker

    @property
    def rank_available(self) -> bool:
        """Whether this run admits a partial decision cross-section."""
        return self._requirements is not None and self._requirements.rank_available

    def record_factor_coverage(
        self,
        day: str,
        signals: pl.DataFrame,
        factor_names: dict[str, str],
        incomplete: dict[int, str],
    ) -> None:
        """Record the observed decision cross-section before selection."""
        missing = signals.filter(pl.col("signal_value").is_null())
        self._factor_counts[day] = (signals.height, signals.height - missing.height)
        for row in missing.iter_rows(named=True):
            names = [name for col, name in factor_names.items() if row[col] is None]
            self._factor_exclusions.append(
                (
                    day,
                    row["instrument_id"],
                    incomplete.get(row["instrument_id"], ", ".join(names)),
                )
            )

    def decision_participation(self, rows: pl.LazyFrame) -> pl.LazyFrame:
        """Attach decision evidence once, when writing the run's participation file."""
        if not self._factor_counts:
            return rows
        counts = pl.DataFrame(
            [
                (day, original, available)
                for day, (original, available) in self._factor_counts.items()
            ],
            schema={
                "trade_date": pl.String,
                "factor_candidates": pl.Int64,
                "factor_available": pl.Int64,
            },
            orient="row",
        )
        exclusions = pl.DataFrame(
            self._factor_exclusions,
            schema={
                "trade_date": pl.String,
                "instrument_id": pl.Int64,
                "missing_factors": pl.String,
            },
            orient="row",
        )
        keys = ["trade_date", "instrument_id"]
        # Participation is unique per member/session at preparation. Keep validation
        # on the small decision table so the full market can stream into Parquet.
        if exclusions.select(keys).is_duplicated().any():
            raise ValueError("duplicate factor exclusion for member and session")
        return rows.join(
            counts.lazy(), on="trade_date", how="left", maintain_order="left"
        ).join(exclusions.lazy(), on=keys, how="left", maintain_order="left")

    def _load_bars(self) -> pl.DataFrame:
        """Lazy-load all bar data via DataProvider.get_bars()."""
        if self._bars_df is not None:
            return self._bars_df

        query = BarQuery(
            instruments=list(self._tickers),
            start=self._start_date,
            end=self._end_date,
            with_execution_state=self._requirements is not None,
        )
        result = self._provider.get_bars(query)
        if self._snapshots.market is not None:
            result = self._snapshots.market(result)
        if self._benchmark_ticker is not None:
            benchmark = self._provider.get_bars(
                BarQuery(
                    instruments=(self._benchmark_ticker,),
                    start=self._requirements.start_date
                    if self._requirements
                    else self._start_date,
                    end=self._end_date,
                    dataset_id="index_daily",
                )
            )
            result = pl.concat([result, benchmark], how="diagonal_relaxed")
        self._bars_df = self._ensure_prev_close(result)
        if not self._bars_df.is_empty() and "trade_date" in self._bars_df.columns:
            partitioned = self._bars_df.with_columns(
                pl.col("trade_date").cast(pl.String).alias("__ditto_dt")
            ).partition_by("__ditto_dt", as_dict=True, include_key=False)
            self._bars_by_date = {str(k[0]): v for k, v in partitioned.items()}
        else:
            self._bars_by_date = {}
        self._validate_required_source_snapshot_lineage(self._bars_df)
        return self._bars_df

    def _required_quote_rows(self, participation: pl.LazyFrame) -> pl.LazyFrame:
        required = pl.col("requires_quote")
        if self.rank_available and "execution_gap" in participation.collect_schema():
            required &= pl.col("execution_gap").is_null() | (
                pl.col("execution_gap") == "unverified_price_limit"
            )
        start = (
            self._requirements.start_date if self._requirements else self._start_date
        )
        return participation.filter(
            required,
            pl.col("trade_date").is_between(pl.lit(start), pl.lit(self._end_date)),
        )

    def validate_inputs(self, *, require_complete_benchmark: bool = False) -> None:
        """Reject missing members/dates before the first order or return."""
        requirements = self._requirements
        if requirements is None:
            return
        days = self.trading_days()
        run_days = [
            day for day in days if requirements.start_date <= day <= self._end_date
        ]
        if not run_days:
            raise ValueError("backtest interval contains no trading days")
        cutoff = (
            date.fromisoformat(run_days[0])
            - timedelta(days=requirements.knowledge_lag_days)
        ).isoformat()
        prior = [day for day in days if day < cutoff]
        if len(prior) < requirements.warmup_days:
            raise ValueError(
                f"insufficient warmup calendar before {cutoff}: {len(prior)} < "
                + f"{requirements.warmup_days}"
            )
        required_days = (
            prior[-requirements.warmup_days :] + run_days
            if requirements.warmup_days
            else run_days
        )
        if self.participation is None:
            expected = (
                pl.Series("instrument_id", list(self._id_map.values()), dtype=pl.Int64)
                .to_frame()
                .join(
                    pl.Series("trade_date", required_days, dtype=pl.String).to_frame(),
                    how="cross",
                )
            )
        else:
            required = self._required_quote_rows(self.participation)
            expected = required.select(
                pl.col("instrument_id").cast(pl.Int64),
                pl.col("trade_date").cast(pl.String),
                (
                    pl.col("execution_gap")
                    if self.rank_available
                    and "execution_gap" in required.collect_schema()
                    else pl.lit(None, dtype=pl.String)
                ).alias("allowed_gap"),
            )
        expected = expected.lazy()
        if self._benchmark_id is not None:
            benchmark = pl.DataFrame({"trade_date": run_days}).select(
                pl.lit(int(self._benchmark_id), dtype=pl.Int64).alias("instrument_id"),
                "trade_date",
            )
            expected = pl.concat([expected, benchmark.lazy()], how="diagonal")
        optional_index = (
            self._benchmark_id
            if self.report_only_benchmark and not require_complete_benchmark
            else None
        )
        self._validate_market_window(expected, optional_index=optional_index)
        initial_ids = list(self._id_map.values())
        if self.participation is not None:
            # A mature listing with missing observations must not evade history
            # validation merely because the market pass labels it "warmup".
            listed_for_warmup = (
                self.participation.filter(
                    pl.col("requires_quote") & (pl.col("trade_date") < cutoff)
                )
                .group_by("instrument_id")
                .len()
                .filter(pl.col("len") >= requirements.warmup_days)
                .select("instrument_id")
                .collect()["instrument_id"]
                .to_list()
            )
            initial_ids = [
                InstrumentId(int(iid))
                for iid in self.participation.filter(
                    (pl.col("trade_date") == run_days[0])
                    & (
                        (pl.col("status") == "eligible")
                        | (
                            (pl.col("status") == "warmup")
                            & pl.lit(not requirements.rank_available)
                            & pl.col("instrument_id").is_in(listed_for_warmup)
                        )
                    )
                )
                .select("instrument_id")
                .collect()["instrument_id"]
                .to_list()
            ]
        if initial_ids:
            self.get_history(initial_ids, cutoff, requirements.warmup_days)

    def _month_bars(self, day: str) -> pl.DataFrame:
        """Keep only the current execution month decoded for long bound runs."""
        view = self._execution
        if view is None:
            raise ValueError("monthly execution requires a fixed execution view")
        first = date.fromisoformat(day).replace(day=1)
        after = (first + timedelta(days=32)).replace(day=1)
        if self._bars_month != first.isoformat() or self._bars_df is None:
            self._bars_df = (
                view.filter(
                    pl.col("trade_date")
                    .cast(pl.Date)
                    .is_between(first, after, closed="left")
                )
                .sort("instrument_id", "trade_date")
                .collect()
            )
            self._bars_month = first.isoformat()
        return self._bars_df

    def _validate_market_window(
        self, expected: pl.LazyFrame, *, optional_index: InstrumentId | None = None
    ) -> None:
        view = self._execution
        if view is None:
            _validate_input_rows(
                self._load_bars(), expected.collect(), optional_index=optional_index
            )
            return
        self._validate_required_source_snapshot_lineage(view)
        month = date.fromisoformat(self._start_date).replace(day=1)
        end = date.fromisoformat(self._end_date)
        observed = False
        while month <= end:
            after = (month + timedelta(days=32)).replace(day=1)
            wanted = expected.filter(
                pl.col("trade_date").is_between(
                    pl.lit(month.isoformat()), pl.lit(after.isoformat()), closed="left"
                )
            ).collect()
            frame = self._month_bars(month.isoformat())
            observed |= not frame.is_empty()
            if not frame.is_empty() or not wanted.is_empty():
                _validate_input_rows(frame, wanted, optional_index=optional_index)
            month = after
        if not observed:
            raise ValueError("missing backtest inputs: []")

    def _validate_required_source_snapshot_lineage(
        self, df: pl.DataFrame | pl.LazyFrame
    ) -> None:
        """Fail closed when a research/context-bound run has incomplete bar lineage."""
        if not self._require_source_snapshot_lineage:
            return
        expected = {
            iid
            for ticker, iid in self._id_map.items()
            if ticker in self._tickers and iid != self._benchmark_id
        }
        if self.participation is not None:
            expected &= set(
                self._required_quote_rows(self.participation)
                .select("instrument_id")
                .unique()
                .collect()["instrument_id"]
            )
        if _SOURCE_SNAPSHOT_ID_COLUMN not in df.collect_schema():
            missing = sorted(int(item) for item in expected)
        else:
            relevant = (
                df.lazy()
                .filter(pl.col("instrument_id").is_in([int(item) for item in expected]))
                .group_by("instrument_id")
                .agg(
                    (
                        pl.col(_SOURCE_SNAPSHOT_ID_COLUMN).is_null()
                        | (
                            pl.col(_SOURCE_SNAPSHOT_ID_COLUMN)
                            .cast(pl.String)
                            .str.strip_chars()
                            == ""
                        )
                    )
                    .any()
                    .alias("invalid")
                )
                .collect(engine="streaming")
            )
            observed = set(relevant["instrument_id"])
            unresolved = set(relevant.filter("invalid")["instrument_id"])
            missing = sorted(int(item) for item in (expected - observed) | unresolved)
        if missing:
            rendered = ", ".join(str(item) for item in missing)
            raise ValueError(
                "source snapshot lineage is incomplete for instruments: " + rendered
            )

    @staticmethod
    @overload
    def _ensure_prev_close(df: pl.DataFrame) -> pl.DataFrame: ...

    @staticmethod
    @overload
    def _ensure_prev_close(df: pl.LazyFrame) -> pl.LazyFrame: ...

    @staticmethod
    def _ensure_prev_close(
        df: pl.DataFrame | pl.LazyFrame,
    ) -> pl.DataFrame | pl.LazyFrame:
        """
        若数据不含 prev_close，则通过 shift(1) 按标的计算。

        首日（每个 instrument_id 的第一行）无历史 close，
        fill_null(close) 用当日 close 填充，即 prev_close == close。
        """
        columns = df.collect_schema()
        if (isinstance(df, pl.DataFrame) and df.is_empty()) or "prev_close" in columns:
            return df
        if "pre_close" in columns:
            return df.with_columns(pl.col("pre_close").alias("prev_close"))
        return df.sort(["instrument_id", "trade_date"]).with_columns(
            pl.col("close")
            .shift(1)
            .over("instrument_id")
            .fill_null(pl.col("close"))
            .alias("prev_close"),
        )

    # -- public interface --------------------------------------------------

    def trading_days(self) -> list[str]:
        """Return sorted trading days from DataProvider.get_schedule()."""
        if self._trading_days_cache is not None:
            return self._trading_days_cache

        schedule = self._provider.get_schedule(self._start_date, self._end_date)
        if "trade_date" in schedule.columns:
            self._trading_days_cache = sorted(
                schedule["trade_date"].cast(pl.String).to_list()
            )
        else:
            self._trading_days_cache = []
        return self._trading_days_cache

    def execution_calendar(self) -> tuple[str, ...]:
        """Read through the verified calendar horizon without fetching future bars."""
        end = self._snapshots.execution_calendar_end
        if end is None:
            return tuple(self.trading_days())
        schedule = self._provider.get_schedule(self._start_date, end)
        return tuple(sorted(schedule["trade_date"].cast(pl.String).to_list()))

    def get_slice(self, date: str) -> Slice:
        """Build Slice for the given date from pre-indexed bar data."""
        if self._execution is not None:
            df = self._month_bars(date)
            day_df = df.filter(pl.col("trade_date").cast(pl.String) == date)
        else:
            df = self._load_bars()
            if self._bars_by_date is not None:
                day_df = self._bars_by_date.get(date, df.clear())
            else:
                day_df = df.filter(pl.col("trade_date").cast(pl.String) == date)
        date_obj = datetime.strptime(date, "%Y-%m-%d")
        step_time = date_obj.replace(
            hour=15,
            minute=0,
            second=0,
            tzinfo=UTC,
        )

        eligible_ids = None
        unavailable_marks: dict[InstrumentId, str] = {}
        if self.participation is not None:
            daily = self.participation.filter(pl.col("trade_date") == date).collect()
            if "execution_gap" in daily.columns:
                unavailable_marks = dict(
                    daily.filter(pl.col("execution_gap") != "unverified_price_limit")
                    .select("instrument_id", "execution_gap")
                    .iter_rows()
                )
            selected = (
                pl.col("factor_candidate")
                if self._requirements
                and self._requirements.rank_available
                and "factor_candidate" in daily.columns
                else pl.col("status") == "eligible"
            )
            eligible_ids = frozenset(
                InstrumentId(int(iid))
                for iid in daily.filter(selected)["instrument_id"]
            )
            quote_ids = daily.filter(pl.col("execution_available"))[
                "instrument_id"
            ].to_list()
            if self._benchmark_id is not None:
                quote_ids.append(int(self._benchmark_id))
            day_df = day_df.filter(pl.col("instrument_id").is_in(quote_ids))
        self._record_consumed_inputs(day_df, kind="execution", cutoff=date)
        day_source_snapshot_ids = _aggregate_source_snapshot_ids_by_instrument(
            day_df,
            exclude_instrument_id=self._benchmark_id,
        )

        bars, benchmark_close = _extract_day_snapshots(day_df, date, self._benchmark_id)

        return Slice(
            trade_date=date,
            step_time=step_time,
            bars=bars,
            eligible_ids=eligible_ids,
            unavailable_marks=unavailable_marks,
            benchmark_close=benchmark_close,
            source_snapshot_ids={
                iid: day_source_snapshot_ids[iid]
                for iid in bars
                if iid in day_source_snapshot_ids
            },
        )

    def source_snapshot_ids(self) -> dict[InstrumentId, str]:
        """Return stable source snapshot IDs exposed by the provider, if any."""
        if self._source_snapshot_ids_cache is not None:
            return self._source_snapshot_ids_cache

        if self._execution is None:
            self._source_snapshot_ids_cache = (
                _aggregate_source_snapshot_ids_by_instrument(
                    self._load_bars(), exclude_instrument_id=self._benchmark_id
                )
            )
        else:
            sources: dict[InstrumentId, set[str]] = {}
            month = date.fromisoformat(self._start_date).replace(day=1)
            end = date.fromisoformat(self._end_date)
            while month <= end:
                for iid, ids in _source_snapshot_sets_by_instrument(
                    self._month_bars(month.isoformat()),
                    exclude_instrument_id=self._benchmark_id,
                ).items():
                    sources.setdefault(iid, set()).update(ids)
                month = (month + timedelta(days=32)).replace(day=1)
            self._source_snapshot_ids_cache = {
                iid: aggregate
                for iid, ids in sources.items()
                if (aggregate := aggregate_source_snapshot_id(ids)) is not None
            }
        return self._source_snapshot_ids_cache

    def get_history(
        self,
        instrument_ids: list[InstrumentId],
        as_of_date: str,
        lookback_days: int,
    ) -> pl.DataFrame:
        """
        获取指定标的历史行情窗口。

        从预加载的 _bars_df 中过滤:
        - instrument_id IN (instrument_ids)
        - trade_date < as_of_date
        - 按 trade_date desc 限制 lookback_days 行
        返回按 (instrument_id, trade_date) 排序的 DataFrame。
        """
        if self._requirements is not None and lookback_days > 0:
            requested = set(instrument_ids)
            query = BarQuery(
                instruments=tuple(
                    t for t, iid in self._id_map.items() if iid in requested
                ),
                start=self._start_date,
                end=(date.fromisoformat(as_of_date) - timedelta(days=1)).isoformat(),
                adj="qfq",
                asof=as_of_date,
            )
            df = (
                self._published.recent_bars(query, lookback_days)
                if self._published is not None and self._version is not None
                else self._provider.get_bars(query)
            )
            if not df.is_empty():
                if "knowledge_date" not in df.columns:
                    raise ValueError("missing history knowledge_date")
                df = df.filter(
                    pl.col("knowledge_date").cast(pl.Date)
                    <= date.fromisoformat(as_of_date)
                )
        else:
            df = self._load_bars().with_columns(pl.col("^close$").name.prefix("raw_"))
        if (
            self._requirements is not None
            and df.is_empty()
            and lookback_days > 0
            and not self.rank_available
        ):
            raise ValueError(
                f"missing visible history before {as_of_date}: {instrument_ids}"
            )
        if df.is_empty() or lookback_days <= 0:
            return df.clear()

        iid_values = [int(iid) for iid in instrument_ids]
        cutoff = date.fromisoformat(as_of_date)
        filtered = df.filter(
            (pl.col("instrument_id").is_in(iid_values))
            # PIT: strict < 排除当日数据，防止未来数据泄露到因子回看窗口
            & (pl.col("trade_date").cast(pl.Date) < cutoff),
        )

        # 按 instrument_id 分组，每组取最近 lookback_days 个交易日
        result = (
            filtered.sort(["instrument_id", "trade_date"])
            .group_by("instrument_id", maintain_order=True)
            .tail(lookback_days)
        )
        if self._requirements is not None:
            counts = dict(result.group_by("instrument_id").len().iter_rows())
            missing = {
                int(iid): counts.get(int(iid), 0)
                for iid in instrument_ids
                if counts.get(int(iid), 0) < lookback_days
            }
            if missing and not self.rank_available:
                raise ValueError(
                    f"insufficient warmup before {as_of_date}, "
                    + f"require {lookback_days}: "
                    + f"{missing}"
                )
            lineage = ["source_snapshot_id", "adjustment_source_snapshot_id"]
            if (
                not set(lineage).issubset(result.columns)
                or result.filter(
                    pl.any_horizontal(
                        pl.col(column).is_null()
                        | (pl.col(column).cast(pl.String).str.strip_chars() == "")
                        for column in lineage
                    )
                ).height
            ):
                raise ValueError("history source/adjustment lineage is incomplete")
            self._record_consumed_inputs(
                result, kind=f"qfq-history:{lookback_days}", cutoff=as_of_date
            )
            if missing:
                result = result.filter(~pl.col("instrument_id").is_in(list(missing)))
        return result

    def _record_consumed_inputs(
        self, frame: pl.DataFrame, *, kind: str, cutoff: str
    ) -> None:
        """Hash actual consumed rows, including benchmark, history and revisions."""
        if self._requirements is None or frame.is_empty() or self._snapshots.fast_mode:
            return
        if self._version is not None:
            # The verified publication owns the prices and revisions. Each bit
            # identifies an actual request cutoff, including repeat and reordered reads.
            offset = (
                date.fromisoformat(cutoff) - date.fromisoformat(self._start_date)
            ).days
            if offset < 0:
                raise ValueError("consumed cutoff predates the frozen window")
            mask = 1 << offset
            observed = frame.group_by("instrument_id").agg(
                pl.col("trade_date").min().cast(pl.String).alias("first"),
                pl.col("trade_date").max().cast(pl.String).alias("last"),
            )
            for key, first, last in observed.iter_rows():
                iid = InstrumentId(key)
                uses = self._bound_uses.setdefault(iid, {})
                uses[kind] = uses.get(kind, 0) | mask
                prior = self._bound_ranges.get(iid, (first, last))
                self._bound_ranges[iid] = (min(first, prior[0]), max(last, prior[1]))
            return
        sources = _aggregate_source_snapshot_ids_by_instrument(frame)
        for key, group in frame.partition_by("instrument_id", as_dict=True).items():
            iid = InstrumentId(int(key[0]))
            rows = group.sort("trade_date").select(sorted(group.columns))
            dates = rows["trade_date"].cast(pl.String).to_list()
            payload = backtest_json_dumps_bytes(
                [kind, cutoff, rows.to_dicts()],
                sort_keys=True,
            )
            ref = InputRef(
                instrument_id=iid,
                data_hash="sha256:" + sha256(payload).hexdigest(),
                date_range=(min(dates), max(dates)),
                source="backtest:provider:" + kind,
                source_snapshot_id=sources.get(iid, ""),
            )
            identity = (int(iid), kind, cutoff)
            previous = self._consumed_inputs.get(identity)
            if previous is not None and previous != ref:
                raise ValueError(f"input changed during backtest: {identity}")
            self._consumed_inputs[identity] = ref

    def consumed_input_refs(self) -> tuple[InputRef, ...]:
        """One manifest identity per dependency; trading universe stays separate."""
        if version := self._version:
            return tuple(
                InputRef(
                    instrument_id=iid,
                    date_range=self._bound_ranges[iid],
                    source="backtest:canonical:execution-history-benchmark",
                    source_snapshot_id="canonical:" + version,
                    data_hash="sha256:"
                    + sha256(
                        backtest_json_dumps_bytes(
                            [
                                version,
                                int(iid),
                                self._start_date,
                                self._bound_ranges[iid],
                                [
                                    (kind, format(bits, "x"))
                                    for kind, bits in sorted(uses.items())
                                ],
                            ]
                        )
                    ).hexdigest(),
                )
                for iid, uses in sorted(self._bound_uses.items())
            )
        grouped: dict[InstrumentId, list[InputRef]] = {}
        for _, ref in sorted(self._consumed_inputs.items()):
            grouped.setdefault(ref.instrument_id, []).append(ref)
        return tuple(
            InputRef(
                instrument_id=iid,
                data_hash="sha256:"
                + sha256(
                    backtest_json_dumps_bytes([ref.data_hash for ref in refs])
                ).hexdigest(),
                date_range=(
                    min(ref.date_range[0] for ref in refs),
                    max(ref.date_range[1] for ref in refs),
                ),
                source="backtest:provider:execution-history-benchmark",
                source_snapshot_id=aggregate_source_snapshot_id(
                    ref.source_snapshot_id for ref in refs
                )
                or "",
            )
            for iid, refs in sorted(grouped.items())
        )

    def get_fundamental_snapshot(
        self,
        instrument_ids: Sequence[InstrumentId],
        as_of_date: date,
    ) -> pl.DataFrame:
        """
        委托注入的 fundamental_snapshot_fn；未注入返回空 schema DataFrame.

        backtest 只做数据通道委托，PIT 查询与因子列预计算由 application 层
        注入的闭包（build_fundamental_snapshot_fn）负责。
        """
        fn = self._snapshots.fundamental
        if fn is None:
            return pl.DataFrame(schema=_EMPTY_FUNDAMENTAL_SCHEMA)
        return fn(instrument_ids, as_of_date)

    def get_classification_snapshot(
        self,
        instrument_ids: Sequence[InstrumentId],
        as_of_date: date,
    ) -> pl.DataFrame:
        """
        委托注入的 classification_snapshot_fn；未注入返回空 schema DataFrame.

        backtest 只做数据通道委托，PIT 行业查询由 application 层注入的闭包
        （build_classification_snapshot_fn）负责。
        """
        fn = self._snapshots.classification
        if fn is None:
            return pl.DataFrame(schema=_EMPTY_CLASSIFICATION_SCHEMA)
        return fn(instrument_ids, as_of_date)
