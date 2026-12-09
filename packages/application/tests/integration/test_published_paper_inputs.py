"""Forward Paper consumes exact prepared bars and dated rules, without raw replay."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import polars as pl
import pytest
from ditto_application.exceptions import AppProcessError
from ditto_application.processes.execution.manual_sizing_context import (
    ManualSizingContextBuilder,
    ManualSizingQuery,
)
from ditto_application.queries.published_paper_inputs import PublishedPaperInputs
from ditto_data.services.canonical_data import CanonicalDataset
from ditto_kernel.identity import InstrumentId
from packages.application.tests.unit.process.execution.test_manual_sizing_unit import (
    _AccountBaselineQuery,
    _baseline,
    _MarketQuery,
)
from packages.application.tests.unit.process.strategy import (
    test_strategy_slice_builder_unit as daily_support,
)

CUTOFF = datetime(2026, 1, 13, 8, tzinfo=UTC)


def _publication(tmp_path, *, native_limits=True, minimum_commission_unit="currency"):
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
        "min_commission": ("5", minimum_commission_unit),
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
    execution = datasets["etf_execution"]
    assert isinstance(execution.frame, pl.DataFrame)
    origin = "snapshot:tushare:etf_limit:sha256:" + "d" * 64 if native_limits else None
    bars = execution.frame.with_columns(
        pl.lit(origin, dtype=pl.String).alias("limit_source_snapshot_id"),
        pl.lit("native" if native_limits else "rule_derived").alias(
            "price_limit_source"
        ),
    )
    datasets["etf_execution"] = CanonicalDataset(
        bars, execution.date_column, execution.key_columns, execution.time_semantics
    )
    if origin is not None:
        datasets["etf_limit"] = CanonicalDataset(
            bars.select(
                "instrument_id",
                "trade_date",
                "knowledge_date",
                pl.col("limit_up").alias("up_limit"),
                pl.col("limit_down").alias("down_limit"),
                pl.col("limit_source_snapshot_id").alias("source_snapshot_id"),
            ),
            "trade_date",
            ("instrument_id", "trade_date"),
            "execution",
        )
        inputs = inputs.model_copy(
            update={"source_observations": (*inputs.source_observations, origin)}
        )
    return service, service.publish(datasets, inputs), datasets, inputs


@pytest.mark.parametrize("minimum_commission_unit", ["currency", "cny"])
def test_forward_paper_reads_same_prepared_execution_and_exact_rules(
    tmp_path, minimum_commission_unit
):
    service, identity, datasets, inputs = _publication(
        tmp_path, minimum_commission_unit=minimum_commission_unit
    )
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
    rules = paper.rules(2_000_001)
    assert rules.commission_rate == 0.0003
    assert rules.min_commission == 5
    assert rules.order_types_supported == ("market", "limit")
    assert paper.settlement_date(1) == "2026-01-14"
    assert paper.prices()[InstrumentId(2_000_001)] == 10
    later = service.publish(datasets, inputs.model_copy(update={"code_hash": "e" * 64}))
    assert later != identity
    assert paper.market(2_000_001) == market
    service.revoke(identity, "bad source")
    with pytest.raises(ValueError, match="revoked"):
        paper.assert_usable()


@pytest.mark.pit
def test_forward_paper_rejects_a_historical_rule_derived_limit(tmp_path):
    service, identity, _, _ = _publication(tmp_path, native_limits=False)
    research = service.read(service.bind(identity), "etf_execution")
    assert research["limit_up"][0] == 11
    assert research["price_limit_source"][0] == "rule_derived"
    paper = PublishedPaperInputs(service, identity, day="2026-01-13", cutoff=CUTOFF)
    assert paper.prices()[InstrumentId(2_000_001)] == 10
    with pytest.raises(AppProcessError, match="native ETF price limits"):
        paper.market(2_000_001)


@pytest.mark.pit
@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("up_limit", 11.1),
        ("knowledge_date", date(2026, 1, 14)),
        ("trade_date", date(2026, 1, 12)),
    ],
)
def test_forward_paper_requires_matching_visible_native_limit(tmp_path, column, value):
    service, _, datasets, inputs = _publication(tmp_path)
    limit = datasets["etf_limit"]
    assert isinstance(limit.frame, pl.DataFrame)
    datasets["etf_limit"] = CanonicalDataset(
        limit.frame.filter(pl.col("trade_date") == date(2026, 1, 13)).with_columns(
            pl.lit(value).alias(column)
        ),
        limit.date_column,
        limit.key_columns,
        limit.time_semantics,
    )
    identity = service.publish(datasets, inputs)
    paper = PublishedPaperInputs(service, identity, day="2026-01-13", cutoff=CUTOFF)
    assert paper.prices()[InstrumentId(2_000_001)] == 10
    with pytest.raises(AppProcessError, match="native ETF price limits"):
        paper.market(2_000_001)


@pytest.mark.pit
@pytest.mark.parametrize("native_limits", [True, False])
def test_forward_manual_sizing_requires_the_same_native_etf_prices(
    tmp_path, native_limits
):
    service, identity, _, _ = _publication(tmp_path, native_limits=native_limits)
    builder = ManualSizingContextBuilder(
        account_query=_AccountBaselineQuery(replace(_baseline(), positions=())),
        market_query=_MarketQuery(pl.DataFrame()),
        canonical_data=service,
    )
    contexts = builder.build(
        ManualSizingQuery(
            account_id="paper-a",
            strategy_id="strategy-a",
            signal_date="2026-01-13",
            instrument_ids=(2_000_001,),
            data_version_id=identity,
            knowledge_cutoff=CUTOFF,
        )
    )
    context = contexts.contexts[2_000_001]
    assert context.reference_price == 10.0
    assert context.tradability_reason == (
        None if native_limits else "tradability_unverified"
    )


@pytest.mark.pit
@pytest.mark.parametrize(
    ("bar_days", "limit_days", "release_hour", "expected"),
    [
        (1, 1, 16, (10.0, None)),
        (1, 1, 14, (None, "tradability_unverified")),
        (1, 2, 16, (10.0, "tradability_unverified")),
    ],
)
def test_etf_sizing_follows_the_release_and_paper_the_knowledge_date(
    tmp_path, bar_days, limit_days, release_hour, expected
):
    """
    The release vouches for a session's bar and its limits alike. Paper keeps the
    knowledge date, so it never sees the session the next day.
    """
    service, _, datasets, inputs = _publication(tmp_path)
    for name, days in (("etf_execution", bar_days), ("etf_limit", limit_days)):
        table = datasets[name]
        assert isinstance(table.frame, pl.DataFrame)
        datasets[name] = CanonicalDataset(
            table.frame.with_columns(
                (pl.col("trade_date") + pl.duration(days=days)).alias("knowledge_date")
            ),
            table.date_column,
            table.key_columns,
            table.time_semantics,
        )
    # Shanghai hours: 16 is after the session's close, 14 is before it.
    released = datetime(2026, 1, 13, release_hour - 8, tzinfo=UTC)
    identity = service.publish(
        datasets, inputs.model_copy(update={"source_cutoff": released})
    )
    builder = ManualSizingContextBuilder(
        account_query=_AccountBaselineQuery(replace(_baseline(), positions=())),
        market_query=_MarketQuery(pl.DataFrame()),
        canonical_data=service,
    )

    context = builder.build(
        ManualSizingQuery(
            account_id="paper-a",
            strategy_id="strategy-a",
            signal_date="2026-01-13",
            instrument_ids=(2_000_001,),
            data_version_id=identity,
        )
    ).contexts[2_000_001]

    # Built before the close: nothing is vouched. A limit stamped later than its
    # session's next day: the bar is priced, the limit stays unverified.
    assert (context.reference_price, context.tradability_reason) == expected
    paper = PublishedPaperInputs(service, identity, day="2026-01-13", cutoff=CUTOFF)
    assert paper.prices() == {}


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
