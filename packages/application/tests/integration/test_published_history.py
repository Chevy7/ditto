"""Canonical history survives process restart and cannot fall back to raw replay."""

from dataclasses import replace
from datetime import date

import polars as pl
import pytest
from ditto_application.exceptions import AppBuilderError
from ditto_application.processes.ingestion.frozen_history import (
    FrozenHistoryProvider,
    HistoryFreezeRequest,
)
from ditto_data.provider import BarQuery
from ditto_data.services.canonical_data import CanonicalDataService, PublicationInputs
from ditto_portfolio.accounting.dividends import Distribution
from packages.application.tests.unit.process.strategy import (
    test_frozen_history_chunking as history_support,
)


@pytest.mark.integration
@pytest.mark.pit
@pytest.mark.parametrize("compressed_scan", [False, True])
def test_prepared_history_restarts_without_source_reader(
    tmp_path, monkeypatch, compressed_scan
):
    snapshots, contents = history_support._stock_catalog()
    prepared = history_support._freeze_stock_catalog(
        snapshots, contents, scratch_root=tmp_path / "scratch", monkeypatch=monkeypatch
    )
    query = BarQuery(
        instruments=tuple(history_support._IDS), start="2014-10-13", end="2014-10-17"
    )
    expected = prepared.get_bars(query)
    execution_query = replace(query, with_execution_state=True)
    expected_execution = prepared.get_bars(execution_query)
    member = next(iter(history_support._IDS.values()))
    ex_date = date(2014, 10, 15)
    prepared.cash_dividends = (
        Distribution(
            instrument_id=member,
            record_date=date(2014, 10, 14),
            ex_date=ex_date,
            pay_date=None,
            gross_per_share=0.0,
            announcement_date=date(2014, 10, 13),
            source_snapshot_id="bonus-shares",
            share_ratio=1.0,
            listing_date=ex_date,
        ),
    )
    prepared._frames["income_statement"] = prepared._frame_view(
        "income_statement"
    ).with_columns(
        pl.when(pl.col("instrument_id") == member)
        .then(pl.lit(date(2014, 10, 13)))
        .otherwise(pl.col("report_date"))
        .alias("report_date")
    )
    inputs = PublicationInputs(
        source_observations=tuple(str(row["snapshot_id"]) for row in prepared.sources),
        source_cutoff=prepared.frozen_at,
        mapping_hash="1" * 64,
        rules_hash="2" * 64,
        code_hash="3" * 64,
        environment_hash="4" * 64,
        limitations=("local historical possession unverified",),
    )
    service = CanonicalDataService(tmp_path / "canonical")
    version_id = service.publish(
        *prepared.publication(
            inputs, start=query.start, end=query.end, execution=expected_execution
        )
    )
    prepared.release()
    restarted = CanonicalDataService(service.root)
    loaded = FrozenHistoryProvider.from_publication(
        restarted, restarted.bind(version_id)
    )
    if compressed_scan:
        monkeypatch.setattr(
            "ditto_application.processes.ingestion.frozen_history._SPILL_CELL_THRESHOLD",
            0,
        )
    loaded.prepare_calendar(start="2014-10-14", end=query.end, warmup=1, lag=0)
    loaded.freeze(
        HistoryFreezeRequest(
            ticker_ids=history_support._IDS,
            asset_class="stock",
            start=query.start,
            end=query.end,
            financial_datasets=("income_statement", "balance_sheet"),
        )
    )

    def prohibit_execution_rebuild(*args, **kwargs):
        raise AssertionError("published runs must not rebuild daily execution facts")

    monkeypatch.setattr(
        "ditto_application.processes.ingestion.frozen_history.stock_execution_bars",
        prohibit_execution_rebuild,
    )
    assert loaded.get_bars(execution_query).equals(expected_execution)
    assert loaded.get_bars(query).equals(expected)
    instrument_id = next(iter(history_support._IDS.values()))
    expected_financials = prepared.get_income_statement(
        instrument_id, date(2014, 10, 17)
    )
    actual_financials = loaded.get_income_statement(instrument_id, date(2014, 10, 17))
    assert actual_financials is not None
    assert expected_financials is not None
    assert not actual_financials.is_empty()
    assert actual_financials.equals(expected_financials)
    # The pinned facts qualify valuation before the ledger is initialized and
    # after it narrows execution events to the requested backtest window.
    snapshot = loaded.financial_snapshot((member,), date(2014, 10, 16))
    assert snapshot["eps_basis_until"].item() == ex_date
    assert snapshot["eps_basis_floor"].item() == date(2014, 10, 13)
    loaded.freeze_cash_dividends(start="2014-10-16", end=query.end)
    assert not loaded.cash_dividends
    assert loaded.financial_snapshot((member,), date(2014, 10, 16)).equals(snapshot)
    assert loaded.data_version_id == version_id
    with pytest.raises(AppBuilderError, match="cannot replay raw data"):
        loaded._reader.list_snapshots(dataset_id="stock_daily", source="tushare")
    outside = FrozenHistoryProvider.from_publication(restarted, restarted.bind())
    with pytest.raises(AppBuilderError, match="prepare data first"):
        outside.freeze(
            HistoryFreezeRequest(
                ticker_ids=history_support._IDS,
                asset_class="stock",
                start="2013-01-01",
                end=query.end,
            )
        )


@pytest.mark.pit
def test_ordinary_financial_window_before_first_disclosure(tmp_path, monkeypatch):
    snapshots, contents = history_support._stock_catalog()
    prepared = history_support._freeze_stock_catalog(
        snapshots, contents, scratch_root=tmp_path / "scratch", monkeypatch=monkeypatch
    )
    for name in ("income_statement", "balance_sheet"):
        prepared._frames[name] = prepared._frame_view(name).with_columns(
            pl.lit(date(2014, 10, 17)).alias("knowledge_date")
        )
    service = CanonicalDataService(tmp_path / "canonical")
    query = BarQuery(
        instruments=tuple(history_support._IDS),
        start="2014-10-13",
        end="2014-10-17",
        with_execution_state=True,
    )
    version = service.publish(
        *prepared.publication(
            PublicationInputs(
                source_observations=tuple(
                    str(row["snapshot_id"]) for row in prepared.sources
                ),
                source_cutoff=prepared.frozen_at,
                mapping_hash="1" * 64,
                rules_hash="2" * 64,
                code_hash="3" * 64,
                environment_hash="4" * 64,
                limitations=(),
            ),
            start=query.start,
            end=query.end,
            execution=prepared.get_bars(query),
        )
    )
    provider = FrozenHistoryProvider.from_publication(service, service.bind(version))
    provider.freeze(
        HistoryFreezeRequest(
            ticker_ids=history_support._IDS,
            asset_class="stock",
            start=query.start,
            end="2014-10-14",
            financial_datasets=("income_statement", "balance_sheet"),
            ordinary_replay=True,
        )
    )
    early = provider.financial_snapshot(
        tuple(history_support._IDS.values()), date(2014, 10, 14)
    )
    assert early.height == len(history_support._IDS)
    assert early["roe"].null_count() == early["eps"].null_count() == early.height


@pytest.mark.pit
def test_batched_financial_selection_respects_revision_and_entity_cutoffs(
    tmp_path, monkeypatch
):
    snapshots, contents = history_support._stock_catalog()
    provider = history_support._freeze_stock_catalog(
        snapshots, contents, scratch_root=tmp_path, monkeypatch=monkeypatch
    )
    first, second = tuple(history_support._IDS.values())[:2]
    income = provider._frames["income_statement"]
    assert isinstance(income, pl.DataFrame)
    late = income.filter(pl.col("instrument_id") == first).with_columns(
        pl.lit(date(2014, 10, 16)).alias("knowledge_date"),
        pl.lit(999.0).alias("net_profit"),
    )
    provider._frames["income_statement"] = pl.concat([income, late])
    early = provider.financial_snapshot((first, second), date(2014, 10, 15))
    visible = provider.financial_snapshot((first, second), date(2014, 10, 16))
    assert early["roe"].to_list() == [0.1, 0.1]
    assert visible["roe"].to_list() == [9.99, 0.1]
    provider._frames.pop("balance_sheet")
    income_only = provider.financial_snapshot((first,), date(2014, 10, 15))
    assert income_only["eps"].item() == 1.0
    assert income_only["roe"].item() is None
