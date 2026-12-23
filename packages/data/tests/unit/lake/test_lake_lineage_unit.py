"""Unit tests for AST-scoped dataset lineage & credibility summary builder."""

from __future__ import annotations

from datetime import date

from ditto_data.catalog.lake_catalog_store import (
    DatasetWatermarkRow,
    WatermarkStatus,
)
from ditto_data.lake.lineage import (
    build_dataset_lineage_summary,
    snapshot_dataset_generations,
)


def _wm(
    dataset_key: str,
    *,
    latest_date: date | None = date(2026, 3, 20),
    gen_id: int = 10,
    status: WatermarkStatus = "ready",
    source: str = "tushare",
    optional_skip: bool = False,
) -> DatasetWatermarkRow:
    return DatasetWatermarkRow(
        dataset_key=dataset_key,
        wave="wave1",
        latest_business_date=latest_date,
        row_count=100,
        lake_generation_id=gen_id,
        status=status,
        source=source,
        degraded_reason=None,
        optional_skip=optional_skip,
        updated_at="2026-03-20T12:00:00+00:00",
    )


def test_price_volume_strategy_reports_statutory_and_ignores_unrelated_c3() -> None:
    watermarks = {
        "eq_bar_daily": _wm("eq_bar_daily", latest_date=date(2026, 3, 20), gen_id=12),
        "eq_valuation_daily": _wm(
            "eq_valuation_daily", latest_date=date(2026, 3, 20), gen_id=15
        ),
        "eq_dragon_tiger_seat_daily": _wm(
            "eq_dragon_tiger_seat_daily",
            latest_date=date(2026, 3, 18),
            gen_id=99,
            status="degraded",
            source="fuyao_fallback",
        ),
    }

    summary = build_dataset_lineage_summary(
        ("eq_bar_daily", "eq_valuation_daily"),
        watermarks,
        as_of_date=date(2026, 3, 20),
        extra_degraded_datasets=("eq_dragon_tiger_seat_daily",),
    )

    assert summary.aligned_business_date == date(2026, 3, 20)
    assert summary.max_lake_generation_id == 15
    assert summary.referenced_dataset_count == 2
    assert summary.authority_tiers == ("statutory_exchange",)
    assert summary.emergency_provenance_datasets == ()
    assert summary.degraded_datasets == ()
    assert summary.macro_carry_forward_days is None


def test_chip_strategy_flags_vendor_modeled_and_emergency_provenance() -> None:
    watermarks = {
        "eq_bar_daily": _wm("eq_bar_daily", gen_id=21, source="eltdx_emergency"),
        "eq_valuation_daily": _wm("eq_valuation_daily", gen_id=20),
        "eq_chip_distribution_daily": _wm(
            "eq_chip_distribution_daily",
            gen_id=18,
            status="degraded",
        ),
    }

    summary = build_dataset_lineage_summary(
        ("eq_bar_daily", "eq_valuation_daily", "eq_chip_distribution_daily"),
        watermarks,
        as_of_date=date(2026, 3, 20),
    )

    assert summary.authority_tiers == ("statutory_exchange", "vendor_modeled")
    assert summary.emergency_provenance_datasets == ("eq_bar_daily",)
    assert summary.degraded_datasets == ("eq_chip_distribution_daily",)
    assert summary.max_lake_generation_id == 21


def test_macro_strategy_computes_macro_carry_forward_days_and_extra_provenance() -> (
    None
):
    watermarks = {
        "eq_bar_daily": _wm("eq_bar_daily", latest_date=date(2026, 3, 20), gen_id=30),
        "macro_cn_indicator_vintages": _wm(
            "macro_cn_indicator_vintages",
            latest_date=date(2026, 3, 12),
            gen_id=25,
        ),
    }

    summary = build_dataset_lineage_summary(
        ("eq_bar_daily", "macro_cn_indicator_vintages"),
        watermarks,
        as_of_date=date(2026, 3, 20),
        extra_provenance={"eq_bar_daily": "fuyao_fallback"},
    )

    assert summary.aligned_business_date == date(2026, 3, 12)
    assert summary.authority_tiers == ("statutory_exchange", "official_macro")
    assert summary.macro_carry_forward_days == 8
    assert summary.emergency_provenance_datasets == ("eq_bar_daily",)
    assert snapshot_dataset_generations(
        ("macro_cn_indicator_vintages", "eq_bar_daily"), watermarks
    ) == (
        ("eq_bar_daily", 30),
        ("macro_cn_indicator_vintages", 25),
    )
