"""Tests for prepare_input_frame and MissingDependencyError."""

from __future__ import annotations

import polars as pl
import pytest
from ditto_application.processes.materialization.types import (
    MissingDependencyError,
    prepare_input_frame,
)
from ditto_features.derived_types import (
    DerivedRole,
    DerivedSpec,
    MaterializationProfile,
)


def _make_spec(**overrides: object) -> DerivedSpec:
    defaults: dict[str, object] = {
        "id": "test.derived",
        "version": 1,
        "role": DerivedRole.FEATURE,
        "materialization_profile": MaterializationProfile.DERIVE,
        "expression": "close",
    }
    defaults.update(overrides)
    return DerivedSpec(**defaults)  # ty: ignore[invalid-argument-type]


def _make_frame(*columns: str) -> pl.DataFrame:
    """Create a minimal frame with given columns plus the required key columns."""
    data: dict[str, list[object]] = {col: [1.0] for col in columns}
    data.setdefault("instrument_id", ["000001.SZ"])
    data.setdefault("trade_date", ["2024-01-01"])
    return pl.DataFrame(data)


# ---------------------------------------------------------------------------
# MissingDependencyError
# ---------------------------------------------------------------------------


class TestMissingDependencyError:
    def test_stores_missing_and_available(self) -> None:
        err = MissingDependencyError(
            missing=["market.close", "market.volume"],
            available=["instrument_id", "trade_date", "open"],
        )
        assert err.missing == ["market.close", "market.volume"]
        assert err.available == ["instrument_id", "trade_date", "open"]

    def test_message_contains_missing_columns(self) -> None:
        err = MissingDependencyError(
            missing=["market.close"],
            available=["instrument_id", "trade_date"],
        )
        assert "market.close" in str(err)

    def test_message_contains_available_columns(self) -> None:
        err = MissingDependencyError(
            missing=["market.close"],
            available=["instrument_id", "trade_date"],
        )
        assert "instrument_id" in str(err)
        assert "trade_date" in str(err)


# ---------------------------------------------------------------------------
# prepare_input_frame — success cases
# ---------------------------------------------------------------------------


class TestPrepareInputFrameSuccess:
    def test_returns_sorted_frame_with_all_dependencies(self) -> None:
        spec = _make_spec()
        frame = _make_frame("close", "open", "volume")
        result = prepare_input_frame(
            frame=frame,
            spec=spec,
            dependencies=("market.close", "market.volume"),
        )
        assert set(result.columns) == {
            "instrument_id",
            "trade_date",
            "close",
            "open",
            "volume",
            "market.close",
            "market.volume",
        }

    @pytest.mark.parametrize("namespace", ["market", "etf"])
    def test_dependency_found_via_stripped_prefix(self, namespace: str) -> None:
        """Dependency 'market.close' is matched by input column 'close'."""
        spec = _make_spec()
        frame = _make_frame("close")
        result = prepare_input_frame(
            frame=frame,
            spec=spec,
            dependencies=(f"{namespace}.close",),
        )
        assert "close" in result.columns

    def test_empty_dependencies_returns_sorted_frame(self) -> None:
        spec = _make_spec()
        frame = _make_frame("close")
        result = prepare_input_frame(
            frame=frame,
            spec=spec,
            dependencies=(),
        )
        assert result.height == 1

    def test_projects_qualified_namespace_columns_for_unambiguous_dependencies(
        self,
    ) -> None:
        """Unambiguous single-dataset bare inputs project to dataset.column names."""
        spec = _make_spec()
        frame = _make_frame("close")
        result = prepare_input_frame(
            frame=frame,
            spec=spec,
            dependencies=("market.close",),
        )
        assert "market.close" in result.columns
        assert result["market.close"].to_list() == [1.0]

    def test_raises_on_ambiguous_multi_dataset_bare_collision(self) -> None:
        """Cross-dataset bare collisions fail closed when only bare close exists."""
        spec = _make_spec()
        frame = _make_frame("close")
        with pytest.raises(MissingDependencyError) as exc_info:
            prepare_input_frame(
                frame=frame,
                spec=spec,
                dependencies=("market.close", "etf.close"),
            )
        assert set(exc_info.value.missing) == {"market.close", "etf.close"}


# ---------------------------------------------------------------------------
# prepare_input_frame — failure cases
# ---------------------------------------------------------------------------


class TestPrepareInputFrameFailure:
    def test_raises_on_missing_dependency(self) -> None:
        spec = _make_spec()
        frame = _make_frame("open")
        with pytest.raises(MissingDependencyError) as exc_info:
            prepare_input_frame(
                frame=frame,
                spec=spec,
                dependencies=("market.close",),
            )
        assert "market.close" in exc_info.value.missing

    def test_raises_with_all_missing_dependencies(self) -> None:
        spec = _make_spec()
        frame = _make_frame("some_other_column")
        with pytest.raises(MissingDependencyError) as exc_info:
            prepare_input_frame(
                frame=frame,
                spec=spec,
                dependencies=("market.close", "market.volume", "market.high"),
            )
        assert set(exc_info.value.missing) == {
            "market.close",
            "market.volume",
            "market.high",
        }

    def test_error_message_lists_available_columns(self) -> None:
        spec = _make_spec()
        frame = _make_frame("open")
        with pytest.raises(MissingDependencyError) as exc_info:
            prepare_input_frame(
                frame=frame,
                spec=spec,
                dependencies=("market.close",),
            )
        assert "open" in str(exc_info.value)
