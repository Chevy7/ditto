"""local-012 回归：手动留存的 config 声明快照必须可被 SnapshotReadService 读出。

覆盖四层证据一致性——lifecycle COMPLETE 行按 checkpoint_matches_snapshot 绑定
快照身份、快照 checksum/schema 指纹与留存载荷一致（read_payload 身份校验）、
同内容重跑幂等（已存在快照跳过追加、lifecycle 幂等短路）、声明演进落新快照
且新旧都保持可读。
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import orjson
import pytest
from ditto_apps.registry.container import make_app_container
from ditto_data.catalog.provider_payload import ProviderPayloadReader
from ditto_data.catalog.snapshot_reader import SnapshotReadService
from ditto_data.catalog.source_snapshot import ProviderSnapshotReader
from ditto_data.ingestion.partition_state import PartitionLifecycleReader
from ditto_data.sources.etf_share_conversions import (
    ETF_SHARE_CONVERSION_RETAINED_REQUIRED_COLUMNS,
)

_REPO_ROOT = Path(__file__).resolve().parents[4]
_SCRIPT_PATH = (
    _REPO_ROOT / "scripts" / "evidence" / "research_2014_retain_config_declarations.py"
)
_DECLARATION = _REPO_ROOT / "config" / "default" / "etf_share_conversions.json"


def _load_retention_script():
    spec = importlib.util.spec_from_file_location(
        "research_2014_retain_config_declarations", _SCRIPT_PATH
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _run_retention(capsys: pytest.CaptureFixture[str]) -> dict[str, object]:
    capsys.readouterr()
    assert _load_retention_script().main() == 0
    summary = orjson.loads(capsys.readouterr().out)
    assert isinstance(summary, dict)
    return summary


def _read_snapshot(snapshot_id: str):
    container = make_app_container()
    try:
        # read() 是完整证据门：COMPLETE 绑定、payload uri 身份/校验和/行数、
        # schema 指纹——任何一段缺失或错配都在此 fail-closed。
        return SnapshotReadService(
            container.get(ProviderSnapshotReader),
            container.get(ProviderPayloadReader),
            container.get(PartitionLifecycleReader),
        ).read(snapshot_id)
    finally:
        container.close()


def _isolate_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, config_root: Path
) -> None:
    monkeypatch.setenv("DITTO_STATE_ROOT", str(tmp_path / "state"))
    monkeypatch.setenv("DITTO_CACHE_ROOT", str(tmp_path / "cache"))
    monkeypatch.setenv("DITTO_CONFIG_ROOT", str(config_root))
    monkeypatch.setenv("PYTHON_KEYRING_BACKEND", "keyring.backends.null.Keyring")


@pytest.mark.integration
def test_manual_config_retention_snapshot_is_readable_and_idempotent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _isolate_state(tmp_path, monkeypatch, _REPO_ROOT)

    first = _run_retention(capsys)
    snapshot_id = str(first["snapshot_id"])
    expected_rows = first["rows"]
    assert isinstance(expected_rows, int)
    assert first["snapshot_previously_retained"] is False

    contents = _read_snapshot(snapshot_id)
    assert contents.frame.height == expected_rows
    assert set(ETF_SHARE_CONVERSION_RETAINED_REQUIRED_COLUMNS).issubset(
        contents.frame.columns
    )
    assert contents.snapshot.checksum == str(first["checksum"])
    assert contents.snapshot.payload_uri is not None
    assert contents.snapshot.payload_uri.endswith(f"{first['checksum']}.parquet")

    # 同内容重跑：跳过追加、lifecycle 幂等短路，身份保持不变。
    second = _run_retention(capsys)
    assert second["snapshot_id"] == snapshot_id
    assert second["snapshot_previously_retained"] is True


@pytest.mark.integration
def test_declaration_evolution_retains_new_readable_snapshot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config_root = tmp_path / "config-root"
    declarations = config_root / "config" / "default"
    declarations.mkdir(parents=True)
    _isolate_state(tmp_path, monkeypatch, config_root)

    declaration = declarations / "etf_share_conversions.json"
    declaration.write_text(_DECLARATION.read_text(), encoding="utf-8")
    first = _run_retention(capsys)

    # 演进：改动一条声明比例 → 新内容身份 → 新快照+新分区，旧证据不动。
    evolved = json.loads(declaration.read_text(encoding="utf-8"))
    evolved["conversions"][0]["rounding_note"] += " (evolution regression mark)"
    declaration.write_text(
        json.dumps(evolved, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    second = _run_retention(capsys)

    assert second["snapshot_id"] != first["snapshot_id"]
    assert second["snapshot_previously_retained"] is False
    for summary in (first, second):
        contents = _read_snapshot(str(summary["snapshot_id"]))
        assert contents.frame.height == summary["rows"]
