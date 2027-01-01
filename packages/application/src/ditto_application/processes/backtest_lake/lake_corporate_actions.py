"""Data Layer v2 QueryClock roster, metadata & corporate-action loaders."""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from math import isfinite
from pathlib import Path
from typing import Literal, Protocol, cast

import polars as pl
from ditto_backtest.errors import BacktestError
from ditto_kernel.etf_taxonomy import evaluate_etf_master_eligibility
from ditto_kernel.identity import InstrumentId
from ditto_kernel.lake_alignment import (
    EvaluationSpine,
    EventWindowSpec,
    VintageAlignSpec,
)
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import (
    InstrumentMasterRow,
    ReferenceReaderPort,
    default_cn_equity_par_value,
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
    "load_lake_announced_halts",
    "load_lake_cash_dividends",
    "load_lake_etf_reference",
    "load_lake_etf_share_conversions",
    "load_lake_stock_status",
    "resolve_lake_benchmark",
    "resolve_lake_roster",
]

FULL_MARKET_UNIVERSES: frozenset[str] = frozenset(
    {"csi_a_share", "all_a_shares", "full_a_share_history", "a_share_all", "etf_all"}
)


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
    """Narrow PIT lake & reference reader port consumed by ``backtest_lake``."""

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


def rule_declaration_hashes(
    lake_market: LakeBacktestMarketPort,
) -> dict[str, str] | None:
    """Identify optional rule overrides, including explicitly empty fixture roots."""
    directory = _state_root_for_lake(lake_market) / "fixture_meta"
    if not directory.is_dir():
        return None
    hashes: dict[str, str] = {}
    for name in (
        "etf_reference",
        "stock_status",
        "announced_halts",
        "issuer_suspensions",
    ):
        path = directory / f"{name}.parquet"
        if path.is_file():
            with path.open("rb") as stream:
                hashes[name] = hashlib.file_digest(stream, "sha256").hexdigest()
    return hashes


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


def _conversion_path(lake_market: LakeBacktestMarketPort) -> Path | None:
    directory = _state_root_for_lake(lake_market) / "fixture_meta"
    if directory.is_dir():
        path = directory / "etf_share_conversions.parquet"
        return path if path.is_file() else None
    return _resolve_config_conversions_path()


def conversion_declaration_checksum(lake_market: LakeBacktestMarketPort) -> str | None:
    path = _conversion_path(lake_market)
    if path is None:
        return None
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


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
    path = _conversion_path(lake_market)
    if path is None:
        return (), None
    raw_bytes = path.read_bytes()
    checksum = hashlib.sha256(raw_bytes).hexdigest()
    snapshot_id = f"config:etf_share_conversions:{checksum[:16]}"
    received_at = datetime.fromtimestamp(path.stat().st_mtime, tz=UTC).isoformat()
    if path.suffix == ".parquet":
        frame = pl.read_parquet(raw_bytes)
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
    if asset_class == "etf":
        selected = [
            row
            for row in rows
            if evaluate_etf_master_eligibility(
                ticker=row.vendor_code,
                name=row.name,
                asset_class=row.asset_class,
                exchange=row.exchange,
                etf_category=row.etf_category,
                list_date=row.list_date,
                delist_date=row.delist_date,
                target_date=None,
            ).eligible
            and (row.list_date is not None and row.list_date <= end)
            and (row.delist_date is None or row.delist_date > start)
        ]
    else:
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
    index_rows = lake_market.reference_store.list_instruments(
        asset_class="index", search=benchmark_code, limit=5
    )
    for row in index_rows:
        if benchmark_code in {row.vendor_code, row.ticker}:
            return InstrumentId(row.instrument_id), row.vendor_code
    return None, benchmark_code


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
