"""Fail-closed edge contracts for the R3 live snapshot builder."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import cast

import polars as pl
import pytest
from ditto_analysis.research.catalog_service import ResearchCatalogService
from ditto_application.processes.experiments.execution_bundle import (
    ContentAddressedResearchInput,
)
from ditto_apps.registry.live import r3_live_snapshot_builder as subject
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.state.control_store import (
    DatasetWatermarkRow,
    InstrumentMasterRow,
    StateControlStore,
)

_CUTOFF = datetime(2026, 8, 1, tzinfo=UTC)


def _watermark(
    dataset_key: str,
    *,
    latest_business_date: date | None = date(2026, 7, 31),
    generation_id: int = 1,
    updated_at: str = "2026-08-01T00:00:00+00:00",
) -> DatasetWatermarkRow:
    return DatasetWatermarkRow(
        dataset_key=dataset_key,
        wave="daily",
        latest_business_date=latest_business_date,
        row_count=100,
        lake_generation_id=generation_id,
        status="ready",
        source="tushare",
        degraded_reason=None,
        optional_skip=False,
        updated_at=updated_at,
    )


class _ControlStoreFake:
    def __init__(
        self,
        watermarks: dict[str, DatasetWatermarkRow] | None = None,
        instruments: list[InstrumentMasterRow] | None = None,
    ) -> None:
        self._watermarks = watermarks or {}
        self._instruments = instruments or []

    def get_watermark(self, dataset_key: str) -> DatasetWatermarkRow | None:
        return self._watermarks.get(dataset_key)

    def list_instruments(
        self, *, instrument_ids: tuple[int, ...] | None = None, **_kwargs: object
    ) -> list[InstrumentMasterRow]:
        if instrument_ids is None:
            return list(self._instruments)
        want = set(instrument_ids)
        return [row for row in self._instruments if row.instrument_id in want]


@pytest.mark.parametrize(
    "condition",
    [
        "early_end",
        "null_business_date",
        "missing_watermark",
    ],
)
def test_observed_binding_rejects_incomplete_history(condition: str) -> None:
    watermarks: dict[str, DatasetWatermarkRow] = {}
    if condition == "early_end":
        watermarks["equity_daily"] = _watermark(
            "equity_daily", latest_business_date=date(2020, 1, 1)
        )
    elif condition == "null_business_date":
        watermarks["equity_daily"] = _watermark(
            "equity_daily", latest_business_date=None
        )
    # else: missing_watermark -> empty dict

    with pytest.raises(ValueError):
        subject._observed_dataset_binding(
            control_store=cast(StateControlStore, _ControlStoreFake(watermarks)),
            dataset_id="stock_daily",
            observed_cutoff=_CUTOFF,
        )


def test_primary_observed_snapshot_is_the_latest_covering_live_end() -> None:
    watermarks = {
        "etf_daily": _watermark("etf_daily", generation_id=2),
        "index_daily": _watermark("index_daily", generation_id=1),
    }

    sources, authority, _by_dataset, bindings = subject._observed_source_snapshots(
        control_store=cast(StateControlStore, _ControlStoreFake(watermarks)),
        lane="etf",
        observed_cutoff=_CUTOFF,
    )

    assert authority == "lake-v2:etf_daily:gen-2:2026-07-31"
    assert tuple(binding.dataset_id for binding in bindings) == (
        "calendar",
        "etf_basic",
        "etf_daily",
        "index_daily",
    )
    assert authority in sources
    assert "lake-v2:index_daily:gen-1:2026-07-31" in sources


def test_instrument_rules_require_every_member_and_benchmark() -> None:
    store = _ControlStoreFake(instruments=[])

    with pytest.raises(ValueError, match="instrument rules are incomplete"):
        subject._instrument_rules(
            cast(StateControlStore, store),
            (1,),
            authority_snapshot_id="snapshot-1",
        )


@pytest.mark.parametrize("lane", ["stock", "etf-default", "etf-explicit"])
def test_live_membership_dispatches_only_to_the_selected_lane(
    monkeypatch: pytest.MonkeyPatch,
    lane: str,
) -> None:
    calls: list[tuple[str, object]] = []
    frame = pl.DataFrame({"instrument_id": [1]})

    def stock(*_args: object, **kwargs: object) -> pl.DataFrame:
        calls.append(("stock", kwargs.get("index_code")))
        return frame

    def etf(*_args: object, **kwargs: object) -> pl.DataFrame:
        calls.append(("etf", kwargs.get("tickers")))
        return frame

    monkeypatch.setattr(subject, "_stock_membership", stock)
    monkeypatch.setattr(subject, "_etf_membership", etf)
    selected_lane: subject.LiveLane = "stock" if lane == "stock" else "etf"
    tickers = ("510300.SH",) if lane == "etf-explicit" else None

    result = subject._live_membership(
        cast(StateControlStore, _ControlStoreFake()),
        cast(LakeQueryService, object()),
        lane=selected_lane,
        sessions=(date(2026, 8, 1),),
        authority_snapshot_id="snapshot-1",
        options=subject.LiveResearchSnapshotOptions(etf_tickers=tickers),
    )

    assert result.equals(frame)
    if lane == "stock":
        assert calls == [("stock", "000300.SH")]
    else:
        assert calls == [("etf", tickers)]


@dataclass
class _ArtifactService:
    drift: bool = False
    calls: list[str] = field(default_factory=list)

    def publish_frozen_research_input(self, input_id: str, _payload: bytes) -> str:
        self.calls.append(input_id)
        return "b" * 64 if self.drift else "a" * 64


def _input(input_id: str) -> tuple[ContentAddressedResearchInput, bytes]:
    return (
        ContentAddressedResearchInput(
            input_id=input_id,
            artifact_kind="dependency_test",
            content_hash="a" * 64,
            schema_hash="b" * 64,
        ),
        b"payload",
    )


def test_input_publication_is_hash_verified_and_sorted() -> None:
    service = _ArtifactService()
    published = subject._publish_inputs(
        cast(subject.ResearchArtifactService, service),
        (_input("z-input"), _input("a-input")),
    )

    assert tuple(item.input_id for item in published) == ("a-input", "z-input")
    assert service.calls == ["z-input", "a-input"]

    with pytest.raises(ValueError, match="publication hash drift"):
        subject._publish_inputs(
            cast(subject.ResearchArtifactService, _ArtifactService(drift=True)),
            (_input("input"),),
        )


class _Catalog:
    def __init__(self, drift: str) -> None:
        self.drift = drift

    def get_spine_spec(self, _identity: str) -> object | None:
        return object() if self.drift == "spine" else None

    def save_spine_spec(self, _value: object) -> None:
        return None

    def get_dataset_spec(self, _identity: str) -> object | None:
        return object() if self.drift == "dataset" else None

    def save_dataset_spec(self, _value: object) -> None:
        return None

    def get_spine_snapshot(self, _identity: str) -> object | None:
        return object() if self.drift == "snapshot" else None

    def save_spine_snapshot(self, _value: object) -> None:
        return None


@pytest.mark.parametrize("drift", ["spine", "dataset", "snapshot"])
def test_catalog_parent_replay_rejects_any_identity_drift(drift: str) -> None:
    with pytest.raises(ValueError, match="replay drift"):
        subject._ensure_live_catalog_parents(
            cast(ResearchCatalogService, _Catalog(drift)),
            lane="stock",
            calendar_input=_input("calendar")[0],
            calendar_row_count=1,
            created_at="2026-08-01T00:00:00Z",
        )
