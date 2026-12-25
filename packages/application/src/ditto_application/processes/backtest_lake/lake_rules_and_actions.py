"""Data Layer v2 QueryClock DataProvider and InstrumentRules helpers."""

from __future__ import annotations

import hashlib
import json
import os
from bisect import bisect_right
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from functools import cache
from math import isfinite
from pathlib import Path
from typing import Literal, Protocol, cast

import polars as pl
from ditto_backtest.errors import BacktestError
from ditto_execution.reality.ordinary_equity import (
    CashEquityListing,
    ExecutionInputConflict,
    cash_stock_board,
    stock_execution_bounds,
    stock_rule_history,
)
from ditto_execution.reality.ordinary_etf import etf_rule_history
from ditto_execution.reality.price_limits import compute_price_limit_bounds
from ditto_execution.rules import InMemoryRuleProvider
from ditto_kernel.etf_taxonomy import (
    etf_board_segment_label,
    resolve_etf_board_segment,
)
from ditto_kernel.identity import InstrumentId
from ditto_kernel.lake_alignment import (
    EvaluationSpine,
    EventWindowSpec,
    VintageAlignSpec,
)
from ditto_kernel.microstructure import (
    effective_list_bound,
    normalize_board,
    resolve_instrument_microstructure,
)
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import (
    InstrumentMasterRow,
    ReferenceReaderPort,
    default_cn_equity_par_value,
)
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

__all__ = [
    "FULL_MARKET_UNIVERSES",
    "LakeBacktestMarketPort",
    "ShareConversionsSourceMeta",
    "assert_lake_version_usable",
    "attach_ordinary_rule_descriptions",
    "build_lake_etf_instrument_rules",
    "build_lake_instrument_rules",
    "build_lake_market_transform",
    "build_lake_mixed_instrument_rules",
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
    prefix = "lake:"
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
    payload: object = json.loads(raw_bytes)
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
        return explicit_id, (row.vendor_code if row is not None else benchmark_code)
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
        if benchmark_code in {row.vendor_code, row.ticker}:
            return InstrumentId(row.instrument_id), row.vendor_code
    return None, benchmark_code


def _etf_board_segment(raw_category: str | None) -> str:
    return resolve_etf_board_segment(raw_category)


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
            par_value=row.par_value,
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
            par_value=row.par_value,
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
    category = etf_board_segment_label(definition.board_segment)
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
            compute_price_limit_bounds(
                float(previous),
                rule.price_limit_pct,
                tick_size=definition.tick_size,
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
    *,
    par_value: float | None = None,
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
    code = str(row.get("ticker") or "")
    nominal = (
        float(par_value)
        if par_value is not None
        else default_cn_equity_par_value(ticker=code, asset_class="stock")
    )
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
    par_value: float | None = None,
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
            _stock_share_distribution_terms(row, ex_date, par_value=par_value)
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
    ticker_by_id = lake_market.reference_store.get_tickers_by_ids(instrument_ids)
    par_by_id: dict[int, float] = {}
    if asset_class == "stock":
        for iid in instrument_ids:
            inst_meta = lake_market.reference_store.get_instrument(int(iid))
            if inst_meta is not None:
                par_by_id[int(iid)] = inst_meta.par_value
    version_id = lake_market.version_id(dataset_key)
    distributions: list[Distribution] = []
    for row in frame.to_dicts():
        iid_val = row.get("instrument_id")
        if not row.get("ticker") and isinstance(iid_val, int):
            row["ticker"] = ticker_by_id.get(iid_val, "")
        row_par = par_by_id.get(iid_val) if isinstance(iid_val, int) else None
        dist = _build_distribution_from_row(
            row,
            asset_class=asset_class,
            window=(start, end),
            version_id=version_id,
            par_value=row_par,
        )
        if dist is not None:
            distributions.append(dist)
    return tuple(distributions)
