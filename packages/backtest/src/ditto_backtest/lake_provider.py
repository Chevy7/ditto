"""Data Layer v2 QueryClock DataProvider and InstrumentRules helpers."""

from __future__ import annotations

import hashlib
import os
from bisect import bisect_right
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from functools import cache
from math import isfinite
from pathlib import Path
from typing import Literal, Protocol, cast

import orjson
import polars as pl
from ditto_data.provider import BarQuery, InstrumentQuery
from ditto_data.services.market_status import effective_list_bound
from ditto_execution.reality.ordinary_equity import (
    CashEquityListing,
    ExecutionInputConflict,
    cash_stock_board,
    stock_execution_bounds,
    stock_rule_history,
)
from ditto_execution.reality.ordinary_etf import etf_rule_history
from ditto_execution.reality.price import round_to_tick
from ditto_execution.rules import InMemoryRuleProvider
from ditto_kernel.identity import InstrumentId
from ditto_kernel.lake_alignment import (
    EvaluationSpine,
    EventWindowSpec,
    VintageAlignSpec,
)
from ditto_kernel.microstructure import (
    DEFAULT_ETF_LIMIT_PCT,
    normalize_board,
    resolve_instrument_microstructure,
)
from ditto_kernel.query_clock import ClockPhase, QueryClock
from ditto_kernel.reference import InstrumentMasterRow, ReferenceReaderPort
from ditto_kernel.trading import (
    DEFAULT_COMMISSION_RATE,
    DEFAULT_MIN_COMMISSION,
    FeeSchedule,
    InstrumentDefinition,
    InstrumentRules,
    TradingRuleSet,
)
from ditto_portfolio.accounting.conversions import (
    ShareConversion,
    validate_share_conversions,
)
from ditto_portfolio.accounting.dividends import Distribution

from ditto_backtest.errors import BacktestError


def _etf_limit_expr(pre_close: pl.Expr, ratio: pl.Expr) -> tuple[pl.Expr, pl.Expr]:
    def half_up(scaled: pl.Expr) -> pl.Expr:
        return (((scaled * 1000.0).round(6) + 0.5).floor() / 1000.0).round(3)

    return half_up(pre_close * (1.0 + ratio)), half_up(pre_close * (1.0 - ratio))


__all__ = [
    "FULL_MARKET_UNIVERSES",
    "LakeBacktestDataProvider",
    "LakeBacktestMarketPort",
    "ShareConversionsSourceMeta",
    "assert_lake_version_usable",
    "attach_ordinary_rule_descriptions",
    "build_lake_etf_instrument_rules",
    "build_lake_instrument_rules",
    "build_lake_market_transform",
    "build_lake_mixed_instrument_rules",
    "financial_knowledge_clock",
    "load_lake_announced_halts",
    "load_lake_cash_dividends",
    "load_lake_etf_reference",
    "load_lake_etf_share_conversions",
    "load_lake_stock_status",
    "ordinary_rule_description",
    "resolve_lake_benchmark",
    "resolve_lake_roster",
]

FULL_MARKET_UNIVERSES: frozenset[str] = frozenset(
    {"csi_a_share", "all_a_shares", "full_a_share_history", "a_share_all", "etf_all"}
)

_EXCHANGE_TO_MIC: dict[str, str] = {
    "SSE": "XSHG",
    "SZSE": "XSHE",
    "BSE": "XBSE",
    "XSHG": "XSHG",
    "XSHE": "XSHE",
    "XBSE": "XBSE",
}

_ETF_CATEGORY_ALIASES: dict[str, str] = {
    "broad_index": "equity_etf",
    "broad_equity": "equity_etf",
    "equity": "equity_etf",
    "sector": "equity_etf",
    "theme": "equity_etf",
    "strategy": "equity_etf",
    "bond": "bond_etf",
    "gold": "gold_etf",
    "cross_border": "cross_border_etf",
    "money": "money_etf",
    "commodity_futures": "commodity_futures_etf",
}

_NON_CNY1_PAR_VALUE: dict[str, float] = {
    "601899": 0.1,
    "603993": 0.2,
}

_SSE_ETF_CLOSING_AUCTION_DATE = "2026-07-06"
_ONE_WORD_TOL = 1e-9


@dataclass(frozen=True, slots=True)
class ShareConversionsSourceMeta:
    """Audit source metadata for loaded ETF share conversion declarations."""

    snapshot_id: str
    checksum: str
    received_at: str
    rows: int
    source: str = "config"


type _AdjMode = Literal["none", "qfq", "hfq"]


class _LakeWatermarkLike(Protocol):
    @property
    def status(self) -> str: ...

    @property
    def lake_generation_id(self) -> int: ...

    @property
    def latest_business_date(self) -> date | None: ...


class _LakeCatalogLike(Protocol):
    @property
    def state_root(self) -> Path: ...

    def get_watermark(self, dataset_key: str) -> _LakeWatermarkLike | None: ...

    def latest_generation_id(self, dataset_key: str) -> int: ...


class LakeBacktestMarketPort(Protocol):
    """Narrow PIT market/reference reader port injected into ``ditto_backtest``."""

    @property
    def reference_store(self) -> ReferenceReaderPort:
        """Return security master and trading calendar reader."""
        ...

    @property
    def catalog_store(self) -> _LakeCatalogLike:
        """Return rebuildable data-lake catalog watermark reader."""
        ...

    def version_id(self, dataset_key: str = "eq_bar_daily") -> str:
        """Return deterministic lake generation version identifier."""
        ...

    def bars(
        self,
        *,
        asset_class: Literal["stock", "etf"] = "stock",
        clock: QueryClock,
        start: date | None = None,
        end: date | None = None,
        instrument_ids: Sequence[int] | None = None,
        adj: str = "none",
        include_quarantined: bool = False,
    ) -> pl.DataFrame:
        """Read PIT-truncated stock or ETF daily bars."""
        ...

    def calendar(
        self,
        start: date | str,
        end: date | str,
        *,
        exchange: str = "SSE",
    ) -> pl.DataFrame:
        """Return trading calendar rows in ``[start, end]``."""
        ...

    def query_aligned(
        self,
        dataset_key: str,
        *,
        spine: EvaluationSpine[pl.DataFrame],
        clock: QueryClock,
        columns: Sequence[str] | None = None,
        partition_filter: Mapping[str, str] | None = None,
        vintage_spec: VintageAlignSpec | None = None,
        event_window: EventWindowSpec[pl.Expr] | None = None,
    ) -> pl.DataFrame:
        """Align ``dataset_key`` onto ``spine`` under ``clock`` with 1:1 row parity."""
        ...

    def query_active_events(
        self,
        dataset_key: str,
        *,
        clock: QueryClock,
        start_date: date | None = None,
        end_date: date | None = None,
        instrument_ids: Sequence[int] | None = None,
        columns: Sequence[str] | None = None,
    ) -> pl.DataFrame:
        """Read PIT-visible active event rows clamped at ``clock``."""
        ...

    def resolve_implemented_dividends(
        self,
        frame: pl.DataFrame,
        *,
        clock: QueryClock,
        instrument_ids: Sequence[int] | None = None,
    ) -> pl.DataFrame:
        """Resolve PIT-visible implemented stock dividend rows."""
        ...

    def filter_implemented_etf_dividends(self, frame: pl.DataFrame) -> pl.DataFrame:
        """Filter ETF dividend rows to implemented stage events."""
        ...

    def apply_adjustment(
        self,
        frame: pl.DataFrame,
        *,
        adj: str,
        asof: date | None = None,
    ) -> pl.DataFrame:
        """Apply raw/qfq/hfq price adjustment to a lake bar frame."""
        ...

    def open_trading_dates(
        self,
        start: date | str,
        end: date | str,
        *,
        exchange: str = "SSE",
    ) -> list[date]:
        """Return sorted open trading dates in ``[start, end]``."""
        ...

    def open_trading_schedule(
        self,
        calendar: pl.DataFrame | pl.LazyFrame,
        start: str,
        end: str,
    ) -> pl.DataFrame:
        """Validate calendar completeness and return open trading sessions."""
        ...


def _parse_lake_version_id(identity: str) -> tuple[str, int] | None:
    prefix = "lake-v2:"
    if not identity.startswith(prefix):
        return None
    rest = identity.removeprefix(prefix)
    dataset_key, sep, gen_part = rest.rpartition(":gen-")
    if not sep or not dataset_key or not gen_part.isdigit():
        return None
    return dataset_key, int(gen_part)


class _AdjEnumLike(Protocol):
    @property
    def value(self) -> str: ...


def _normalize_adj(adj: str | _AdjEnumLike | None) -> _AdjMode:
    raw = adj.value if hasattr(adj, "value") and not isinstance(adj, str) else adj
    value = (str(raw) if raw else "none").lower()
    if value == "qfq":
        return "qfq"
    if value == "hfq":
        return "hfq"
    if value == "none":
        return "none"
    msg = f"unsupported adjustment mode: {adj!r}"
    raise BacktestError(msg)


def _state_root_for_lake(lake_market: LakeBacktestMarketPort) -> Path:
    """Resolve the workstation state root from ``LakeCatalogStore``."""
    root = lake_market.catalog_store.state_root
    if (root / "fixture_meta").is_dir():
        return root
    if (root.parent / "fixture_meta").is_dir():
        return root.parent
    return root


def _read_fixture_meta(
    lake_market: LakeBacktestMarketPort, name: str
) -> pl.DataFrame | None:
    """Read an optional testing-fixture metadata parquet if present."""
    path = _state_root_for_lake(lake_market) / "fixture_meta" / f"{name}.parquet"
    if not path.is_file():
        return None
    return pl.read_parquet(path)


def _coerce_optional_date(value: object) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _coerce_optional_float(value: object) -> float:
    if isinstance(value, bool):
        return 0.0
    if isinstance(value, (int, float)):
        num = float(value)
        return num if isfinite(num) else 0.0
    return 0.0


def _ensure_date_column(frame: pl.DataFrame, col: str) -> pl.DataFrame:
    if col not in frame.columns:
        return frame
    dtype = frame.schema[col]
    if dtype == pl.Date:
        return frame
    if dtype == pl.String:
        return frame.with_columns(pl.col(col).str.slice(0, 10).str.to_date())
    return frame.with_columns(pl.col(col).cast(pl.Date))


def _resolve_config_conversions_path() -> Path | None:
    candidates: list[Path] = []
    cfg_root = os.environ.get("DITTO_CONFIG_ROOT")
    if cfg_root:
        root_path = Path(cfg_root)
        candidates.append(root_path / "default" / "etf_share_conversions.json")
        candidates.append(root_path / "etf_share_conversions.json")
    here = Path(__file__).resolve()
    for parent in here.parents:
        candidate = parent / "config" / "default" / "etf_share_conversions.json"
        if candidate.is_file():
            candidates.append(candidate)
            break
    candidates.append(Path("config/default/etf_share_conversions.json"))
    for path in candidates:
        if path.is_file():
            return path
    return None


def _parse_declared_int(row: Mapping[str, object], field: str) -> int:
    raw = row.get(field)
    if raw is None or raw == "":
        return 0
    if isinstance(raw, bool):
        raise BacktestError(f"invalid {field}: {raw!r}")
    if isinstance(raw, int):
        return raw
    if isinstance(raw, float) and isfinite(raw) and raw.is_integer():
        return int(raw)
    raise BacktestError(f"invalid {field}: {raw!r}")


def _resolve_conversion_identity(
    row: Mapping[str, object],
    id_map: Mapping[str, InstrumentId],
    ticker_by_id: Mapping[int, str],
) -> tuple[InstrumentId, str] | None:
    raw_ticker = str(row.get("source_ticker") or row.get("ts_code") or "").strip()
    if raw_ticker and raw_ticker in id_map:
        return id_map[raw_ticker], raw_ticker
    raw_iid = row.get("instrument_id")
    if (
        isinstance(raw_iid, int)
        and not isinstance(raw_iid, bool)
        and raw_iid in ticker_by_id
    ):
        return InstrumentId(raw_iid), ticker_by_id[raw_iid]
    return None


def _parse_share_conversion_row(
    row: Mapping[str, object],
    *,
    clock: QueryClock,
    window: tuple[date, date],
    identity: tuple[InstrumentId, str],
    snapshot_id: str,
) -> ShareConversion | None:
    start, end = window
    iid, ticker = identity
    effective_date = _coerce_optional_date(
        row.get("effective_date") or row.get("ex_date")
    )
    announcement_date = _coerce_optional_date(
        row.get("announcement_date") or row.get("ann_date")
    )
    if (
        effective_date is None
        or announcement_date is None
        or announcement_date > clock.as_of_date
        or not (start <= effective_date <= end)
    ):
        return None
    raw_ratio = row.get("ratio")
    if raw_ratio is None:
        raw_ratio = row.get("split_ratio")
    ratio = _coerce_optional_float(raw_ratio)
    rounding_note = (
        str(row.get("rounding_note") or "").strip()
        or f"份额折算 1 折 {ratio:g} (按发行人公告比例重标定)"
    )
    try:
        return ShareConversion(
            instrument_id=iid,
            effective_date=effective_date,
            ratio=ratio,
            announcement_date=announcement_date,
            source_snapshot_id=snapshot_id,
            source_ticker=ticker,
            rounding_note=rounding_note,
            factor_drift_quanta=_parse_declared_int(row, "factor_drift_quanta"),
            odd_lot_rounding=str(row.get("odd_lot_rounding") or ""),
            odd_lot_remainder=str(row.get("odd_lot_remainder") or ""),
        )
    except ValueError as exc:
        raise BacktestError(str(exc)) from exc


def _build_share_conversions_from_rows(
    rows: Sequence[Mapping[str, object]],
    *,
    clock: QueryClock,
    start: date,
    end: date,
    id_map: Mapping[str, InstrumentId],
    snapshot_id: str,
) -> tuple[ShareConversion, ...]:
    ticker_by_id = {int(iid): ticker for ticker, iid in id_map.items()}
    conversions: list[ShareConversion] = []
    for row in rows:
        identity = _resolve_conversion_identity(row, id_map, ticker_by_id)
        if identity is None:
            continue
        parsed = _parse_share_conversion_row(
            row,
            clock=clock,
            window=(start, end),
            identity=identity,
            snapshot_id=snapshot_id,
        )
        if parsed is not None:
            conversions.append(parsed)
    try:
        return validate_share_conversions(tuple(conversions))
    except ValueError as exc:
        raise BacktestError(str(exc)) from exc


def load_lake_etf_share_conversions(
    lake_market: LakeBacktestMarketPort,
    *,
    clock: QueryClock,
    start: date,
    end: date,
    id_map: Mapping[str, InstrumentId],
) -> tuple[tuple[ShareConversion, ...], ShareConversionsSourceMeta | None]:
    """
    Load PIT-visible ETF share conversion declarations.

    When testing ``fixture_meta/`` exists under the state root, declarations
    come exclusively from ``fixture_meta/etf_share_conversions.parquet`` so
    isolated fixture scenarios control repair/filtering explicitly. Otherwise
    production declarations load from ``config/default/etf_share_conversions.json``.
    """
    meta_dir = _state_root_for_lake(lake_market) / "fixture_meta"
    if meta_dir.is_dir():
        parquet_path = meta_dir / "etf_share_conversions.parquet"
        if not parquet_path.is_file():
            return (), None
        raw_bytes = parquet_path.read_bytes()
        checksum = hashlib.sha256(raw_bytes).hexdigest()
        snapshot_id = f"config:etf_share_conversions:{checksum[:16]}"
        received_at = datetime.fromtimestamp(
            parquet_path.stat().st_mtime, tz=UTC
        ).isoformat()
        frame = pl.read_parquet(parquet_path)
        rows: list[dict[str, object]] = frame.to_dicts()
        conversions = _build_share_conversions_from_rows(
            rows,
            clock=clock,
            start=start,
            end=end,
            id_map=id_map,
            snapshot_id=snapshot_id,
        )
        return (
            conversions,
            ShareConversionsSourceMeta(
                snapshot_id=snapshot_id,
                checksum=checksum,
                received_at=received_at,
                rows=frame.height,
            ),
        )

    config_path = _resolve_config_conversions_path()
    if config_path is None:
        return (), None
    raw_bytes = config_path.read_bytes()
    checksum = hashlib.sha256(raw_bytes).hexdigest()
    snapshot_id = f"config:etf_share_conversions:{checksum[:16]}"
    received_at = datetime.fromtimestamp(
        config_path.stat().st_mtime, tz=UTC
    ).isoformat()
    payload: object = orjson.loads(raw_bytes)
    raw_entries: object = (
        cast(dict[str, object], payload).get("conversions", [])
        if isinstance(payload, dict)
        else []
    )
    entries = (
        [
            cast(dict[str, object], item)
            for item in cast(list[object], raw_entries)
            if isinstance(item, dict)
        ]
        if isinstance(raw_entries, list)
        else []
    )
    conversions = _build_share_conversions_from_rows(
        entries,
        clock=clock,
        start=start,
        end=end,
        id_map=id_map,
        snapshot_id=snapshot_id,
    )
    return (
        conversions,
        ShareConversionsSourceMeta(
            snapshot_id=snapshot_id,
            checksum=checksum,
            received_at=received_at,
            rows=len(entries),
        ),
    )


def load_lake_etf_reference(
    lake_market: LakeBacktestMarketPort,
    *,
    id_map: Mapping[str, InstrumentId],
    instrument_ids: Sequence[int],
) -> pl.DataFrame | None:
    """Load dated ETF rule declarations from ``fixture_meta/etf_reference.parquet``."""
    frame = _read_fixture_meta(lake_market, "etf_reference")
    if frame is None or frame.is_empty():
        return None
    if "instrument_id" not in frame.columns:
        ticker_col = (
            "source_ticker"
            if "source_ticker" in frame.columns
            else ("ts_code" if "ts_code" in frame.columns else None)
        )
        if ticker_col is None:
            return None
        code_to_id = {code: int(iid) for code, iid in id_map.items()}
        frame = frame.with_columns(
            pl.col(ticker_col)
            .replace_strict(code_to_id, default=None, return_dtype=pl.Int64)
            .alias("instrument_id")
        ).filter(pl.col("instrument_id").is_not_null())
    filtered = frame.with_columns(pl.col("instrument_id").cast(pl.Int64)).filter(
        pl.col("instrument_id").is_in(list(instrument_ids))
    )
    return filtered if not filtered.is_empty() else None


def load_lake_stock_status(
    lake_market: LakeBacktestMarketPort,
    *,
    clock: QueryClock,
    start: date,
    end: date,
    instrument_ids: Sequence[int],
) -> pl.DataFrame | None:
    """Load PIT-bounded stock status overlay metadata if present."""
    frame = _read_fixture_meta(lake_market, "stock_status")
    if frame is None:
        return None
    if frame.is_empty() or "instrument_id" not in frame.columns:
        return frame
    df = _ensure_date_column(frame, "trade_date")
    cutoff = min(end, clock.as_of_date)
    filtered = df.with_columns(pl.col("instrument_id").cast(pl.Int64)).filter(
        pl.col("instrument_id").is_in(list(instrument_ids))
        & pl.col("trade_date").is_between(start, cutoff)
    )
    extras: list[pl.Expr] = []
    if "is_suspended" in filtered.columns:
        extras.append(pl.col("is_suspended").cast(pl.Boolean).fill_null(False))
    else:
        extras.append(pl.lit(False).alias("is_suspended"))
    if "is_st" in filtered.columns:
        extras.append(pl.col("is_st").cast(pl.Boolean).fill_null(False))
    else:
        extras.append(pl.lit(False).alias("is_st"))
    return (
        filtered.with_columns(extras)
        .unique(subset=["instrument_id", "trade_date"], keep="last")
        .sort(["instrument_id", "trade_date"])
    )


def load_lake_announced_halts(
    lake_market: LakeBacktestMarketPort,
    *,
    clock: QueryClock,
    start: date,
    end: date,
    instrument_ids: Sequence[int],
) -> pl.DataFrame | None:
    """Load PIT-bounded announced halts metadata when staged."""
    frame = _read_fixture_meta(lake_market, "announced_halts")
    if frame is None:
        frame = _read_fixture_meta(lake_market, "issuer_suspensions")
    if frame is None or frame.is_empty():
        return None
    if "instrument_id" not in frame.columns or "trade_date" not in frame.columns:
        return None
    known_col = (
        "halt_known_on"
        if "halt_known_on" in frame.columns
        else ("knowledge_date" if "knowledge_date" in frame.columns else None)
    )
    if known_col is None:
        return None
    df = _ensure_date_column(_ensure_date_column(frame, "trade_date"), known_col)
    filtered = df.with_columns(pl.col("instrument_id").cast(pl.Int64)).filter(
        pl.col("instrument_id").is_in(list(instrument_ids))
        & pl.col("trade_date").is_between(start, end)
        & pl.col(known_col).is_not_null()
        & (pl.col(known_col) <= clock.as_of_date)
    )
    if filtered.is_empty():
        return None
    return (
        filtered.select(
            "instrument_id",
            pl.col("trade_date").cast(pl.String).alias("trade_date"),
            pl.col(known_col).cast(pl.Date).alias("halt_known_on"),
        )
        .unique(subset=["instrument_id", "trade_date"], keep="last")
        .sort(["instrument_id", "trade_date"])
    )


def assert_lake_version_usable(
    lake_market: LakeBacktestMarketPort,
    data_version_id: str,
) -> tuple[str, int]:
    """Validate that a Lake v2 generation version id is intact and usable."""
    normalized = data_version_id.removeprefix("canonical:")
    parsed = _parse_lake_version_id(normalized)
    if parsed is None:
        raise BacktestError(
            f"invalid Lake v2 data_version_id: {data_version_id!r}",
            details={"data_version_id": data_version_id},
        )
    dataset_key, pinned_gen = parsed
    wm = lake_market.catalog_store.get_watermark(dataset_key)
    if wm is None:
        raise BacktestError(
            f"Lake v2 dataset watermark missing: {dataset_key}",
            details={"dataset_key": dataset_key},
        )
    if wm.status == "failed":
        raise BacktestError(
            f"Lake v2 dataset watermark is failed: {dataset_key}",
            details={"dataset_key": dataset_key},
        )
    current_gen = max(
        lake_market.catalog_store.latest_generation_id(dataset_key),
        wm.lake_generation_id,
    )
    if current_gen != pinned_gen:
        raise BacktestError(
            f"Lake v2 dataset {dataset_key} generation drifted "
            + f"(pinned={pinned_gen}, current={current_gen})",
            details={
                "dataset_key": dataset_key,
                "pinned_generation": pinned_gen,
                "current_generation": current_gen,
            },
        )
    return dataset_key, pinned_gen


def resolve_lake_roster(
    lake_market: LakeBacktestMarketPort,
    *,
    asset_class: Literal["stock", "etf"],
    start: date,
    end: date,
    instrument_ids: Sequence[int] | None = None,
) -> list[InstrumentMasterRow]:
    """Select active/historically listed instruments covering ``[start, end]``."""
    rows = lake_market.reference_store.list_instruments(
        asset_class=asset_class,
        instrument_ids=instrument_ids,
    )
    selected = [
        row
        for row in rows
        if (row.list_date is None or row.list_date <= end)
        and (row.delist_date is None or row.delist_date > start)
    ]
    if not selected:
        raise BacktestError(
            f"no {asset_class} instruments available in Lake v2 for {start}..{end}"
        )
    return selected


def resolve_lake_benchmark(
    lake_market: LakeBacktestMarketPort,
    benchmark_code: str | None,
    explicit_id: InstrumentId | None = None,
) -> tuple[InstrumentId | None, str | None]:
    """Resolve benchmark ticker/id from ``ReferenceReaderPort`` when configured."""
    if explicit_id is not None:
        row = lake_market.reference_store.get_instrument(int(explicit_id))
        return explicit_id, (row.ts_code if row is not None else benchmark_code)
    if not benchmark_code:
        return None, None
    resolved = lake_market.reference_store.resolve_instrument_id(benchmark_code)
    if resolved is not None:
        return InstrumentId(resolved), benchmark_code
    # Fallback lookup when benchmark exists only as an index row.
    index_rows = lake_market.reference_store.list_instruments(
        asset_class="index", search=benchmark_code, limit=5
    )
    for row in index_rows:
        if benchmark_code in {row.ts_code, row.ticker}:
            return InstrumentId(row.instrument_id), row.ts_code
    return None, benchmark_code


def _etf_board_segment(raw_category: str | None) -> str:
    cat = (raw_category or "equity").strip().lower()
    if cat in _ETF_CATEGORY_ALIASES:
        return _ETF_CATEGORY_ALIASES[cat]
    return cat if cat.endswith("_etf") else f"{cat}_etf"


def _dated_etf_rules_from_master(
    row: InstrumentMasterRow,
    *,
    commission_rate: float,
    start: str,
    end: str,
) -> tuple[InstrumentDefinition, list[TradingRuleSet], list[FeeSchedule]]:
    iid = InstrumentId(row.instrument_id)
    mic = _EXCHANGE_TO_MIC.get(row.exchange, "XSHG")
    settlement_cycle = row.settlement_cycle if row.settlement_cycle is not None else 1
    limit_pct = row.price_limit_rate if row.price_limit_rate is not None else 0.10
    list_str = row.list_date.isoformat() if row.list_date is not None else "2014-01-01"
    effective_from = min(max("2014-01-01", list_str), start)
    definition = InstrumentDefinition(
        instrument_id=iid,
        asset_class="etf",
        exchange=mic,
        currency="CNY",
        tick_size=0.001,
        lot_size=100,
        multiplier=1.0,
        board_segment=_etf_board_segment(row.etf_category),
        lifecycle_state="normal",
        ipo_date=row.list_date.isoformat() if row.list_date else None,
        delisting_date=row.delist_date.isoformat() if row.delist_date else None,
    )
    is_sse = row.exchange in {"SSE", "XSHG"}
    epochs: list[tuple[str, bool]] = []
    if not is_sse:
        epochs.append((effective_from, True))
    elif end < _SSE_ETF_CLOSING_AUCTION_DATE:
        epochs.append((effective_from, False))
    elif effective_from >= _SSE_ETF_CLOSING_AUCTION_DATE:
        epochs.append((effective_from, True))
    else:
        epochs.append((effective_from, False))
        epochs.append((_SSE_ETF_CLOSING_AUCTION_DATE, True))
    trading_rules = [
        TradingRuleSet(
            instrument_id=iid,
            as_of_date=epoch_start,
            settlement_cycle=settlement_cycle,
            fund_settlement_cycle=0,
            price_limit_pct=limit_pct,
            order_types_supported=("market", "limit", "market_on_close")
            if closing
            else ("market", "limit"),
            call_auction_sessions=("09:15-09:25", "14:57-15:00")
            if closing
            else ("09:15-09:25",),
            max_limit_order_quantity=1_000_000,
            max_market_order_quantity=1_000_000,
        )
        for epoch_start, closing in epochs
    ]
    fee_schedules = [
        FeeSchedule(
            instrument_id=iid,
            as_of_date=epoch_start,
            commission_rate=commission_rate,
            min_commission=DEFAULT_MIN_COMMISSION,
            stamp_duty_rate=0.0,
            transfer_fee_rate=0.0,
        )
        for epoch_start, _ in epochs
    ]
    return definition, trading_rules, fee_schedules


def _fallback_stock_rules(
    row: InstrumentMasterRow,
    *,
    commission_rate: float,
    effective_from: str,
    is_st: bool = False,
) -> InstrumentRules:
    iid = InstrumentId(row.instrument_id)
    mic = _EXCHANGE_TO_MIC.get(row.exchange, "XSHG")
    board = (
        cash_stock_board("stock", row.exchange, row.ticker)
        or normalize_board(row.board)
        or "main"
    )
    micro = resolve_instrument_microstructure(
        asset_class="stock",
        board=board,
        ticker=row.ticker,
        exchange=row.exchange,
    )
    if micro.board == "bse":
        limit_pct = 0.30
    elif micro.board in {"star", "chinext"}:
        limit_pct = 0.20
    elif is_st:
        limit_pct = 0.05
    else:
        limit_pct = 0.10
    return (
        InstrumentDefinition(
            instrument_id=iid,
            asset_class="stock",
            exchange=mic,
            currency="CNY",
            tick_size=float(micro.price_increment),
            lot_size=micro.buy_step_qty,
            multiplier=float(micro.contract_multiplier),
            board_segment=micro.board,
            lifecycle_state="normal",
            ipo_date=row.list_date.isoformat() if row.list_date else None,
            delisting_date=row.delist_date.isoformat() if row.delist_date else None,
        ),
        TradingRuleSet(
            instrument_id=iid,
            as_of_date=effective_from,
            settlement_cycle=micro.settlement_days,
            fund_settlement_cycle=0,
            price_limit_pct=limit_pct,
            order_types_supported=("market", "limit", "market_on_close"),
            call_auction_sessions=("09:15-09:25", "14:57-15:00"),
            min_order_quantity=micro.min_buy_qty,
            max_limit_order_quantity=100_000 if micro.board == "star" else 1_000_000,
            max_market_order_quantity=50_000 if micro.board == "star" else 1_000_000,
        ),
        FeeSchedule(
            instrument_id=iid,
            as_of_date=effective_from,
            commission_rate=commission_rate,
            min_commission=DEFAULT_MIN_COMMISSION,
            stamp_duty_rate=0.0005,
            transfer_fee_rate=0.00001,
        ),
    )


def _etf_rules_for_row(
    row: InstrumentMasterRow,
    *,
    ref_frame: pl.DataFrame | None,
    period: tuple[str, str],
    trading_days: list[str],
    commission_rate: float,
) -> tuple[InstrumentDefinition, list[TradingRuleSet], list[FeeSchedule]] | None:
    start, end = period
    list_str = row.list_date.isoformat() if row.list_date is not None else "2014-01-01"
    if list_str > end:
        return None
    iid = InstrumentId(row.instrument_id)
    delist_str = row.delist_date.isoformat() if row.delist_date else None
    if ref_frame is not None and trading_days and end >= "2014-01-01":
        listing = CashEquityListing(
            instrument_id=iid,
            ticker=row.ticker,
            asset_class="etf",
            exchange=row.exchange,
            list_date=list_str,
            delist_date=delist_str,
        )
        try:
            history = etf_rule_history(
                listing,
                facts=ref_frame.to_dicts(),
                commission_rate=commission_rate,
                start=max(start, list_str, "2014-01-01"),
                end=end,
                trading_days=trading_days,
            )
        except ValueError as exc:
            raise BacktestError(str(exc)) from exc
        return (
            history[0][0],
            [item[1] for item in history],
            [item[2] for item in history],
        )
    return _dated_etf_rules_from_master(
        row, commission_rate=commission_rate, start=start, end=end
    )


def _stock_rules_for_row(
    row: InstrumentMasterRow,
    *,
    st_map: Mapping[str, bool],
    period: tuple[str, str],
    trading_days: list[str],
    commission_rate: float,
) -> tuple[InstrumentDefinition, list[TradingRuleSet], list[FeeSchedule]] | None:
    start, end = period
    iid = InstrumentId(row.instrument_id)
    list_str = row.list_date.isoformat() if row.list_date is not None else "2014-01-01"
    delist_str = row.delist_date.isoformat() if row.delist_date else None
    board = cash_stock_board("stock", row.exchange, row.ticker)
    if (
        board is not None
        and row.list_date is not None
        and trading_days
        and end >= "2014-01-01"
    ):
        first = effective_list_bound(list_str, row.exchange)
        if first > end:
            return None
        listing = CashEquityListing(
            instrument_id=iid,
            ticker=row.ticker,
            asset_class="stock",
            exchange=row.exchange,
            list_date=list_str,
            delist_date=delist_str,
        )
        try:
            history = stock_rule_history(
                listing,
                commission_rate=commission_rate,
                start=max(start, first, "2014-01-01"),
                end=end,
                trading_days=trading_days,
                risk_warning=st_map,
            )
        except ValueError:
            history = ()
        if history:
            return (
                history[0][0],
                [item[1] for item in history],
                [item[2] for item in history],
            )
    effective_from = min(max("2014-01-01", list_str), start)
    latest_st = st_map.get(max(st_map), False) if st_map else ("ST" in row.name.upper())
    defn, tr, fee = _fallback_stock_rules(
        row,
        commission_rate=commission_rate,
        effective_from=effective_from,
        is_st=latest_st,
    )
    return defn, [tr], [fee]


def build_lake_etf_instrument_rules(
    instruments: Sequence[InstrumentMasterRow],
    *,
    start: str,
    end: str,
    trading_days: list[str],
    commission_rate: float = DEFAULT_COMMISSION_RATE,
    etf_reference: pl.DataFrame | None = None,
) -> InMemoryRuleProvider:
    """Build PIT ``InMemoryRuleProvider`` for ETFs using dated declarations."""
    definitions: dict[InstrumentId, InstrumentDefinition] = {}
    trading_rules: dict[InstrumentId, list[TradingRuleSet]] = {}
    fee_schedules: dict[InstrumentId, list[FeeSchedule]] = {}
    reference_by_id = (
        etf_reference.partition_by("instrument_id", as_dict=True)
        if etf_reference is not None and not etf_reference.is_empty()
        else {}
    )
    for row in instruments:
        built = _etf_rules_for_row(
            row,
            ref_frame=reference_by_id.get((row.instrument_id,)),
            period=(start, end),
            trading_days=trading_days,
            commission_rate=commission_rate,
        )
        if built is None:
            continue
        iid = InstrumentId(row.instrument_id)
        definitions[iid], trading_rules[iid], fee_schedules[iid] = built
    return InMemoryRuleProvider(
        definitions=definitions,
        trading_rules=trading_rules,
        fee_schedules=fee_schedules,
    )


def build_lake_instrument_rules(
    instruments: Sequence[InstrumentMasterRow],
    *,
    asset_class: Literal["stock", "etf"],
    start: str,
    end: str,
    trading_days: list[str],
    commission_rate: float = DEFAULT_COMMISSION_RATE,
    risk_warning_by_instrument: Mapping[int, Mapping[str, bool]] | None = None,
) -> InMemoryRuleProvider:
    """Build PIT ``InMemoryRuleProvider`` from Tier 2 master and ST flags."""
    if asset_class == "etf":
        return build_lake_etf_instrument_rules(
            instruments,
            start=start,
            end=end,
            trading_days=trading_days,
            commission_rate=commission_rate,
        )
    definitions: dict[InstrumentId, InstrumentDefinition] = {}
    trading_rules: dict[InstrumentId, list[TradingRuleSet]] = {}
    fee_schedules: dict[InstrumentId, list[FeeSchedule]] = {}
    st_lookup = risk_warning_by_instrument or {}
    for row in instruments:
        built = _stock_rules_for_row(
            row,
            st_map=st_lookup.get(row.instrument_id, {}),
            period=(start, end),
            trading_days=trading_days,
            commission_rate=commission_rate,
        )
        if built is None:
            continue
        iid = InstrumentId(row.instrument_id)
        definitions[iid], trading_rules[iid], fee_schedules[iid] = built
    return InMemoryRuleProvider(
        definitions=definitions,
        trading_rules=trading_rules,
        fee_schedules=fee_schedules,
    )


def build_lake_mixed_instrument_rules(
    instruments: Sequence[InstrumentMasterRow],
    *,
    start: str,
    end: str,
    trading_days: list[str],
    commission_rate: float = DEFAULT_COMMISSION_RATE,
    etf_reference: pl.DataFrame | None = None,
    risk_warning_by_instrument: Mapping[int, Mapping[str, bool]] | None = None,
) -> InMemoryRuleProvider:
    """Build PIT ``InMemoryRuleProvider`` for mixed stock and defensive ETF rosters."""
    definitions: dict[InstrumentId, InstrumentDefinition] = {}
    trading_rules: dict[InstrumentId, list[TradingRuleSet]] = {}
    fee_schedules: dict[InstrumentId, list[FeeSchedule]] = {}
    st_lookup = risk_warning_by_instrument or {}
    reference_by_id = (
        etf_reference.partition_by("instrument_id", as_dict=True)
        if etf_reference is not None and not etf_reference.is_empty()
        else {}
    )
    for row in instruments:
        if row.asset_class == "etf":
            built = _etf_rules_for_row(
                row,
                ref_frame=reference_by_id.get((row.instrument_id,)),
                period=(start, end),
                trading_days=trading_days,
                commission_rate=commission_rate,
            )
        else:
            built = _stock_rules_for_row(
                row,
                st_map=st_lookup.get(row.instrument_id, {}),
                period=(start, end),
                trading_days=trading_days,
                commission_rate=commission_rate,
            )
        if built is None:
            continue
        iid = InstrumentId(row.instrument_id)
        definitions[iid], trading_rules[iid], fee_schedules[iid] = built
    return InMemoryRuleProvider(
        definitions=definitions,
        trading_rules=trading_rules,
        fee_schedules=fee_schedules,
    )


def _price_band_description(rules: InstrumentRules) -> str:
    definition, trading, _ = rules
    band = (
        "无日涨跌幅限制"
        if trading.price_limit_pct is None
        else f"涨跌幅 {trading.price_limit_pct:.0%}"
    )
    registration = (
        "2020-08-24" if definition.board_segment == "chinext" else "2023-04-10"
    )
    if trading.delisting_first_session:
        band = "退市整理期首日无日涨跌幅限制"
    elif trading.share_reform_rule:
        band = (
            "股改复牌首日无日涨跌幅限制"
            if trading.price_limit_pct is None
            else "未股改股票涨跌幅 5%"
        )
    elif (
        trading.price_limit_pct is None
        and normalize_board(definition.board_segment) not in {"star", "bse"}
        and (definition.ipo_date or "") < registration
    ):
        band = "上市首日申报价格范围"
    return band


def ordinary_rule_description(
    provider: InMemoryRuleProvider, instrument_id: int, day: str
) -> str | None:
    """Format human-readable rule description from the exact execution rule."""
    rule = provider.get_rules(day, [InstrumentId(instrument_id)]).get(
        InstrumentId(instrument_id)
    )
    if rule is None:
        return None
    definition, trading, _ = rule
    if definition.ipo_date is not None and day < definition.ipo_date:
        return None
    band = _price_band_description(rule)
    if "market" not in trading.order_types_supported:
        band += " · 不接受市价申报"
    if (
        definition.asset_class == "etf"
        and "market_on_close" not in trading.order_types_supported
    ):
        band += " · 无收盘集合竞价"
    if trading.max_daily_buy_quantity is not None:
        band += f" · 当日已买入及未撤销买单合计 ≤{trading.max_daily_buy_quantity} 股"
    unit = "股" if definition.asset_class == "stock" else "份"
    if trading.max_limit_order_quantity is not None:
        band += f" · 限价/收盘单笔 ≤{trading.max_limit_order_quantity} {unit}"
    if trading.max_market_order_quantity is not None:
        band += f" · 市价单笔 ≤{trading.max_market_order_quantity} {unit}"
    quantity = f"买入 {definition.lot_size} {unit}"
    if trading.min_order_quantity > definition.lot_size:
        quantity = (
            f"买卖 {trading.min_order_quantity} {unit}起"
            + f", 递增 {definition.lot_size} {unit}"
            + f"; 不足 {trading.min_order_quantity} {unit}仅可全部卖出"
        )
    category = {
        "equity_etf": "股票 ETF",
        "bond_etf": "债券 ETF",
        "gold_etf": "黄金 ETF",
        "cross_border_etf": "跨境 ETF",
        "money_etf": "货币 ETF",
        "commodity_futures_etf": "商品期货 ETF",
    }.get(definition.board_segment, definition.board_segment)
    suffix = (
        " · 规则依据 docs/evidence/star-rules-755.md"
        if definition.board_segment == "star"
        else (
            " · ETF 历史品类与规则声明已冻结" if definition.asset_class == "etf" else ""
        )
    )
    return (
        f"{definition.exchange}/{category}/{trading.as_of_date}"
        + f" · {band} · {quantity}"
        + f" · 报价 {definition.tick_size:g} 元 · T+{trading.settlement_cycle}"
        + suffix
    )


def attach_ordinary_rule_descriptions(
    provider: InMemoryRuleProvider, participation: pl.DataFrame
) -> pl.DataFrame:
    """Resolve wording at rule changes, then join to the dated participation grid."""
    rows = [
        (int(iid), day, ordinary_rule_description(provider, int(iid), day))
        for iid in participation["instrument_id"].unique().to_list()
        for day in provider.change_dates(InstrumentId(int(iid)))
    ]
    changes = (
        pl.DataFrame(
            rows,
            schema={
                "instrument_id": pl.Int64,
                "_rule_day": pl.String,
                "execution_rule": pl.String,
            },
            orient="row",
        )
        .with_columns(pl.col("_rule_day").str.to_date())
        .sort("_rule_day")
    )
    base = participation.drop("execution_rule", strict=False)
    return (
        base.with_columns(pl.col("trade_date").cast(pl.Date).alias("_rule_day"))
        .sort("_rule_day", maintain_order=True)
        .join_asof(changes, on="_rule_day", by="instrument_id", check_sortedness=False)
        .drop("_rule_day")
    )


def _dated_rule_lookup(
    provider: InMemoryRuleProvider,
) -> Callable[[InstrumentId, str], InstrumentRules | None]:
    change_dates = cache(provider.change_dates)

    @cache
    def version(iid: InstrumentId, effective: str) -> InstrumentRules | None:
        return provider.get_rules(effective, [iid]).get(iid)

    def lookup(iid: InstrumentId, day: str) -> InstrumentRules | None:
        dates = change_dates(iid)
        index = bisect_right(dates, day)
        return version(iid, dates[index - 1] if index else day)

    return lookup


def _compute_etf_price_bounds(
    previous: float, percentage: float, tick_size: float
) -> dict[str, float]:
    band = Decimal(str(percentage))
    bounds: dict[str, float] = {}
    for name, direction in (("limit_up", 1), ("limit_down", -1)):
        raw = Decimal(str(previous)) * (1 + direction * band)
        value = round_to_tick(raw, tick_size)
        if value == previous:
            value = round_to_tick(
                Decimal(str(previous)) + direction * Decimal(str(tick_size)),
                tick_size,
            )
        bounds[name] = max(tick_size, value)
    return bounds


def _apply_row_execution_rules(
    row: dict[str, object],
    rules: InstrumentRules,
) -> str | None:
    definition, rule, _ = rules
    if definition.asset_class == "stock":
        try:
            updates = stock_execution_bounds(row, rules)
        except ExecutionInputConflict as exc:
            row["limit_up"] = None
            row["limit_down"] = None
            if exc.reason == "unverified_price_limit":
                row["is_suspended"] = False
            return exc.reason
        row.update(updates)
        return None

    volume = row.get("volume")
    if isinstance(volume, (int, float)) and isfinite(volume) and volume <= 0:
        row["limit_up"] = None
        row["limit_down"] = None
        row["is_suspended"] = bool(
            row.get("is_valuation_only") is True and row.get("is_suspended") is True
        )
        return None
    previous = row.get("pre_close")
    if (
        rule.price_limit_pct is not None
        and isinstance(previous, (int, float))
        and isfinite(previous)
        and previous > 0
    ):
        row.update(
            _compute_etf_price_bounds(
                float(previous), rule.price_limit_pct, definition.tick_size
            )
        )
    row["is_suspended"] = False
    return None


def build_lake_market_transform(
    provider: InMemoryRuleProvider,
    *,
    start_date: str,
    participation: pl.DataFrame | None = None,
) -> Callable[[pl.DataFrame], pl.DataFrame]:
    """Validate Lake v2 stock/ETF price limits against dated board/IPO rules."""
    rules_on = _dated_rule_lookup(provider)

    def transform(frame: pl.DataFrame) -> pl.DataFrame:
        if frame.is_empty():
            return frame
        ordered = frame.sort(["instrument_id", "trade_date"])
        derived_cols = (
            ("limit_up", pl.Float64),
            ("limit_down", pl.Float64),
            ("is_suspended", pl.Boolean),
        )
        ordered = ordered.with_columns(
            (pl.col(name) if name in ordered.columns else pl.lit(None))
            .cast(dtype)
            .alias(name)
            for name, dtype in derived_cols
        )
        output_cols = [col for col in ordered.columns if col != "execution_gap"]
        if participation is not None:
            ordered = ordered.join(
                participation.select(
                    "instrument_id",
                    pl.col("trade_date").cast(ordered.schema["trade_date"]),
                    pl.col("execution_available").alias("_execution_available"),
                ),
                on=["instrument_id", "trade_date"],
                how="left",
                validate="1:1",
            )
        else:
            ordered = ordered.with_columns(pl.lit(True).alias("_execution_available"))

        check_cols = [
            col
            for col in (
                "instrument_id",
                "trade_date",
                "_execution_available",
                "pre_close",
                "open",
                "high",
                "low",
                "close",
                "volume",
                "amount",
                "is_st",
                "is_suspended",
                "is_valuation_only",
                "limit_up",
                "limit_down",
                "status_source_snapshot_id",
            )
            if col in ordered.columns
        ]
        values: dict[str, list[float | bool | None]] = {
            name: [] for name, _ in derived_cols
        }
        gaps: list[str | None] = []
        for row in ordered.select(check_cols).iter_rows(named=True):
            iid = InstrumentId(int(row["instrument_id"]))
            raw_day = row["trade_date"]
            day = raw_day.isoformat() if isinstance(raw_day, date) else str(raw_day)
            gap: str | None = None
            if day >= start_date and row.get("_execution_available"):
                rules = rules_on(iid, day)
                if rules is not None:
                    gap = _apply_row_execution_rules(row, rules)
            for name, _ in derived_cols:
                values[name].append(row[name])
            gaps.append(gap)

        result = ordered.select(output_cols).with_columns(
            *(
                pl.Series(name, values[name], dtype=dtype)
                for name, dtype in derived_cols
            ),
            pl.Series("execution_gap", gaps, dtype=pl.String),
        )
        if result["execution_gap"].null_count() == result.height:
            return result.drop("execution_gap")
        return result

    return transform


def _stock_share_distribution_terms(
    row: Mapping[str, object],
    ex_date: date,
) -> tuple[float, date | None, float, str]:
    bonus_ratio = max(0.0, _coerce_optional_float(row.get("bonus_share_ratio")))
    transfer_ratio = max(0.0, _coerce_optional_float(row.get("transfer_share_ratio")))
    raw_stk = max(0.0, _coerce_optional_float(row.get("stock_div_per_share")))
    share_ratio = raw_stk if raw_stk > 0.0 else (bonus_ratio + transfer_ratio)
    if share_ratio <= 0.0:
        return 0.0, None, 0.0, ""
    raw_listing = _coerce_optional_date(row.get("share_listing_date"))
    listing_date = (
        raw_listing if raw_listing is not None and raw_listing >= ex_date else ex_date
    )
    if bonus_ratio <= 0.0:
        return share_ratio, listing_date, 0.0, ""
    ts_code = str(row.get("ticker") or "")
    nominal = _NON_CNY1_PAR_VALUE.get(ts_code[:6], 1.0)
    return (
        share_ratio,
        listing_date,
        bonus_ratio * nominal,
        f"bonus_share_face_value_cny_{nominal:g}",
    )


def _build_distribution_from_row(
    row: Mapping[str, object],
    *,
    asset_class: Literal["stock", "etf"],
    window: tuple[date, date],
    version_id: str,
) -> Distribution | None:
    start, end = window
    ex_date = _coerce_optional_date(row.get("ex_date"))
    record_date = _coerce_optional_date(row.get("record_date"))
    ann_date = _coerce_optional_date(row.get("imp_ann_date")) or _coerce_optional_date(
        row.get("ann_date")
    )
    pay_date = _coerce_optional_date(row.get("pay_date"))
    if (
        ex_date is None
        or record_date is None
        or ann_date is None
        or not (start <= ex_date <= end)
    ):
        return None
    raw_cash = (
        row.get("cash_div_per_unit")
        if asset_class == "etf"
        else row.get("cash_div_per_share_pretax")
    )
    cash = max(0.0, _coerce_optional_float(raw_cash))
    if asset_class == "etf":
        share_ratio, listing_date, taxable_share_income, share_tax_basis = (
            0.0,
            None,
            0.0,
            "",
        )
    else:
        share_ratio, listing_date, taxable_share_income, share_tax_basis = (
            _stock_share_distribution_terms(row, ex_date)
        )
    if cash <= 0.0 and share_ratio <= 0.0:
        return None
    effective_pay = (
        pay_date if pay_date is not None and pay_date >= ex_date else ex_date
    )
    try:
        return Distribution(
            instrument_id=InstrumentId(int(str(row["instrument_id"]))),
            record_date=record_date,
            ex_date=ex_date,
            pay_date=effective_pay,
            gross_per_share=cash,
            announcement_date=ann_date,
            source_snapshot_id=version_id,
            source_ticker=str(row.get("ticker") or ""),
            share_ratio=share_ratio,
            listing_date=listing_date,
            taxable_share_income=taxable_share_income,
            share_tax_basis=share_tax_basis,
            asset_class=asset_class,
        )
    except ValueError:
        return None


def _filter_implemented_dividend_frame(
    lake_market: LakeBacktestMarketPort,
    frame: pl.DataFrame,
    *,
    asset_class: Literal["stock", "etf"],
    clock: QueryClock,
    start: date,
    end: date,
    instrument_ids: Sequence[int],
) -> pl.DataFrame:
    if asset_class == "stock":
        resolved = lake_market.resolve_implemented_dividends(
            frame, clock=clock, instrument_ids=instrument_ids
        )
        if resolved.is_empty():
            return resolved
        return resolved.filter(
            pl.col("ex_date").is_not_null()
            & pl.col("record_date").is_not_null()
            & pl.coalesce(["imp_ann_date", "ann_date"]).is_not_null()
            & pl.col("ex_date").is_between(start, end)
        ).sort(["instrument_id", "ex_date"])
    if frame.is_empty():
        return frame
    etf_frame = (
        lake_market.filter_implemented_etf_dividends(frame)
        if "stage" in frame.columns
        else frame
    )
    if etf_frame.is_empty():
        return etf_frame
    etf_frame = etf_frame.filter(
        pl.col("ex_date").is_not_null()
        & pl.col("record_date").is_not_null()
        & pl.col("ann_date").is_not_null()
        & pl.col("ex_date").is_between(start, end)
    )
    if etf_frame.is_empty():
        return etf_frame
    return (
        etf_frame.sort(["instrument_id", "ex_date", "ann_date"])
        .unique(subset=["instrument_id", "ex_date"], keep="last")
        .sort(["instrument_id", "ex_date"])
    )


def load_lake_cash_dividends(
    lake_market: LakeBacktestMarketPort,
    *,
    asset_class: Literal["stock", "etf"],
    clock: QueryClock,
    start: date,
    end: date,
    instrument_ids: Sequence[int],
) -> tuple[Distribution, ...]:
    """Load PIT-visible cash/share distributions from Tier 1 dividend datasets."""
    dataset_key = (
        "etf_dividend_events" if asset_class == "etf" else "corp_dividend_events"
    )
    raw = lake_market.query_active_events(
        dataset_key,
        clock=clock,
        instrument_ids=instrument_ids,
    )
    frame = _filter_implemented_dividend_frame(
        lake_market,
        raw,
        asset_class=asset_class,
        clock=clock,
        start=start,
        end=end,
        instrument_ids=instrument_ids,
    )
    if frame.is_empty():
        return ()
    ticker_by_id = lake_market.reference_store.get_ts_codes_by_ids(instrument_ids)
    version_id = lake_market.version_id(dataset_key)
    distributions: list[Distribution] = []
    for row in frame.to_dicts():
        if not row.get("ticker") and isinstance(row.get("instrument_id"), int):
            row["ticker"] = ticker_by_id.get(row["instrument_id"], "")
        dist = _build_distribution_from_row(
            row,
            asset_class=asset_class,
            window=(start, end),
            version_id=version_id,
        )
        if dist is not None:
            distributions.append(dist)
    return tuple(distributions)


def _asset_bar_expressions(
    frame: pl.DataFrame, *, asset_class: Literal["stock", "etf"]
) -> list[pl.Expr]:
    cols = set(frame.columns)
    if asset_class == "stock":
        return [
            pl.col("is_suspended").cast(pl.Boolean).fill_null(False)
            if "is_suspended" in cols
            else pl.lit(False).alias("is_suspended"),
            pl.col("is_st").cast(pl.Boolean).fill_null(False)
            if "is_st" in cols
            else pl.lit(False).alias("is_st"),
        ]
    exprs: list[pl.Expr] = []
    if "is_suspended" not in cols:
        exprs.append(pl.lit(False).alias("is_suspended"))
    if "price_limit_rate" in cols:
        # The exchange rule Wave 2 and published Paper inputs derive limits with,
        # preferring persisted physical etf_limit columns when populated.
        limit_up, limit_down = _etf_limit_expr(
            pl.col("pre_close"),
            pl.col("price_limit_rate").fill_null(DEFAULT_ETF_LIMIT_PCT),
        )
        if "limit_up" not in cols:
            up_expr = (
                pl.coalesce([pl.col("up_limit"), limit_up])
                if "up_limit" in cols
                else limit_up
            )
            exprs.append(up_expr.alias("limit_up"))
        if "limit_down" not in cols:
            down_expr = (
                pl.coalesce([pl.col("down_limit"), limit_down])
                if "down_limit" in cols
                else limit_down
            )
            exprs.append(down_expr.alias("limit_down"))
    return exprs


def _scale_hfq_limits(frame: pl.DataFrame, *, adj: _AdjMode) -> pl.DataFrame:
    """Keep price limits in the same HFQ coordinate space as adjusted OHLC."""
    if frame.is_empty() or adj != "hfq":
        return frame
    factor_col = (
        "adjustment_adj_factor"
        if "adjustment_adj_factor" in frame.columns
        else ("adj_factor" if "adj_factor" in frame.columns else None)
    )
    if factor_col is None:
        return frame
    exprs = [
        (pl.col(col) * pl.col(factor_col)).alias(col)
        for col in ("up_limit", "down_limit", "limit_up", "limit_down")
        if col in frame.columns
    ]
    return frame.with_columns(exprs) if exprs else frame


def _fail_closed_vol_price_expr(
    ecols: set[str],
    *,
    already_adjusted: bool,
) -> pl.Expr:
    factor_col = "adj_factor" if "adj_factor" in ecols else None
    if already_adjusted or factor_col is None:
        return pl.col("close").cast(pl.Float64)
    raw_f = pl.col(factor_col).cast(pl.Float64, strict=False)
    f_ok = raw_f.is_not_null() & (raw_f > 0.0)
    if "adj_status" in ecols:
        f_ok = f_ok & (
            ~pl.col("adj_status")
            .cast(pl.String)
            .fill_null("")
            .is_in(["MISSING", "SUSPECT_JUMP"])
        )
    return pl.when(f_ok).then(pl.col("close").cast(pl.Float64) * raw_f).otherwise(None)


def _limit_alias_exprs(
    cols: set[str], asset_class: Literal["stock", "etf"]
) -> list[pl.Expr]:
    if asset_class == "etf" and "price_limit_rate" in cols:
        return []
    exprs: list[pl.Expr] = []
    if "up_limit" in cols and "limit_up" not in cols:
        exprs.append(pl.col("up_limit").alias("limit_up"))
    if "down_limit" in cols and "limit_down" not in cols:
        exprs.append(pl.col("down_limit").alias("limit_down"))
    return exprs


def _enrich_bar_frame(
    frame: pl.DataFrame,
    *,
    asset_class: Literal["stock", "etf"],
    version_id: str,
    already_adjusted: bool = False,
) -> pl.DataFrame:
    cols = set(frame.columns)
    extras: list[pl.Expr] = [
        pl.lit(version_id).alias("source_snapshot_id"),
        pl.lit(version_id).alias("adjustment_source_snapshot_id"),
    ]
    if "is_valuation_only" not in cols:
        extras.append(pl.lit(False).alias("is_valuation_only"))
    if "knowledge_date" not in cols:
        extras.append(pl.col("trade_date").alias("knowledge_date"))
    if "valuation_date" not in cols:
        extras.append(pl.col("trade_date").alias("valuation_date"))
    extras.extend(_limit_alias_exprs(cols, asset_class))
    extras.extend(_asset_bar_expressions(frame, asset_class=asset_class))
    enriched = frame.with_columns(extras).sort(["instrument_id", "trade_date"])

    # Vectorized microstructure fields consumed by Track 2 SquareRootImpactSlippage
    # and AShareFillModel (vwap, adv_20d, volatility_20d, is_one_word_limit).
    micro: list[pl.Expr] = []
    ecols = set(enriched.columns)
    if "vwap" not in ecols and {"amount", "volume", "close"}.issubset(ecols):
        micro.append(
            pl.when((pl.col("volume") > 0) & (pl.col("amount") > 0))
            .then(pl.col("amount").cast(pl.Float64) / pl.col("volume").cast(pl.Float64))
            .otherwise(pl.col("close").cast(pl.Float64))
            .alias("vwap")
        )
    if "adv_20d" not in ecols and "amount" in ecols:
        micro.append(
            pl.col("amount")
            .cast(pl.Float64)
            .rolling_mean(window_size=20, min_samples=1)
            .shift(1)
            .over("instrument_id")
            .alias("adv_20d")
        )
    if "volatility_20d" not in ecols and "close" in ecols:
        # Use split-adjusted close when raw bars carry adj_factor/fund_adj so
        # corporate splits do not spike 20d volatility; lag by 1 session for PIT.
        vol_price = _fail_closed_vol_price_expr(
            ecols, already_adjusted=already_adjusted
        )
        ret_expr = vol_price.pct_change().over("instrument_id")
        micro.append(
            ret_expr.rolling_std(window_size=20, min_samples=2)
            .shift(1)
            .over("instrument_id")
            .alias("volatility_20d")
        )
    limit_tol = 5e-4 if asset_class == "etf" else 1e-4
    at_up = (
        (pl.col("limit_up").is_not_null())
        & (pl.col("close").is_not_null())
        & (pl.col("close") >= pl.col("limit_up") - limit_tol)
        if "limit_up" in ecols and "close" in ecols
        else pl.lit(False)
    )
    at_down = (
        (pl.col("limit_down").is_not_null())
        & (pl.col("close").is_not_null())
        & (pl.col("close") <= pl.col("limit_down") + limit_tol)
        if "limit_down" in ecols and "close" in ecols
        else pl.lit(False)
    )
    if "is_limit_up" not in ecols and "close" in ecols:
        micro.append(at_up.fill_null(False).alias("is_limit_up"))
    if "is_limit_down" not in ecols and "close" in ecols:
        micro.append(at_down.fill_null(False).alias("is_limit_down"))
    if "is_one_word_limit" not in ecols and {"high", "low", "close"}.issubset(ecols):
        micro.append(
            (
                (pl.col("high") > 0)
                & ((pl.col("high") - pl.col("low")).abs() <= _ONE_WORD_TOL)
                & (at_up | at_down)
            )
            .fill_null(False)
            .alias("is_one_word_limit")
        )
    return enriched.with_columns(micro) if micro else enriched


def financial_knowledge_clock(
    reference_store: ReferenceReaderPort,
    as_of_date: date,
) -> QueryClock:
    """
    Resolve PIT QueryClock for disclosures known on or before ``as_of_date``.

    Under local-213 T1.8, all financial/event announcements made on day ``A``
    (trading day or weekend/holiday) become visible at
    ``PRE_OPEN(next_trading_day(A))``. Callers must pair this with an explicit
    ``coalesce(f_ann_date, ann_date) <= as_of_date`` bound so later disclosures
    within the same non-trading block never leak.
    """
    try:
        next_open = reference_store.next_trading_day(as_of_date)
    except LookupError:
        return QueryClock.post_close(as_of_date)
    return QueryClock.pre_open(next_open)


def _filter_effective_ann_cutoff(frame: pl.DataFrame, as_of_date: date) -> pl.DataFrame:
    ann_cols = [col for col in ("first_ann_date", "ann_date") if col in frame.columns]
    if not ann_cols or frame.is_empty():
        return frame
    anchor = pl.coalesce(ann_cols) if len(ann_cols) > 1 else pl.col(ann_cols[0])
    return frame.filter(anchor.is_not_null() & (anchor <= as_of_date))


class LakeBacktestDataProvider:
    """DataProvider implementation backed by Data Layer v2 ``LakeMarketReader``."""

    def __init__(
        self,
        *,
        lake_market: LakeBacktestMarketPort,
        asset_class: Literal["stock", "etf"],
        clock: QueryClock,
        id_map: Mapping[str, InstrumentId],
        benchmark_ticker: str | None = None,
        benchmark_id: InstrumentId | None = None,
        default_adj: str | _AdjEnumLike = "none",
    ) -> None:
        self._lake_market = lake_market
        self._asset_class: Literal["stock", "etf"] = asset_class
        self._clock = clock
        self._id_map = dict(id_map)
        self._benchmark_ticker = benchmark_ticker
        self._benchmark_id = benchmark_id
        self._default_adj = default_adj
        self._etf_instrument_ids: frozenset[int] = frozenset()
        self._stock_status: pl.DataFrame | None = None
        self._roster_bounds: dict[int, tuple[date | None, date | None]] = {}
        self._dataset_key = "etf_bar_daily" if asset_class == "etf" else "eq_bar_daily"

    def bind_etf_instruments(self, etf_instrument_ids: Collection[int]) -> None:
        """Register ETF instrument ids queried alongside stocks in mixed rosters."""
        self._etf_instrument_ids = frozenset(int(i) for i in etf_instrument_ids)

    def bind_stock_status(
        self,
        stock_status: pl.DataFrame | None,
        *,
        roster_bounds: Mapping[int, tuple[date | None, date | None]] | None = None,
    ) -> None:
        """Attach PIT stock status metadata and listing bounds for carry marks."""
        self._stock_status = stock_status
        self._roster_bounds = dict(roster_bounds) if roster_bounds is not None else {}

    @property
    def version_id(self) -> str:
        """Return Lake v2 version identifier for the primary bar dataset."""
        return self._lake_market.version_id(self._dataset_key)

    def get_bars(self, query: BarQuery) -> pl.DataFrame:
        """Read PIT-truncated stock, ETF, or benchmark index bars from Tier 1 lake."""
        start = date.fromisoformat(query.start)
        end = date.fromisoformat(query.end)
        effective_clock = (
            min(QueryClock.post_close(date.fromisoformat(query.asof)), self._clock)
            if query.asof is not None
            else self._clock
        )

        if query.dataset_id in {"index_daily", "idx_bar_daily", "idx_bars_daily"}:
            return self._get_index_bars(
                query, start=start, end=end, clock=effective_clock
            )

        instrument_ids = [
            int(iid)
            for ticker in query.instruments
            if (iid := self._id_map.get(ticker)) is not None
        ]
        if not instrument_ids:
            return pl.DataFrame(
                schema={
                    "instrument_id": pl.Int64,
                    "trade_date": pl.Date,
                    "knowledge_date": pl.Date,
                    "valuation_date": pl.Date,
                    "open": pl.Float64,
                    "high": pl.Float64,
                    "low": pl.Float64,
                    "close": pl.Float64,
                    "pre_close": pl.Float64,
                    "volume": pl.Float64,
                    "amount": pl.Float64,
                    "is_suspended": pl.Boolean,
                    "limit_up": pl.Float64,
                    "limit_down": pl.Float64,
                    "source_snapshot_id": pl.String,
                    "adjustment_source_snapshot_id": pl.String,
                }
            )

        requested_adj = _normalize_adj(query.adj) if query.adj else "none"
        default_adj = _normalize_adj(self._default_adj)
        adj: _AdjMode = default_adj if requested_adj == "none" else requested_adj
        if self._asset_class == "stock" and self._etf_instrument_ids:
            return self._get_mixed_stock_etf_bars(
                query=query,
                start=start,
                end=end,
                clock=effective_clock,
                instrument_ids=instrument_ids,
                adj=adj,
            )

        frame = self._load_asset_bars(
            start=start,
            end=end,
            clock=effective_clock,
            instrument_ids=instrument_ids,
            adj=adj,
        )
        enriched = (
            _enrich_bar_frame(
                frame,
                asset_class=self._asset_class,
                version_id=self.version_id,
                already_adjusted=(adj != "none"),
            )
            if not frame.is_empty()
            else frame
        )
        has_unpriced_susp = (
            self._asset_class == "stock"
            and query.with_execution_state
            and not enriched.is_empty()
            and "is_suspended" in enriched.columns
            and "close" in enriched.columns
            and enriched.filter(
                pl.col("is_suspended").fill_null(False) & pl.col("close").is_null()
            ).height
            > 0
        )
        if (
            self._asset_class == "stock"
            and query.with_execution_state
            and (
                (self._stock_status is not None and not self._stock_status.is_empty())
                or has_unpriced_susp
            )
        ):
            enriched = self._attach_stock_status_and_carry_marks(
                enriched,
                start=start,
                end=end,
                clock=effective_clock,
                instrument_ids=instrument_ids,
                adj=adj,
            )
        return enriched

    def _attach_stock_status_and_carry_marks(
        self,
        enriched: pl.DataFrame,
        *,
        start: date,
        end: date,
        clock: QueryClock,
        instrument_ids: list[int],
        adj: _AdjMode,
    ) -> pl.DataFrame:
        cutoff = min(end, clock.as_of_date)
        status_parts: list[pl.DataFrame] = []
        if self._stock_status is not None and not self._stock_status.is_empty():
            filtered_status = self._stock_status.filter(
                pl.col("instrument_id").is_in(instrument_ids)
                & pl.col("trade_date").is_between(start, cutoff)
            )
            if not filtered_status.is_empty():
                status_parts.append(
                    filtered_status.select(
                        "instrument_id", "trade_date", "is_suspended", "is_st"
                    )
                )
        if (
            not enriched.is_empty()
            and "is_suspended" in enriched.columns
            and "close" in enriched.columns
        ):
            unpriced = enriched.filter(
                pl.col("is_suspended").fill_null(False) & pl.col("close").is_null()
            )
            if not unpriced.is_empty():
                status_parts.append(
                    unpriced.select(
                        pl.col("instrument_id").cast(pl.Int64),
                        pl.col("trade_date").cast(pl.Date),
                        pl.lit(True, dtype=pl.Boolean).alias("is_suspended"),
                        (
                            pl.col("is_st").cast(pl.Boolean).fill_null(False)
                            if "is_st" in unpriced.columns
                            else pl.lit(False, dtype=pl.Boolean)
                        ).alias("is_st"),
                    )
                )
                enriched = enriched.filter(
                    ~(
                        pl.col("is_suspended").fill_null(False)
                        & pl.col("close").is_null()
                    )
                )
        if not status_parts:
            return enriched
        status = (
            status_parts[0]
            if len(status_parts) == 1
            else pl.concat(status_parts, how="vertical").unique(
                subset=["instrument_id", "trade_date"], keep="first"
            )
        )
        if not enriched.is_empty():
            status_overlay = status.select(
                "instrument_id",
                "trade_date",
                pl.col("is_suspended").alias("_st_suspended"),
                pl.col("is_st").alias("_st_flag"),
            )
            enriched = (
                enriched.join(
                    status_overlay, on=["instrument_id", "trade_date"], how="left"
                )
                .with_columns(
                    pl.coalesce("_st_suspended", "is_suspended").alias("is_suspended"),
                    pl.coalesce("_st_flag", "is_st").alias("is_st"),
                )
                .drop("_st_suspended", "_st_flag")
            )
        carry = self._build_suspension_carry_bars(
            enriched, status=status, cutoff=cutoff, clock=clock, adj=adj
        )
        if carry is None:
            return enriched
        if enriched.is_empty():
            return carry.sort(["instrument_id", "trade_date"])
        return pl.concat([enriched, carry], how="diagonal_relaxed").sort(
            ["instrument_id", "trade_date"]
        )

    def _build_suspension_carry_bars(
        self,
        enriched: pl.DataFrame,
        *,
        status: pl.DataFrame,
        cutoff: date,
        clock: QueryClock,
        adj: _AdjMode,
    ) -> pl.DataFrame | None:
        suspended = status.filter(pl.col("is_suspended"))
        if suspended.is_empty():
            return None
        if not enriched.is_empty():
            suspended = suspended.join(
                enriched.select("instrument_id", "trade_date"),
                on=["instrument_id", "trade_date"],
                how="anti",
            )
        if self._roster_bounds and not suspended.is_empty():
            keep_mask = [
                self._within_listing_bounds(
                    int(row["instrument_id"]), row["trade_date"]
                )
                for row in suspended.select("instrument_id", "trade_date").iter_rows(
                    named=True
                )
            ]
            suspended = suspended.filter(pl.Series("_keep", keep_mask))
        if suspended.is_empty():
            return None

        susp_ids = sorted(
            {int(x) for x in suspended.get_column("instrument_id").to_list()}
        )
        history = self._load_asset_bars(
            start=date(1990, 1, 1),
            end=cutoff,
            clock=clock,
            instrument_ids=susp_ids,
            adj=adj,
        )
        if history.is_empty():
            return None
        if "close" in history.columns:
            history = history.filter(
                pl.col("close").is_not_null() & (pl.col("close") > 0.0)
            )
            if history.is_empty():
                return None
        prior_cols = [
            pl.col("instrument_id").cast(pl.Int64),
            pl.col("trade_date").cast(pl.Date).alias("_anchor_date"),
            pl.col("close").cast(pl.Float64).alias("_anchor_close"),
            pl.col("adj_factor").cast(pl.Float64).alias("_anchor_adj")
            if "adj_factor" in history.columns
            else pl.lit(1.0, dtype=pl.Float64).alias("_anchor_adj"),
            pl.col("ticker").cast(pl.String).alias("_anchor_ticker")
            if "ticker" in history.columns
            else (
                pl.col("ts_code").cast(pl.String).alias("_anchor_ticker")
                if "ts_code" in history.columns
                else pl.lit("", dtype=pl.String).alias("_anchor_ticker")
            ),
            pl.col("board").cast(pl.String).alias("_anchor_board")
            if "board" in history.columns
            else pl.lit("main", dtype=pl.String).alias("_anchor_board"),
        ]
        prior = (
            history.select(prior_cols)
            .sort(["_anchor_date", "instrument_id"])
            .unique(
                subset=["instrument_id", "_anchor_date"],
                keep="last",
                maintain_order=True,
            )
            .sort(["_anchor_date", "instrument_id"])
        )
        matched = (
            suspended.select("instrument_id", "trade_date", "is_st")
            .sort(["trade_date", "instrument_id"])
            .join_asof(
                prior,
                left_on="trade_date",
                right_on="_anchor_date",
                by="instrument_id",
                strategy="backward",
                allow_exact_matches=False,
                check_sortedness=False,
            )
            .filter(pl.col("_anchor_close").is_not_null())
        )
        if matched.is_empty():
            return None
        return matched.select(
            pl.col("instrument_id").cast(pl.Int64),
            pl.col("trade_date").cast(pl.Date),
            pl.col("_anchor_ticker").alias("ticker"),
            pl.col("_anchor_board").alias("board"),
            pl.col("_anchor_close").alias("open"),
            pl.col("_anchor_close").alias("high"),
            pl.col("_anchor_close").alias("low"),
            pl.col("_anchor_close").alias("close"),
            pl.col("_anchor_close").alias("pre_close"),
            pl.lit(0.0, dtype=pl.Float64).alias("volume"),
            pl.lit(0.0, dtype=pl.Float64).alias("amount"),
            pl.col("_anchor_adj").alias("adj_factor"),
            pl.lit(None, dtype=pl.Float64).alias("up_limit"),
            pl.lit(None, dtype=pl.Float64).alias("down_limit"),
            pl.lit(None, dtype=pl.Float64).alias("limit_up"),
            pl.lit(None, dtype=pl.Float64).alias("limit_down"),
            pl.lit(True, dtype=pl.Boolean).alias("is_suspended"),
            pl.col("is_st").cast(pl.Boolean).fill_null(False).alias("is_st"),
            pl.lit(False, dtype=pl.Boolean).alias("is_limit_up"),
            pl.lit(False, dtype=pl.Boolean).alias("is_limit_down"),
            pl.lit(False, dtype=pl.Boolean).alias("is_one_word_limit"),
            pl.lit(True, dtype=pl.Boolean).alias("is_valuation_only"),
            pl.col("trade_date").cast(pl.Date).alias("knowledge_date"),
            pl.col("_anchor_date").cast(pl.Date).alias("valuation_date"),
            pl.lit(self.version_id, dtype=pl.String).alias("source_snapshot_id"),
            pl.lit(self.version_id, dtype=pl.String).alias(
                "adjustment_source_snapshot_id"
            ),
        )

    def _within_listing_bounds(self, instrument_id: int, trade_date: date) -> bool:
        bounds = self._roster_bounds.get(instrument_id)
        if bounds is None:
            return True
        list_date, delist_date = bounds
        if list_date is not None and trade_date < list_date:
            return False
        return not (delist_date is not None and trade_date >= delist_date)

    def _attach_stock_reference_and_status(
        self,
        frame: pl.DataFrame,
        *,
        clock: QueryClock,
        instrument_ids: list[int],
    ) -> pl.DataFrame:
        if frame.is_empty():
            return frame
        out = frame
        if "ticker" not in out.columns or "board" not in out.columns:
            summaries = self._lake_market.reference_store.get_instrument_summaries(
                instrument_ids
            )
            if summaries:
                ref_df = pl.DataFrame(
                    [
                        {
                            "instrument_id": iid,
                            "_ref_ticker": s.vendor_code,
                            "_ref_board": s.board or "main",
                        }
                        for iid, s in summaries.items()
                    ],
                    schema={
                        "instrument_id": pl.Int64,
                        "_ref_ticker": pl.String,
                        "_ref_board": pl.String,
                    },
                )
                out = out.join(ref_df, on="instrument_id", how="left")
                exprs: list[pl.Expr] = []
                if "ticker" not in frame.columns:
                    exprs.append(pl.col("_ref_ticker").fill_null("").alias("ticker"))
                if "board" not in frame.columns:
                    exprs.append(pl.col("_ref_board").fill_null("main").alias("board"))
                out = out.with_columns(exprs).drop(["_ref_ticker", "_ref_board"])
        if "is_st" not in out.columns:
            spine = EvaluationSpine(
                frame=out.select("instrument_id", "trade_date"),
                decision_phase=ClockPhase.POST_CLOSE,
            )
            st_aligned = self._lake_market.query_aligned(
                "ref_security_status_intervals",
                spine=spine,
                clock=clock,
                columns=("is_st",),
            )
            if "is_st" in st_aligned.columns:
                out = out.with_columns(
                    st_aligned.get_column("is_st")
                    .cast(pl.Boolean, strict=False)
                    .fill_null(False)
                    .alias("is_st")
                )
            else:
                out = out.with_columns(pl.lit(False, dtype=pl.Boolean).alias("is_st"))
        return out

    def _attach_etf_reference(
        self,
        frame: pl.DataFrame,
        *,
        instrument_ids: list[int],
    ) -> pl.DataFrame:
        if frame.is_empty():
            return frame
        need_ticker = "ticker" not in frame.columns
        need_limit = "price_limit_rate" not in frame.columns
        if not need_ticker and not need_limit:
            return frame
        summaries = self._lake_market.reference_store.get_instrument_summaries(
            instrument_ids
        )
        profiles = self._lake_market.reference_store.list_etf_profiles()
        rows: list[dict[str, object]] = []
        for iid in dict.fromkeys(instrument_ids):
            summary = summaries.get(iid)
            prof = profiles.get(iid)
            rows.append(
                {
                    "instrument_id": iid,
                    "_ref_ticker": summary.vendor_code if summary is not None else "",
                    "_ref_limit_rate": float(prof.price_limit_rate)
                    if prof is not None
                    else DEFAULT_ETF_LIMIT_PCT,
                }
            )
        if not rows:
            return frame
        ref_df = pl.DataFrame(
            rows,
            schema={
                "instrument_id": pl.Int64,
                "_ref_ticker": pl.String,
                "_ref_limit_rate": pl.Float64,
            },
        )
        out = frame.join(ref_df, on="instrument_id", how="left")
        exprs: list[pl.Expr] = []
        if need_ticker:
            exprs.append(pl.col("_ref_ticker").fill_null("").alias("ticker"))
        if need_limit:
            exprs.append(
                pl.col("_ref_limit_rate")
                .fill_null(DEFAULT_ETF_LIMIT_PCT)
                .alias("price_limit_rate")
            )
        return out.with_columns(exprs).drop(["_ref_ticker", "_ref_limit_rate"])

    def _load_stock_bars(
        self,
        *,
        start: date,
        end: date,
        clock: QueryClock,
        instrument_ids: list[int],
        adj: _AdjMode,
    ) -> pl.DataFrame:
        frame = self._lake_market.bars(
            asset_class="stock",
            clock=clock,
            start=start,
            end=end,
            instrument_ids=instrument_ids,
            adj=adj,
        )
        frame = self._attach_stock_reference_and_status(
            frame, clock=clock, instrument_ids=instrument_ids
        )
        return _scale_hfq_limits(frame, adj=adj)

    def _load_etf_bars(
        self,
        *,
        start: date,
        end: date,
        clock: QueryClock,
        instrument_ids: list[int],
        adj: _AdjMode,
    ) -> pl.DataFrame:
        frame = self._lake_market.bars(
            asset_class="etf",
            clock=clock,
            start=start,
            end=end,
            instrument_ids=instrument_ids,
            adj=adj,
        )
        frame = self._attach_etf_reference(frame, instrument_ids=instrument_ids)
        return _scale_hfq_limits(frame, adj=adj)

    def _load_asset_bars(
        self,
        *,
        start: date,
        end: date,
        clock: QueryClock,
        instrument_ids: list[int],
        adj: _AdjMode,
    ) -> pl.DataFrame:
        if self._asset_class != "etf":
            return self._load_stock_bars(
                start=start,
                end=end,
                clock=clock,
                instrument_ids=instrument_ids,
                adj=adj,
            )
        return self._load_etf_bars(
            start=start,
            end=end,
            clock=clock,
            instrument_ids=instrument_ids,
            adj=adj,
        )

    def _get_index_bars(
        self,
        query: BarQuery,
        *,
        start: date,
        end: date,
        clock: QueryClock,
    ) -> pl.DataFrame:
        effective_end = min(end, clock.as_of_date)
        if start > effective_end or not query.instruments:
            return pl.DataFrame()
        open_days = [
            d
            for d in self._lake_market.open_trading_dates(start, effective_end)
            if QueryClock.post_close(d) <= clock
        ]
        if not open_days:
            return pl.DataFrame()
        date_spine = EvaluationSpine(
            frame=pl.DataFrame(
                {"trade_date": open_days}, schema={"trade_date": pl.Date}
            ),
            decision_phase=ClockPhase.POST_CLOSE,
        )
        parts: list[pl.DataFrame] = []
        for code in dict.fromkeys(query.instruments):
            idx_iid = self._lake_market.reference_store.resolve_instrument_id(code)
            if (
                idx_iid is None
                and self._benchmark_id is not None
                and self._benchmark_ticker is not None
                and code.upper() == self._benchmark_ticker.upper()
            ):
                idx_iid = int(self._benchmark_id)
            if idx_iid is None:
                continue
            aligned = self._lake_market.query_aligned(
                "idx_bar_daily",
                spine=date_spine,
                clock=clock,
                partition_filter={"instrument_id": str(idx_iid)},
            )
            if "close" in aligned.columns:
                part = aligned.filter(pl.col("close").is_not_null())
                if not part.is_empty():
                    parts.append(part)
        if not parts:
            return pl.DataFrame()
        filtered = pl.concat(parts, how="vertical") if len(parts) > 1 else parts[0]
        bench_id = int(self._benchmark_id) if self._benchmark_id is not None else 0
        version_id = self._lake_market.version_id("idx_bar_daily")
        return filtered.with_columns(
            pl.lit(bench_id, dtype=pl.Int64).alias("instrument_id"),
            pl.col("trade_date").alias("knowledge_date"),
            pl.col("trade_date").alias("valuation_date"),
            pl.lit(False).alias("is_suspended"),
            pl.lit(None, dtype=pl.Float64).alias("limit_up"),
            pl.lit(None, dtype=pl.Float64).alias("limit_down"),
            pl.lit(version_id).alias("source_snapshot_id"),
        ).sort(["instrument_id", "trade_date"])

    def _get_mixed_stock_etf_bars(
        self,
        *,
        query: BarQuery,
        start: date,
        end: date,
        clock: QueryClock,
        instrument_ids: list[int],
        adj: _AdjMode,
    ) -> pl.DataFrame:
        stock_ids = [
            iid for iid in instrument_ids if iid not in self._etf_instrument_ids
        ]
        etf_ids = [iid for iid in instrument_ids if iid in self._etf_instrument_ids]
        parts: list[pl.DataFrame] = []
        if stock_ids:
            s_enriched = self._load_enriched_stock_subset(
                query=query,
                start=start,
                end=end,
                clock=clock,
                stock_ids=stock_ids,
                adj=adj,
            )
            if not s_enriched.is_empty():
                parts.append(s_enriched)
        if etf_ids:
            e_frame = self._load_etf_bars(
                start=start, end=end, clock=clock, instrument_ids=etf_ids, adj=adj
            )
            if not e_frame.is_empty():
                parts.append(
                    _enrich_bar_frame(
                        e_frame,
                        asset_class="etf",
                        version_id=self._lake_market.version_id("etf_bar_daily"),
                        already_adjusted=(adj != "none"),
                    )
                )
        if not parts:
            return pl.DataFrame()
        if len(parts) == 1:
            return parts[0]
        return pl.concat(parts, how="diagonal_relaxed").sort(
            ["instrument_id", "trade_date"]
        )

    def _load_enriched_stock_subset(
        self,
        *,
        query: BarQuery,
        start: date,
        end: date,
        clock: QueryClock,
        stock_ids: list[int],
        adj: _AdjMode,
    ) -> pl.DataFrame:
        s_frame = self._load_stock_bars(
            start=start, end=end, clock=clock, instrument_ids=stock_ids, adj=adj
        )
        s_enriched = (
            _enrich_bar_frame(
                s_frame,
                asset_class="stock",
                version_id=self._lake_market.version_id("eq_bar_daily"),
                already_adjusted=(adj != "none"),
            )
            if not s_frame.is_empty()
            else s_frame
        )
        s_has_unpriced = (
            query.with_execution_state
            and not s_enriched.is_empty()
            and "is_suspended" in s_enriched.columns
            and "close" in s_enriched.columns
            and s_enriched.filter(
                pl.col("is_suspended").fill_null(False) & pl.col("close").is_null()
            ).height
            > 0
        )
        has_status = (
            self._stock_status is not None and not self._stock_status.is_empty()
        )
        if query.with_execution_state and (has_status or s_has_unpriced):
            return self._attach_stock_status_and_carry_marks(
                s_enriched,
                start=start,
                end=end,
                clock=clock,
                instrument_ids=stock_ids,
                adj=adj,
            )
        return s_enriched

    def get_schedule(self, start: str, end: str) -> pl.DataFrame:
        """Return open trading days in ``[start, end]`` from Tier 2 control store."""
        calendar = self._lake_market.calendar(start, end)
        return self._lake_market.open_trading_schedule(calendar, start, end)

    def get_instruments(self, query: InstrumentQuery) -> pl.DataFrame:
        """Return matching instruments from Tier 2 ``instrument_master``."""
        rows = self._lake_market.reference_store.list_instruments(
            asset_class=query.asset_class,
            exchange=query.exchange,
        )
        if not rows:
            return pl.DataFrame()
        return pl.DataFrame(
            [
                {
                    "instrument_id": row.instrument_id,
                    "ts_code": row.ts_code,
                    "ticker": row.ticker,
                    "name": row.name,
                    "asset_class": row.asset_class,
                    "exchange": row.exchange,
                    "list_date": row.list_date.isoformat() if row.list_date else None,
                    "delist_date": row.delist_date.isoformat()
                    if row.delist_date
                    else None,
                }
                for row in rows
            ],
            schema={
                "instrument_id": pl.Int64,
                "ts_code": pl.String,
                "ticker": pl.String,
                "name": pl.String,
                "asset_class": pl.String,
                "exchange": pl.String,
                "list_date": pl.String,
                "delist_date": pl.String,
            },
        )

    def get_factor(
        self,
        name: str,
        instruments: tuple[str, ...],
        start: str,
        end: str,
        asof: str | None = None,
    ) -> pl.DataFrame:
        """Return empty factor frame (factors compile over bars/fundamentals)."""
        _ = (name, instruments, start, end, asof)
        return pl.DataFrame(
            schema={
                "instrument_id": pl.Int64,
                "trade_date": pl.Date,
                "value": pl.Float64,
            }
        )

    def fundamental_snapshot(
        self,
        instrument_ids: Sequence[InstrumentId],
        as_of_date: date,
    ) -> pl.DataFrame:
        """Return PIT financial TTM snapshot from ``fin_metric_vintages``."""
        empty_schema = {
            "instrument_id": pl.Int64,
            "roe": pl.Float64,
            "net_margin": pl.Float64,
            "eps": pl.Float64,
        }
        ids = [int(iid) for iid in instrument_ids]
        if not ids:
            return pl.DataFrame(schema=empty_schema)
        clock = min(
            financial_knowledge_clock(self._lake_market.reference_store, as_of_date),
            self._clock,
        )
        spine = EvaluationSpine(
            frame=pl.DataFrame(
                {
                    "instrument_id": ids,
                    "trade_date": [clock.as_of_date] * len(ids),
                },
                schema={"instrument_id": pl.Int64, "trade_date": pl.Date},
            ),
            decision_phase=clock.clock_phase,
        )
        aligned = self._lake_market.query_aligned(
            "fin_metric_vintages",
            spine=spine,
            clock=clock,
            columns=(
                "roe_ttm",
                "roe_q",
                "net_margin",
                "eps_ttm",
                "eps_q",
                "_anchor_period_end",
            ),
            vintage_spec=VintageAlignSpec(
                fiscal_lags=(0,),
                prevent_period_regression=True,
                dual_ttm_anchor=True,
                max_announcement_date=as_of_date,
            ),
        )
        populated = aligned.filter(pl.col("_anchor_period_end").is_not_null())
        if populated.is_empty():
            return pl.DataFrame(schema=empty_schema)
        return populated.with_columns(
            pl.coalesce(["roe_ttm", "roe_q"]).alias("roe"),
            pl.col("net_margin").cast(pl.Float64),
            pl.coalesce(["eps_ttm", "eps_q"]).alias("eps"),
        ).sort("instrument_id")

    def classification_snapshot(
        self,
        instrument_ids: Sequence[InstrumentId],
        as_of_date: date,
    ) -> pl.DataFrame:
        """Return PIT industry snapshot from ``ref_industry_intervals``."""
        empty_schema = {"instrument_id": pl.Int64, "sector_id": pl.String}
        ids = [int(iid) for iid in instrument_ids]
        if not ids:
            return pl.DataFrame(schema=empty_schema)
        clock = min(QueryClock.post_close(as_of_date), self._clock)
        spine = EvaluationSpine(
            frame=pl.DataFrame(
                {
                    "instrument_id": ids,
                    "trade_date": [clock.as_of_date] * len(ids),
                },
                schema={"instrument_id": pl.Int64, "trade_date": pl.Date},
            ),
            decision_phase=clock.clock_phase,
        )
        frame = self._lake_market.query_aligned(
            "ref_industry_intervals",
            spine=spine,
            clock=clock,
            columns=("l1_code",),
            partition_filter={"taxonomy": "sw_pit"},
        )
        populated = frame.filter(pl.col("l1_code").is_not_null())
        if populated.is_empty():
            return pl.DataFrame(schema=empty_schema)
        return populated.select(
            pl.col("instrument_id").cast(pl.Int64),
            pl.col("l1_code").cast(pl.String).alias("sector_id"),
        ).sort("instrument_id")
