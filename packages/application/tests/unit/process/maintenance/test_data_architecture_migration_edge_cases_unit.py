"""Focused unit tests for G5D offline migrator defensive edge cases and guards."""

from __future__ import annotations

import fcntl
import json
import os
import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path

import polars as pl
import pytest
from ditto_application.processes.maintenance._catalog_and_verify import (
    _verify_catalog_contents,
    _verify_lake_materialization_and_pks,
    _verify_sqlite_db,
    has_non_canonical_checkpoint_tokens,
    stage_bootstrap_checkpoint,
    stage_workstation_v7,
)
from ditto_application.processes.maintenance._migration_contracts import (
    DataArchitectureMigrationError,
    DataArchitectureMigrationLockError,
    SqliteBackupReceipt,
    WorkstationMigrationHooks,
    is_orphan_partition_key,
    verify_sqlite_integrity_and_checkpoint,
)
from ditto_application.processes.maintenance._parquet_fin_and_intervals import (
    attach_next_open_date,
    attach_offset_open_date,
    compact_margin_eligibility_transitions,
    compact_security_status_transitions,
    next_open_day,
    offset_open_days,
    transform_fin_metrics_ttm,
    transform_fin_statements_all,
    transform_ref_industry,
)
from ditto_application.processes.maintenance._parquet_transforms import (
    _map_code_to_id,
    _preserve_insider_disclosure_stage,
    _split_etf_bars_nav,
    _split_margin_rows,
)
from ditto_application.processes.maintenance._reference_staging import (
    _collect_sw_taxonomy_rows,
    _infer_cn_index_exchange,
    _infer_global_index_region_currency,
    stage_reference_v3,
)
from ditto_application.processes.maintenance._swap_and_rollback import (
    _restore_one_sqlite_db,
    acquire_exclusive_locks,
    check_incomplete_prior_migration,
    resolve_domain_paths,
)
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.reference.store import ReferenceStore


def test_calendar_fallbacks_and_empty_interval_financial_transforms(
    tmp_path: Path,
) -> None:
    ref_store = ReferenceStore(tmp_path)
    # Empty calendar triggers LookupError -> weekday fallback (Fri -> Mon, neg offset)
    assert next_open_day(date(2025, 1, 3), ref_store) == date(2025, 1, 6)
    assert offset_open_days(date(2025, 1, 3), 2, ref_store) == date(2025, 1, 7)
    assert offset_open_days(date(2025, 1, 6), -1, ref_store) == date(2025, 1, 3)

    empty_dates = pl.DataFrame(schema={"trade_date": pl.Date})
    assert attach_next_open_date(empty_dates, "trade_date", ref_store).is_empty()
    assert attach_offset_open_date(empty_dates, "trade_date", 2, ref_store).is_empty()

    # preserve_existing=True keeps populated target_col while filling nulls
    mixed = pl.DataFrame(
        {
            "trade_date": [date(2025, 1, 3), date(2025, 1, 6)],
            "available_date": [date(2025, 1, 10), None],
        }
    )
    preserved = attach_next_open_date(
        mixed, "trade_date", ref_store, preserve_existing=True
    )
    assert preserved["available_date"].to_list() == [
        date(2025, 1, 10),
        date(2025, 1, 7),
    ]

    # Empty interval and financial transforms
    assert compact_security_status_transitions([], ref_store).is_empty()
    assert compact_security_status_transitions(
        [
            pl.DataFrame(
                schema={
                    "instrument_id": pl.Int64,
                    "trade_date": pl.Date,
                    "is_st": pl.Boolean,
                }
            )
        ],
        ref_store,
    ).is_empty()
    assert compact_margin_eligibility_transitions([], ref_store).is_empty()
    assert compact_margin_eligibility_transitions(
        [pl.DataFrame(schema={"instrument_id": pl.Int64, "trade_date": pl.Date})],
        ref_store,
    ).is_empty()
    assert transform_ref_industry(pl.DataFrame()).is_empty()

    # Legacy industry frame without taxonomy column derives sw_2014 / sw_2021 / sw_pit
    no_tax = pl.DataFrame(
        {
            "instrument_id": [1],
            "l1_code": ["801120.SI"],
            "l2_code": ["801123.SI"],
            "l3_code": ["851231.SI"],
            "effective_from": [date(2019, 1, 1)],
            "effective_to": [None],
        }
    )
    ind_out = transform_ref_industry(no_tax)
    assert {"sw_2014", "sw_2021", "sw_pit"}.issubset(set(ind_out["taxonomy"].to_list()))

    staged, all_stmts, src_cnt = transform_fin_statements_all(
        [], ref_store, staging_root=tmp_path / "s", lake_root=tmp_path / "l"
    )
    assert staged == []
    assert all_stmts.is_empty()
    assert src_cnt == 0

    empty_pq = tmp_path / "empty_stmt.parquet"
    pl.DataFrame(
        schema={"instrument_id": pl.Int64, "period_end_date": pl.Date}
    ).write_parquet(empty_pq)
    staged2, all_stmts2, _ = transform_fin_statements_all(
        [empty_pq], ref_store, staging_root=tmp_path / "s", lake_root=tmp_path / "l"
    )
    assert staged2 == []
    assert all_stmts2.is_empty()

    metrics_none, _ = transform_fin_metrics_ttm(None, all_stmts, ref_store)
    assert metrics_none.is_empty()
    empty_metrics_pq = tmp_path / "empty_metrics.parquet"
    pl.DataFrame(schema={"instrument_id": pl.Int64}).write_parquet(empty_metrics_pq)
    metrics_empty, _ = transform_fin_metrics_ttm(empty_metrics_pq, all_stmts, ref_store)
    assert metrics_empty.is_empty()


def test_parquet_transform_defensive_branches(tmp_path: Path) -> None:
    ref_store = ReferenceStore(tmp_path)
    # Empty frame and unresolved vendor code error in _map_code_to_id
    empty_code = pl.DataFrame(schema={"index_code": pl.String})
    assert _map_code_to_id(empty_code, "index_code", {}).is_empty()
    with pytest.raises(DataArchitectureMigrationError, match="Unresolved index_code"):
        _map_code_to_id(pl.DataFrame({"index_code": ["UNKNOWN.XX"]}), "index_code", {})

    # _split_etf_bars_nav with no nav columns / all-null nav columns
    bar_only = pl.DataFrame({"instrument_id": [3], "trade_date": [date(2025, 1, 6)]})
    _, nav_none = _split_etf_bars_nav(bar_only, ref_store)
    assert nav_none.is_empty()
    all_null_nav = bar_only.with_columns(
        pl.lit(None, dtype=pl.Float64).alias("unit_nav")
    )
    _, nav_empty = _split_etf_bars_nav(all_null_nav, ref_store)
    assert nav_empty.is_empty()

    # _split_margin_rows on empty frame and frame without is_margin_eligible
    m_empty, e_empty = _split_margin_rows(pl.DataFrame(), ref_store)
    assert m_empty.is_empty()
    assert e_empty.is_empty()
    no_elig_col = pl.DataFrame(
        {
            "instrument_id": [1],
            "trade_date": [date(2025, 1, 6)],
            "margin_buy_balance": [100.0],
        }
    )
    m_df, e_df = _split_margin_rows(no_elig_col, ref_store)
    assert m_df.height == 1
    assert e_df.height == 1

    # _preserve_insider_disclosure_stage coalescing when event_stage already present
    coalesced = _preserve_insider_disclosure_stage(
        pl.DataFrame(
            {"event_stage": [None, "实施"], "disclosure_stage": ["减持计划", "预案"]}
        )
    )
    assert coalesced["event_stage"].to_list() == ["减持计划", "实施"]


def test_reference_staging_helpers_and_fresh_bootstrap(tmp_path: Path) -> None:
    assert _infer_cn_index_exchange("000300.SH") == "SSE"
    assert _infer_cn_index_exchange("399001.SZ") == "SZSE"
    assert _infer_cn_index_exchange("000905.CSI") == "CSI"
    assert _infer_cn_index_exchange("801010.SI") == "SW"
    assert _infer_cn_index_exchange("CUSTOM") == "INDEX"

    assert _infer_global_index_region_currency("SPX") == ("US", "USD")
    assert _infer_global_index_region_currency("HSI") == ("HK", "HKD")
    assert _infer_global_index_region_currency("FTSE") == ("GLOBAL", "USD")

    assert _collect_sw_taxonomy_rows([]) == []
    no_tax_path = tmp_path / "ind_no_tax.parquet"
    pl.DataFrame(
        {
            "l1_code": ["801120.SI"],
            "l1_name": ["食品饮料"],
            "effective_from": [date(2019, 1, 1)],
        }
    ).write_parquet(no_tax_path)
    rows_eff = _collect_sw_taxonomy_rows([no_tax_path])
    assert {r.taxonomy for r in rows_eff} == {"sw_2014", "sw_2021", "sw_pit"}

    no_eff_path = tmp_path / "ind_no_eff.parquet"
    pl.DataFrame({"l1_code": ["801120.SI"], "l1_name": ["食品饮料"]}).write_parquet(
        no_eff_path
    )
    rows_no_eff = _collect_sw_taxonomy_rows([no_eff_path])
    assert {r.taxonomy for r in rows_no_eff} == {"sw_2021", "sw_pit"}

    # Fresh reference staging when source_ref_db does not exist yet
    staged_ref = tmp_path / "staged" / "reference.sqlite"
    _, enrichment = stage_reference_v3(
        state_root=tmp_path,
        source_ref_db=tmp_path / "missing_ref.sqlite",
        staged_ref_db=staged_ref,
        discovered=[],
    )
    assert staged_ref.is_file()
    assert enrichment["index_instruments_registered"] == 0


def test_workstation_and_checkpoint_staging_guards(tmp_path: Path) -> None:
    # 1. is_orphan_partition_key + verify_sqlite_integrity_and_checkpoint FK failure
    assert is_orphan_partition_key("unknown_dataset", "all") is True
    assert is_orphan_partition_key("eq_bar_daily", "all") is True
    assert is_orphan_partition_key("fin_metric_vintages", "2025") is True
    assert is_orphan_partition_key("eq_bar_daily", "2025") is False

    fk_db = tmp_path / "fk_bad.sqlite"
    with closing(sqlite3.connect(str(fk_db))) as conn:
        conn.execute("CREATE TABLE p (id INTEGER PRIMARY KEY) STRICT")
        conn.execute("CREATE TABLE c (pid INTEGER REFERENCES p(id)) STRICT")
        conn.execute("INSERT INTO c VALUES (999)")
        conn.commit()
    with pytest.raises(DataArchitectureMigrationError, match="foreign_key_check"):
        verify_sqlite_integrity_and_checkpoint(fk_db, label="fk_bad")

    # 2. stage_workstation_v7 edge cases
    assert stage_workstation_v7(
        source_ws_db=tmp_path / "absent.sqlite",
        staged_ws_db=tmp_path / "staged_absent.sqlite",
        hooks=None,
    ) == (False, None, None)

    v6_db = tmp_path / "ws_v6.sqlite"
    with closing(sqlite3.connect(str(v6_db))) as conn:
        conn.execute("PRAGMA user_version = 6")
        conn.commit()
    with pytest.raises(
        DataArchitectureMigrationError, match="no WorkstationMigrationHooks"
    ):
        stage_workstation_v7(
            source_ws_db=v6_db, staged_ws_db=tmp_path / "s1.sqlite", hooks=None
        )
    bad_hooks = WorkstationMigrationHooks(
        migrate_to_v7=lambda _p: 6,
        record_marker=lambda _p, _k: None,
    )
    with pytest.raises(DataArchitectureMigrationError, match="expected 8"):
        stage_workstation_v7(
            source_ws_db=v6_db, staged_ws_db=tmp_path / "s2.sqlite", hooks=bad_hooks
        )

    v8_db = tmp_path / "ws_v8.sqlite"
    with closing(sqlite3.connect(str(v8_db))) as conn:
        conn.execute("PRAGMA user_version = 8")
        conn.commit()
    assert stage_workstation_v7(
        source_ws_db=v8_db, staged_ws_db=tmp_path / "s3.sqlite", hooks=None
    ) == (True, 8, 8)

    # 3. Checkpoint invalid JSON, non-dict JSON, and completed_partitions legacy key
    bad_ckpt = tmp_path / "bad.json"
    bad_ckpt.write_text("{not-json", encoding="utf-8")
    assert has_non_canonical_checkpoint_tokens(bad_ckpt) is False
    assert (
        stage_bootstrap_checkpoint(
            source_checkpoint=bad_ckpt,
            staged_checkpoint=tmp_path / "out_bad.json",
            staged_partitions=[],
        )
        is False
    )
    list_ckpt = tmp_path / "list.json"
    list_ckpt.write_text("[1, 2]", encoding="utf-8")
    assert has_non_canonical_checkpoint_tokens(list_ckpt) is False
    assert (
        stage_bootstrap_checkpoint(
            source_checkpoint=list_ckpt,
            staged_checkpoint=tmp_path / "out_list.json",
            staged_partitions=[],
        )
        is False
    )
    legacy_key_ckpt = tmp_path / "legacy_key.json"
    legacy_key_ckpt.write_bytes(
        json.dumps(
            {"completed_partitions": ["eq_bar_daily:2025"]},
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
    )
    assert has_non_canonical_checkpoint_tokens(legacy_key_ckpt) is True


def test_verify_sqlite_catalog_and_pk_error_reporting(tmp_path: Path) -> None:
    # 1. _verify_sqlite_db errors (missing, wrong version, non-STRICT, wrong count)
    _, miss_errs = _verify_sqlite_db(
        tmp_path / "no_db.sqlite",
        db_name="test.sqlite",
        expected_version=2,
        expected_tables=None,
        expected_table_count=1,
    )
    assert any("missing" in e for e in miss_errs)

    non_strict_db = tmp_path / "non_strict.sqlite"
    with closing(sqlite3.connect(str(non_strict_db))) as conn:
        conn.execute("PRAGMA user_version = 1")
        conn.execute("CREATE TABLE loose (id INTEGER PRIMARY KEY)")
        conn.commit()
    _, ns_errs = _verify_sqlite_db(
        non_strict_db,
        db_name="loose.sqlite",
        expected_version=2,
        expected_tables=frozenset({"expected_tbl"}),
        expected_table_count=2,
    )
    assert any("user_version" in e for e in ns_errs)
    assert any("table set mismatch" in e for e in ns_errs)
    assert any("expected 2 tables" in e for e in ns_errs)
    assert any("non-STRICT" in e for e in ns_errs)

    # 5. _verify_catalog_contents & _verify_lake_materialization_and_pks errors
    cat_store = LakeCatalogStore(tmp_path / "cat_verify")
    with closing(sqlite3.connect(str(cat_store.db_path))) as conn:
        now_z = "2026-06-01T00:00:00Z"
        conn.execute(
            "INSERT INTO dataset_watermark "
            "(dataset_key, wave, row_count, lake_generation_id, status, source, "
            "optional_skip, updated_at) "
            "VALUES ('bogus_ds', 'wave1', 1, 1, 'ready', 'tushare', 0, ?)",
            (now_z,),
        )
        conn.execute(
            "INSERT INTO lake_generation "
            "(dataset_key, partition_key, row_count, checksum_sha256, source, "
            "committed_at) "
            "VALUES ('eq_bar_daily', 'all', 1, 'abc', 'tushare', ?)",
            (now_z,),
        )
        conn.execute(
            "INSERT INTO dq_anomaly "
            "(dataset_key, severity, rule_code, reason, disposition, detected_at) "
            "VALUES ('eq_bars_daily', 'L3_DEGRADE_WITH_BADGE', 'R1', 'x', 'open', ?)",
            (now_z,),
        )
        conn.commit()
    cat_errs = _verify_catalog_contents(
        cat_store.db_path, expected_datasets={"eq_bar_daily"}
    )
    assert any("unknown dataset_watermark" in e for e in cat_errs)
    assert any("missing dataset_watermark" in e for e in cat_errs)
    assert any("orphan lake_generation" in e for e in cat_errs)
    assert any("legacy dataset keys remain" in e for e in cat_errs)

    # Duplicate PK detection + missing expected dataset detection
    dup_lake = tmp_path / "dup_lake"
    dup_path = dup_lake / "eq" / "bar_daily" / "2025.parquet"
    dup_path.parent.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(
        {
            "instrument_id": [1, 1],
            "trade_date": [date(2025, 1, 6), date(2025, 1, 6)],
        }
    ).write_parquet(dup_path)
    pk_errs = _verify_lake_materialization_and_pks(
        LakePartitionReader(dup_lake),
        expected_datasets={"eq_bar_daily", "etf_bar_daily"},
    )
    assert any("duplicate PK" in e for e in pk_errs)
    assert any("missing expected dataset" in e for e in pk_errs)


def test_swap_rollback_and_preflight_defensive_guards(tmp_path: Path) -> None:
    paths = resolve_domain_paths(tmp_path / "s_guards")

    # 1. Corrupt journal JSON & leftover backup dir fail closed
    paths.journal_path.parent.mkdir(parents=True, exist_ok=True)
    paths.journal_path.write_text("{corrupt", encoding="utf-8")
    with pytest.raises(DataArchitectureMigrationError, match="Unreadable"):
        check_incomplete_prior_migration(paths)
    paths.journal_path.unlink()

    leftover_file = paths.backup_lake_dir / "lake_entries" / "marker.txt"
    leftover_file.parent.mkdir(parents=True, exist_ok=True)
    leftover_file.write_text("x", encoding="utf-8")
    with pytest.raises(DataArchitectureMigrationError, match="Leftover rollback"):
        check_incomplete_prior_migration(paths)
    leftover_file.unlink()

    # 2. Active wave_*.lock and active SQLite writer lock both fail closed
    wave_lock = paths.runtime_dir / "wave_1.lock"
    fd = os.open(wave_lock, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(DataArchitectureMigrationLockError):
            with acquire_exclusive_locks(paths, create_locks=False):
                pass
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)

    paths.reference_db.parent.mkdir(parents=True, exist_ok=True)
    holder = sqlite3.connect(str(paths.reference_db), isolation_level=None)
    try:
        holder.execute("CREATE TABLE t (id INTEGER PRIMARY KEY)")
        holder.execute("BEGIN EXCLUSIVE")
        with pytest.raises(
            DataArchitectureMigrationLockError, match="SQLite writer lock"
        ):
            with acquire_exclusive_locks(paths, create_locks=False):
                pass
        holder.execute("ROLLBACK")
    finally:
        holder.close()

    # 3. _restore_one_sqlite_db fallback to pre_backups and unlink when absent
    bak_file = tmp_path / "pre_bak.sqlite"
    bak_file.write_bytes(b"backup-content")
    target = tmp_path / "restored.sqlite"
    target.write_bytes(b"modified")
    _restore_one_sqlite_db(
        "reference",
        target,
        tmp_path / "no_orig_dir",
        {"reference": SqliteBackupReceipt("reference", bak_file, "sha")},
    )
    assert target.read_bytes() == b"backup-content"

    _restore_one_sqlite_db("reference", target, tmp_path / "no_orig_dir", {})
    assert not target.exists()
