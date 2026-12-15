"""Exercise the same two-tier CI scope selection and gate aggregation as hosted CI."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

import pytest
import yaml

from tooling.ci.ci import DEEP_JOBS, FAST_JOBS, deep_jobs, required_jobs

ROOT = Path(__file__).resolve().parents[3]


def _run_gate(wf: str, job: str, extra_env: Mapping[str, str]) -> bool:
    loaded = yaml.safe_load((ROOT / ".github/workflows" / wf).read_text("utf-8"))
    bash = shutil.which("bash")
    assert bash is not None
    r = subprocess.run(  # noqa: S603 - checked-in workflow gate script
        [bash, "-c", loaded["jobs"][job]["steps"][0]["run"]],
        env={**os.environ, **extra_env},
        capture_output=True,
        text=True,
        check=False,
    )
    return r.returncode != 0


def _ci_select(cwd: Path, env: Mapping[str, str], out: Path) -> dict[str, str]:
    out.unlink(missing_ok=True)
    subprocess.run(
        [sys.executable, "-m", "tooling.ci.ci", "select"],
        cwd=cwd,
        env={**os.environ, "PYTHONPATH": str(ROOT), **env, "GITHUB_OUTPUT": str(out)},
        check=True,
        capture_output=True,
    )
    return dict(ln.split("=", 1) for ln in out.read_text("utf-8").splitlines())


def _git(cwd: Path, *args: str) -> str:
    git = shutil.which("git")
    assert git is not None
    return subprocess.check_output([git, *args], cwd=cwd, text=True).strip()  # noqa: S603


def _commit(cwd: Path, msg: str) -> str:
    _git(cwd, "add", ".")
    _git(cwd, "commit", "-qm", msg)
    return _git(cwd, "rev-parse", "HEAD")


def test_two_tier_scope_selection_and_red_lines() -> None:
    alw = {"repository-policy", "security-quick"}
    for p in (
        ".agents/skills/ditto-pit-safety/SKILL.md",
        ".agents/skills/registry.toml",
    ):
        assert (
            required_jobs([p, "docs/guide.md"]),
            deep_jobs([p, "docs/guide.md"]),
        ) == (
            alw | {"skill-validation"},
            set(),
        )
    for agents_doc in ("AGENTS.md", "packages/data/AGENTS.md"):
        assert (required_jobs([agents_doc]), deep_jobs([agents_doc])) == (
            alw | {"skill-validation"},
            set(),
        )
    assert "backend-tests" in required_jobs(["packages/risk/src/ditto_risk/rules.py"])
    assert "system-e2e" in deep_jobs(["contracts/openapi/v1.json"])

    wp = ["apps/web/src/features/watchlist/card.tsx"]
    web_f = required_jobs(wp)
    assert {"web-build", "web-quality", "api-contract"} <= web_f
    assert "backend-shards" not in web_f
    assert {"system-e2e", "security-full"} <= deep_jobs(wp)

    # Pure backend & backend high-risk changes skip unconsumed web/skill/macOS jobs
    for paths in (
        ["packages/platform/src/ditto_platform/foundation/logging.py"],
        ["packages/risk/src/ditto_risk/rules.py", "docs/guide.md"],
        ["apps/backend/src/ditto_apps/api/routes/signals_v2_routes.py"],
        ["apps/backend/src/ditto_apps/api/routes/system.py"],
        ["apps/backend/src/ditto_apps/models/signals_v2.py"],
        [
            "apps/backend/src/ditto_apps/api/routes/signals_v2_routes.py",
            "packages/platform/src/ditto_platform/foundation/logging.py",
        ],
    ):
        f_jobs, d_jobs = required_jobs(paths), deep_jobs(paths)
        assert {
            "backend-shards",
            "backend-tests",
            "marker-dump",
            "api-contract",
        } <= f_jobs, paths
        assert not ({"web-build", "web-quality", "skill-validation"} & f_jobs), paths
        assert d_jobs == {"system-e2e", "security-full"}, paths
        assert (bool(d_jobs & FAST_JOBS), bool(f_jobs & DEEP_JOBS)) == (False, False)

    pr_deep_full = DEEP_JOBS - {"platform-smoke"}
    full_s = (
        "apps/web/package.json apps/web/vite.config.ts uv.lock tach.toml "
        "ty.tests.toml pyproject.toml mise.toml deploy/docker/Dockerfile "
        ".github/workflows/ci.yml tooling/dev/system.py unknown.bin "
        "apps/backend/src/ditto_apps/main.py "
        "apps/backend/src/ditto_apps/middleware.py "
        "apps/backend/src/ditto_apps/openapi_contract.py "
        "apps/backend/src/ditto_apps/api/static_web.py"
    )
    for full_p in full_s.split():
        assert (required_jobs([full_p]), deep_jobs([full_p])) == (
            FAST_JOBS,
            pr_deep_full,
        )
        assert deep_jobs([full_p], event="push") == DEEP_JOBS
    assert (
        required_jobs(["docs/guide.md"], full=True),
        deep_jobs(["docs/guide.md"], full=True),
    ) == (
        FAST_JOBS,
        pr_deep_full,
    )
    assert deep_jobs(["docs/guide.md"], full=True, event="schedule") == DEEP_JOBS


def test_cli_select_git_modes_and_push_evidence_matrix(tmp_path: Path) -> None:
    for a in (
        ("init", "-q"),
        ("config", "user.name", "T"),
        ("config", "user.email", "t@e"),
    ):
        _git(tmp_path, *a)
    doc = tmp_path / "README.md"
    doc.write_text("base\n", "utf-8")
    base, out = _commit(tmp_path, "base"), tmp_path / ".git/out.txt"

    def _sel(ev: str, b: str, h: str, **extra: str) -> dict[str, str]:
        return _ci_select(
            tmp_path,
            {"GITHUB_EVENT_NAME": ev, "CHECK_BASE_SHA": b, "GITHUB_SHA": h, **extra},
            out,
        )

    doc.write_text("doc\n", "utf-8")
    res = _sel("pull_request", base, _commit(tmp_path, "doc"))
    assert set(json.loads(res["required"])) == {"repository-policy", "security-quick"}
    assert res["full"] == "false"

    skill = tmp_path / ".agents/skills/example/SKILL.md"
    skill.parent.mkdir(parents=True)
    doc.rename(skill)
    assert "skill-validation" in json.loads(
        _sel("pull_request", base, _commit(tmp_path, "skill"))["required"]
    )

    skill.chmod(0o755)
    res = _sel("pull_request", base, _commit(tmp_path, "exec"))
    assert set(json.loads(res["required"])) == set(FAST_JOBS)
    assert set(json.loads(res["deep"])) == set(DEEP_JOBS - {"platform-smoke"})
    assert res["needs_backend_capacity"] == "true"

    be = tmp_path / "packages/platform/src/ditto_platform/foundation/logging.py"
    be.parent.mkdir(parents=True)
    be.write_text("x = 1\n", "utf-8")
    b0 = _commit(tmp_path, "be0")
    be.write_text("x = 2\n", "utf-8")
    b1 = _commit(tmp_path, "be1")
    res = _sel("push", b0, b1, MAIN_EVIDENCE="verified", DEEP_EVIDENCE="full-required")
    assert set(json.loads(res["required"])) == {"repository-policy", "security-quick"}
    assert set(json.loads(res["deep"])) == {
        "system-e2e",
        "security-full",
        "platform-smoke",
    }
    assert res["needs_deep_web_build"] == "true"
    assert res["needs_backend_capacity"] == "true"

    be.chmod(0o755)
    res = _sel(
        "push",
        b1,
        _commit(tmp_path, "be_exec"),
        MAIN_EVIDENCE="verified",
        DEEP_EVIDENCE="full-required",
    )
    assert set(json.loads(res["deep"])) == set(DEEP_JOBS)


def test_push_main_docs_and_skills_skip_macos_platform_smoke(tmp_path: Path) -> None:
    for a in (
        ("init", "-q"),
        ("config", "user.name", "T"),
        ("config", "user.email", "t@e"),
    ):
        _git(tmp_path, *a)
    doc = tmp_path / "README.md"
    doc.write_text("base\n", "utf-8")
    skill = tmp_path / ".agents/skills/example/SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("skill-base\n", "utf-8")
    be = tmp_path / "packages/platform/src/ditto_platform/foundation/logging.py"
    be.parent.mkdir(parents=True)
    be.write_text("x = 1\n", "utf-8")
    out = tmp_path / ".git/out.txt"
    c0 = _commit(tmp_path, "init")

    def _sel(b: str, h: str, **extra: str) -> dict[str, str]:
        return _ci_select(
            tmp_path,
            {
                "GITHUB_EVENT_NAME": "push",
                "CHECK_BASE_SHA": b,
                "GITHUB_SHA": h,
                **extra,
            },
            out,
        )

    doc.write_text("doc v2\n", "utf-8")
    c_doc = _commit(tmp_path, "doc")
    for deep_ev in ("verified", "full-required"):
        res = _sel(c0, c_doc, MAIN_EVIDENCE="verified", DEEP_EVIDENCE=deep_ev)
        assert set(json.loads(res["required"])) == {
            "repository-policy",
            "security-quick",
        }
        assert json.loads(res["deep"]) == []
        assert res["needs_deep_web_build"] == "false"

    skill.write_text("skill v2\n", "utf-8")
    c_skill = _commit(tmp_path, "skill")
    res = _sel(c_doc, c_skill, MAIN_EVIDENCE="verified", DEEP_EVIDENCE="verified")
    assert json.loads(res["deep"]) == []

    # Executable bit on doc must fail closed and run macOS platform-smoke.
    doc.chmod(0o755)
    c_exec = _commit(tmp_path, "doc_exec")
    res = _sel(c_skill, c_exec, MAIN_EVIDENCE="verified", DEEP_EVIDENCE="verified")
    assert "platform-smoke" in json.loads(res["deep"])

    # Code change with verified evidence still runs platform-smoke.
    be.write_text("x = 2\n", "utf-8")
    c_be = _commit(tmp_path, "be")
    res = _sel(c_exec, c_be, MAIN_EVIDENCE="verified", DEEP_EVIDENCE="verified")
    assert json.loads(res["deep"]) == ["platform-smoke"]


@pytest.mark.parametrize(
    ("main_ev", "deep_ev", "exp_fast", "exp_deep", "exp_web"),
    [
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
    ],
)
def test_push_evidence_fallback_matrix(
    tmp_path: Path,
    main_ev: str,
    deep_ev: str,
    exp_fast: set[str] | frozenset[str],
    exp_deep: set[str] | frozenset[str],
    exp_web: str,
) -> None:
    env = {
        "GITHUB_EVENT_NAME": "push",
        "CHECK_BASE_SHA": "0" * 40,
        "GITHUB_SHA": "0" * 40,
        "MAIN_EVIDENCE": main_ev,
        "DEEP_EVIDENCE": deep_ev,
    }
    res = _ci_select(ROOT, env, tmp_path / "out.txt")
    got = (
        set(json.loads(res["required"])),
        set(json.loads(res["deep"])),
        res["needs_deep_web_build"],
    )
    assert got == (set(exp_fast), set(exp_deep), exp_web)


def test_ci_gate_deep_gate_and_concurrency_invariants() -> None:
    req = {"repository-policy", "security-quick", "web-quality"}
    ok_res = {j: {"result": "success" if j in req else "skipped"} for j in FAST_JOBS}
    rj = json.dumps(sorted(req))
    assert not _run_gate(
        "ci.yml", "ci-gate", {"REQUIRED_JOBS": rj, "NEEDS_JSON": json.dumps(ok_res)}
    )
    for bad in ("failure", "cancelled", "skipped"):
        nj = json.dumps({**ok_res, "web-quality": {"result": bad}})
        assert _run_gate("ci.yml", "ci-gate", {"REQUIRED_JOBS": rj, "NEEDS_JSON": nj})
    assert _run_gate("ci.yml", "ci-gate", {"REQUIRED_JOBS": "[]", "NEEDS_JSON": "{}"})
    assert _run_gate(
        "ci.yml",
        "ci-gate",
        {"REQUIRED_JOBS": '["unknown"]', "NEEDS_JSON": json.dumps(ok_res)},
    )

    def _dg(deep: set[str], res: Mapping[str, str]) -> bool:
        env = {
            "DEEP_JOBS": json.dumps(sorted(deep)),
            "NEEDS_DEEP_WEB_BUILD": str(
                bool(deep & {"system-e2e", "container-smoke"})
            ).lower(),
            "NEEDS_JSON": json.dumps({k: {"result": v} for k, v in res.items()}),
        }
        return _run_gate("deep-ci.yml", "deep-gate", env)

    rp, dw, se = "repository-policy", "deep-web-build", "system-e2e"
    assert not _dg(set(), {rp: "success"})
    assert not _dg({se}, {rp: "success", dw: "success", se: "success"})
    assert _dg({se}, {rp: "success", dw: "skipped", se: "success"})
    assert _dg({"security-full"}, {rp: "success", "security-full": "failure"})
    assert _dg(set(), {rp: "failure"})

    for fn in ("ci.yml", "deep-ci.yml", "security.yml", "security-quick.yml"):
        conc = yaml.safe_load((ROOT / ".github/workflows" / fn).read_text("utf-8"))[
            "concurrency"
        ]
        assert (
            conc["cancel-in-progress"] == "${{ github.event_name == 'pull_request' }}"
        )
        assert "github.run_id" in conc["group"]
