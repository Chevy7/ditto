"""Contract tests for pure OpenAPI exporter and checked-in contract config."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from tooling.contracts import export_openapi

_ROOT = Path(__file__).resolve().parents[3]


def test_exporter_isolation_snapshot_and_contract_configuration(tmp_path: Path) -> None:
    code = (
        "import sys, tooling.contracts.export_openapi; "
        "assert 'ditto_apps.main' not in sys.modules"
    )
    res = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code],
        cwd=_ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stderr

    snap, canonical = tmp_path / "v1.json", b'{\n  "openapi": "3.1.0"\n}\n'
    snap.write_bytes(canonical)
    export_openapi.check_snapshot(snap, canonical)
    stale = b'{"openapi":"3.1.0"}\n'
    snap.write_bytes(stale)
    with pytest.raises(export_openapi.SnapshotMismatchError, match="snapshot mismatch"):
        export_openapi.check_snapshot(snap, canonical)
    assert snap.read_bytes() == stale

    cfg = yaml.safe_load((_ROOT / ".redocly.yaml").read_text("utf-8"))
    assert cfg["extends"] == ["recommended-strict"]
    assert cfg["apis"]["ditto@v1"]["root"] == "./contracts/openapi/v1.json"
    assert "rules" not in cfg
    attrs = (_ROOT / ".gitattributes").read_text("utf-8")
    assert "contracts/openapi/v1.json text eol=lf linguist-generated=true" in attrs
    assert (
        "apps/web/src/api/generated/schema.d.ts text eol=lf linguist-generated=true"
        in attrs
    )
    script = (_ROOT / "apps/web/scripts/gen-api.sh").read_text("utf-8")
    assert "uv run --no-sync python -m tooling.contracts.generate_web_schema" in script
    assert "curl" not in script
    assert "bunx" not in script
