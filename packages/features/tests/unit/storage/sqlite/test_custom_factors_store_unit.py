"""Unit tests for SQLiteCustomFactorStore and SQLiteExternalAlphaSignalStore."""

from __future__ import annotations

import threading
from datetime import date
from pathlib import Path

import pytest
from ditto_features.custom_factors import CustomFactorInput, ExternalAlphaSignalInput
from ditto_features.storage.sqlite.custom_factors import (
    SQLiteCustomFactorStore,
    SQLiteExternalAlphaSignalStore,
)
from ditto_platform.foundation import SQLitePool


@pytest.mark.unit
def test_concurrent_upsert_custom_factor_same_name_serializes_cleanly(
    tmp_path: Path,
) -> None:
    """F5: Concurrent factor upserts with the same name never raise IntegrityError."""
    db_path = tmp_path / "workstation.sqlite"
    pool = SQLitePool(str(db_path))
    try:
        store = SQLiteCustomFactorStore(pool)
        store.init_schema()

        workers = 4
        barrier = threading.Barrier(workers)
        results: list[str] = []
        errors: list[BaseException] = []
        lock = threading.Lock()

        def _worker(idx: int) -> None:
            try:
                barrier.wait(timeout=5.0)
                row = store.upsert_custom_factor(
                    CustomFactorInput(
                        name="concurrent_mom_factor",
                        expression=f"eq.close / ts_delay(eq.close, {idx + 5}) - 1",
                        asset_class="stock",
                    )
                )
                with lock:
                    results.append(row.factor_id)
            except BaseException as exc:  # pragma: no cover - surfaced below
                with lock:
                    errors.append(exc)

        threads = [threading.Thread(target=_worker, args=(i,)) for i in range(workers)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10.0)

        assert errors == []
        assert len(results) == workers
        assert len(set(results)) == 1
        assert len(store.list_custom_factors()) == 1
    finally:
        pool.close_all()


@pytest.mark.unit
def test_external_alpha_signal_store_round_trip(tmp_path: Path) -> None:
    """SQLiteExternalAlphaSignalStore persists, lists, and deletes signal rows."""
    db_path = tmp_path / "workstation.sqlite"
    pool = SQLitePool(str(db_path))
    try:
        store = SQLiteExternalAlphaSignalStore(pool)
        store.init_schema()

        saved = store.upsert_external_signal(
            ExternalAlphaSignalInput(
                signal_name="ml_alpha_v1",
                storage_path=str(tmp_path / "ml_alpha_v1.parquet"),
                file_format="parquet",
                asset_class="stock",
                description="External ML score",
                row_count=120,
                instrument_count=10,
                min_trade_date=date(2025, 1, 2),
                max_trade_date=date(2025, 6, 30),
                has_available_at=True,
                checksum_sha256="abc123",
            )
        )
        assert saved.signal_name == "ml_alpha_v1"
        assert saved.has_available_at is True

        fetched = store.get_external_signal("ml_alpha_v1")
        assert fetched == saved
        assert [row.signal_name for row in store.list_external_signals()] == [
            "ml_alpha_v1"
        ]
        assert store.delete_external_signal("ml_alpha_v1") is True
        assert store.get_external_signal("ml_alpha_v1") is None
    finally:
        pool.close_all()


@pytest.mark.unit
def test_upsert_custom_factor_explicit_id_and_sibling_name_conflict_raises(
    tmp_path: Path,
) -> None:
    """Explicit factor_id updates in place and rejects colliding with sibling name."""
    store = SQLiteCustomFactorStore(tmp_path / "workstation.sqlite")
    fa = store.upsert_custom_factor(
        CustomFactorInput(
            name="alpha_a",
            expression="cs_zscore(eq.close)",
            asset_class="stock",
            category="momentum",
        )
    )
    fb = store.upsert_custom_factor(
        CustomFactorInput(
            name="alpha_b",
            expression="cs_rank(eq.volume)",
            asset_class="stock",
            category="liquidity",
        )
    )

    renamed = store.upsert_custom_factor(
        CustomFactorInput(
            factor_id=fa.factor_id,
            name="alpha_a_v2",
            expression="cs_zscore(eq.adj_close)",
            asset_class="stock",
            category="momentum",
        )
    )
    assert renamed.factor_id == fa.factor_id
    assert renamed.name == "alpha_a_v2"

    with pytest.raises(ValueError, match="already exists"):
        store.upsert_custom_factor(
            CustomFactorInput(
                factor_id=fa.factor_id,
                name="alpha_b",
                expression="cs_zscore(eq.close)",
                asset_class="stock",
                category="momentum",
            )
        )
    # Sibling alpha_b and renamed alpha_a_v2 remain untouched.
    by_id = {row.factor_id: row for row in store.list_custom_factors()}
    assert by_id[fa.factor_id].name == "alpha_a_v2"
    assert by_id[fb.factor_id].name == "alpha_b"
