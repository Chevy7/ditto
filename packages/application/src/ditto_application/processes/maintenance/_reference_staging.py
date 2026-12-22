"""Stage 3: Offline ``reference.sqlite v2 -> v3`` upgrade and master enrichment."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Final

import polars as pl
from ditto_data.ingestion.fetchers.cn_macro import (
    CN_BOND_CODE_TO_RATE_VENDOR_CODE,
    US_BOND_CODE_TO_RATE_VENDOR_CODE,
)
from ditto_data.lake.intervals import SW_2021_CUTOVER_DATE
from ditto_data.reference.store import (
    InstrumentRegistrationSpec,
    ReferenceStore,
    reference_store_migrations,
)
from ditto_kernel.reference import (
    ETFProfileRow,
    FuturesProductRow,
    MarketRegion,
    TaxonomySectorRow,
)
from ditto_platform.foundation.db.sqlite_migrator import run_sqlite_migrations

from ditto_application.processes.maintenance._migration_contracts import (
    DiscoveredPartition,
    verify_sqlite_integrity_and_checkpoint,
)

__all__ = [
    "stage_reference_v3",
]

_FUTURES_PRODUCT_META: Final[dict[str, tuple[str, float, float]]] = {
    "IF": ("000300.SH", 300.0, 0.12),
    "IH": ("000016.SH", 300.0, 0.12),
    "IC": ("000905.SH", 200.0, 0.14),
    "IM": ("000852.SH", 200.0, 0.14),
}

_US_GLOBAL_INDEX_CODES: Final[frozenset[str]] = frozenset(
    {"SPX", "DJI", "IXIC", "RUT", "NDX", "SOX", "VIX"}
)
_HK_GLOBAL_INDEX_CODES: Final[frozenset[str]] = frozenset({"HSI", "HKTECH"})
_REFERENCE_V3_VERSION: Final[int] = 3


def _infer_cn_index_exchange(code: str) -> str:
    upper = code.strip().upper()
    if upper.endswith(".SH"):
        return "SSE"
    if upper.endswith(".SZ"):
        return "SZSE"
    if upper.endswith(".CSI"):
        return "CSI"
    if upper.endswith(".SI"):
        return "SW"
    return "INDEX"


def _infer_global_index_region_currency(code: str) -> tuple[MarketRegion, str]:
    upper = code.strip().upper()
    if upper in _US_GLOBAL_INDEX_CODES:
        return "US", "USD"
    if upper in _HK_GLOBAL_INDEX_CODES:
        return "HK", "HKD"
    return "GLOBAL", "USD"


def _scan_files_by_old_key(
    discovered: list[DiscoveredPartition],
) -> dict[str, list[Path]]:
    by_key: dict[str, list[Path]] = {}
    for item in discovered:
        by_key.setdefault(item.entry.old_key, []).append(item.path)
    return by_key


def _snapshot_v2_null_etf_profile_ids(conn: sqlite3.Connection) -> set[int]:
    """Capture v2 ETF ``instrument_id``s missing profile attributes before v3 SQL."""
    uv_row = conn.execute("PRAGMA user_version").fetchone()
    if uv_row is None or int(uv_row[0]) >= _REFERENCE_V3_VERSION:
        return set()
    tables = {
        str(r[0])
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
    }
    if "instrument_master" not in tables:
        return set()
    cols = {
        str(r[1])
        for r in conn.execute("PRAGMA table_info(instrument_master)").fetchall()
    }
    null_checks = [
        f"{col} IS NULL"
        for col in (
            "etf_category",
            "settlement_cycle",
            "price_limit_rate",
            "nav_lag_days",
        )
        if col in cols
    ]
    if not null_checks:
        return set()
    where_null = " OR ".join(null_checks)
    rows = conn.execute(
        f"SELECT instrument_id FROM instrument_master "  # noqa: S608
        f"WHERE asset_class = 'etf' AND ({where_null})"
    ).fetchall()
    return {int(r[0]) for r in rows}


def _collect_etf_profile_latest(etf_files: list[Path]) -> pl.DataFrame:
    wanted_cols = [
        "instrument_id",
        "trade_date",
        "etf_category",
        "settlement_cycle",
        "price_limit_rate",
    ]
    parts: list[pl.DataFrame] = []
    for path in etf_files:
        sch = pl.read_parquet_schema(path)
        present = [c for c in wanted_cols if c in sch]
        if "instrument_id" not in present:
            continue
        frame = pl.scan_parquet(path).select(present).collect()
        if not frame.is_empty():
            parts.append(frame)
    if not parts:
        return pl.DataFrame()
    combined = pl.concat(parts, how="diagonal_relaxed")
    if "trade_date" in combined.columns:
        combined = combined.sort(["instrument_id", "trade_date"])
    return combined.unique(subset=["instrument_id"], keep="last")


def _enrich_etf_profiles(
    ref_store: ReferenceStore,
    etf_files: list[Path],
    *,
    fallback_etf_ids: set[int],
) -> int:
    """Backfill missing or SQL-defaulted ``etf_profile`` rows from local ETF Parquet."""
    if not etf_files:
        return 0
    latest = _collect_etf_profile_latest(etf_files)
    if latest.is_empty():
        return 0
    existing_profiles = ref_store.list_etf_profiles()
    known_instruments = {
        row.instrument_id for row in ref_store.list_instruments(asset_class="etf")
    }
    to_upsert: list[ETFProfileRow] = []
    for row in latest.iter_rows(named=True):
        raw_iid = row.get("instrument_id")
        if raw_iid is None:
            continue
        iid = int(raw_iid)
        if iid not in known_instruments:
            continue
        existing = existing_profiles.get(iid)
        if existing is not None and iid not in fallback_etf_ids:
            continue
        raw_cat = row.get("etf_category")
        cat_str = str(raw_cat).strip() if raw_cat is not None else ""
        cat = cat_str or (existing.etf_category if existing is not None else "other")
        raw_settle = row.get("settlement_cycle")
        settle = (
            int(raw_settle)
            if raw_settle is not None
            else (existing.settlement_days if existing is not None else 1)
        )
        raw_limit = row.get("price_limit_rate")
        limit_rate = (
            float(raw_limit)
            if raw_limit is not None
            else (existing.price_limit_rate if existing is not None else 0.10)
        )
        nav_lag = 1 if cat.lower() in {"qdii", "cross_border", "overseas"} else 0
        candidate = ETFProfileRow(
            instrument_id=iid,
            etf_category=cat,
            settlement_days=settle,
            price_limit_rate=limit_rate,
            nav_lag_days=nav_lag,
            underlying_index_id=(
                existing.underlying_index_id if existing is not None else None
            ),
        )
        if existing is None or candidate != existing:
            to_upsert.append(candidate)
    return ref_store.upsert_etf_profiles(to_upsert) if to_upsert else 0


def _collect_index_codes(
    by_key: dict[str, list[Path]],
) -> tuple[set[str], set[str]]:
    cn_codes: set[str] = set()
    global_codes: set[str] = set()
    for path in by_key.get("idx_bars_daily", []):
        sch = pl.read_parquet_schema(path)
        if "index_code" not in sch:
            continue
        cols = ["index_code", "market"] if "market" in sch else ["index_code"]
        df = pl.scan_parquet(path).select(cols).unique().collect()
        for row in df.iter_rows(named=True):
            code = str(row.get("index_code") or "").strip().upper()
            if not code:
                continue
            market = str(row.get("market") or "CN").strip().upper()
            (global_codes if market == "GLOBAL" else cn_codes).add(code)

    for key in ("idx_valuation_daily", "idx_constituent_weights_monthly"):
        for path in by_key.get(key, []):
            if "index_code" not in pl.read_parquet_schema(path):
                continue
            codes = (
                pl.scan_parquet(path)
                .select("index_code")
                .drop_nulls()
                .unique()
                .collect()
                .get_column("index_code")
                .to_list()
            )
            for raw_code in codes:
                code = str(raw_code).strip().upper()
                if code and code not in global_codes:
                    cn_codes.add(code)
    return cn_codes, global_codes


def _enrich_index_instruments(
    ref_store: ReferenceStore,
    by_key: dict[str, list[Path]],
) -> int:
    """Deterministically register all domestic CN/SW and global index codes."""
    cn_codes, global_codes = _collect_index_codes(by_key)
    specs: list[InstrumentRegistrationSpec] = [
        InstrumentRegistrationSpec(
            asset_class="index",
            vendor_code=code,
            exchange=_infer_cn_index_exchange(code),
            ticker=code.split(".", 1)[0],
            name=code,
            market_region="CN",
            currency="CNY",
        )
        for code in sorted(cn_codes)
    ]
    for code in sorted(global_codes):
        region, currency = _infer_global_index_region_currency(code)
        specs.append(
            InstrumentRegistrationSpec(
                asset_class="index",
                vendor_code=code,
                exchange="GLOBAL",
                ticker=code,
                name=code,
                market_region=region,
                currency=currency,
            )
        )
    return len(ref_store.register_instruments(specs)) if specs else 0


def _scan_futures_product_spots(fut_files: list[Path]) -> dict[str, str | None]:
    prod_to_spot: dict[str, str | None] = {}
    for path in fut_files:
        sch = pl.read_parquet_schema(path)
        if "product" not in sch:
            continue
        cols = (
            ["product", "spot_index_code"] if "spot_index_code" in sch else ["product"]
        )
        df = pl.scan_parquet(path).select(cols).unique().collect()
        for row in df.iter_rows(named=True):
            prod = str(row.get("product") or "").strip().upper()
            if not prod:
                continue
            spot_raw = row.get("spot_index_code")
            spot_code = str(spot_raw).strip().upper() if spot_raw else None
            if prod not in prod_to_spot or (prod_to_spot[prod] is None and spot_code):
                prod_to_spot[prod] = spot_code
    return prod_to_spot


def _enrich_futures_products(
    ref_store: ReferenceStore,
    fut_files: list[Path],
) -> tuple[int, int]:
    """Register futures instruments and populate ``futures_product`` specs."""
    if not fut_files:
        return 0, 0
    prod_to_spot = _scan_futures_product_spots(fut_files)
    if not prod_to_spot:
        return 0, 0

    spot_specs: list[InstrumentRegistrationSpec] = []
    for prod, spot_code in sorted(prod_to_spot.items()):
        resolved_spot = spot_code or (
            _FUTURES_PRODUCT_META[prod][0] if prod in _FUTURES_PRODUCT_META else None
        )
        if resolved_spot:
            spot_specs.append(
                InstrumentRegistrationSpec(
                    asset_class="index",
                    vendor_code=resolved_spot,
                    exchange=_infer_cn_index_exchange(resolved_spot),
                    ticker=resolved_spot.split(".", 1)[0],
                    name=resolved_spot,
                    market_region="CN",
                    currency="CNY",
                )
            )
    spot_ids = ref_store.register_instruments(spot_specs) if spot_specs else {}
    fut_ids = ref_store.register_instruments(
        [
            InstrumentRegistrationSpec(
                asset_class="futures",
                vendor_code=prod,
                exchange="CFFEX",
                ticker=prod,
                name=f"CFFEX {prod} Index Futures",
                market_region="CN",
                currency="CNY",
            )
            for prod in sorted(prod_to_spot)
        ]
    )

    fp_rows: list[FuturesProductRow] = []
    for prod in sorted(prod_to_spot):
        fut_iid = fut_ids.get(prod)
        if fut_iid is None:
            continue
        meta = _FUTURES_PRODUCT_META.get(prod)
        spot_code = prod_to_spot[prod] or (meta[0] if meta is not None else None)
        spot_iid = spot_ids.get(spot_code) if spot_code is not None else None
        if spot_iid is None and spot_code is not None:
            spot_iid = ref_store.resolve_instrument_id(spot_code)
        fp_rows.append(
            FuturesProductRow(
                product_code=prod,
                instrument_id=fut_iid,
                spot_instrument_id=spot_iid,
                exchange="CFFEX",
                contract_multiplier=meta[1] if meta is not None else 200.0,
                default_margin_ratio=meta[2] if meta is not None else 0.12,
            )
        )
    written_fp = ref_store.upsert_futures_products(fp_rows) if fp_rows else 0
    return len(fut_ids), written_fp


def _enrich_rate_instruments(
    ref_store: ReferenceStore,
    by_key: dict[str, list[Path]],
) -> int:
    """Register CN and US sovereign yield benchmark tenors as ``rate`` instruments."""
    specs: list[InstrumentRegistrationSpec] = []

    for path in by_key.get("macro_cn_indicators_pit", []):
        sch = pl.read_parquet_schema(path)
        if "indicator_code" not in sch:
            continue
        codes = (
            pl.scan_parquet(path)
            .select("indicator_code")
            .drop_nulls()
            .unique()
            .collect()
            .get_column("indicator_code")
            .to_list()
        )
        for raw_code in codes:
            vendor_code = CN_BOND_CODE_TO_RATE_VENDOR_CODE.get(str(raw_code).strip())
            if vendor_code:
                tenor = vendor_code.removeprefix("CN")
                specs.append(
                    InstrumentRegistrationSpec(
                        asset_class="rate",
                        vendor_code=vendor_code,
                        exchange="CHINABOND",
                        ticker=vendor_code,
                        name=f"China Sovereign Bond Yield {tenor}",
                        market_region="CN",
                        currency="CNY",
                    )
                )

    for path in by_key.get("macro_us_indicators_pit", []):
        sch = pl.read_parquet_schema(path)
        cols = [c for c in ("indicator_code", "series_id") if c in sch]
        if not cols:
            continue
        df = pl.scan_parquet(path).select(cols).unique().collect()
        for row in df.iter_rows(named=True):
            ic = str(row.get("indicator_code") or "").strip()
            sid = str(row.get("series_id") or "").strip()
            vendor_code = US_BOND_CODE_TO_RATE_VENDOR_CODE.get(
                ic
            ) or US_BOND_CODE_TO_RATE_VENDOR_CODE.get(sid)
            if vendor_code:
                specs.append(
                    InstrumentRegistrationSpec(
                        asset_class="rate",
                        vendor_code=vendor_code,
                        exchange="FRED",
                        ticker=vendor_code,
                        name=f"US Treasury Yield {vendor_code.removeprefix('US')}",
                        market_region="US",
                        currency="USD",
                    )
                )

    if not specs:
        return 0
    return len(ref_store.register_instruments(specs))


def _enrich_fx_and_commodity_instruments(
    ref_store: ReferenceStore,
    fx_cmd_files: list[Path],
) -> int:
    """Register FX currency pairs (``fx``) and spot precious metals (``commodity``)."""
    if not fx_cmd_files:
        return 0
    specs: list[InstrumentRegistrationSpec] = []
    for path in fx_cmd_files:
        sch = pl.read_parquet_schema(path)
        if "symbol" not in sch:
            continue
        cols = ["symbol", "category"] if "category" in sch else ["symbol"]
        df = pl.scan_parquet(path).select(cols).unique().collect()
        for row in df.iter_rows(named=True):
            sym = str(row.get("symbol") or "").strip().upper()
            if not sym:
                continue
            cat = str(row.get("category") or "fx").strip().lower()
            asset_class = "commodity" if cat == "commodity" else "fx"
            specs.append(
                InstrumentRegistrationSpec(
                    asset_class=asset_class,
                    vendor_code=sym,
                    exchange="FXCM",
                    ticker=sym,
                    name=sym,
                    market_region="GLOBAL",
                    currency="USD",
                )
            )
    if not specs:
        return 0
    return len(ref_store.register_instruments(specs))


def _extract_sw_sector_entries(
    df: pl.DataFrame,
    taxonomy: str,
) -> dict[str, TaxonomySectorRow]:
    """Extract deterministic level 1-3 sector dictionary entries for one SW taxonomy."""
    level_specs = (
        (1, "l1_code", "l1_name", None),
        (2, "l2_code", "l2_name", "l1_code"),
        (3, "l3_code", "l3_name", "l2_code"),
    )
    by_code: dict[str, TaxonomySectorRow] = {}
    if df.is_empty():
        return by_code
    for level, code_col, name_col, parent_col in level_specs:
        if code_col not in df.columns or name_col not in df.columns:
            continue
        cols = [code_col, name_col] + (
            [parent_col] if parent_col and parent_col in df.columns else []
        )
        sub = (
            df.select(cols).drop_nulls(subset=[code_col, name_col]).unique().sort(cols)
        )
        for item in sub.iter_rows(named=True):
            code = str(item[code_col]).strip()
            name = str(item[name_col]).strip()
            if not code or not name or code in by_code:
                continue
            parent = (
                str(item[parent_col]).strip()
                if parent_col and item.get(parent_col) is not None
                else None
            )
            by_code[code] = TaxonomySectorRow(
                taxonomy=taxonomy,
                sector_code=code,
                sector_name=name,
                level=level,
                parent_code=parent or None,
            )
    return by_code


def _collect_sw_taxonomy_rows(
    paths: list[Path],
) -> list[TaxonomySectorRow]:
    """Collect taxonomy-scoped SW sector rows without cross-taxonomy pollution."""
    if not paths:
        return []
    frames = [pl.read_parquet(p) for p in paths]
    combined = pl.concat(
        [f for f in frames if not f.is_empty()], how="diagonal_relaxed"
    )
    if combined.is_empty():
        return []

    if "taxonomy" in combined.columns:
        sw2014_df = combined.filter(pl.col("taxonomy") == "sw_2014")
        sw2021_df = combined.filter(pl.col("taxonomy") == "sw_2021")
        if sw2014_df.is_empty() and sw2021_df.is_empty():
            sw2021_df = combined
    elif "effective_from" in combined.columns:
        eff = pl.col("effective_from").cast(pl.Date)
        sw2014_df = combined.filter(eff < SW_2021_CUTOVER_DATE)
        sw2021_df = combined
    else:
        sw2014_df = combined.head(0)
        sw2021_df = combined

    by_2014 = _extract_sw_sector_entries(sw2014_df, "sw_2014")
    by_2021 = _extract_sw_sector_entries(sw2021_df, "sw_2021")
    # Build sw_pit: sw_2021 overrides shared codes; sw_2014 fills retired codes.
    by_pit: dict[str, TaxonomySectorRow] = {}
    for code, row in sorted(by_2014.items()):
        by_pit[code] = TaxonomySectorRow(
            taxonomy="sw_pit",
            sector_code=row.sector_code,
            sector_name=row.sector_name,
            level=row.level,
            parent_code=row.parent_code,
        )
    for code, row in sorted(by_2021.items()):
        by_pit[code] = TaxonomySectorRow(
            taxonomy="sw_pit",
            sector_code=row.sector_code,
            sector_name=row.sector_name,
            level=row.level,
            parent_code=row.parent_code,
        )

    return [
        *by_2014.values(),
        *by_2021.values(),
        *by_pit.values(),
    ]


def _collect_ths_taxonomy_rows(
    paths: list[Path],
) -> list[TaxonomySectorRow]:
    seen: set[str] = set()
    rows: list[TaxonomySectorRow] = []
    for path in paths:
        sch = pl.read_parquet_schema(path)
        if not {"sector_code", "sector_name"}.issubset(sch):
            continue
        sub = (
            pl.scan_parquet(path)
            .select("sector_code", "sector_name")
            .drop_nulls()
            .unique()
            .sort(["sector_code", "sector_name"])
            .collect()
        )
        for code_raw, name_raw in sub.iter_rows():
            code = str(code_raw).strip()
            name = str(name_raw).strip()
            if not code or not name or code in seen:
                continue
            seen.add(code)
            rows.append(
                TaxonomySectorRow(
                    taxonomy="ths",
                    sector_code=code,
                    sector_name=name,
                    level=1,
                    parent_code=None,
                )
            )
    return rows


def _enrich_taxonomy_sectors(
    ref_store: ReferenceStore,
    by_key: dict[str, list[Path]],
) -> int:
    """Populate ``taxonomy_sector`` from Shenwan membership and THS sector flow."""
    rows = _collect_sw_taxonomy_rows(
        by_key.get("ref_industry_membership_intervals", [])
    )
    rows.extend(
        _collect_ths_taxonomy_rows(by_key.get("idx_ths_sector_moneyflow_daily", []))
    )
    return ref_store.upsert_taxonomy_sectors(rows) if rows else 0


def stage_reference_v3(
    *,
    state_root: Path,
    source_ref_db: Path,
    staged_ref_db: Path,
    discovered: list[DiscoveredPartition],
) -> tuple[ReferenceStore, dict[str, int]]:
    """
    Upgrade a staging copy of ``reference.sqlite`` to v3 and enrich offline.

    Zero network calls. Preserves 100% of existing ``instrument_id`` mappings,
    backfills NULL v2 ETF attributes from local Parquet, and deterministically
    registers newly managed asset classes (index, futures, rate, fx, commodity)
    plus ``futures_product`` and ``taxonomy_sector``.
    """
    staged_ref_db.parent.mkdir(parents=True, exist_ok=True)
    fallback_etf_ids: set[int] = set()
    if source_ref_db.is_file():
        with (
            closing(sqlite3.connect(str(source_ref_db), timeout=30.0)) as src_conn,
            closing(sqlite3.connect(str(staged_ref_db), timeout=30.0)) as dst_conn,
        ):
            src_conn.backup(dst_conn)
            fallback_etf_ids = _snapshot_v2_null_etf_profile_ids(dst_conn)
            dst_conn.execute("PRAGMA journal_mode = WAL")
            dst_conn.execute("PRAGMA synchronous = NORMAL")
            run_sqlite_migrations(dst_conn, reference_store_migrations())
    else:
        with closing(sqlite3.connect(str(staged_ref_db), timeout=30.0)) as dst_conn:
            dst_conn.execute("PRAGMA journal_mode = WAL")
            dst_conn.execute("PRAGMA synchronous = NORMAL")
            run_sqlite_migrations(dst_conn, reference_store_migrations())

    ref_store = ReferenceStore(state_root, db_path=staged_ref_db)
    by_key = _scan_files_by_old_key(discovered)

    etf_profiles = _enrich_etf_profiles(
        ref_store,
        by_key.get("etf_bars_nav_daily", []),
        fallback_etf_ids=fallback_etf_ids,
    )
    idx_registered = _enrich_index_instruments(ref_store, by_key)
    fut_registered, fut_products = _enrich_futures_products(
        ref_store, by_key.get("fut_index_basis_daily", [])
    )
    rate_registered = _enrich_rate_instruments(ref_store, by_key)
    fx_cmd_registered = _enrich_fx_and_commodity_instruments(
        ref_store, by_key.get("mkt_fx_commodity_bars_daily", [])
    )
    taxonomy_sectors = _enrich_taxonomy_sectors(ref_store, by_key)

    verify_sqlite_integrity_and_checkpoint(
        staged_ref_db, label="Staged reference.sqlite v3"
    )

    enrichment = {
        "etf_profiles_backfilled": etf_profiles,
        "index_instruments_registered": idx_registered,
        "futures_instruments_registered": fut_registered,
        "futures_products_upserted": fut_products,
        "rate_instruments_registered": rate_registered,
        "fx_commodity_instruments_registered": fx_cmd_registered,
        "taxonomy_sectors_upserted": taxonomy_sectors,
    }
    return ref_store, enrichment
