"""Exercise the same scope selection and result aggregation used by hosted CI."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Mapping
from pathlib import Path

import yaml

from tooling.agent_harness.ci import (
    DEEP_JOBS,
    FAST_JOBS,
    deep_jobs,
    required_jobs,
)


def gate_failures(required: set[str], results: Mapping[str, object]) -> bool:
    workflow = yaml.safe_load(
        (Path(__file__).resolve().parents[3] / ".github/workflows/ci.yml").read_text()
    )
    script = workflow["jobs"]["ci-gate"]["steps"][0]["run"]
    completed = subprocess.run(
        ["bash", "-c", script],
        env={
            **os.environ,
            "REQUIRED_JOBS": json.dumps(sorted(required)),
            "NEEDS_JSON": json.dumps(results),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    return completed.returncode != 0


def deep_gate_failures(
    deep: set[str],
    results: Mapping[str, object],
    *,
    needs_deep_web_build: bool | None = None,
) -> bool:
    workflow = yaml.safe_load(
        (
            Path(__file__).resolve().parents[3] / ".github/workflows/deep-ci.yml"
        ).read_text()
    )
    script = workflow["jobs"]["deep-gate"]["steps"][0]["run"]
    needs_web = (
        bool(deep & {"system-e2e", "container-smoke"})
        if needs_deep_web_build is None
        else needs_deep_web_build
    )
    completed = subprocess.run(
        ["bash", "-c", script],
        env={
            **os.environ,
            "DEEP_JOBS": json.dumps(sorted(deep)),
            "NEEDS_DEEP_WEB_BUILD": str(needs_web).lower(),
            "NEEDS_JSON": json.dumps(results),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    return completed.returncode != 0


class CiTests(unittest.TestCase):
    def test_skill_changes_select_lightweight_validation(self) -> None:
        for path in (
            ".agents/skills/ditto-pit-safety/SKILL.md",
            ".agents/skills/registry.toml",
        ):
            with self.subTest(path=path):
                assert required_jobs([path, "docs/guide.md"]) == {
                    "repository-policy",
                    "security-quick",
                    "skill-validation",
                }
                assert deep_jobs([path, "docs/guide.md"]) == set()

    def test_scope_preserves_shared_and_risk_checks(self) -> None:
        assert required_jobs(["packages/data/AGENTS.md"]) == {
            "repository-policy",
            "security-quick",
        }
        assert "backend-tests" in required_jobs(
            ["packages/risk/src/ditto_risk/rules.py"]
        )
        assert "system-e2e" in deep_jobs(["contracts/openapi/v1.json"])
        assert "web-quality" in required_jobs(["apps/web/src/app.tsx"])
        for path in ["pixi.lock", "tooling/dev/system.py", "unknown.bin"]:
            assert required_jobs([path]) == FAST_JOBS
            assert deep_jobs([path]) == DEEP_JOBS
        assert required_jobs(["docs/guide.md"], full=True) == FAST_JOBS
        assert deep_jobs(["docs/guide.md"], full=True) == DEEP_JOBS

    def test_two_tier_split_keeps_red_lines_blocking(self) -> None:
        """#538：PIT/OpenAPI 证据留快速门；深度层归属与 merge freeze 兜底."""
        for path in (
            "packages/risk/src/ditto_risk/rules.py",
            "apps/web/src/app.tsx",
            "tooling/dev/unknown.py",
        ):
            fast = required_jobs([path])
            deep = deep_jobs([path])
            assert "backend-shards" in fast or "web-quality" in fast
            assert not (deep & FAST_JOBS), deep
            assert not (fast & DEEP_JOBS), fast
        backend_fast = required_jobs(
            ["packages/platform/src/ditto_platform/foundation/logging.py"]
        )
        assert {"backend-shards", "backend-tests", "marker-dump"} <= backend_fast
        assert "web-build" not in backend_fast
        assert {
            "backend-capacity",
            "system-e2e",
            "security-full",
        } <= deep_jobs(["packages/platform/src/ditto_platform/foundation/logging.py"])
        assert "web-prototype" not in deep_jobs(["apps/web/src/app.tsx"])
        assert "web-prototype" not in required_jobs(["apps/web/src/app.tsx"])
        assert "web-build" in required_jobs(["apps/web/src/app.tsx"])

    def test_real_selector_checks_both_git_modes(self) -> None:
        repo = Path(__file__).resolve().parents[3]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)

            def git(*args: str) -> str:
                return subprocess.check_output(
                    ["git", *args], cwd=root, text=True
                ).strip()

            git("init", "--quiet")
            git("config", "user.name", "Scope test")
            git("config", "user.email", "scope@example.invalid")
            document = root / "README.md"
            document.write_text("base\n")
            git("add", ".")
            git("commit", "--quiet", "-m", "base")
            base = git("rev-parse", "HEAD")
            document.write_text("updated\n")
            git("add", ".")
            git("commit", "--quiet", "-m", "docs")
            for kind in ("docs", "skills", "executable"):
                if kind == "skills":
                    skill = root / ".agents/skills/example/SKILL.md"
                    skill.parent.mkdir(parents=True)
                    document.rename(skill)
                    document = skill
                    git("add", ".")
                    git("commit", "--quiet", "-m", "skill")
                if kind == "executable":
                    document.chmod(0o755)
                    git("add", ".")
                    git("commit", "--quiet", "-m", "executable")
                output = root / ".git/ci-output.txt"
                output.unlink(missing_ok=True)
                subprocess.run(
                    [sys.executable, "-m", "tooling.agent_harness.ci", "select"],
                    cwd=root,
                    env={
                        **os.environ,
                        "PYTHONPATH": str(repo),
                        "GITHUB_EVENT_NAME": "pull_request",
                        "CHECK_BASE_SHA": base,
                        "GITHUB_SHA": git("rev-parse", "HEAD"),
                        "GITHUB_OUTPUT": str(output),
                    },
                    check=True,
                    capture_output=True,
                )
                content = output.read_text()
                selected = json.loads(content.splitlines()[0].removeprefix("required="))
                deep = json.loads(
                    next(
                        line.removeprefix("deep=")
                        for line in content.splitlines()
                        if line.startswith("deep=")
                    )
                )
                assert set(selected) == (
                    set(FAST_JOBS)
                    if kind == "executable"
                    else {
                        "repository-policy",
                        "security-quick",
                    }
                    | ({"skill-validation"} if kind == "skills" else set())
                )
                assert set(deep) == (DEEP_JOBS if kind == "executable" else set())
                expected_full = kind == "executable"
                assert f"full={str(expected_full).lower()}" in content

    def test_push_event_narrows_deep_only_when_deep_evidence_verified(self) -> None:
        """push+快门与深度证据均 verified 时才将深度层收窄为 platform-smoke."""
        repo = Path(__file__).resolve().parents[3]
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "ci-output.txt"
            subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "tooling.agent_harness.ci",
                    "select",
                ],
                cwd=repo,
                env={
                    **os.environ,
                    "GITHUB_EVENT_NAME": "push",
                    "GITHUB_SHA": "0" * 40,
                    "MAIN_EVIDENCE": "verified",
                    "DEEP_EVIDENCE": "verified",
                    "GITHUB_OUTPUT": str(output),
                },
                check=True,
                capture_output=True,
            )
            outputs = dict(
                line.split("=", 1) for line in output.read_text().splitlines()
            )
            assert json.loads(outputs["required"]) == [
                "repository-policy",
                "security-quick",
            ]
            assert json.loads(outputs["deep"]) == ["platform-smoke"]
            assert json.loads(outputs["all_deep"]) == sorted(DEEP_JOBS)
            assert outputs["full"] == "false"
            assert outputs["needs_deep_web_build"] == "false"

    def test_push_with_fast_verified_but_deep_unverified_runs_scoped_deep_lanes(
        self,
    ) -> None:
        """#538 盲区闭合：MAIN_EVIDENCE=verified 但深度未证时按 diff 跑深度车道."""
        repo = Path(__file__).resolve().parents[3]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)

            def git(*args: str) -> str:
                return subprocess.check_output(
                    ["git", *args], cwd=root, text=True
                ).strip()

            git("init", "--quiet")
            git("config", "user.name", "Scope test")
            git("config", "user.email", "scope@example.invalid")
            target = root / "packages/platform/src/ditto_platform/foundation/logging.py"
            target.parent.mkdir(parents=True)
            target.write_text("x = 1\n")
            git("add", ".")
            git("commit", "--quiet", "-m", "base")
            before = git("rev-parse", "HEAD")

            target.write_text("x = 2\n")
            git("add", ".")
            git("commit", "--quiet", "-m", "backend change")
            after = git("rev-parse", "HEAD")

            output = root / ".git/ci-output.txt"
            subprocess.run(
                [sys.executable, "-m", "tooling.agent_harness.ci", "select"],
                cwd=root,
                env={
                    **os.environ,
                    "PYTHONPATH": str(repo),
                    "GITHUB_EVENT_NAME": "push",
                    "CHECK_BASE_SHA": before,
                    "GITHUB_SHA": after,
                    "MAIN_EVIDENCE": "verified",
                    "DEEP_EVIDENCE": "full-required",
                    "GITHUB_OUTPUT": str(output),
                },
                check=True,
                capture_output=True,
            )
            outputs = dict(
                line.split("=", 1) for line in output.read_text().splitlines()
            )
            assert set(json.loads(outputs["required"])) == {
                "repository-policy",
                "security-quick",
            }
            assert set(json.loads(outputs["deep"])) == {
                "backend-capacity",
                "system-e2e",
                "security-full",
                "platform-smoke",
            }
            assert outputs["needs_deep_web_build"] == "true"

            # Mode anomaly on push fails closed to full DEEP_JOBS.
            target.chmod(0o755)
            git("add", ".")
            git("commit", "--quiet", "-m", "exec bit")
            exec_sha = git("rev-parse", "HEAD")
            output.unlink()
            subprocess.run(
                [sys.executable, "-m", "tooling.agent_harness.ci", "select"],
                cwd=root,
                env={
                    **os.environ,
                    "PYTHONPATH": str(repo),
                    "GITHUB_EVENT_NAME": "push",
                    "CHECK_BASE_SHA": after,
                    "GITHUB_SHA": exec_sha,
                    "MAIN_EVIDENCE": "verified",
                    "DEEP_EVIDENCE": "full-required",
                    "GITHUB_OUTPUT": str(output),
                },
                check=True,
                capture_output=True,
            )
            outputs = dict(
                line.split("=", 1) for line in output.read_text().splitlines()
            )
            assert set(json.loads(outputs["deep"])) == set(DEEP_JOBS)
            assert outputs["needs_deep_web_build"] == "true"

            # When MAIN_EVIDENCE is not verified (e.g. --admin merge during an
            # active merge freeze), push MUST run full DEEP_JOBS even when
            # DEEP_EVIDENCE=verified or the diff is backend-only, so frozen
            # lanes re-run on main and auto-unfreeze.
            for deep_ev in ("verified", "full-required"):
                output.unlink()
                subprocess.run(
                    [sys.executable, "-m", "tooling.agent_harness.ci", "select"],
                    cwd=root,
                    env={
                        **os.environ,
                        "PYTHONPATH": str(repo),
                        "GITHUB_EVENT_NAME": "push",
                        "CHECK_BASE_SHA": before,
                        "GITHUB_SHA": after,
                        "MAIN_EVIDENCE": "full-required",
                        "DEEP_EVIDENCE": deep_ev,
                        "GITHUB_OUTPUT": str(output),
                    },
                    check=True,
                    capture_output=True,
                )
                outputs = dict(
                    line.split("=", 1) for line in output.read_text().splitlines()
                )
                assert set(json.loads(outputs["required"])) == set(FAST_JOBS)
                assert set(json.loads(outputs["deep"])) == set(DEEP_JOBS)
                assert outputs["needs_deep_web_build"] == "true"

    def test_push_without_verified_evidence_requires_full_gate(self) -> None:
        """#351：证据未 verified 或无有效 base 时 push 退回全量."""
        import subprocess as sp
        import tempfile as tmp

        repo = Path(__file__).resolve().parents[3]
        for main_ev, deep_ev, expected_fast, expected_deep, expected_web_build in (
            ("full-required", "full-required", FAST_JOBS, DEEP_JOBS, "true"),
            ("full-required", "verified", FAST_JOBS, DEEP_JOBS, "true"),
            ("", "", FAST_JOBS, DEEP_JOBS, "true"),
            (
                "verified",
                "full-required",
                {"repository-policy", "security-quick"},
                DEEP_JOBS,
                "true",
            ),
            (
                "verified",
                "verified",
                {"repository-policy", "security-quick"},
                {"platform-smoke"},
                "false",
            ),
        ):
            with self.subTest(
                main_ev=main_ev or "missing", deep_ev=deep_ev or "missing"
            ):
                with tmp.TemporaryDirectory() as temporary:
                    output = Path(temporary) / "ci-output.txt"
                    sp.run(
                        [sys.executable, "-m", "tooling.agent_harness.ci", "select"],
                        cwd=repo,
                        env={
                            **os.environ,
                            "GITHUB_EVENT_NAME": "push",
                            "CHECK_BASE_SHA": "0" * 40,
                            "GITHUB_SHA": "0" * 40,
                            "MAIN_EVIDENCE": main_ev,
                            "DEEP_EVIDENCE": deep_ev,
                            "GITHUB_OUTPUT": str(output),
                        },
                        check=True,
                        capture_output=True,
                    )
                    outputs = dict(
                        line.split("=", 1) for line in output.read_text().splitlines()
                    )
                    assert set(json.loads(outputs["required"])) == set(expected_fast)
                    assert set(json.loads(outputs["deep"])) == set(expected_deep)
                    assert outputs["needs_deep_web_build"] == expected_web_build

    def test_backend_scope_selects_capacity_lane(self) -> None:
        assert "backend-capacity" in deep_jobs(
            ["packages/application/src/ditto_application/x.py"]
        )
        assert "backend-shards" in required_jobs(
            ["packages/application/src/ditto_application/x.py"]
        )

    def test_gate_accepts_only_explicitly_unneeded_skips(self) -> None:
        required = {"repository-policy", "security-quick", "web-quality"}
        results = {
            job: {"result": "success" if job in required else "skipped"}
            for job in FAST_JOBS
        }
        assert not gate_failures(required, results)
        for status in ["failure", "cancelled", "skipped"]:
            results["web-quality"] = {"result": status}
            assert gate_failures(required, results)
        del results["web-quality"]
        assert gate_failures(required, results)
        results["web-quality"] = {"result": "success"}
        results["backend-tests"] = {"result": "failure"}
        assert gate_failures(required, results)
        assert gate_failures(set(), {})
        assert gate_failures({"unknown-job"}, results)

    def test_deep_gate_validates_selection_and_results(self) -> None:
        assert not deep_gate_failures(
            set(), {"repository-policy": {"result": "success"}}
        )
        assert not deep_gate_failures(
            {"backend-capacity"},
            {
                "repository-policy": {"result": "success"},
                "backend-capacity": {"result": "success"},
                "platform-smoke": {"result": "skipped"},
            },
        )
        assert deep_gate_failures(
            {"backend-capacity"},
            {
                "repository-policy": {"result": "success"},
                "backend-capacity": {"result": "failure"},
            },
        )
        assert deep_gate_failures(
            set(),
            {
                "repository-policy": {"result": "failure"},
                "backend-capacity": {"result": "skipped"},
            },
        )
        assert deep_gate_failures(
            set(),
            {
                "repository-policy": {"result": "success"},
                "platform-smoke": {"result": "failure"},
            },
        )
        # system-e2e / container-smoke require deep-web-build to succeed.
        assert not deep_gate_failures(
            {"system-e2e"},
            {
                "repository-policy": {"result": "success"},
                "deep-web-build": {"result": "success"},
                "system-e2e": {"result": "success"},
                "container-smoke": {"result": "skipped"},
            },
        )
        assert deep_gate_failures(
            {"system-e2e"},
            {
                "repository-policy": {"result": "success"},
                "deep-web-build": {"result": "skipped"},
                "system-e2e": {"result": "success"},
            },
        )
        assert deep_gate_failures(
            {"container-smoke"},
            {
                "repository-policy": {"result": "success"},
                "deep-web-build": {"result": "failure"},
                "container-smoke": {"result": "skipped"},
            },
        )

    def test_workflows_never_cancel_main_concurrency(self) -> None:
        workflows = Path(__file__).resolve().parents[3] / ".github/workflows"
        for filename in ("ci.yml", "deep-ci.yml", "security.yml"):
            workflow = yaml.safe_load((workflows / filename).read_text())
            concurrency = workflow["concurrency"]
            assert (
                concurrency["cancel-in-progress"]
                == "${{ github.event_name == 'pull_request' }}"
            ), filename
            # Non-PR runs must isolate concurrency groups by github.run_id so a
            # 3rd push to main cannot cancel a queued 2nd push.
            assert "github.run_id" in concurrency["group"], filename
            assert "github.event_name == 'pull_request'" in concurrency["group"], (
                filename
            )


def test_ordinary_scopes_keep_required_cross_stack_proof() -> None:
    web_fast = required_jobs(["apps/web/src/features/watchlist/card.tsx"])
    assert {
        "web-build",
        "web-quality",
        "api-contract",
    } <= web_fast
    assert {
        "system-e2e",
        "security-full",
    } <= deep_jobs(["apps/web/src/features/watchlist/card.tsx"])
    assert "backend-shards" not in web_fast
    backend = required_jobs(
        ["packages/platform/src/ditto_platform/foundation/logging.py"]
    )
    assert {
        "backend-shards",
        "backend-tests",
        "api-contract",
    } <= backend
    assert {
        "system-e2e",
        "backend-capacity",
        "security-full",
    } <= deep_jobs(["packages/platform/src/ditto_platform/foundation/logging.py"])
    # platform-smoke runs weekly, on demand, and on platform-sensitive paths
    # (pyproject/Dockerfile/deploy select the full gate below), not per PR.
    assert "platform-smoke" not in deep_jobs(
        ["packages/platform/src/ditto_platform/foundation/logging.py"]
    )
    assert "container-smoke" not in deep_jobs(
        ["packages/platform/src/ditto_platform/foundation/logging.py"]
    )
    for path in [
        "apps/web/package.json",
        "apps/web/vite.config.ts",
        "apps/web/tsconfig.json",
        "uv.lock",
        "tach.toml",
        "ty.tests.toml",
        "packages/platform/pyproject.toml",
        "deploy/docker/Dockerfile",
        ".github/workflows/ci.yml",
        ".github/workflows/deep-ci.yml",
    ]:
        assert required_jobs([path]) == FAST_JOBS
        assert deep_jobs([path]) == DEEP_JOBS
