"""Transactional SQLite write helpers for ``ReferenceStore`` (v3)."""

from __future__ import annotations

import json
import math
import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date

from ditto_kernel.reference import (
    CBProfileRow,
    ETFProfileRow,
    FuturesProductRow,
    InstrumentMasterRow,
    MarketRegion,
    ReferenceAssetClass,
    TaxonomySectorRow,
    default_cn_equity_par_value,
)
from ditto_platform.foundation.db.workstation import utc_iso_now

from ditto_data.reference._snapshot import (
    coerce_asset_class,
    coerce_market_region,
    parse_optional_date,
)

__all__ = [
    "InstrumentRegistrationSpec",
    "register_instruments_in_conn",
    "upsert_cb_profiles_in_conn",
    "upsert_etf_profiles_in_conn",
    "upsert_futures_products_in_conn",
    "upsert_instruments_in_conn",
    "upsert_taxonomy_sectors_in_conn",
]


@dataclass(frozen=True, slots=True)
class InstrumentRegistrationSpec:
    """Typed registration input for deterministic ``instrument_id`` allocation."""

    asset_class: ReferenceAssetClass
    vendor_code: str
    exchange: str
    ticker: str | None = None
    name: str | None = None
    board: str | None = None
    market_region: MarketRegion = "CN"
    currency: str = "CNY"
    par_value: float | None = None
    list_date: date | None = None
    delist_date: date | None = None
    is_active: bool = True


def _clean_required_str(raw: object, field_name: str) -> str:
    if raw is None:
        msg = f"{field_name} must be a non-empty string, got None"
        raise ValueError(msg)
    cleaned = str(raw).strip()
    if not cleaned:
        msg = f"{field_name} must be a non-empty string"
        raise ValueError(msg)
    return cleaned


def _clean_optional_str(raw: object) -> str | None:
    if raw is None:
        return None
    cleaned = str(raw).strip()
    return cleaned or None


def _validate_positive_finite_par_value(value: float) -> float:
    if not math.isfinite(value) or value <= 0.0:
        msg = f"par_value must be a positive finite float, got {value!r}"
        raise ValueError(msg)
    return value


def _coerce_registration_spec(
    raw: InstrumentRegistrationSpec | Mapping[str, object],
) -> InstrumentRegistrationSpec:
    if isinstance(raw, InstrumentRegistrationSpec):
        vendor_code = _clean_required_str(raw.vendor_code, "vendor_code")
        exchange = _clean_required_str(raw.exchange, "exchange")
        ticker = _clean_optional_str(raw.ticker) or vendor_code
        name = _clean_optional_str(raw.name) or ticker
        currency = _clean_optional_str(raw.currency) or "CNY"
        asset_cls = coerce_asset_class(raw.asset_class)
        resolved_par = _validate_positive_finite_par_value(
            float(raw.par_value)
            if raw.par_value is not None
            else default_cn_equity_par_value(
                ticker=ticker,
                exchange=exchange,
                asset_class=asset_cls,
            )
        )
        return InstrumentRegistrationSpec(
            asset_class=asset_cls,
            vendor_code=vendor_code,
            exchange=exchange,
            ticker=ticker,
            name=name,
            board=_clean_optional_str(raw.board),
            market_region=coerce_market_region(raw.market_region),
            currency=currency,
            par_value=resolved_par,
            list_date=raw.list_date,
            delist_date=raw.delist_date,
            is_active=bool(raw.is_active),
        )
    vendor_code = _clean_required_str(raw.get("vendor_code"), "vendor_code")
    exchange = _clean_required_str(raw.get("exchange"), "exchange")
    ticker = _clean_optional_str(raw.get("ticker")) or vendor_code
    name = _clean_optional_str(raw.get("name")) or ticker
    raw_active = raw.get("is_active")
    is_active = True if raw_active is None else bool(raw_active)
    raw_region = raw.get("market_region")
    market_region = coerce_market_region("CN" if raw_region is None else raw_region)
    currency = _clean_optional_str(raw.get("currency")) or "CNY"
    asset_cls = coerce_asset_class(raw["asset_class"])
    raw_par = raw.get("par_value")
    resolved_par = _validate_positive_finite_par_value(
        float(str(raw_par))
        if raw_par is not None
        else default_cn_equity_par_value(
            ticker=ticker,
            exchange=exchange,
            asset_class=asset_cls,
        )
    )
    return InstrumentRegistrationSpec(
        asset_class=asset_cls,
        vendor_code=vendor_code,
        exchange=exchange,
        ticker=ticker,
        name=name,
        board=_clean_optional_str(raw.get("board")),
        market_region=market_region,
        currency=currency,
        par_value=resolved_par,
        list_date=parse_optional_date(raw.get("list_date")),
        delist_date=parse_optional_date(raw.get("delist_date")),
        is_active=is_active,
    )


def _normalize_registration_specs(
    specs: Iterable[InstrumentRegistrationSpec | Mapping[str, object]],
) -> list[InstrumentRegistrationSpec]:
    normalized: list[InstrumentRegistrationSpec] = []
    seen_codes: set[str] = set()
    for raw in specs:
        item = _coerce_registration_spec(raw)
        if item.vendor_code in seen_codes:
            continue
        seen_codes.add(item.vendor_code)
        normalized.append(item)
    normalized.sort(key=lambda item: (item.asset_class, item.vendor_code))
    return normalized


def _coalesce_etf_profile_items(
    conn: sqlite3.Connection,
    etf_rows: list[InstrumentMasterRow],
) -> list[tuple[int, str, int, float, int]]:
    if not etf_rows:
        return []
    ids_json = json.dumps([row.instrument_id for row in etf_rows])
    existing: dict[int, tuple[str, int, float, int]] = {
        int(r["instrument_id"]): (
            str(r["etf_category"]),
            int(r["settlement_days"]),
            float(r["price_limit_rate"]),
            int(r["nav_lag_days"]),
        )
        for r in conn.execute(
            """
            SELECT instrument_id, etf_category, settlement_days,
                   price_limit_rate, nav_lag_days
            FROM etf_profile
            WHERE instrument_id IN (SELECT value FROM json_each(?))
            """,
            (ids_json,),
        ).fetchall()
    }
    items: list[tuple[int, str, int, float, int]] = []
    for row in etf_rows:
        prev = existing.get(row.instrument_id)
        etf_category = (
            row.etf_category
            if row.etf_category is not None
            else (prev[0] if prev is not None else "other")
        )
        settlement_days = (
            row.settlement_cycle
            if row.settlement_cycle is not None
            else (prev[1] if prev is not None else 1)
        )
        price_limit_rate = (
            row.price_limit_rate
            if row.price_limit_rate is not None
            else (prev[2] if prev is not None else 0.10)
        )
        nav_lag_days = (
            row.nav_lag_days
            if row.nav_lag_days is not None
            else (prev[3] if prev is not None else 0)
        )
        items.append(
            (
                row.instrument_id,
                etf_category,
                settlement_days,
                price_limit_rate,
                nav_lag_days,
            )
        )
    return items


def upsert_instruments_in_conn(
    conn: sqlite3.Connection,
    rows: Iterable[InstrumentMasterRow],
) -> int:
    """Upsert ``instrument`` rows and coalesce ETF fields into ``etf_profile``."""
    row_list = list(rows)
    if not row_list:
        return 0
    now = utc_iso_now()
    inst_items = [
        (
            row.instrument_id,
            row.vendor_code,
            row.ticker,
            row.name,
            row.asset_class,
            row.exchange,
            row.board,
            row.market_region,
            row.currency,
            row.par_value,
            row.list_date.isoformat() if row.list_date else None,
            row.delist_date.isoformat() if row.delist_date else None,
            1 if row.is_active else 0,
            now,
        )
        for row in row_list
    ]
    etf_rows = [
        row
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
                board, market_region, currency, par_value, list_date, delist_date,
                is_active, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(instrument_id) DO UPDATE SET
                vendor_code = excluded.vendor_code,
                ticker = excluded.ticker,
                name = excluded.name,
                asset_class = excluded.asset_class,
                exchange = excluded.exchange,
                board = excluded.board,
                market_region = excluded.market_region,
                currency = excluded.currency,
                par_value = excluded.par_value,
                list_date = excluded.list_date,
                delist_date = excluded.delist_date,
                is_active = excluded.is_active,
                updated_at = excluded.updated_at
            """,
            inst_items,
        )
        etf_items = _coalesce_etf_profile_items(conn, etf_rows)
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
    specs: Iterable[InstrumentRegistrationSpec | Mapping[str, object]],
) -> dict[str, int]:
    """Deterministically allocate & persist ``instrument_id`` in one IMMEDIATE TX."""
    normalized = _normalize_registration_specs(specs)
    if not normalized:
        return {}
    now = utc_iso_now()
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
            for item in normalized:
                existing_id = existing_map.get(item.vendor_code)
                if existing_id is not None:
                    assigned[item.vendor_code] = existing_id
                    continue
                assigned[item.vendor_code] = next_id
                existing_map[item.vendor_code] = next_id
                to_insert.append(
                    (
                        next_id,
                        item.vendor_code,
                        item.ticker or item.vendor_code,
                        item.name or item.ticker or item.vendor_code,
                        item.asset_class,
                        item.exchange,
                        item.board,
                        item.market_region,
                        item.currency,
                        _validate_positive_finite_par_value(
                            float(item.par_value)
                            if item.par_value is not None
                            else default_cn_equity_par_value(
                                ticker=item.ticker or item.vendor_code,
                                exchange=item.exchange,
                                asset_class=item.asset_class,
                            )
                        ),
                        item.list_date.isoformat() if item.list_date else None,
                        item.delist_date.isoformat() if item.delist_date else None,
                        1 if item.is_active else 0,
                        now,
                    )
                )
                next_id += 1
            if to_insert:
                conn.executemany(
                    """
                    INSERT INTO instrument (
                        instrument_id, vendor_code, ticker, name, asset_class,
                        exchange, board, market_region, currency, par_value,
                        list_date, delist_date, is_active, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
    rows: Iterable[ETFProfileRow],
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
    rows: Iterable[CBProfileRow],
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
