"""Coverage publication must reflect both monorepo stacks."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[3]


def _yaml(rel: str) -> dict[str, Any]:
    val = yaml.safe_load((ROOT / rel).read_text("utf-8"))
    assert isinstance(val, dict)
    return val


def test_codecov_flags_oidc_and_blocking_floors() -> None:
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
    for job_name, report, fl, up_name, floor_step in (
        (
            "backend-tests",
            "coverage.xml",
            "backend,backend-critical",
            "Publish backend coverage",
            "Verify shard completeness and coverage floor",
        ),
        (
            "web-quality",
            "apps/web/coverage/coverage-final.json",
            "web",
            "Publish Web coverage",
            "Web CI",
        ),
    ):
        job = jobs[job_name]
        assert job["permissions"] == {"contents": "read", "id-token": "write"}
        steps = job["steps"]
        up = next(
            s
            for s in steps
            if str(s.get("uses", "")).startswith("codecov/codecov-action@")
        )
        sha = up["uses"].split("@", 1)[1]
        assert (sha.isalnum(), len(sha), up["continue-on-error"]) == (True, 40, True)
        assert up["with"] == {
            "disable_search": True,
            "fail_ci_if_error": True,
            "files": report,
            "flags": fl,
            "use_oidc": True,
        }
        assert [s.get("name") for s in steps if s.get("continue-on-error")] == [up_name]
        assert "continue-on-error" not in next(
            s for s in steps if s.get("name") == floor_step
        )
