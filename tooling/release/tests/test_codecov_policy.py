"""Local blocking coverage floors must stay aligned with codecov.yml path flags."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[3]


def _yaml(rel: str) -> dict[str, Any]:
    val = yaml.safe_load((ROOT / rel).read_text("utf-8"))
    assert isinstance(val, dict)
    return val


def test_codecov_flags_and_local_blocking_floors_without_oidc() -> None:
    flags = _yaml(".github/codecov.yml")["flags"]
    assert flags["backend"]["paths"] == ["apps/backend/src/", "packages/"]
    assert set(flags["backend-critical"]["paths"]) == {
        f"packages/{p}/src/" for p in ("backtest", "execution", "portfolio", "risk")
    }
    assert flags["web"]["paths"] == ["apps/web/src/"]
    raw = (ROOT / ".github/codecov.yml").read_text("utf-8")
    assert all(
        r not in raw for r in ("packages/engine", "packages/infra", "interfaces/src")
    )

    jobs = _yaml(".github/workflows/ci.yml")["jobs"]
    for job_name, floor_step in (
        ("backend-tests", "Verify shard completeness and coverage floor"),
        ("web-quality", "Web CI"),
    ):
        job = jobs[job_name]
        assert "id-token" not in (job.get("permissions") or {})
        steps = job["steps"]
        assert not any(
            str(s.get("uses", "")).startswith("codecov/codecov-action@") for s in steps
        )
        assert not any(s.get("continue-on-error") for s in steps)
        assert "continue-on-error" not in next(
            s for s in steps if s.get("name") == floor_step
        )
