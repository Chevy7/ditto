"""Coverage publication must reflect both monorepo stacks."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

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
    for job_name, report, flags, upload_blocks in (
        ("backend-tests", "coverage.xml", "backend,backend-critical", True),
        ("web-quality", "apps/web/coverage/coverage-final.json", "web", False),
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
        # 只有 Web 的上传暂不阻断（新仓库未在 Codecov 登记）；后端上传仍 fail-closed。
        assert upload.get("continue-on-error", False) is (not upload_blocks)


def test_web_coverage_floor_still_blocks_while_the_upload_does_not() -> None:
    """上传不阻断不得连带放松覆盖率地板：web-quality 里只有上传步骤可以带
    continue-on-error，跑地板的 Web CI 步骤保持阻断。"""
    workflow = _yaml(ROOT / ".github" / "workflows" / "ci.yml")
    steps = workflow["jobs"]["web-quality"]["steps"]
    relaxed = [step.get("name") for step in steps if step.get("continue-on-error")]
    assert relaxed == ["Publish Web coverage"]
    web_ci = next(step for step in steps if step.get("name") == "Web CI")
    assert web_ci["run"] == "task web-quality"
    assert "continue-on-error" not in web_ci
