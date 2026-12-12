"""Unit tests for Lake v2 + QueryClock server-side selection fact assembly."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path
from typing import Literal
from unittest.mock import MagicMock

import polars as pl
import pytest
from ditto_application.exceptions import AppProcessError
from ditto_application.processes.selection.assemble_facts import (
    AssembleSelectionFacts,
    AssembleSelectionFactsRequest,
)
from ditto_application.processes.selection.facade import (
    SelectionFactorConditionDraft,
    SelectionFactorWeightDraft,
)
from ditto_data.services.metadata_service import MetadataService
from ditto_features.factors.spec import FactorSpec
from packages.application.tests.lake_v2_test_support import (
    build_lake_fixture,
    seed_instruments,
    seed_weekday_calendar,
    write_equity_bars,
)

_AS_OF = datetime(2026, 9, 29, 10, 0, tzinfo=UTC)  # 18:00 Asia/Shanghai
_CROSS = date(2026, 9, 29)


class _FactorRegistry:
    def __init__(self, specs: dict[str, FactorSpec]) -> None:
        self._specs = specs

    def get(self, factor_id: str) -> FactorSpec | None:
        return self._specs.get(factor_id)


def _factor_registry() -> _FactorRegistry:
    return _FactorRegistry(
        {
            "momentum_20d": FactorSpec(
                id="momentum_20d",
                expression="ts_pct_change(close, 20)",
                description="20-day close return",
            )
        }
    )


def _seed_selection_lake(tmp_path: Path, *, include_future: bool = True):
    fx = build_lake_fixture(tmp_path)
    days = seed_weekday_calendar(fx.store, date(2026, 7, 1), date(2026, 10, 5))
    seed_instruments(
        fx.store,
        [1_000_001, 1_000_002, 1_000_003],
        asset_class="stock",
        list_dates={
            1_000_001: date(2020, 1, 1),
            1_000_002: date(2020, 1, 1),
            1_000_003: date(2020, 1, 1),
        },
    )
    visible_days = [d for d in days if d <= _CROSS]
    target_days = [*visible_days, date(2026, 9, 30)] if include_future else visible_days

    rows: list[dict[str, object]] = []
    for idx, day in enumerate(target_days):
        is_future = day > _CROSS
        for iid, base, slope in (
            (1_000_001, 10.0, 0.10),
            (1_000_002, 20.0, 0.25),
            (1_000_003, 30.0, 0.02),
        ):
            close = 999_999.0 if is_future else base + slope * idx
            rows.append(
                {
                    "instrument_id": iid,
                    "trade_date": day,
                    "open": close,
                    "high": close * 1.02,
                    "low": close * 0.98,
                    "close": close,
                    "pre_close": close,
                    "volume": 5_000_000.0,
                    "amount": 100_000_000.0,
                    "adj_factor": 1.0,
                }
            )
    write_equity_bars(fx.writer, pl.DataFrame(rows))
    return fx


def _assembler(
    fx,
    *,
    universe_constituents: list[int] | None = None,
    universe_error: Exception | None = None,
) -> AssembleSelectionFacts:
    metadata = MagicMock(spec=MetadataService)
    metadata.get_universe.return_value = [1_000_001, 1_000_002, 1_000_003]
    metadata.instrument = MagicMock()
    metadata.instrument.get_stock_names.return_value = {
        1_000_001: "Alpha",
        1_000_002: "Beta",
        1_000_003: "Gamma",
    }
    metadata.instrument.get_industry_map.return_value = {}
    if universe_constituents is not None or universe_error is not None:
        metadata.universe = MagicMock()
        if universe_error is not None:
            metadata.universe.get_constituent_instrument_ids.side_effect = (
                universe_error
            )
        else:
            metadata.universe.get_constituent_instrument_ids.return_value = (
                universe_constituents
            )
    return AssembleSelectionFacts(
        lake_market=fx.lake_market,
        metadata=metadata,
        factors=_factor_registry(),
        clock=lambda: _AS_OF,
    )


def _request(
    *,
    as_of: datetime = _AS_OF,
    asset_kind: Literal["stock", "etf"] = "stock",
    filter_groups: tuple[tuple[SelectionFactorConditionDraft, ...], ...] = (),
) -> AssembleSelectionFactsRequest:
    return AssembleSelectionFactsRequest(
        universe_id="a_share_all",
        as_of=as_of,
        knowledge_cutoff=as_of if as_of.tzinfo else None,
        publication_cutoff=as_of if as_of.tzinfo else None,
        asset_kind=asset_kind,
        spec_id="test-stock-select",
        spec_version="1",
        top_k=2,
        min_average_turnover=1_000_000.0,
        min_listing_days=60,
        factor_weights=(SelectionFactorWeightDraft("momentum_20d", 1.0),),
        factor_filter_groups=filter_groups,
        seed=42,
    )


@pytest.mark.pit
def test_assemble_facts_refuses_past_instant_when_newer_session_committed(
    tmp_path: Path,
) -> None:
    fx = _seed_selection_lake(tmp_path, include_future=True)
    with pytest.raises(AppProcessError, match="past instants"):
        _assembler(fx).assemble(_request())


@pytest.mark.pit
def test_assemble_facts_computes_factors_on_latest_committed_session(
    tmp_path: Path,
) -> None:
    fx = _seed_selection_lake(tmp_path, include_future=False)
    assembled = _assembler(fx).assemble(_request())

    assert len(assembled.instruments) == 3
    by_id = {int(item.instrument_id): item for item in assembled.instruments}
    assert set(by_id) == {1_000_001, 1_000_002, 1_000_003}
    for item in assembled.instruments:
        vals = {fv.name: fv.value for fv in item.factor_values}
        assert "momentum_20d" in vals
        assert abs(vals["momentum_20d"]) < 10.0
    assert assembled.universe_snapshot_id.startswith("universe:sha256:")
    assert assembled.selection_source_snapshot_ids == ("lake-v2:equity_daily:gen-1",)


@pytest.mark.pit
def test_assemble_facts_supports_factor_conditions_and_validates_bounds(
    tmp_path: Path,
) -> None:
    fx = _seed_selection_lake(tmp_path, include_future=False)
    assembler = _assembler(fx)

    assembled = assembler.assemble(
        _request(
            filter_groups=(
                (SelectionFactorConditionDraft("momentum_20d", "gte", 0.5),),
            )
        )
    )
    assert len(assembled.instruments) == 3

    with pytest.raises(AppProcessError, match="unit-rank"):
        assembler.assemble(
            _request(
                filter_groups=(
                    (SelectionFactorConditionDraft("momentum_20d", "gte", 1.5),),
                )
            )
        )


def test_assemble_facts_rejects_empty_lake_and_unsupported_lane(tmp_path: Path) -> None:
    fx = build_lake_fixture(tmp_path)
    assembler = _assembler(fx)

    with pytest.raises(AppProcessError, match="stock lane"):
        assembler.assemble(_request(asset_kind="etf"))

    with pytest.raises(AppProcessError, match="watermark"):
        assembler.assemble(_request())

    with pytest.raises(AppProcessError, match="timezone"):
        assembler.assemble(_request(as_of=datetime(2026, 9, 29, 10, 0)))


@pytest.mark.pit
def test_assemble_facts_fails_closed_on_empty_or_errored_custom_universe(
    tmp_path: Path,
) -> None:
    from dataclasses import replace

    fx = _seed_selection_lake(tmp_path, include_future=False)

    # Empty custom universe MUST raise ASSEMBLY_UNIVERSE_EMPTY, never widen!
    assembler_empty = _assembler(fx, universe_constituents=[])
    with pytest.raises(AppProcessError, match="ASSEMBLY_UNIVERSE_EMPTY") as empty_exc:
        assembler_empty.assemble(replace(_request(), universe_id="custom_empty_pool"))
    assert empty_exc.value.details.get("reason") == "ASSEMBLY_UNIVERSE_EMPTY"

    # Lookup error on custom universe MUST also fail closed!
    assembler_err = _assembler(
        fx, universe_error=RuntimeError("universe store offline")
    )
    with pytest.raises(AppProcessError, match="ASSEMBLY_UNIVERSE_EMPTY") as err_exc:
        assembler_err.assemble(replace(_request(), universe_id="custom_broken_pool"))
    assert err_exc.value.details.get("reason") == "ASSEMBLY_UNIVERSE_EMPTY"

    # Valid non-empty custom universe restricts assembled instruments strictly.
    assembler_ok = _assembler(fx, universe_constituents=[1_000_002])
    assembled = assembler_ok.assemble(
        replace(_request(), universe_id="custom_focus_pool")
    )
    assert [int(item.instrument_id) for item in assembled.instruments] == [1_000_002]
