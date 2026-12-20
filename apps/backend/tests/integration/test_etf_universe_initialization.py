"""Frozen ETF selection uses real metadata storage without replacing history."""

import json
import sqlite3
from collections.abc import Mapping
from datetime import date
from pathlib import Path
from typing import Any, Literal

import pytest
from ditto_apps.registry.contexts.universe import create_universe_write_context
from ditto_apps.scripts.materialize_research_universe import main
from ditto_data.reference.store import ReferenceStore
from ditto_kernel.reference import InstrumentMasterRow
from ditto_platform.foundation import SQLiteClient


def _prepare_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    asset_class: Literal["stock", "etf", "index", "futures"],
) -> None:
    """Isolate state roots and seed the instrument registry the plan freezes."""
    monkeypatch.setenv("DITTO_STATE_ROOT", str(tmp_path))
    monkeypatch.setenv("DITTO_CACHE_ROOT", str(tmp_path / "cache"))
    monkeypatch.setenv("PYTHON_KEYRING_BACKEND", "keyring.backends.null.Keyring")
    from ditto_apps.registry.container import make_app_container

    container = make_app_container()
    try:
        store = container.get(ReferenceStore)
        store.upsert_instruments(
            [
                InstrumentMasterRow(
                    instrument_id=2000001,
                    ts_code="510300.SH",
                    ticker="510300",
                    name="Test ETF",
                    asset_class=asset_class,
                    exchange="SSE",
                    list_date=date(2020, 1, 2),
                    delist_date=None,
                    is_active=True,
                ),
                InstrumentMasterRow(
                    instrument_id=2000002,
                    ts_code="159915.SZ",
                    ticker="159915",
                    name="Closed ETF",
                    asset_class=asset_class,
                    exchange="SZSE",
                    list_date=date(2020, 1, 3),
                    delist_date=date(2020, 2, 1),
                    is_active=False,
                ),
            ]
        )
    finally:
        container.close()


def _plan(asset_class: str, universe_id: str) -> dict[str, Any]:
    return {
        "universe_id": universe_id,
        "name": "Frozen sample",
        "selected_at": "2026-11-08T04:00:00+00:00",
        "source_observed_at": "2026-11-08T04:00:00+00:00",
        "source": "instrument_registry",
        "selection_rule": "Explicit finite list before returns",
        "excluded_scope": "All other funds",
        "candidate_window": {"start": "2020-01-03", "end": "2020-01-31"},
        "limitations": "Fixed current sample; historical availability not certified",
        "members": [
            {
                "instrument_id": 2000001,
                "ticker": "510300",
                "name": "Test ETF",
                "exchange": "SSE",
                "asset_class": asset_class,
                "list_date": "2020-01-02",
                "delist_date": None,
            },
            {
                "instrument_id": 2000002,
                "ticker": "159915",
                "name": "Closed ETF",
                "exchange": "SZSE",
                "asset_class": asset_class,
                "list_date": "2020-01-03",
                "delist_date": "2020-02-01",
            },
        ],
    }


def _write_plan(tmp_path: Path, filename: str, plan: Mapping[str, Any]) -> Path:
    path = tmp_path / filename
    path.write_text(json.dumps(dict(plan)))
    return path


@pytest.mark.parametrize(
    ("asset_class", "universe_id"),
    [("etf", "csi_etf_broad"), ("stock", "ordinary_stock_acceptance")],
)
@pytest.mark.pit
def test_frozen_etf_initialization_is_repeatable_and_preserves_history(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    asset_class: Literal["stock", "etf"],
    universe_id: str,
) -> None:
    _prepare_state(tmp_path, monkeypatch, asset_class)
    plan = _plan(asset_class, universe_id)
    selection = _write_plan(tmp_path, "selection.json", plan)
    args = ["--selection", str(selection)]
    with create_universe_write_context() as metadata:
        metadata.universe.create_universe("unrelated", "Preserve")
        metadata.universe.add_constituents(
            "unrelated",
            [
                {
                    "instrument_id": 2000001,
                    "effective_from": "2019-01-01",
                    "effective_to": "2020-01-01",
                }
            ],
        )
    assert main(args) == 0  # dry-run is read-only
    with create_universe_write_context() as metadata:
        assert metadata.universe.get_universe_detail(universe_id) is None
    assert main([*args, "--apply"]) == 0
    with create_universe_write_context() as metadata:
        before = metadata.universe.get_constituent_history(universe_id)
        assert (
            metadata.universe.get_constituent_instrument_ids(universe_id, "2020-01-01")
            == []
        )
        assert metadata.universe.get_constituent_instrument_ids(
            universe_id, "2020-01-02"
        ) == [2000001]
        assert metadata.universe.get_constituent_instrument_ids(
            universe_id, "2020-01-03"
        ) == [
            2000001,
            2000002,
        ]
        assert metadata.universe.get_constituent_instrument_ids(
            universe_id, "2020-02-01"
        ) == [2000001]
    assert main([*args, "--apply"]) == 0
    with create_universe_write_context() as metadata:
        assert metadata.universe.get_constituent_history(universe_id) == before
        assert metadata.universe.get_constituent_instrument_ids(
            "unrelated", "2019-12-31"
        ) == [2000001]
        assert (
            metadata.universe.get_constituent_instrument_ids("unrelated", "2020-01-01")
            == []
        )
        metadata.universe.add_constituents(
            universe_id,
            [
                {
                    "instrument_id": 2000001,
                    "effective_from": "2019-01-01",
                    "effective_to": "2020-01-01",
                }
            ],
        )
    with pytest.raises(ValueError, match="conflict"):
        main([*args, "--apply"])
    with create_universe_write_context() as metadata:
        assert metadata.universe.get_constituent_instrument_ids(
            universe_id, "2019-12-31"
        ) == [2000001]
    # --apply --force 是已评审的整池替换：重建定义与区间，不合并旧行。
    replacement = {**plan, "name": "Frozen sample v2", "members": plan["members"][:1]}
    replacement_path = _write_plan(tmp_path, "replacement.json", replacement)
    force_args = ["--selection", str(replacement_path), "--apply", "--force"]
    assert main(force_args) == 0
    with create_universe_write_context() as metadata:
        detail = metadata.universe.get_universe_detail(universe_id)
        assert detail is not None
        assert detail["name"] == "Frozen sample v2"
        assert metadata.universe.get_constituent_instrument_ids(
            universe_id, "2020-01-03"
        ) == [2000001]
        assert metadata.universe.get_constituent_instrument_ids(
            "unrelated", "2019-12-31"
        ) == [2000001]


@pytest.mark.parametrize(
    ("asset_class", "universe_id"),
    [("etf", "csi_etf_broad"), ("stock", "ordinary_stock_acceptance")],
)
@pytest.mark.pit
def test_force_replacement_is_atomic_when_constituent_add_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    asset_class: Literal["stock", "etf"],
    universe_id: str,
) -> None:
    """整池替换单事务：成分插入步失败 → 旧池完整原状，绝不 0 成员半成品."""
    _prepare_state(tmp_path, monkeypatch, asset_class)
    plan = _plan(asset_class, universe_id)
    selection = _write_plan(tmp_path, "selection.json", plan)
    assert main(["--selection", str(selection), "--apply"]) == 0
    replacement = {**plan, "name": "Frozen sample v2", "members": plan["members"][:1]}
    replacement_path = _write_plan(tmp_path, "replacement.json", replacement)
    force_args = ["--selection", str(replacement_path), "--apply", "--force"]

    original_executemany = SQLiteClient.executemany

    def _fail_constituent_insert(
        client: SQLiteClient,
        sql: str,
        params_list: list[list[object] | tuple[object, ...]],
    ) -> sqlite3.Cursor:
        if "INSERT INTO universe_constituent" in sql:
            raise sqlite3.IntegrityError("injected constituent add failure")
        return original_executemany(client, sql, params_list)

    monkeypatch.setattr(SQLiteClient, "executemany", _fail_constituent_insert)
    with pytest.raises(sqlite3.IntegrityError, match="injected constituent add"):
        main(force_args)
    with create_universe_write_context() as metadata:
        detail = metadata.universe.get_universe_detail(universe_id)
        assert detail is not None
        assert detail["name"] == "Frozen sample"
        assert metadata.universe.get_constituent_instrument_ids(
            universe_id, "2020-01-02"
        ) == [2000001]
        assert metadata.universe.get_constituent_instrument_ids(
            universe_id, "2020-01-03"
        ) == [2000001, 2000002]
        assert metadata.universe.get_constituent_instrument_ids(
            universe_id, "2020-02-01"
        ) == [2000001]
