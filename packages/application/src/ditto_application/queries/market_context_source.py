"""Derive market-context facts from verified published observations."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import timedelta
from hashlib import sha256
from typing import Literal
from zoneinfo import ZoneInfo

import orjson
import polars as pl
from ditto_data.catalog.provider_payload import (
    ProviderPayloadArtifact,
    ProviderPayloadReader,
)
from ditto_data.catalog.source_snapshot import ProviderSnapshotReader
from ditto_data.models import FRED_INDICATOR_CODES
from ditto_data.query.contracts import DatasetSnapshot, PITQueryContext
from ditto_data.query.service import PITDatasetReader, PITQueryService
from ditto_data.services.canonical_data import (
    BoundPublication,
    CanonicalDataService,
    CanonicalRead,
)
from ditto_features.market_context.contracts import MarketRegimeInput

from ditto_application.canonical_market import CanonicalMarket
from ditto_application.exceptions import AppQueryError
from ditto_application.market_context_observations import (
    CONTEXT_OBSERVATION_KEYS,
    CONTEXT_OBSERVATION_SCOPE,
    normalize_context_observation,
)
from ditto_application.queries.market_context import (
    MarketContextFacts,
    MarketContextMetric,
)

__all__ = ["ProviderPayloadMarketContextSource", "PublishedMarketContextSource"]

_SHANGHAI = ZoneInfo("Asia/Shanghai")
_BENCHMARK_PREFERENCE = ("000300.SH", "000001.SH", "000985.CSI")
_SMALL_CAP_PREFERENCE = ("000852.SH", "000905.SH", "399006.SZ")
_LARGE_CAP_PREFERENCE = ("000300.SH", "000016.SH")
_PERCENT_SCALE_THRESHOLD = 2.0
_RETURN_WINDOW_OBSERVATIONS = 21
_PAIR_SIZE = 2


class _ProviderSnapshotDatasetReader(PITDatasetReader):
    def __init__(
        self,
        *,
        snapshot_reader: ProviderSnapshotReader,
        payload_reader: ProviderPayloadReader,
    ) -> None:
        self._snapshot_reader = snapshot_reader
        self._payload_reader = payload_reader

    def read_dataset(self, snapshot: DatasetSnapshot) -> pl.DataFrame:
        frames: list[pl.DataFrame] = []
        for snapshot_id in snapshot.source_snapshot_ids:
            provider_snapshot = self._snapshot_reader.get_snapshot(snapshot_id)
            if (
                provider_snapshot is None
                or provider_snapshot.snapshot_id != snapshot_id
                or provider_snapshot.dataset_id != snapshot.dataset_id
                or provider_snapshot.schema_version != snapshot.dataset_version
                or not provider_snapshot.payload_retained
                or provider_snapshot.payload_uri is None
            ):
                raise AppQueryError(
                    f"provider snapshot {snapshot_id!r} lacks exact retained payload"
                )
            artifact = ProviderPayloadArtifact(
                dataset_id=provider_snapshot.dataset_id,
                source=provider_snapshot.source,
                checksum=provider_snapshot.checksum,
                row_count=provider_snapshot.row_count,
                uri=provider_snapshot.payload_uri,
                schema_fingerprint=provider_snapshot.schema_fingerprint,
            )
            frames.append(
                normalize_context_observation(
                    provider_snapshot,
                    self._payload_reader.read_payload(artifact),
                )
            )
        if not frames:
            raise AppQueryError(
                f"dataset {snapshot.dataset_id!r} has no retained payload"
            )
        return pl.concat(frames, how="diagonal_relaxed")


def _evidence_ref(snapshot: DatasetSnapshot) -> str:
    if len(snapshot.source_snapshot_ids) == 1:
        return snapshot.source_snapshot_ids[0]
    digest = sha256(orjson.dumps(sorted(snapshot.source_snapshot_ids))).hexdigest()
    return f"snapshot-set:sha256:{digest}"


def _ticker_column(frame: pl.DataFrame) -> str | None:
    return next(
        (
            name
            for name in (
                "source_ticker",
                "index_code",
                "instrument_code",
                "instrument_id",
            )
            if name in frame.columns
        ),
        None,
    )


def _normalized_return_expr(frame: pl.DataFrame) -> pl.Expr | None:
    if "pct_chg" in frame.columns:
        return (
            pl.when(pl.col("pct_chg").cast(pl.Float64).abs() > _PERCENT_SCALE_THRESHOLD)
            .then(pl.col("pct_chg").cast(pl.Float64) / 100.0)
            .otherwise(pl.col("pct_chg").cast(pl.Float64))
        )
    if {"close", "pre_close"}.issubset(frame.columns):
        return (
            pl.col("close").cast(pl.Float64) / pl.col("pre_close").cast(pl.Float64)
            - 1.0
        )
    return None


def _breadth(frame: pl.DataFrame) -> tuple[int, int, int] | None:
    expression = _normalized_return_expr(frame)
    if expression is None or frame.is_empty():
        return None
    latest = frame.get_column("event_time").max()
    cross_section = frame.filter(pl.col("event_time") == latest).with_columns(
        expression.alias("_return")
    )
    ticker = _ticker_column(cross_section)
    if ticker is not None:
        cross_section = cross_section.unique(subset=[ticker], keep="last")
    returns = cross_section.get_column("_return").drop_nulls()
    return (
        int((returns > 0).sum()),
        int((returns < 0).sum()),
        len(returns),
    )


def _ticker_values(frame: pl.DataFrame) -> tuple[str, ...]:
    column = _ticker_column(frame)
    if column is None:
        return ("all",)
    return tuple(sorted(str(value) for value in frame[column].drop_nulls().unique()))


def _select_ticker(
    frame: pl.DataFrame,
    preference: tuple[str, ...],
) -> str | None:
    available = _ticker_values(frame)
    if available == ("all",):
        return "all"
    return next((ticker for ticker in preference if ticker in available), None)


def _close_series(frame: pl.DataFrame, ticker: str) -> pl.Series:
    selected = frame
    column = _ticker_column(frame)
    if column is not None:
        selected = frame.filter(pl.col(column).cast(pl.String) == ticker)
    return (
        selected.sort("event_time")
        .unique(subset=["event_time"], keep="last")
        .get_column("close")
        .cast(pl.Float64)
        .drop_nulls()
    )


def _return_and_volatility(
    frame: pl.DataFrame,
    preference: tuple[str, ...],
) -> tuple[float | None, float | None]:
    if "close" not in frame.columns:
        return None, None
    ticker = _select_ticker(frame, preference)
    if ticker is None:
        return None, None
    closes = _close_series(frame, ticker)
    if len(closes) < _RETURN_WINDOW_OBSERVATIONS:
        return None, None
    window = closes.tail(_RETURN_WINDOW_OBSERVATIONS)
    start = float(window[0])
    end = float(window[-1])
    if start == 0:
        return None, None
    returns = window.pct_change().drop_nulls()
    volatility = returns.std(ddof=1)
    volatility_value = (
        float(volatility) * math.sqrt(252.0)
        if isinstance(volatility, (int, float))
        else None
    )
    return (
        end / start - 1.0,
        volatility_value,
    )


def _decision_macro_frame(frame: pl.DataFrame) -> pl.DataFrame | None:
    """
    Restrict decision inputs to non-FRED macro indicators (#432/#451).

    FRED 宏观为全球参考数据，本轮只展示：不得进入策略特征/回测/Paper
    自动决策/Agent 决策输入。A股本土宏观（Tushare CN_* 系列）不受限。
    指标身份列不可判（无 indicator_code/indicator/series_id）时
    fail-closed 返回 None，不喂未标识行。
    """
    identity = next(
        (
            name
            for name in ("indicator_code", "indicator", "series_id")
            if name in frame.columns
        ),
        None,
    )
    if identity is None:
        return None
    domestic = ~pl.col(identity).is_in(FRED_INDICATOR_CODES)
    if "source" in frame.columns:
        domestic &= pl.col("source") != "fred"
    return frame.filter(domestic)


def _macro_scores(frame: pl.DataFrame) -> tuple[float | None, float | None]:
    value_column = next(
        (name for name in ("value", "actual", "close") if name in frame.columns),
        None,
    )
    if value_column is None or frame.is_empty():
        return None, None
    indicator = next(
        (
            name
            for name in ("indicator_code", "indicator", "series_id", "source_ticker")
            if name in frame.columns
        ),
        None,
    )
    trend_values: list[float] = []
    groups = (frame,) if indicator is None else frame.partition_by(indicator)
    for group in groups:
        values = (
            group.sort("event_time")
            .get_column(value_column)
            .cast(pl.Float64, strict=False)
            .drop_nulls()
            .tail(_PAIR_SIZE)
        )
        if len(values) == _PAIR_SIZE:
            scale = max(abs(float(values[0])), 1.0)
            trend_values.append(max(-1.0, min(1.0, (values[1] - values[0]) / scale)))
    trend = sum(trend_values) / len(trend_values) if trend_values else None
    surprise = None
    forecast_column = next(
        (
            name
            for name in ("forecast", "consensus", "expected")
            if name in frame.columns
        ),
        None,
    )
    if forecast_column is not None:
        latest = frame.sort("event_time").tail(1)
        actual = latest.get_column(value_column).cast(pl.Float64, strict=False)[0]
        forecast = latest.get_column(forecast_column).cast(pl.Float64, strict=False)[0]
        if actual is not None and forecast is not None:
            scale = max(abs(float(forecast)), 1.0)
            surprise = max(-1.0, min(1.0, (float(actual) - float(forecast)) / scale))
    return surprise, trend


@dataclass(frozen=True, slots=True)
class _CoreFacts:
    advancing: int | None
    declining: int | None
    universe: int | None
    benchmark_return: float | None
    small_cap_return: float | None
    large_cap_return: float | None
    volatility: float | None
    metrics: tuple[MarketContextMetric, ...]
    missing: frozenset[str]


def _breadth_facts(
    context: PITQueryContext,
    frame: pl.DataFrame | None,
) -> tuple[int | None, int | None, int | None, tuple[MarketContextMetric, ...]]:
    breadth = None if frame is None else _breadth(frame)
    if breadth is None or breadth[2] == 0:
        return None, None, None, ()
    advancing, declining, universe = breadth
    metric = MarketContextMetric(
        name="a_share_breadth",
        category="a_share",
        value=(advancing - declining) / universe,
        unit="ratio",
        trend=(
            "rising"
            if advancing > declining
            else "falling"
            if declining > advancing
            else "flat"
        ),
        freshness="fresh",
        evidence_ref=_evidence_ref(context.snapshot_for("stock_daily")),
    )
    return advancing, declining, universe, (metric,)


def _index_facts(
    context: PITQueryContext,
    frame: pl.DataFrame | None,
) -> tuple[
    float | None,
    float | None,
    float | None,
    float | None,
    tuple[MarketContextMetric, ...],
]:
    if frame is None:
        return None, None, None, None, ()
    benchmark, volatility = _return_and_volatility(frame, _BENCHMARK_PREFERENCE)
    small_cap, _ = _return_and_volatility(frame, _SMALL_CAP_PREFERENCE)
    large_cap, _ = _return_and_volatility(frame, _LARGE_CAP_PREFERENCE)
    reference = _evidence_ref(context.snapshot_for("index_daily"))
    metrics: list[MarketContextMetric] = []
    if benchmark is not None:
        metrics.append(
            MarketContextMetric(
                name="benchmark_return_20d",
                category="a_share",
                value=benchmark,
                unit="decimal_return",
                trend="rising" if benchmark > 0 else "falling",
                freshness="fresh",
                evidence_ref=reference,
            )
        )
    if volatility is not None:
        metrics.append(
            MarketContextMetric(
                name="realized_volatility_20d",
                category="a_share",
                value=volatility,
                unit="annualized_decimal",
                trend="unknown",
                freshness="fresh",
                evidence_ref=reference,
            )
        )
    return benchmark, small_cap, large_cap, volatility, tuple(metrics)


def _derive_core_facts(
    context: PITQueryContext,
    frames: dict[str, pl.DataFrame],
) -> _CoreFacts:
    advancing, declining, universe, breadth_metrics = _breadth_facts(
        context,
        frames.get("stock_daily"),
    )
    benchmark, small_cap, large_cap, volatility, index_metrics = _index_facts(
        context,
        frames.get("index_daily"),
    )
    values = {
        "advancing_count": advancing,
        "declining_count": declining,
        "universe_count": universe,
        "benchmark_return_20d": benchmark,
        "small_cap_return_20d": small_cap,
        "large_cap_return_20d": large_cap,
        "realized_volatility_20d": volatility,
    }
    return _CoreFacts(
        advancing=advancing,
        declining=declining,
        universe=universe,
        benchmark_return=benchmark,
        small_cap_return=small_cap,
        large_cap_return=large_cap,
        volatility=volatility,
        metrics=(*breadth_metrics, *index_metrics),
        missing=frozenset(name for name, value in values.items() if value is None),
    )


def _global_display_facts(
    context: PITQueryContext,
    frame: pl.DataFrame | None,
) -> tuple[MarketContextMetric, ...]:
    """
    Derive display-only latest global index observations (#435).

    全球参考展示-only（#451 裁决）：仅产出展示 metrics，不进入
    MarketRegimeInput（global_return_1d 恒为 None）。每个源代码取
    请求快照内最新观察日的 close；close 缺失不造零；发布时刻不可知，
    可见性由快照 PIT 身份保证。
    """
    if frame is None or frame.is_empty():
        return ()
    if "source_ticker" not in frame.columns or "close" not in frame.columns:
        return ()
    # PIT 载荷帧以 event_time 为观察时间轴；无 event_time 时回退 trade_date。
    time_column = "event_time" if "event_time" in frame.columns else "trade_date"
    try:
        reference = _evidence_ref(context.snapshot_for("global_index_daily"))
    except ValueError:
        return ()
    latest = frame.sort(time_column).group_by("source_ticker").last()
    metrics: list[MarketContextMetric] = []
    for row in latest.iter_rows(named=True):
        close = row.get("close")
        if close is None:
            continue
        pct_change = row.get("pct_change")
        if pct_change is None:
            trend: Literal["rising", "falling", "unknown"] = "unknown"
        elif float(pct_change) > 0:
            trend = "rising"
        elif float(pct_change) < 0:
            trend = "falling"
        else:
            trend = "unknown"
        metrics.append(
            MarketContextMetric(
                name=f"global_index_{str(row['source_ticker']).lower()}_close",
                category="global",
                value=float(close),
                unit="index_point",
                trend=trend,
                freshness="fresh",
                evidence_ref=reference,
            )
        )
    return tuple(sorted(metrics, key=lambda metric: metric.name))


def _derive_optional_facts(
    context: PITQueryContext,
    frames: dict[str, pl.DataFrame],
) -> tuple[
    float | None,
    float | None,
    float | None,
    frozenset[str],
    tuple[MarketContextMetric, ...],
]:
    # 全球指数与 FRED 宏观均为展示-only 全球参考（#432/#451 裁决），不进入
    # 决策输入：global_return_1d 恒为 None 并计入 declared_missing_inputs；
    # 宏观分数只允许非 FRED（A股本土 CN_*）指标参与。全球指数最新值仅以
    # 展示 metrics 暴露（#435）。
    macro = frames.get("macro_indicators")
    decision_macro = None if macro is None else _decision_macro_frame(macro)
    macro_surprise, macro_trend = (
        (None, None) if decision_macro is None else _macro_scores(decision_macro)
    )
    values = {
        "global_return_1d": None,
        "macro_surprise_score": macro_surprise,
        "macro_trend_score": macro_trend,
    }
    metrics = _global_display_facts(context, frames.get("global_index_daily"))
    return (
        None,
        macro_surprise,
        macro_trend,
        frozenset(name for name, value in values.items() if value is None),
        metrics,
    )


def _market_context_facts(
    context: PITQueryContext, frames: dict[str, pl.DataFrame]
) -> MarketContextFacts:
    core = _derive_core_facts(context, frames)
    (
        global_return,
        macro_surprise,
        macro_trend,
        optional_missing,
        optional_metrics,
    ) = _derive_optional_facts(context, frames)
    missing = core.missing | optional_missing
    uncertainties = tuple(
        f"{name}_not_derivable_from_requested_snapshots" for name in sorted(missing)
    )
    return MarketContextFacts(
        regime_input=MarketRegimeInput(
            as_of=context.as_of,
            knowledge_cutoff=context.knowledge_cutoff,
            publication_cutoff=context.publication_cutoff,
            source_snapshot_ids=context.source_snapshot_ids,
            advancing_count=core.advancing,
            declining_count=core.declining,
            universe_count=core.universe,
            benchmark_return_20d=core.benchmark_return,
            small_cap_return_20d=core.small_cap_return,
            large_cap_return_20d=core.large_cap_return,
            realized_volatility_20d=core.volatility,
            global_return_1d=global_return,
            macro_surprise_score=macro_surprise,
            macro_trend_score=macro_trend,
            declared_missing_inputs=tuple(sorted(missing)),
        ),
        metrics=(*core.metrics, *optional_metrics),
        data_conflicts=(),
        uncertainties=uncertainties,
    )


class PublishedMarketContextSource:
    """Bind stock quotes and the required benchmark and macro observations."""

    def __init__(self, canonical: CanonicalDataService) -> None:
        self._canonical = canonical

    def load(self, context: PITQueryContext) -> MarketContextFacts:
        """Use only the requested source observations visible at each cutoff."""
        frames: dict[str, pl.DataFrame] = {}
        references: BoundPublication | None = None
        try:
            for snapshot in context.source_snapshots:
                dataset = snapshot.dataset_id
                if dataset == "stock_daily":
                    frames[dataset] = self._stock_breadth_input(context, snapshot)
                elif dataset in CONTEXT_OBSERVATION_KEYS:
                    if references is None:
                        references = self._canonical.bind(
                            scope_key=CONTEXT_OBSERVATION_SCOPE
                        )
                    frames[dataset] = self._reference_input(
                        references, context, snapshot
                    )
        except (AppQueryError, OSError, ValueError, pl.exceptions.PolarsError) as exc:
            raise AppQueryError(
                f"market context publication failed closed: {exc}"
            ) from exc
        return _market_context_facts(context, frames)

    def _stock_breadth_input(
        self, context: PITQueryContext, snapshot: DatasetSnapshot
    ) -> pl.DataFrame:
        market = CanonicalMarket.bind(self._canonical, context.publication_cutoff)
        day = context.as_of.astimezone(_SHANGHAI).date()
        prices = market.prices(CanonicalRead(start=day - timedelta(days=14), end=day))
        clock = (
            (pl.col("trade_date").cast(pl.Datetime("us")) + pl.duration(hours=15))
            .dt.replace_time_zone(_SHANGHAI.key)
            .dt.convert_time_zone("UTC")
        )
        visible = prices.with_columns(clock.alias("event_time")).filter(
            pl.col("event_time") <= context.as_of
        )
        selected = visible.filter(
            pl.col("source_snapshot_id").is_in(snapshot.source_snapshot_ids)
        )
        if selected.is_empty():
            return selected
        latest = pl.col("event_time") == selected["event_time"].max()
        breadth_day = selected.filter(latest)
        if breadth_day.height != visible.filter(latest).height:
            raise AppQueryError("requested market breadth omits published stock quotes")
        return breadth_day

    def _reference_input(
        self,
        publication: BoundPublication,
        context: PITQueryContext,
        snapshot: DatasetSnapshot,
    ) -> pl.DataFrame:
        if not set(snapshot.source_snapshot_ids).issubset(
            publication.manifest.inputs.source_observations
        ):
            raise AppQueryError(
                f"requested {snapshot.dataset_id} observations are unpublished"
            )
        day = context.as_of.astimezone(_SHANGHAI).date()
        query = CanonicalRead(
            start=day - timedelta(days=60)
            if snapshot.dataset_id == "index_daily"
            else None,
            end=day,
        )
        keys = (CONTEXT_OBSERVATION_KEYS[snapshot.dataset_id], "event_time")
        latest = (
            self._canonical.scan_verified(publication, snapshot.dataset_id, query)
            .filter(
                pl.col("source_snapshot_id").is_in(snapshot.source_snapshot_ids)
                & (pl.col("dataset_version") == snapshot.dataset_version)
                & (pl.col("event_time") <= context.as_of)
                & (pl.col("published_at") <= context.publication_cutoff)
                & (pl.col("available_at") <= context.knowledge_cutoff)
            )
            .filter(pl.col("available_at") == pl.col("available_at").max().over(keys))
            .filter(pl.col("published_at") == pl.col("published_at").max().over(keys))
            .collect()
        )
        metric_columns = [
            name for name in ("close", "value", "pct_change") if name in latest.columns
        ]
        distinct = latest.select(*keys, *metric_columns).unique()
        if distinct.select(keys).is_duplicated().any():
            raise AppQueryError(f"tied {snapshot.dataset_id} observations disagree")
        return latest.sort("source_snapshot_id").unique(subset=keys)


class ProviderPayloadMarketContextSource:
    """Compute facts from exact provider artifacts in archived replay fixtures."""

    def __init__(
        self,
        *,
        snapshot_reader: ProviderSnapshotReader,
        payload_reader: ProviderPayloadReader,
    ) -> None:
        self._query = PITQueryService(
            _ProviderSnapshotDatasetReader(
                snapshot_reader=snapshot_reader,
                payload_reader=payload_reader,
            )
        )

    def load(self, context: PITQueryContext) -> MarketContextFacts:
        """Load every requested dataset through the common PIT filter."""
        frames: dict[str, pl.DataFrame] = {}
        for snapshot in context.source_snapshots:
            try:
                frames[snapshot.dataset_id] = self._query.query(
                    dataset_id=snapshot.dataset_id,
                    context=context,
                )
            except (OSError, ValueError, pl.exceptions.PolarsError) as error:
                message = "market context payload failed closed for "
                message += f"{snapshot.dataset_id!r}: {error}"
                raise AppQueryError(message) from error
        return _market_context_facts(context, frames)
