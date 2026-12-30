"""
Polars schemas and L1 pre-write validation for all 39 Tier 1 lake tables.

Derived single-source from :mod:`ditto_data.lake.contracts`.

Physical unit invariants:
- Monetary amounts & market values -> RMB yuan (Float64)
- Share / unit quantities -> shares or fund units (Float64)
- Ratios, yields, returns, turnover -> decimal fraction (Float64, e.g. 0.052 = 5.2%)
- Identity -> pure ``instrument_id: Int64`` (zero redundant ``ticker``/``source``)
"""

from __future__ import annotations

import hashlib
from decimal import Decimal, InvalidOperation
from typing import Final

import polars as pl

from ditto_data.lake.contracts import LAKE_FIELD_CONTRACTS
from ditto_data.lake.layout import LAKE_PARQUET_ROW_GROUP_SIZE, get_lake_dataset_spec

__all__ = [
    "ENUM_ALLOWED_VALUES",
    "LAKE_SCHEMAS",
    "NULLABLE_PK_COLUMNS",
    "attach_dividend_terms_hash",
    "compute_dividend_terms_hash",
    "empty_lake_frame",
    "get_lake_schema",
    "validate_and_align_frame",
]


_DIVIDEND_TERMS_QUANT: Final[Decimal] = Decimal("0.000001")


def _canonical_decimal_token(value: object) -> str:
    if value is None:
        return "NULL"
    try:
        dec = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return "NULL"
    if not dec.is_finite():
        return "NULL"
    return f"{dec.quantize(_DIVIDEND_TERMS_QUANT):.6f}"


def compute_dividend_terms_hash(
    cash_div_per_share_pretax: object,
    stock_div_per_share: object,
    base_shares: object,
) -> str:
    """
    Deterministic fixed-decimal hash for ``corp_dividend_events`` monetary/share terms.

    Replaces the 3 ``Float64`` columns in ``corp_dividend_events``'s composite PK
    to eliminate IEEE-754 floating-point anti-join drift.
    """
    canonical = "|".join(
        (
            _canonical_decimal_token(cash_div_per_share_pretax),
            _canonical_decimal_token(stock_div_per_share),
            _canonical_decimal_token(base_shares),
        )
    )
    return hashlib.sha256(canonical.encode("ascii")).hexdigest()[:16]


def attach_dividend_terms_hash(frame: pl.DataFrame) -> pl.DataFrame:
    """Populate deterministic ``terms_hash`` on ``corp_dividend_events`` frames."""
    if frame.is_empty():
        if "terms_hash" in frame.columns:
            return frame.with_columns(pl.col("terms_hash").cast(pl.String))
        return frame.with_columns(pl.lit(None, dtype=pl.String).alias("terms_hash"))
    has_existing = "terms_hash" in frame.columns
    hashes = [
        str(row["terms_hash"])
        if has_existing and row.get("terms_hash")
        else compute_dividend_terms_hash(
            row.get("cash_div_per_share_pretax"),
            row.get("stock_div_per_share"),
            row.get("base_shares"),
        )
        for row in frame.select(
            [
                col
                for col in (
                    "terms_hash",
                    "cash_div_per_share_pretax",
                    "stock_div_per_share",
                    "base_shares",
                )
                if col in frame.columns
            ]
        ).iter_rows(named=True)
    ]
    return frame.with_columns(pl.Series("terms_hash", hashes, dtype=pl.String))


type SchemaMap = dict[str, pl.DataType | type[pl.DataType]]

LAKE_SCHEMAS: Final[dict[str, SchemaMap]] = {
    dataset_key: {c.canonical_name: c.dtype for c in contracts}
    for dataset_key, contracts in LAKE_FIELD_CONTRACTS.items()
}


def get_lake_schema(dataset_key: str) -> SchemaMap:
    """Return canonical Polars schema for ``dataset_key`` or raise KeyError."""
    schema = LAKE_SCHEMAS.get(dataset_key)
    if schema is None:
        msg = f"No Tier 1 lake schema registered for {dataset_key!r}"
        raise KeyError(msg)
    return schema


def empty_lake_frame(dataset_key: str) -> pl.DataFrame:
    """Construct a zero-row Polars DataFrame with canonical column types."""
    return pl.DataFrame(schema=get_lake_schema(dataset_key))


_OPTIONAL_LAKE_COLUMNS: Final[dict[str, frozenset[str]]] = {
    dataset_key: frozenset(c.canonical_name for c in contracts if c.optional_on_write)
    for dataset_key, contracts in LAKE_FIELD_CONTRACTS.items()
    if any(c.optional_on_write for c in contracts)
}

_NON_NULL_NON_PK_COLUMNS: Final[dict[str, tuple[str, ...]]] = {
    dataset_key: tuple(
        c.canonical_name
        for c in contracts
        if not c.nullable and not c.optional_on_write
    )
    for dataset_key, contracts in LAKE_FIELD_CONTRACTS.items()
}


NULLABLE_PK_COLUMNS: Final[dict[str, frozenset[str]]] = {
    "etf_dividend_events": frozenset({"ex_date", "stage"}),
    "corp_dividend_events": frozenset(
        {
            "imp_ann_date",
            "period_end_date",
            "base_date",
            "stage",
        }
    ),
    "corp_insider_trade_events": frozenset({"begin_date"}),
    "corp_repurchase_events": frozenset({"cutoff_date", "expiration_date"}),
    "corp_share_unlock_events": frozenset({"holder_name", "share_type"}),
}


ENUM_ALLOWED_VALUES: Final[dict[str, dict[str, frozenset[str]]]] = {
    dataset_key: {
        c.canonical_name: c.allowed_values
        for c in contracts
        if c.allowed_values is not None
    }
    for dataset_key, contracts in LAKE_FIELD_CONTRACTS.items()
    if any(c.allowed_values is not None for c in contracts)
}


def _validate_enum_domains(dataset_key: str, aligned: pl.DataFrame) -> None:
    enum_rules = ENUM_ALLOWED_VALUES.get(dataset_key)
    if not enum_rules:
        return
    for col_name, allowed_values in enum_rules.items():
        if col_name not in aligned.columns:
            continue
        non_null = aligned.get_column(col_name).drop_nulls()
        invalid = non_null.filter(~non_null.is_in(list(allowed_values)))
        if invalid.len() > 0:
            bad_samples = sorted({str(v) for v in invalid.head(5).to_list()})
            msg = (
                f"L1 DQ reject for {dataset_key!r}: column {col_name!r} "
                f"contains disallowed enum values {bad_samples} "
                f"(allowed: {sorted(allowed_values)})"
            )
            raise ValueError(msg)


def _validate_primary_keys(
    dataset_key: str,
    aligned: pl.DataFrame,
    pk_cols: list[str],
    *,
    allow_null_pk: bool,
) -> None:
    if not allow_null_pk:
        nullable_pk = NULLABLE_PK_COLUMNS.get(dataset_key, frozenset())
        for col in pk_cols:
            if col not in nullable_pk and aligned.get_column(col).null_count() > 0:
                msg = (
                    f"L1 DQ reject for {dataset_key!r}: primary key column "
                    + f"{col!r} contains null values"
                )
                raise ValueError(msg)
        pk_set = set(pk_cols)
        for col in _NON_NULL_NON_PK_COLUMNS.get(dataset_key, ()):
            if (
                col not in pk_set
                and col in aligned.columns
                and aligned.get_column(col).null_count() > 0
            ):
                msg = (
                    f"L1 DQ reject for {dataset_key!r}: non-null contract column "
                    + f"{col!r} contains null values"
                )
                raise ValueError(msg)
    # Unlocks have millions of five-part keys with two variable-width fields.
    # After sorting, count exact keys one batch at a time. Never split a security,
    # even if its rows alone span multiple groups or have different visible dates.
    distinct = pl.struct(pk_cols).n_unique()
    remaining = aligned
    unique_count = 0
    if dataset_key == "corp_share_unlock_events" and not allow_null_pk:
        block = LAKE_PARQUET_ROW_GROUP_SIZE
        while remaining.height > block:
            instruments = remaining["instrument_id"]
            end = instruments.search_sorted(instruments[block - 1], side="right")
            unique_count += remaining.head(end).select(distinct).item()
            remaining = remaining.slice(end)
    unique_count += remaining.select(distinct).item()
    if unique_count != aligned.height:
        msg = (
            f"L1 DQ reject for {dataset_key!r}: duplicate primary key rows "
            + f"detected on {pk_cols} ({aligned.height - unique_count} duplicates)"
        )
        raise ValueError(msg)


def validate_and_align_frame(
    dataset_key: str,
    frame: pl.DataFrame,
    *,
    allow_null_pk: bool = False,
) -> pl.DataFrame:
    """Validate L1 schema + strict casting + enum domains + PK uniqueness, and sort."""
    spec = get_lake_dataset_spec(dataset_key)
    schema = get_lake_schema(dataset_key)
    optional = _OPTIONAL_LAKE_COLUMNS.get(dataset_key, frozenset())

    missing = [
        col for col in schema if col not in frame.columns and col not in optional
    ]
    if missing:
        msg = f"L1 DQ reject for {dataset_key!r}: missing required columns {missing}"
        raise ValueError(msg)

    cast_exprs = [
        pl.col(name).cast(dtype, strict=True).alias(name)
        if name in frame.columns
        else pl.lit(None, dtype=dtype).alias(name)
        for name, dtype in schema.items()
    ]
    try:
        aligned = frame.select(cast_exprs)
    except (pl.exceptions.InvalidOperationError, pl.exceptions.ComputeError) as exc:
        msg = (
            f"L1 DQ reject for {dataset_key!r}: strict cast failed against "
            f"canonical schema ({exc})"
        )
        raise ValueError(msg) from exc

    if aligned.height > 0:
        if dataset_key == "corp_dividend_events":
            aligned = attach_dividend_terms_hash(aligned)
        elif dataset_key == "fin_statement_vintages":
            aligned = aligned.with_columns(
                pl.col("report_type").fill_null(1).alias("report_type")
            )
        elif dataset_key == "fin_earnings_events":
            aligned = aligned.with_columns(
                pl.col("update_flag").fill_null(0).alias("update_flag")
            )
        elif dataset_key == "idx_sector_moneyflow_daily":
            aligned = aligned.with_columns(
                pl.col("taxonomy").fill_null("ths").alias("taxonomy")
            )
        _validate_enum_domains(dataset_key, aligned)
        sort_cols = [col for col in spec.sort_columns if col in aligned.columns]
        unlocks = dataset_key == "corp_share_unlock_events"
        # The committed partition is usually already in order. Check both
        # columns before reusing it, including after an external replacement.
        if unlocks and not aligned.select(sort_cols).to_struct("ordering").is_sorted():
            aligned = aligned.sort(sort_cols)
        pk_cols = list(spec.primary_key_columns)
        _validate_primary_keys(
            dataset_key, aligned, pk_cols, allow_null_pk=allow_null_pk
        )
        if sort_cols and not unlocks:
            aligned = aligned.sort(sort_cols)
    return aligned
