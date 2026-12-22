"""Transactional SQLite write helpers for ``ReferenceStore`` (v3)."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Mapping
from datetime import UTC, date, datetime

from ditto_kernel.reference import (
    CbProfileRow,
    EtfProfileRow,
    FuturesProductRow,
    InstrumentMasterRow,
    TaxonomySectorRow,
)

from ditto_data.reference._snapshot import (
    coerce_asset_class,
    coerce_market_region,
    parse_optional_date,
)

__all__ = [
    "register_instruments_in_conn",
    "upsert_cb_profiles_in_conn",
    "upsert_etf_profiles_in_conn",
    "upsert_futures_products_in_conn",
    "upsert_instruments_in_conn",
    "upsert_taxonomy_sectors_in_conn",
]

type _NormalizedRegSpec = tuple[
    str,
    str,
    str,
    str,
    str,
    str | None,
    str,
    str,
    str | None,
    str | None,
    int,
]


def _now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _normalize_registration_specs(
    specs: Iterable[Mapping[str, object]],
) -> list[_NormalizedRegSpec]:
    normalized: list[_NormalizedRegSpec] = []
    seen_codes: set[str] = set()
    for spec in specs:
        asset_class = coerce_asset_class(spec["asset_class"])
        vendor_code = str(spec["vendor_code"]).strip()
        if not vendor_code or vendor_code in seen_codes:
            continue
        seen_codes.add(vendor_code)
        ticker = str(spec.get("ticker") or vendor_code).strip()
        name = str(spec.get("name") or ticker).strip()
        exchange = str(spec["exchange"]).strip()
        raw_board = spec.get("board")
        board = str(raw_board).strip() if raw_board else None
        market_region = coerce_market_region(spec.get("market_region", "CN"))
        currency = str(spec.get("currency") or "CNY").strip()
        list_d = parse_optional_date(spec.get("list_date"))
        delist_d = parse_optional_date(spec.get("delist_date"))
        is_active = 1 if bool(spec.get("is_active", True)) else 0
        normalized.append(
            (
                asset_class,
                vendor_code,
                ticker,
                name,
                exchange,
                board,
                market_region,
                currency,
                list_d.isoformat() if list_d else None,
                delist_d.isoformat() if delist_d else None,
                is_active,
            )
        )
    normalized.sort(key=lambda item: (item[0], item[1]))
    return normalized


def upsert_instruments_in_conn(
    conn: sqlite3.Connection,
    rows: Iterable[InstrumentMasterRow],
) -> int:
    """Upsert ``instrument`` rows and sync attached ETF fields to ``etf_profile``."""
    row_list = list(rows)
    if not row_list:
        return 0
    now = _now_iso()
    inst_items = [
        (
            row.instrument_id,
            row.ts_code,
            row.ticker,
            row.name,
            row.asset_class,
            row.exchange,
            row.board,
            row.market_region,
            row.currency,
            row.list_date.isoformat() if row.list_date else None,
            row.delist_date.isoformat() if row.delist_date else None,
            1 if row.is_active else 0,
            now,
        )
        for row in row_list
    ]
    etf_items = [
        (
            row.instrument_id,
            row.etf_category or "other",
            row.settlement_cycle if row.settlement_cycle is not None else 1,
            row.price_limit_rate if row.price_limit_rate is not None else 0.10,
            row.nav_lag_days if row.nav_lag_days is not None else 0,
        )
        for row in row_list
        if row.asset_class == "etf"
        and (
            row.etf_category is not None
            or row.settlement_cycle is not None
            or row.price_limit_rate is not None
            or row.nav_lag_days is not None
        )
    ]
    with conn:
        conn.executemany(
            """
            INSERT INTO instrument (
                instrument_id, vendor_code, ticker, name, asset_class, exchange,
                board, market_region, currency, list_date, delist_date,
                is_active, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(instrument_id) DO UPDATE SET
                vendor_code = excluded.vendor_code,
                ticker = excluded.ticker,
                name = excluded.name,
                asset_class = excluded.asset_class,
                exchange = excluded.exchange,
                board = excluded.board,
                market_region = excluded.market_region,
                currency = excluded.currency,
                list_date = excluded.list_date,
                delist_date = excluded.delist_date,
                is_active = excluded.is_active,
                updated_at = excluded.updated_at
            """,
            inst_items,
        )
        if etf_items:
            conn.executemany(
                """
                INSERT INTO etf_profile (
                    instrument_id, etf_category, settlement_days,
                    price_limit_rate, nav_lag_days
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(instrument_id) DO UPDATE SET
                    etf_category = excluded.etf_category,
                    settlement_days = excluded.settlement_days,
                    price_limit_rate = excluded.price_limit_rate,
                    nav_lag_days = excluded.nav_lag_days
                """,
                etf_items,
            )
    return len(inst_items)


def register_instruments_in_conn(
    conn: sqlite3.Connection,
    specs: Iterable[Mapping[str, object]],
) -> dict[str, int]:
    """Deterministically allocate & persist ``instrument_id`` in one IMMEDIATE TX."""
    normalized = _normalize_registration_specs(specs)
    if not normalized:
        return {}
    now = _now_iso()
    assigned: dict[str, int] = {}
    prior_iso = conn.isolation_level
    conn.isolation_level = None
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            existing_map = {
                str(r["vendor_code"]): int(r["instrument_id"])
                for r in conn.execute(
                    "SELECT vendor_code, instrument_id FROM instrument"
                ).fetchall()
            }
            max_row = conn.execute(
                "SELECT COALESCE(MAX(instrument_id), 0) AS max_id FROM instrument"
            ).fetchone()
            next_id = int(max_row["max_id"]) + 1 if max_row is not None else 1
            to_insert: list[tuple[object, ...]] = []
            for (
                asset_class,
                vendor_code,
                ticker,
                name,
                exchange,
                board,
                market_region,
                currency,
                list_iso,
                delist_iso,
                is_active,
            ) in normalized:
                existing_id = existing_map.get(vendor_code)
                if existing_id is not None:
                    assigned[vendor_code] = existing_id
                    continue
                assigned[vendor_code] = next_id
                existing_map[vendor_code] = next_id
                to_insert.append(
                    (
                        next_id,
                        vendor_code,
                        ticker,
                        name,
                        asset_class,
                        exchange,
                        board,
                        market_region,
                        currency,
                        list_iso,
                        delist_iso,
                        is_active,
                        now,
                    )
                )
                next_id += 1
            if to_insert:
                conn.executemany(
                    """
                    INSERT INTO instrument (
                        instrument_id, vendor_code, ticker, name, asset_class,
                        exchange, board, market_region, currency, list_date,
                        delist_date, is_active, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    to_insert,
                )
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
    finally:
        conn.isolation_level = prior_iso
    return assigned


def upsert_etf_profiles_in_conn(
    conn: sqlite3.Connection,
    rows: Iterable[EtfProfileRow],
) -> int:
    """Upsert orthogonal ETF static profiles into ``etf_profile``."""
    items = [
        (
            row.instrument_id,
            row.etf_category,
            row.settlement_days,
            row.price_limit_rate,
            row.nav_lag_days,
            row.underlying_index_id,
        )
        for row in rows
    ]
    if not items:
        return 0
    with conn:
        conn.executemany(
            """
            INSERT INTO etf_profile (
                instrument_id, etf_category, settlement_days,
                price_limit_rate, nav_lag_days, underlying_index_id
            ) VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(instrument_id) DO UPDATE SET
                etf_category = excluded.etf_category,
                settlement_days = excluded.settlement_days,
                price_limit_rate = excluded.price_limit_rate,
                nav_lag_days = excluded.nav_lag_days,
                underlying_index_id = excluded.underlying_index_id
            """,
            items,
        )
    return len(items)


def upsert_cb_profiles_in_conn(
    conn: sqlite3.Connection,
    rows: Iterable[CbProfileRow],
) -> int:
    """Upsert convertible bond static terms into ``cb_profile``."""
    items = [
        (
            row.instrument_id,
            row.underlying_instrument_id,
            row.par_value,
            row.issue_size_cny,
            row.maturity_date.isoformat()
            if isinstance(row.maturity_date, date)
            else None,
            (
                row.convert_start_date.isoformat()
                if isinstance(row.convert_start_date, date)
                else None
            ),
            (
                row.convert_end_date.isoformat()
                if isinstance(row.convert_end_date, date)
                else None
            ),
            row.initial_convert_price,
            row.redeem_trigger_ratio,
            row.put_trigger_ratio,
        )
        for row in rows
    ]
    if not items:
        return 0
    with conn:
        conn.executemany(
            """
            INSERT INTO cb_profile (
                instrument_id, underlying_instrument_id, par_value, issue_size_cny,
                maturity_date, convert_start_date, convert_end_date,
                initial_convert_price, redeem_trigger_ratio, put_trigger_ratio
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(instrument_id) DO UPDATE SET
                underlying_instrument_id = excluded.underlying_instrument_id,
                par_value = excluded.par_value,
                issue_size_cny = excluded.issue_size_cny,
                maturity_date = excluded.maturity_date,
                convert_start_date = excluded.convert_start_date,
                convert_end_date = excluded.convert_end_date,
                initial_convert_price = excluded.initial_convert_price,
                redeem_trigger_ratio = excluded.redeem_trigger_ratio,
                put_trigger_ratio = excluded.put_trigger_ratio
            """,
            items,
        )
    return len(items)


def upsert_futures_products_in_conn(
    conn: sqlite3.Connection,
    rows: Iterable[FuturesProductRow],
) -> int:
    """Upsert futures product specifications into ``futures_product``."""
    items = [
        (
            row.product_code,
            row.instrument_id,
            row.spot_instrument_id,
            row.exchange,
            row.contract_multiplier,
            row.default_margin_ratio,
        )
        for row in rows
    ]
    if not items:
        return 0
    with conn:
        conn.executemany(
            """
            INSERT INTO futures_product (
                product_code, instrument_id, spot_instrument_id,
                exchange, contract_multiplier, default_margin_ratio
            ) VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(product_code) DO UPDATE SET
                instrument_id = excluded.instrument_id,
                spot_instrument_id = excluded.spot_instrument_id,
                exchange = excluded.exchange,
                contract_multiplier = excluded.contract_multiplier,
                default_margin_ratio = excluded.default_margin_ratio
            """,
            items,
        )
    return len(items)


def upsert_taxonomy_sectors_in_conn(
    conn: sqlite3.Connection,
    rows: Iterable[TaxonomySectorRow],
) -> int:
    """Upsert sector taxonomy dictionary rows into ``taxonomy_sector``."""
    items = [
        (
            row.taxonomy,
            row.sector_code,
            row.sector_name,
            row.level,
            row.parent_code,
            1 if row.is_active else 0,
        )
        for row in rows
    ]
    if not items:
        return 0
    with conn:
        conn.executemany(
            """
            INSERT INTO taxonomy_sector (
                taxonomy, sector_code, sector_name, level, parent_code, is_active
            ) VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(taxonomy, sector_code) DO UPDATE SET
                sector_name = excluded.sector_name,
                level = excluded.level,
                parent_code = excluded.parent_code,
                is_active = excluded.is_active
            """,
            items,
        )
    return len(items)
