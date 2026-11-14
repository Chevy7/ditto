"""local-012 回归：手动留存的 config 声明快照必须可被 SnapshotReadService 读出。

覆盖三层证据一致性——lifecycle COMPLETE 行按 checkpoint_matches_snapshot 绑定
快照身份、快照 checksum/schema 指纹与留存载荷一致（read_payload 身份校验）、
同内容重跑幂等（append_snapshot 不可变冲突与 lifecycle 重推进都不发生）。
"""

from __future__ import annotations

import importlib.util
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


@pytest.mark.integration
def test_manual_config_retention_snapshot_is_readable_and_idempotent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("DITTO_STATE_ROOT", str(tmp_path))
    monkeypatch.setenv("DITTO_CACHE_ROOT", str(tmp_path / "cache"))
    monkeypatch.setenv("DITTO_CONFIG_ROOT", str(_REPO_ROOT))
    monkeypatch.setenv("PYTHON_KEYRING_BACKEND", "keyring.backends.null.Keyring")

    first = _run_retention(capsys)
    snapshot_id = str(first["snapshot_id"])
    declared_rows = first["rows"]
    assert isinstance(declared_rows, int)
    expected_rows = declared_rows

    container = make_app_container()
    try:
        # read() 是完整证据门：COMPLETE 绑定、payload uri 身份/校验和/行数、
        # schema 指纹——任何一段缺失或错配都在此 fail-closed。
        contents = SnapshotReadService(
            container.get(ProviderSnapshotReader),
            container.get(ProviderPayloadReader),
            container.get(PartitionLifecycleReader),
        ).read(snapshot_id)
    finally:
        container.close()

    assert contents.frame.height == expected_rows
    assert set(ETF_SHARE_CONVERSION_RETAINED_REQUIRED_COLUMNS).issubset(
        contents.frame.columns
    )
    assert contents.snapshot.checksum == str(first["checksum"])
    assert contents.snapshot.payload_uri is not None
    assert contents.snapshot.payload_uri.endswith(f"{first['checksum']}.parquet")

    # 同内容重跑：不可变快照不冲突、lifecycle 幂等短路，身份保持不变。
    second = _run_retention(capsys)
    assert second["snapshot_id"] == snapshot_id
