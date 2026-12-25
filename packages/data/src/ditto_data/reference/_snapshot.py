"""In-memory O(1) master & profile snapshot loader for ``ReferenceStore``."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date

from ditto_kernel.reference import (
    CBProfileRow,
    ETFProfileRow,
    FuturesProductRow,
    InstrumentMasterRow,
    InstrumentSummary,
    MarketRegion,
    ReferenceAssetClass,
    TaxonomySectorRow,
    default_cn_equity_par_value,
)

__all__ = [
    "ReferenceMasterSnapshot",
    "coerce_asset_class",
    "coerce_market_region",
    "load_master_snapshot",
    "parse_optional_date",
    "row_to_instrument",
]


def parse_optional_date(raw: object) -> date | None:
    """Parse an optional ISO date column value."""
    if raw is None or raw == "":
        return None
    if isinstance(raw, date):
        return raw
    return date.fromisoformat(str(raw))


_ASSET_CLASS_MAP: dict[str, ReferenceAssetClass] = {
    "stock": "stock",
    "etf": "etf",
    "index": "index",
    "futures": "futures",
    "cb": "cb",
    "repo": "repo",
    "fx": "fx",
    "commodity": "commodity",
    "crypto": "crypto",
    "rate": "rate",
}

_MARKET_REGION_MAP: dict[str, MarketRegion] = {
    "CN": "CN",
    "HK": "HK",
    "US": "US",
    "GLOBAL": "GLOBAL",
}


def coerce_asset_class(raw: object) -> ReferenceAssetClass:
    """Validate and narrow a SQLite ``asset_class`` string."""
    value = str(raw)
    mapped = _ASSET_CLASS_MAP.get(value)
    if mapped is not None:
        return mapped
    msg = f"Unexpected asset_class in reference.instrument: {value!r}"
    raise ValueError(msg)


def coerce_market_region(raw: object) -> MarketRegion:
    """Validate and narrow a SQLite ``market_region`` string."""
    value = str(raw) if raw is not None else "CN"
    mapped = _MARKET_REGION_MAP.get(value)
    if mapped is not None:
        return mapped
    msg = f"Unexpected market_region in reference.instrument: {value!r}"
    raise ValueError(msg)


def row_to_instrument(
    row: sqlite3.Row,
    etf_profile: ETFProfileRow | None = None,
) -> InstrumentMasterRow:
    """Build ``InstrumentMasterRow`` from ``instrument`` (+ optional ETF) row."""
    keys = set(row.keys())
    if etf_profile is not None:
        etf_category: str | None = etf_profile.etf_category
        settlement_cycle: int | None = etf_profile.settlement_days
        price_limit_rate: float | None = etf_profile.price_limit_rate
        nav_lag_days: int | None = etf_profile.nav_lag_days
    else:
        etf_category = (
            str(row["etf_category"])
            if "etf_category" in keys and row["etf_category"] is not None
            else None
        )
        settlement_cycle = (
            int(row["settlement_days"])
            if "settlement_days" in keys and row["settlement_days"] is not None
            else None
        )
        price_limit_rate = (
            float(row["price_limit_rate"])
            if "price_limit_rate" in keys and row["price_limit_rate"] is not None
            else None
        )
        nav_lag_days = (
            int(row["nav_lag_days"])
            if "nav_lag_days" in keys and row["nav_lag_days"] is not None
            else None
        )
    ticker = str(row["ticker"])
    exchange = str(row["exchange"])
    asset_cls = coerce_asset_class(row["asset_class"])
    par_value = (
        float(row["par_value"])
        if "par_value" in keys and row["par_value"] is not None
        else default_cn_equity_par_value(
            ticker=ticker,
            exchange=exchange,
            asset_class=asset_cls,
        )
    )
    return InstrumentMasterRow(
        instrument_id=int(row["instrument_id"]),
        vendor_code=str(row["vendor_code"]),
        ticker=ticker,
        name=str(row["name"]),
        asset_class=asset_cls,
        exchange=exchange,
        board=str(row["board"]) if row["board"] is not None else None,
        list_date=parse_optional_date(row["list_date"]),
        delist_date=parse_optional_date(row["delist_date"]),
        is_active=bool(row["is_active"]),
        etf_category=etf_category,
        settlement_cycle=settlement_cycle,
        price_limit_rate=price_limit_rate,
        nav_lag_days=nav_lag_days,
        market_region=coerce_market_region(row["market_region"]),
        currency=str(row["currency"]),
        par_value=par_value,
    )


@dataclass(frozen=True, slots=True)
class ReferenceMasterSnapshot:
    """Immutable O(1) in-memory snapshot of all reference master & profile tables."""

    instruments: dict[int, InstrumentMasterRow]
    summaries: dict[int, InstrumentSummary]
    vendor_code_to_id: dict[str, int]
    aliases_by_source_code: dict[
        tuple[str, str], tuple[tuple[date, date | None, int], ...]
    ]
    etf_profiles: dict[int, ETFProfileRow]
    cb_profiles: dict[int, CBProfileRow]
    futures_products: dict[str, FuturesProductRow]
    taxonomy_sectors: dict[tuple[str, str], TaxonomySectorRow]
    taxonomy_sectors_by_taxonomy: dict[str, tuple[TaxonomySectorRow, ...]]
    all_taxonomy_sectors: tuple[TaxonomySectorRow, ...]


def _load_tables_in_tx(conn: sqlite3.Connection) -> ReferenceMasterSnapshot:
    etf_profiles: dict[int, ETFProfileRow] = {}
    for r in conn.execute(
        """
        SELECT instrument_id, etf_category, settlement_days,
               price_limit_rate, nav_lag_days, underlying_index_id
        FROM etf_profile
        """
    ).fetchall():
        iid = int(r["instrument_id"])
        etf_profiles[iid] = ETFProfileRow(
            instrument_id=iid,
            etf_category=str(r["etf_category"]),
            settlement_days=int(r["settlement_days"]),
            price_limit_rate=float(r["price_limit_rate"]),
            nav_lag_days=int(r["nav_lag_days"]),
            underlying_index_id=(
                int(r["underlying_index_id"])
                if r["underlying_index_id"] is not None
                else None
            ),
        )

    inst_cols = {
        str(r["name"]) for r in conn.execute("PRAGMA table_info(instrument)").fetchall()
    }
    inst_sql = (
        """
        SELECT instrument_id, vendor_code, ticker, name, asset_class, exchange,
               board, market_region, currency, par_value,
               list_date, delist_date, is_active
        FROM instrument
        ORDER BY instrument_id ASC
        """
        if "par_value" in inst_cols
        else """
        SELECT instrument_id, vendor_code, ticker, name, asset_class, exchange,
               board, market_region, currency, NULL AS par_value,
               list_date, delist_date, is_active
        FROM instrument
        ORDER BY instrument_id ASC
        """
    )
    instruments: dict[int, InstrumentMasterRow] = {}
    summaries: dict[int, InstrumentSummary] = {}
    vendor_code_to_id: dict[str, int] = {}
    for r in conn.execute(inst_sql).fetchall():
        iid = int(r["instrument_id"])
        inst = row_to_instrument(r, etf_profiles.get(iid))
        instruments[iid] = inst
        vendor_code_to_id[inst.vendor_code] = iid
        summaries[iid] = InstrumentSummary(
            instrument_id=inst.instrument_id,
            vendor_code=inst.vendor_code,
            ticker=inst.ticker,
            name=inst.name,
            asset_class=inst.asset_class,
            exchange=inst.exchange,
            board=inst.board,
            market_region=inst.market_region,
            currency=inst.currency,
        )

    alias_lists: dict[tuple[str, str], list[tuple[date, date | None, int]]] = {}
    for r in conn.execute(
        """
        SELECT source, alias_code, effective_from, effective_to, instrument_id
        FROM instrument_alias
        ORDER BY effective_from DESC
        """
    ).fetchall():
        eff_from = parse_optional_date(r["effective_from"])
        if eff_from is None:
            continue
        eff_to = parse_optional_date(r["effective_to"])
        key = (str(r["source"]), str(r["alias_code"]))
        alias_lists.setdefault(key, []).append(
            (eff_from, eff_to, int(r["instrument_id"]))
        )
    aliases_by_source_code = {k: tuple(v) for k, v in alias_lists.items()}

    cb_profiles: dict[int, CBProfileRow] = {}
    for r in conn.execute(
        """
        SELECT instrument_id, underlying_instrument_id, par_value, issue_size_cny,
               maturity_date, convert_start_date, convert_end_date,
               initial_convert_price, redeem_trigger_ratio, put_trigger_ratio
        FROM cb_profile
        """
    ).fetchall():
        iid = int(r["instrument_id"])
        cb_profiles[iid] = CBProfileRow(
            instrument_id=iid,
            underlying_instrument_id=int(r["underlying_instrument_id"]),
            par_value=float(r["par_value"]),
            issue_size_cny=(
                float(r["issue_size_cny"]) if r["issue_size_cny"] is not None else None
            ),
            maturity_date=parse_optional_date(r["maturity_date"]),
            convert_start_date=parse_optional_date(r["convert_start_date"]),
            convert_end_date=parse_optional_date(r["convert_end_date"]),
            initial_convert_price=(
                float(r["initial_convert_price"])
                if r["initial_convert_price"] is not None
                else None
            ),
            redeem_trigger_ratio=float(r["redeem_trigger_ratio"]),
            put_trigger_ratio=float(r["put_trigger_ratio"]),
        )

    futures_products: dict[str, FuturesProductRow] = {}
    for r in conn.execute(
        """
        SELECT product_code, instrument_id, spot_instrument_id,
               exchange, contract_multiplier, default_margin_ratio
        FROM futures_product
        ORDER BY product_code ASC
        """
    ).fetchall():
        code = str(r["product_code"])
        futures_products[code] = FuturesProductRow(
            product_code=code,
            instrument_id=int(r["instrument_id"]),
            spot_instrument_id=(
                int(r["spot_instrument_id"])
                if r["spot_instrument_id"] is not None
                else None
            ),
            exchange=str(r["exchange"]),
            contract_multiplier=float(r["contract_multiplier"]),
            default_margin_ratio=float(r["default_margin_ratio"]),
        )

    taxonomy_sectors: dict[tuple[str, str], TaxonomySectorRow] = {}
    by_tax_lists: dict[str, list[TaxonomySectorRow]] = {}
    all_sectors: list[TaxonomySectorRow] = []
    for r in conn.execute(
        """
        SELECT taxonomy, sector_code, sector_name, level, parent_code, is_active
        FROM taxonomy_sector
        ORDER BY taxonomy ASC, sector_code ASC
        """
    ).fetchall():
        sec = TaxonomySectorRow(
            taxonomy=str(r["taxonomy"]),
            sector_code=str(r["sector_code"]),
            sector_name=str(r["sector_name"]),
            level=int(r["level"]),
            parent_code=str(r["parent_code"]) if r["parent_code"] is not None else None,
            is_active=bool(r["is_active"]),
        )
        taxonomy_sectors[(sec.taxonomy, sec.sector_code)] = sec
        by_tax_lists.setdefault(sec.taxonomy, []).append(sec)
        all_sectors.append(sec)

    return ReferenceMasterSnapshot(
        instruments=instruments,
        summaries=summaries,
        vendor_code_to_id=vendor_code_to_id,
        aliases_by_source_code=aliases_by_source_code,
        etf_profiles=etf_profiles,
        cb_profiles=cb_profiles,
        futures_products=futures_products,
        taxonomy_sectors=taxonomy_sectors,
        taxonomy_sectors_by_taxonomy={k: tuple(v) for k, v in by_tax_lists.items()},
        all_taxonomy_sectors=tuple(all_sectors),
    )


def load_master_snapshot(conn: sqlite3.Connection) -> ReferenceMasterSnapshot:
    """Load all 6 master/profile/alias tables inside one consistent read transaction."""
    if conn.in_transaction:
        return _load_tables_in_tx(conn)
    prior_iso = conn.isolation_level
    conn.isolation_level = None
    try:
        conn.execute("BEGIN DEFERRED")
        try:
            snap = _load_tables_in_tx(conn)
            conn.execute("COMMIT")
            return snap
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
    finally:
        conn.isolation_level = prior_iso
