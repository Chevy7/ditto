"""Forward Paper consumes exact prepared bars and dated rules, without raw replay."""

from datetime import UTC, date, datetime, timedelta

import polars as pl
import pytest
from ditto_application.exceptions import AppProcessError
from ditto_application.queries.published_paper_inputs import PublishedPaperInputs
from ditto_data.services.canonical_data import CanonicalDataset
from ditto_kernel.identity import InstrumentId
from packages.application.tests.unit.process.strategy import (
    test_strategy_slice_builder_unit as daily_support,
)

CUTOFF = datetime(2026, 1, 13, 8, tzinfo=UTC)


def _publication(tmp_path):
    _, service, _ = daily_support._published(tmp_path)
    original = service.bind(scope_key="cn_etf")
    datasets = {
        name: CanonicalDataset(
            service.read(original, name),
            table.date_column,
            table.key_columns,
            table.time_semantics,
        )
        for name, table in original.manifest.datasets.items()
    }
    reference = datasets["etf_reference"]
    assert isinstance(reference.frame, pl.DataFrame)
    frame = reference.frame
    fields = {
        "trading_restriction": ("none", "text"),
        "commission_rate": ("0.0003", "ratio"),
        "min_commission": ("5", "currency"),
        "stamp_duty_rate": ("0", "ratio"),
        "transfer_fee_rate": ("0", "ratio"),
    }
    additional = pl.DataFrame(
        [
            {**row, "field": name, "value": value, "unit": unit}
            for row in frame.filter(pl.col("field") == "trading_currency").to_dicts()
            for name, (value, unit) in fields.items()
        ],
        schema=frame.schema,
    )
    datasets["etf_reference"] = CanonicalDataset(
        pl.concat([frame, additional]),
        reference.date_column,
        reference.key_columns,
        reference.time_semantics,
    )
    inputs = original.manifest.inputs.model_copy(update={"source_cutoff": CUTOFF})
    return service, service.publish(datasets, inputs), datasets, inputs


def test_forward_paper_reads_same_prepared_execution_and_exact_rules(tmp_path):
    service, identity, datasets, inputs = _publication(tmp_path)
    paper = PublishedPaperInputs(service, identity, day="2026-01-13", cutoff=CUTOFF)
    market = paper.market(2_000_001)
    assert (market.close, market.prev_close, market.volume, market.amount) == (
        10,
        10,
        1_000_000,
        1_000_000,
    )
    assert (market.limit_up, market.limit_down) == (11, 9)
    assert market.publication_cutoff == CUTOFF
    assert market.source_snapshot_id == f"canonical:{identity}"
    assert paper.rules(2_000_001).commission_rate == 0.0003
    assert paper.rules(2_000_001).order_types_supported == ("market", "limit")
    assert paper.settlement_date(1) == "2026-01-14"
    assert paper.prices()[InstrumentId(2_000_001)] == 10
    later = service.publish(datasets, inputs.model_copy(update={"code_hash": "e" * 64}))
    assert later != identity
    assert paper.market(2_000_001) == market
    service.revoke(identity, "bad source")
    with pytest.raises(ValueError, match="revoked"):
        paper.assert_usable()


@pytest.mark.parametrize(
    "failure", ["future", "date", "identity", "missing_rules", "future_bar", "calendar"]
)
def test_paper_rejects_non_current_or_incomplete_canonical_inputs(tmp_path, failure):
    service, identity, datasets, inputs = _publication(tmp_path)
    if failure == "missing_rules":
        reference = datasets["etf_reference"]
        assert isinstance(reference.frame, pl.DataFrame)
        datasets["etf_reference"] = CanonicalDataset(
            reference.frame.filter(pl.col("field") != "commission_rate"),
            reference.date_column,
            reference.key_columns,
            reference.time_semantics,
        )
        identity = service.publish(datasets, inputs)

    if failure in {"future_bar", "calendar"}:
        name = "etf_execution" if failure == "future_bar" else "calendar"
        dataset = datasets[name]
        assert isinstance(dataset.frame, pl.DataFrame)
        changed = (
            dataset.frame.with_columns(
                pl.lit(date(2026, 1, 14)).alias("knowledge_date")
            )
            if failure == "future_bar"
            else dataset.frame.filter(pl.col("trade_date") != date(2026, 1, 14))
        )
        datasets[name] = CanonicalDataset(
            changed, dataset.date_column, dataset.key_columns, dataset.time_semantics
        )
        identity = service.publish(datasets, inputs)

    def read_inputs():
        paper = PublishedPaperInputs(
            service,
            identity,
            day="2025-01-13" if failure == "date" else "2026-01-13",
            cutoff=CUTOFF - timedelta(microseconds=1)
            if failure == "future"
            else CUTOFF,
        )
        paper.market(999 if failure == "identity" else 2_000_001)
        paper.rules(2_000_001)
        paper.settlement_date(1)

    error_type = ValueError if failure == "missing_rules" else AppProcessError
    with pytest.raises(error_type):
        read_inputs()
