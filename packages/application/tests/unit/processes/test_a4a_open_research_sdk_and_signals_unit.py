"""Stage A4A tests: ditto.sqlite v3 research library, PIT signals, and SDK."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import polars as pl
import pytest
from ditto_application.exceptions import AppValidationError
from ditto_application.processes.research.sdk import (
    SdkFactorEvalOptions,
    export_parquet,
    open_research_workspace,
)
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_features.custom_factors import CustomFactorInput
from ditto_features.panel.external_signals import (
    ExternalSignalRegistryService,
)
from ditto_features.storage.sqlite.custom_factors import SQLiteExternalAlphaSignalStore
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow


def _seed_minimal_lake(root: Path) -> list[date]:
    """Create a tiny valid Lake v2 equity dataset for zero-DI SDK & PIT tests."""
    lake_root = root / "lake"
    ref_store = ReferenceStore(root)
    cat_store = LakeCatalogStore(root)
    start = date(2025, 1, 2)
    days: list[date] = []
    cur = start
    while len(days) < 35:
        if cur.weekday() < 5:
            days.append(cur)
        cur += timedelta(days=1)
    ref_store.upsert_trading_calendar(
        exchange="SSE",
        days=[(d, True) for d in days],
    )
    instruments = [
        InstrumentMasterRow(
            instrument_id=100 + i,
            vendor_code=f"60000{i}.SH",
            ticker=f"60000{i}",
            name=f"测试标的{i}",
            asset_class="stock",
            exchange="SSE",
            board="MAIN",
            list_date=date(2020, 1, 1),
            is_active=True,
        )
        for i in range(1, 7)
    ]
    ref_store.upsert_instruments(instruments)

    eq_rows: list[dict[str, object]] = []
    val_rows: list[dict[str, object]] = []
    for idx, td in enumerate(days):
        for i in range(1, 7):
            base = 10.0 + i * 2.0 + idx * (0.05 * i)
            eq_rows.append(
                {
                    "instrument_id": 100 + i,
                    "trade_date": td,
                    "open": base,
                    "high": base * 1.01,
                    "low": base * 0.99,
                    "close": base * 1.005,
                    "pre_close": base,
                    "volume": 100_000.0 + i * 1000.0,
                    "amount": 1_000_000.0 * i,
                    "adj_factor": 1.0,
                    "up_limit": base * 1.1,
                    "down_limit": base * 0.9,
                    "limit_rule": "MAIN_10",
                    "is_suspended": False,
                    "adj_status": "OK",
                }
            )
            val_rows.append(
                {
                    "instrument_id": 100 + i,
                    "trade_date": td,
                    "pe": 15.0 + i,
                    "pe_ttm": 15.0 + i,
                    "pb": 2.0,
                    "ps": 3.0,
                    "ps_ttm": 3.0,
                    "dividend_yield": 1.5,
                    "dividend_yield_ttm": 1.5,
                    "total_market_cap": 1e10 * i,
                    "float_market_cap": 8e9 * i,
                    "free_float_shares": 5e8 * i,
                    "free_float_turnover_rate": 1.5,
                    "volume_ratio": 1.1,
                }
            )

    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    writer.write_dataset_frame("eq_bar_daily", pl.DataFrame(eq_rows))
    writer.write_dataset_frame("eq_valuation_daily", pl.DataFrame(val_rows))
    return days


@pytest.mark.unit
@pytest.mark.pit
def test_external_signal_protocol_enforces_schema_and_pit_fail_closed(
    tmp_path: Path,
) -> None:
    days = _seed_minimal_lake(tmp_path)
    ws = open_research_workspace(tmp_path, read_only=False)
    assert ws.reference_store.user_version() == 3
    assert ws.catalog_store.user_version() == 2

    # 1) Invalid schema / missing columns fail closed (inside whitelisted dir)
    ext_dir = tmp_path / "external_signals"
    ext_dir.mkdir(parents=True, exist_ok=True)
    bad_csv = ext_dir / "bad.csv"
    bad_csv.write_text("trade_date,score\n2025-01-02,1.5\n", encoding="utf-8")
    with pytest.raises(AppValidationError, match="missing required columns"):
        ws.register_external_signal("bad_sig", bad_csv)

    # 2) Valid external ML signal with causal + retroactive + future rows
    cutoff = days[20]
    future_day = days[25]
    rows: list[dict[str, object]] = []
    for td in days:
        for i in range(1, 7):
            # Retroactive leak on day 10 for id 101 (available_at > trade_date)
            avail = days[15] if (td == days[10] and i == 1) else td
            score = 999.0 if td >= future_day else float(i) * 0.5
            rows.append(
                {
                    "trade_date": td,
                    "instrument_id": 100 + i,
                    "alpha_score": score,
                    "available_at": avail,
                }
            )
    sig_df = pl.DataFrame(rows)
    reg = ws.register_external_signal(
        "lgbm_alpha_v1",
        sig_df,
        description="External LightGBM 5d residual alpha",
    )
    assert reg.signal_name == "lgbm_alpha_v1"
    assert reg.file_format == "parquet"
    assert reg.has_available_at is True
    assert reg.instrument_count == 6

    # 3) Strict PIT load excludes future_day and retroactive available_at > trade_date
    svc = ExternalSignalRegistryService(ws.external_signal_store, state_root=tmp_path)
    pit_df = svc.load_pit_signal(
        "lgbm_alpha_v1",
        clock=QueryClock.post_close(cutoff),
    )
    assert pit_df["trade_date"].max() == cutoff
    leaked_row = pit_df.filter(
        (pl.col("trade_date") == days[10]) & (pl.col("instrument_id") == 101)
    )
    assert leaked_row.is_empty(), (
        "Retroactive row (available_at > trade_date) must fail closed"
    )

    # 4) Panel builder joins ext.lgbm_alpha_v1 causally & schema advertises it
    panel_a = ws.load_panel(
        start_date=days[5],
        end_date=cutoff,
        as_of_date=cutoff,
        dependencies=("eq.close", "ext.lgbm_alpha_v1"),
    )
    assert "ext.lgbm_alpha_v1" in panel_a.columns
    assert panel_a["trade_date"].max() == cutoff

    # Mutating future signal values beyond cutoff must leave historical panel identical
    mutated = sig_df.with_columns(
        pl.when(pl.col("trade_date") > pl.lit(cutoff))
        .then(pl.lit(-7777.0))
        .otherwise(pl.col("alpha_score"))
        .alias("alpha_score")
    )
    ws.register_external_signal("lgbm_alpha_v1", mutated)
    panel_b = ws.load_panel(
        start_date=days[5],
        end_date=cutoff,
        as_of_date=cutoff,
        dependencies=("eq.close", "ext.lgbm_alpha_v1"),
    )
    assert panel_a.equals(panel_b)

    # 5) Factor Lab schema dictionary dynamically includes ext.lgbm_alpha_v1
    fields, _ = ws._factor_lab.get_schema_dictionary()
    assert any(f.name == "ext.lgbm_alpha_v1" and f.namespace == "ext" for f in fields)

    # 6) Atomic Parquet export helper works cleanly
    exported = export_parquet(panel_a, tmp_path / "exports" / "panel.parquet")
    assert exported.exists()
    assert pl.read_parquet(exported).height == panel_a.height


@pytest.mark.unit
def test_sqlite_v3_custom_factor_library_and_sdk_factor_eval(tmp_path: Path) -> None:
    days = _seed_minimal_lake(tmp_path)
    ws = open_research_workspace(tmp_path, read_only=False)

    # Persist custom factor to ditto.sqlite
    saved = ws.save_custom_factor(
        CustomFactorInput(
            name="mom_5d_custom",
            expression="cs_rank(eq.close / ts_delay(eq.close, 5) - 1)",
            category="momentum",
            tags=("a4a", "demo"),
            last_ic=0.045,
            last_icir=0.72,
        )
    )
    assert saved.name == "mom_5d_custom"
    assert saved.last_ic == pytest.approx(0.045)
    assert len(ws.list_custom_factors()) == 1

    # Invalid DSL expression rejected before SQLite write
    with pytest.raises(AppValidationError):
        ws.save_custom_factor(
            CustomFactorInput(
                name="broken_expr",
                expression="unknown_op_xyz(eq.close)",
            )
        )

    # Delete custom factor
    assert ws.custom_factor_store.delete_custom_factor(saved.factor_id) is True
    assert ws.list_custom_factors() == ()

    # Evaluate external signal directly through Factor Lab SDK (inside whitelisted dir)
    ext_dir = tmp_path / "external_signals"
    ext_dir.mkdir(parents=True, exist_ok=True)
    sig_csv = ext_dir / "ext_alpha.csv"
    csv_lines = ["trade_date,instrument_id,alpha_score"]
    for td in days:
        for i in range(1, 7):
            csv_lines.append(f"{td.isoformat()},{100 + i},{float(i):.4f}")
    sig_csv.write_text("\n".join(csv_lines) + "\n", encoding="utf-8")
    ws.register_external_signal("csv_alpha", sig_csv)

    eval_out = ws.evaluate_factor(
        "cs_zscore(ext.csv_alpha)",
        start_date=days[5],
        end_date=days[25],
        options=SdkFactorEvalOptions(holding_period=3, n_quantiles=3),
    )
    assert "ext.csv_alpha" in eval_out.dependencies
    assert eval_out.diagnostics.n_dates > 0


@pytest.mark.unit
@pytest.mark.pit
def test_external_signal_pre_open_strictly_excludes_same_day_d(tmp_path: Path) -> None:
    """PRE_OPEN(D) must exclude trade_date == D and available_at == D signals."""
    store = SQLiteExternalAlphaSignalStore(tmp_path / "workstation.sqlite")
    svc = ExternalSignalRegistryService(store, state_root=tmp_path)
    ext_dir = tmp_path / "external_signals"
    ext_dir.mkdir(parents=True, exist_ok=True)
    sig_path = ext_dir / "ext_preopen.parquet"
    pl.DataFrame(
        {
            "trade_date": [date(2026, 6, 1), date(2026, 6, 2)],
            "instrument_id": [101, 101],
            "alpha_score": [0.25, 0.99],
            "available_at": [date(2026, 6, 1), date(2026, 6, 2)],
        }
    ).write_parquet(sig_path)
    svc.register_file(
        signal_name="preopen_pit",
        file_path=sig_path,
        asset_class="stock",
    )

    pre = svc.load_pit_signal(
        "preopen_pit",
        clock=QueryClock.pre_open(date(2026, 6, 2)),
    )
    assert pre["trade_date"].to_list() == [date(2026, 6, 1)]

    post = svc.load_pit_signal(
        "preopen_pit",
        clock=QueryClock.post_close(date(2026, 6, 2)),
    )
    assert post["trade_date"].to_list() == [date(2026, 6, 1), date(2026, 6, 2)]
