"""Shared declarative ``LakeFieldContract`` primitives and enum domains."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Literal, TypedDict, Unpack

import polars as pl

__all__ = [
    "ADJ_STATUS_ENUM",
    "INDUSTRY_TAXONOMY_ENUM",
    "LIMIT_TYPE_ENUM",
    "STATEMENT_TYPE_ENUM",
    "TRADE_DIRECTION_ENUM",
    "FieldDimension",
    "LakeFieldContract",
    "event_lifecycle_fields",
    "fc",
    "iid",
    "interval_boundary_fields",
]

type FieldDimension = Literal[
    "id",
    "code",
    "date",
    "enum",
    "text",
    "boolean",
    "price_cny",
    "currency_cny",
    "price_native",
    "shares",
    "count",
    "decimal_rate",
    "multiple",
    "index_level",
]


@dataclass(frozen=True, slots=True)
class LakeFieldContract:
    """Declarative vendor-to-canonical field governance contract."""

    canonical_name: str
    dtype: pl.DataType | type[pl.DataType]
    dimension: FieldDimension
    vendor_endpoint: str
    vendor_field: str
    vendor_scale: float = 1.0
    nullable: bool = True
    allowed_values: frozenset[str] | None = None
    optional_on_write: bool = False

    def to_metadata_dict(self) -> dict[str, object]:
        """Serialize field lineage contract for Parquet footer metadata."""
        payload: dict[str, object] = {
            "dimension": self.dimension,
            "dtype": str(self.dtype),
            "nullable": self.nullable,
            "vendor_endpoint": self.vendor_endpoint,
            "vendor_field": self.vendor_field,
            "vendor_scale": self.vendor_scale,
        }
        if self.allowed_values is not None:
            payload["allowed_values"] = sorted(self.allowed_values)
        return payload


class _FieldFlags(TypedDict, total=False):
    nullable: bool
    allowed: frozenset[str] | None
    optional: bool


def fc(
    name: str,
    dtype: pl.DataType | type[pl.DataType],
    dimension: FieldDimension,
    endpoint: str,
    vendor_field: str,
    scale: float = 1.0,
    **flags: Unpack[_FieldFlags],
) -> LakeFieldContract:
    """Construct one canonical ``LakeFieldContract`` entry."""
    return LakeFieldContract(
        canonical_name=name,
        dtype=dtype,
        dimension=dimension,
        vendor_endpoint=endpoint,
        vendor_field=vendor_field,
        vendor_scale=scale,
        nullable=flags.get("nullable", True),
        allowed_values=flags.get("allowed"),
        optional_on_write=flags.get("optional", False),
    )


def iid(endpoint: str = "reference.instrument") -> LakeFieldContract:
    """Construct canonical non-null ``instrument_id: Int64`` field contract."""
    return fc(
        "instrument_id", pl.Int64, "id", endpoint, "instrument_id", nullable=False
    )


def event_lifecycle_fields(
    endpoint: str, *, include_stage: bool = False
) -> tuple[LakeFieldContract, ...]:
    """Return standard PIT lifecycle fields shared by event tables."""
    fields: list[LakeFieldContract] = [
        fc(
            "available_date",
            pl.Date,
            "date",
            endpoint,
            "available_date",
            nullable=False,
        ),
        fc("event_key", pl.String, "code", endpoint, "event_key", nullable=False),
    ]
    if include_stage:
        fields.append(
            fc(
                "event_stage",
                pl.String,
                "enum",
                endpoint,
                "event_stage",
                nullable=False,
            )
        )
    fields.extend(
        (
            fc(
                "is_cancelled",
                pl.Boolean,
                "boolean",
                endpoint,
                "is_cancelled",
                nullable=False,
            ),
            fc(
                "superseded_date",
                pl.Date,
                "date",
                endpoint,
                "superseded_date",
                nullable=False,
            ),
        )
    )
    return tuple(fields)


def interval_boundary_fields(endpoint: str) -> tuple[LakeFieldContract, ...]:
    """Return standard half-open SCD2 interval boundary fields."""
    return (
        fc(
            "raw_effective_from",
            pl.Date,
            "date",
            endpoint,
            "raw_effective_from",
            nullable=False,
        ),
        fc(
            "effective_from",
            pl.Date,
            "date",
            endpoint,
            "effective_from",
            nullable=False,
        ),
        fc(
            "effective_to",
            pl.Date,
            "date",
            endpoint,
            "effective_to",
            nullable=False,
        ),
        fc(
            "available_date",
            pl.Date,
            "date",
            endpoint,
            "available_date",
            nullable=False,
        ),
    )


ADJ_STATUS_ENUM: Final[frozenset[str]] = frozenset({"OK", "SUSPECT_JUMP", "MISSING"})
STATEMENT_TYPE_ENUM: Final[frozenset[str]] = frozenset(
    {"income", "balance", "cashflow"}
)
LIMIT_TYPE_ENUM: Final[frozenset[str]] = frozenset({"U", "D", "Z"})
TRADE_DIRECTION_ENUM: Final[frozenset[str]] = frozenset({"increase", "decrease"})
INDUSTRY_TAXONOMY_ENUM: Final[frozenset[str]] = frozenset(
    {"sw_2014", "sw_2021", "sw_pit"}
)
