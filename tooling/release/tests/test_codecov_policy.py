"""Coverage publication must reflect both monorepo stacks."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]


def _yaml(path: Path) -> dict[str, Any]:
    value = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(value, dict)
    return cast("dict[str, Any]", value)


def test_codecov_flags_cover_current_backend_and_web_trees() -> None:
    config = _yaml(ROOT / ".github" / "codecov.yml")
    flags = config["flags"]
    assert flags["backend"]["paths"] == ["apps/backend/src/", "packages/"]
    assert set(flags["backend-critical"]["paths"]) == {
        "packages/backtest/src/",
        "packages/execution/src/",
        "packages/portfolio/src/",
        "packages/risk/src/",
    }
    assert flags["web"]["paths"] == ["apps/web/src/"]
    serialized = (ROOT / ".github" / "codecov.yml").read_text(encoding="utf-8")
    for removed in ("packages/engine", "packages/infra", "interfaces/src"):
        assert removed not in serialized


def test_ci_publishes_both_coverage_reports_with_oidc() -> None:
    workflow = _yaml(ROOT / ".github" / "workflows" / "ci.yml")
    jobs = workflow["jobs"]
    for job_name, report, flags in (
        ("backend-tests", "coverage.xml", "backend,backend-critical"),
        ("web-quality", "apps/web/coverage/coverage-final.json", "web"),
    ):
        job = jobs[job_name]
        assert job["permissions"] == {"contents": "read", "id-token": "write"}
        upload = next(
            step
            for step in job["steps"]
            if str(step.get("uses", "")).startswith("codecov/codecov-action@")
        )
        assert upload["uses"].split("@", maxsplit=1)[1].isalnum()
        assert len(upload["uses"].split("@", maxsplit=1)[1]) == 40
        assert upload["with"] == {
            "disable_search": True,
            "fail_ci_if_error": True,
            "files": report,
            "flags": flags,
            "use_oidc": True,
        }
        # 两处上传都暂不阻断（新仓库未在 Codecov 登记）；地板仍由本地步骤阻断。
        assert upload["continue-on-error"] is True


@pytest.mark.parametrize(
    ("job_name", "upload_name", "floor_step"),
    [
        (
            "backend-tests",
            "Publish backend coverage",
            "Verify shard completeness and coverage floor",
        ),
        ("web-quality", "Publish Web coverage", "Web CI"),
    ],
)
def test_coverage_floor_still_blocks_while_the_upload_does_not(
    job_name: str, upload_name: str, floor_step: str
) -> None:
    """上传不阻断不得连带放松覆盖率地板：任务里只有上传步骤可以带
    continue-on-error，跑地板的步骤保持阻断。"""
    workflow = _yaml(ROOT / ".github" / "workflows" / "ci.yml")
    steps = workflow["jobs"][job_name]["steps"]
    relaxed = [step.get("name") for step in steps if step.get("continue-on-error")]
    assert relaxed == [upload_name]
    floor = next(step for step in steps if step.get("name") == floor_step)
    assert "continue-on-error" not in floor
