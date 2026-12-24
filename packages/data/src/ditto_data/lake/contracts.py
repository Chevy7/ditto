"""
OpenBB-style declarative ``LakeFieldContract`` registry and Parquet lineage metadata.

Single source of truth for all 39 canonical Data Lake v2 tables (G5B-2 + G8B + S4C):
- Pure ``instrument_id: Int64`` identity (zero ``ticker``/``source`` columns)
- Canonical financial English column names (zero pinyin/typos/AIP-140 ``_pct`` bugs)
- Polars column types, physical dimensions, nullable & enum domains
- Upstream vendor endpoint, raw field name, and physical scaling factor
- Deterministic Parquet footer metadata serialization & readback validation
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Final

from ditto_platform.foundation import json_dumps

from ditto_data.lake._field_contracts import (
    CROSS_MARKET_MACRO_FIELD_CONTRACTS,
    EQUITY_FIELD_CONTRACTS,
    ETF_CB_INDEX_FIELD_CONTRACTS,
    FINANCIALS_EVENTS_FIELD_CONTRACTS,
    FieldDimension,
    LakeFieldContract,
)

__all__ = [
    "LAKE_FIELD_CONTRACTS",
    "PARQUET_METADATA_DATASET_KEY",
    "PARQUET_METADATA_FIELD_CONTRACTS_KEY",
    "PARQUET_METADATA_SCHEMA_VERSION_KEY",
    "PARQUET_SCHEMA_VERSION",
    "FieldDimension",
    "LakeFieldContract",
    "build_parquet_lineage_metadata",
    "get_lake_field_contract",
    "get_lake_field_contracts",
    "parse_parquet_lineage_metadata",
    "validate_parquet_lineage_metadata",
]

PARQUET_METADATA_SCHEMA_VERSION_KEY: Final[str] = "ditto.schema_version"
PARQUET_METADATA_DATASET_KEY: Final[str] = "ditto.dataset_key"
PARQUET_METADATA_FIELD_CONTRACTS_KEY: Final[str] = "ditto.field_contracts"
PARQUET_SCHEMA_VERSION: Final[str] = "lake-v2-canonical-2"

_ALL_DOMAIN_CONTRACTS: Final[dict[str, tuple[LakeFieldContract, ...]]] = {
    **EQUITY_FIELD_CONTRACTS,
    **ETF_CB_INDEX_FIELD_CONTRACTS,
    **FINANCIALS_EVENTS_FIELD_CONTRACTS,
    **CROSS_MARKET_MACRO_FIELD_CONTRACTS,
}

_CANONICAL_CONTRACT_ORDER: Final[tuple[str, ...]] = (
    "eq_bar_daily",
    "eq_valuation_daily",
    "eq_moneyflow_daily",
    "eq_chip_distribution_daily",
    "eq_limit_hit_daily",
    "eq_dragon_tiger_seat_daily",
    "eq_margin_daily",
    "etf_bar_daily",
    "etf_nav_daily",
    "etf_dividend_events",
    "idx_bar_daily",
    "idx_global_bar_daily",
    "idx_valuation_daily",
    "idx_constituent_weight_monthly",
    "idx_sector_moneyflow_daily",
    "fut_index_basis_daily",
    "rate_cn_yield_daily",
    "rate_us_yield_daily",
    "fx_bar_daily",
    "commodity_spot_bar_daily",
    "fin_statement_vintages",
    "fin_metric_vintages",
    "fin_earnings_events",
    "corp_dividend_events",
    "corp_repurchase_events",
    "corp_share_unlock_events",
    "corp_insider_trade_events",
    "corp_holder_count_events",
    "corp_equity_pledge_weekly",
    "ref_industry_intervals",
    "ref_security_status_intervals",
    "ref_margin_eligibility_intervals",
    "macro_us_indicator_vintages",
    "macro_cn_indicator_vintages",
    "crypto_bar_daily",
    "fut_global_bar_daily",
    "fut_cn_bar_daily",
    "cb_bar_daily",
    "rate_exchange_repo_daily",
)

LAKE_FIELD_CONTRACTS: Final[dict[str, tuple[LakeFieldContract, ...]]] = {
    key: _ALL_DOMAIN_CONTRACTS[key] for key in _CANONICAL_CONTRACT_ORDER
}


def get_lake_field_contracts(dataset_key: str) -> tuple[LakeFieldContract, ...]:
    """Return ordered declarative ``LakeFieldContract`` tuple for ``dataset_key``."""
    contracts = LAKE_FIELD_CONTRACTS.get(dataset_key)
    if contracts is None:
        msg = f"No LakeFieldContract registered for {dataset_key!r}"
        raise KeyError(msg)
    return contracts


def get_lake_field_contract(dataset_key: str, column_name: str) -> LakeFieldContract:
    """Return the ``LakeFieldContract`` for one canonical column or raise KeyError."""
    for contract in get_lake_field_contracts(dataset_key):
        if contract.canonical_name == column_name:
            return contract
    msg = f"No LakeFieldContract registered for {dataset_key!r}.{column_name!r}"
    raise KeyError(msg)


def build_parquet_lineage_metadata(dataset_key: str) -> dict[str, str]:
    """Build deterministic Parquet footer metadata embedding all field contracts."""
    contracts = get_lake_field_contracts(dataset_key)
    fields_payload = {c.canonical_name: c.to_metadata_dict() for c in contracts}
    encoded_fields = json_dumps(fields_payload, sort_keys=True)
    return {
        PARQUET_METADATA_SCHEMA_VERSION_KEY: PARQUET_SCHEMA_VERSION,
        PARQUET_METADATA_DATASET_KEY: dataset_key,
        PARQUET_METADATA_FIELD_CONTRACTS_KEY: encoded_fields,
    }


def parse_parquet_lineage_metadata(
    raw_metadata: Mapping[str, str] | None,
) -> dict[str, dict[str, object]]:
    """Decode ``ditto.field_contracts`` from Parquet footer metadata."""
    if not raw_metadata:
        return {}
    encoded = raw_metadata.get(PARQUET_METADATA_FIELD_CONTRACTS_KEY)
    if not encoded:
        return {}
    try:
        parsed = json.loads(encoded)
    except json.JSONDecodeError:
        return {}
    if not isinstance(parsed, dict):
        return {}
    out: dict[str, dict[str, object]] = {}
    for key, val in parsed.items():
        if isinstance(key, str) and isinstance(val, dict):
            out[key] = dict(val)
    return out


def validate_parquet_lineage_metadata(
    dataset_key: str,
    raw_metadata: Mapping[str, str] | None,
) -> list[str]:
    """Validate that a Parquet file carries complete canonical field lineage."""
    if not raw_metadata:
        return [f"{dataset_key}: missing Parquet lineage metadata"]
    errors: list[str] = []
    meta_ver = raw_metadata.get(PARQUET_METADATA_SCHEMA_VERSION_KEY)
    if meta_ver != PARQUET_SCHEMA_VERSION:
        errors.append(
            f"{dataset_key}: lineage metadata schema_version mismatch "
            f"(expected {PARQUET_SCHEMA_VERSION!r}, got {meta_ver!r})"
        )
    meta_ds = raw_metadata.get(PARQUET_METADATA_DATASET_KEY)
    if meta_ds != dataset_key:
        errors.append(
            f"{dataset_key}: lineage metadata dataset_key mismatch "
            f"(expected {dataset_key!r}, got {meta_ds!r})"
        )
    parsed = parse_parquet_lineage_metadata(raw_metadata)
    if not parsed:
        errors.append(f"{dataset_key}: missing or invalid ditto.field_contracts")
        return errors
    contracts = get_lake_field_contracts(dataset_key)
    for c in contracts:
        entry = parsed.get(c.canonical_name)
        if entry is None:
            errors.append(
                f"{dataset_key}: lineage metadata missing field {c.canonical_name!r}"
            )
            continue
        for req_key in ("vendor_endpoint", "vendor_field", "dimension"):
            val = entry.get(req_key)
            if not isinstance(val, str) or not val.strip():
                errors.append(
                    f"{dataset_key}.{c.canonical_name}: missing lineage {req_key!r}"
                )
        scale_val = entry.get("vendor_scale")
        if not isinstance(scale_val, (int, float)) or float(scale_val) <= 0.0:
            errors.append(
                f"{dataset_key}.{c.canonical_name}: invalid lineage vendor_scale"
            )
    return errors
