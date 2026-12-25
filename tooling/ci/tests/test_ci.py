"""Exercise the same two-tier CI scope selection and gate aggregation as hosted CI."""

from __future__ import annotations

import http.server
import json
import os
import shutil
import subprocess
import sys
import threading
from collections.abc import Mapping
from pathlib import Path

import pytest
import yaml

from tooling.ci.ci import (
    ALL_CODEQL_LANGUAGES,
    DEEP_JOBS,
    FAST_JOBS,
    codeql_languages,
    deep_jobs,
    required_jobs,
)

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
    assert {"web-build", "web-shards", "web-quality", "api-contract"} <= web_f
    assert "backend-shards" not in web_f
    assert "golden-snapshot" not in web_f
    assert deep_jobs(wp) == {"system-e2e", "security-full"}
    assert codeql_languages(wp) == ("javascript-typescript",)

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
            "golden-snapshot",
            "marker-dump",
            "api-contract",
        } <= f_jobs, paths
        assert not (
            {"web-build", "web-shards", "web-quality", "skill-validation"} & f_jobs
        ), paths
        assert d_jobs == {"system-e2e", "backend-capacity", "security-full"}, paths
        assert codeql_languages(paths) == ("python",), paths
        assert (bool(d_jobs & FAST_JOBS), bool(f_jobs & DEEP_JOBS)) == (False, False)

    # Compositional monotonic union: backend/web code + plain AGENTS.md adds
    # skill-validation without exploding to full-stack container/web jobs.
    be_plus_agents = [
        "packages/data/src/ditto_data/lake/adapter.py",
        "packages/data/AGENTS.md",
    ]
    assert "skill-validation" in required_jobs(be_plus_agents)
    assert {"backend-shards", "golden-snapshot"} <= required_jobs(be_plus_agents)
    assert "web-shards" not in required_jobs(be_plus_agents)
    assert "web-quality" not in required_jobs(be_plus_agents)
    assert deep_jobs(be_plus_agents) == {
        "system-e2e",
        "backend-capacity",
        "security-full",
    }
    assert codeql_languages(be_plus_agents) == ("python",)

    web_plus_agents = [
        "apps/web/src/features/watchlist/card.tsx",
        "AGENTS.md",
    ]
    assert {"skill-validation", "web-shards", "web-quality", "web-build"} <= (
        required_jobs(web_plus_agents)
    )
    assert "backend-shards" not in required_jobs(web_plus_agents)
    assert "golden-snapshot" not in required_jobs(web_plus_agents)
    assert deep_jobs(web_plus_agents) == {"system-e2e", "security-full"}
    assert codeql_languages(web_plus_agents) == ("javascript-typescript",)

    pr_deep_full = DEEP_JOBS - {"platform-smoke"}
    full_s = (
        "apps/web/package.json apps/web/vite.config.ts uv.lock tach.toml "
        "ty.tests.toml pyproject.toml mise.toml deploy/docker/Dockerfile "
        ".github/workflows/ci.yml .github/codeql/codeql-config.yml "
        "apps/web/scripts/generate-route-tree.mjs apps/web/src/api/client.ts "
        "contracts/openapi/v1.json tests/system/cohort.spec.ts "
        "tooling/dev/system.py unknown.bin "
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
        assert codeql_languages([full_p]) == ALL_CODEQL_LANGUAGES
        assert deep_jobs([full_p], event="push") == pr_deep_full
        assert deep_jobs([full_p], event="workflow_dispatch") == DEEP_JOBS
    assert (
        required_jobs(["docs/guide.md"], full=True),
        deep_jobs(["docs/guide.md"], full=True),
    ) == (
        FAST_JOBS,
        pr_deep_full,
    )
    assert deep_jobs(["docs/guide.md"], full=True, event="schedule") == DEEP_JOBS
    assert codeql_languages(["docs/guide.md"], event="schedule") == ALL_CODEQL_LANGUAGES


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
    assert "backend-capacity" in json.loads(res["deep"])
    assert "needs_backend_capacity" not in res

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
        "backend-capacity",
        "security-full",
    }
    assert json.loads(res["codeql_languages"]) == ["python"]
    assert res["needs_deep_web_build"] == "true"

    web = tmp_path / "apps/web/src/features/watchlist/card.tsx"
    web.parent.mkdir(parents=True)
    web.write_text("export const x = 1;\n", "utf-8")
    w0 = _commit(tmp_path, "web0")
    web.write_text("export const x = 2;\n", "utf-8")
    w1 = _commit(tmp_path, "web1")
    res_web = _sel(
        "push", w0, w1, MAIN_EVIDENCE="verified", DEEP_EVIDENCE="full-required"
    )
    assert set(json.loads(res_web["deep"])) == {
        "system-e2e",
        "security-full",
    }
    assert json.loads(res_web["codeql_languages"]) == ["javascript-typescript"]

    res_sched = _sel("schedule", w0, w1)
    assert set(json.loads(res_sched["deep"])) == set(DEEP_JOBS)
    assert tuple(json.loads(res_sched["codeql_languages"])) == ALL_CODEQL_LANGUAGES

    be.chmod(0o755)
    res = _sel(
        "push",
        b1,
        _commit(tmp_path, "be_exec"),
        MAIN_EVIDENCE="verified",
        DEEP_EVIDENCE="full-required",
    )
    assert set(json.loads(res["deep"])) == set(DEEP_JOBS - {"platform-smoke"})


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

    # Executable bit on doc with DEEP_EVIDENCE=verified still skips routine main Mac,
    # while unverified DEEP_EVIDENCE fails closed to full Linux deep lanes.
    doc.chmod(0o755)
    c_exec = _commit(tmp_path, "doc_exec")
    res = _sel(c_skill, c_exec, MAIN_EVIDENCE="verified", DEEP_EVIDENCE="full-required")
    assert set(json.loads(res["deep"])) == set(DEEP_JOBS - {"platform-smoke"})

    # Routine main push with verified PR deep evidence skips per-commit hosted macOS.
    be.write_text("x = 2\n", "utf-8")
    c_be = _commit(tmp_path, "be")
    res = _sel(c_exec, c_be, MAIN_EVIDENCE="verified", DEEP_EVIDENCE="verified")
    assert json.loads(res["deep"]) == []


@pytest.mark.parametrize(
    ("main_ev", "deep_ev", "exp_fast", "exp_deep", "exp_web", "exp_langs"),
    [
        (
            "full-required",
            "full-required",
            FAST_JOBS,
            DEEP_JOBS - {"platform-smoke"},
            "true",
            list(ALL_CODEQL_LANGUAGES),
        ),
        (
            "full-required",
            "verified",
            FAST_JOBS,
            DEEP_JOBS - {"platform-smoke"},
            "true",
            list(ALL_CODEQL_LANGUAGES),
        ),
        (
            "",
            "",
            FAST_JOBS,
            DEEP_JOBS - {"platform-smoke"},
            "true",
            list(ALL_CODEQL_LANGUAGES),
        ),
        (
            "verified",
            "full-required",
            {"repository-policy", "security-quick"},
            DEEP_JOBS - {"platform-smoke"},
            "true",
            list(ALL_CODEQL_LANGUAGES),
        ),
        (
            "verified",
            "verified",
            {"repository-policy", "security-quick"},
            set(),
            "false",
            [],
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
    exp_langs: list[str],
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
        json.loads(res["codeql_languages"]),
    )
    assert got == (set(exp_fast), set(exp_deep), exp_web, exp_langs)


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

    def _dg(
        deep: set[str],
        res: Mapping[str, str],
        *,
        codeql_langs: str = '["python"]',
    ) -> bool:
        env = {
            "DEEP_JOBS": json.dumps(sorted(deep)),
            "NEEDS_DEEP_WEB_BUILD": str(
                bool(deep & {"system-e2e", "container-smoke"})
            ).lower(),
            "CODEQL_LANGUAGES": codeql_langs,
            "NEEDS_JSON": json.dumps({k: {"result": v} for k, v in res.items()}),
        }
        return _run_gate("deep-ci.yml", "deep-gate", env)

    rp, dw, se, sev, bc = (
        "repository-policy",
        "deep-web-build",
        "system-e2e",
        "system-e2e-verify",
        "backend-capacity",
    )
    assert not _dg(set(), {rp: "success", sev: "skipped"})
    assert not _dg({se}, {rp: "success", dw: "success", se: "success", sev: "success"})
    assert _dg({se}, {rp: "success", dw: "success", se: "success", sev: "skipped"})
    assert _dg({se}, {rp: "success", dw: "success", se: "success", sev: "failure"})
    assert _dg({se}, {rp: "success", dw: "success", se: "success"})
    assert not _dg(
        {se, bc},
        {rp: "success", dw: "success", se: "success", sev: "success", bc: "success"},
    )
    assert _dg(
        {se, bc},
        {rp: "success", dw: "success", se: "success", sev: "success", bc: "skipped"},
    )
    assert _dg({se}, {rp: "success", dw: "skipped", se: "success", sev: "success"})
    assert _dg({"security-full"}, {rp: "success", "security-full": "failure"})
    for bad_langs in (
        "[]",
        '["ruby"]',
        '["python","python"]',
        "[{}]",
        "not-json",
    ):
        assert _dg(
            {"security-full"},
            {rp: "success", "security-full": "success"},
            codeql_langs=bad_langs,
        )
    assert not _dg(
        {"security-full"},
        {rp: "success", "security-full": "success"},
        codeql_langs=json.dumps(list(ALL_CODEQL_LANGUAGES)),
    )
    assert _dg(set(), {rp: "failure"})

    # security-gate fails closed on empty/unknown/duplicate/non-str codeql-languages.
    sec_ok = {
        "FULL_ANALYSIS": "true",
        "SKIP_QUICK": "true",
        "CODEQL_LANGUAGES": json.dumps(list(ALL_CODEQL_LANGUAGES)),
        "CODEQL_RESULT": "success",
        "QUICK_RESULT": "skipped",
    }
    assert not _run_gate("security.yml", "security-gate", sec_ok)
    for bad_langs in ("[]", '["unknown"]', '["python","python"]', "[{}]", "not-json"):
        assert _run_gate(
            "security.yml",
            "security-gate",
            {**sec_ok, "CODEQL_LANGUAGES": bad_langs},
        )
    assert _run_gate(
        "security.yml",
        "security-gate",
        {**sec_ok, "CODEQL_RESULT": "skipped"},
    )
    assert not _run_gate(
        "security.yml",
        "security-gate",
        {
            **sec_ok,
            "FULL_ANALYSIS": "false",
            "SKIP_QUICK": "false",
            "CODEQL_LANGUAGES": "[]",
            "CODEQL_RESULT": "skipped",
            "QUICK_RESULT": "success",
        },
    )

    for fn in ("ci.yml", "deep-ci.yml", "security.yml", "security-quick.yml"):
        conc = yaml.safe_load((ROOT / ".github/workflows" / fn).read_text("utf-8"))[
            "concurrency"
        ]
        assert (
            conc["cancel-in-progress"] == "${{ github.event_name == 'pull_request' }}"
        )
        assert "github.run_id" in conc["group"]


def test_deep_gate_classifies_macos_starvation_vs_real_failure(
    tmp_path: Path,
) -> None:
    loaded = yaml.safe_load((ROOT / ".github/workflows/deep-ci.yml").read_text("utf-8"))
    script = loaded["jobs"]["deep-gate"]["steps"][0]["run"]
    bash = shutil.which("bash")
    assert bash is not None

    def _run_dg(
        plat_result: str, runner_started: str, summary_file: Path
    ) -> subprocess.CompletedProcess[str]:
        needs = {
            "repository-policy": {"result": "success"},
            "platform-smoke": {"result": plat_result},
            "deep-web-build": {"result": "skipped"},
            "system-e2e": {"result": "skipped"},
            "system-e2e-verify": {"result": "skipped"},
            "backend-capacity": {"result": "skipped"},
            "container-smoke": {"result": "skipped"},
            "security-full": {"result": "skipped"},
        }
        env = {
            **os.environ,
            "DEEP_JOBS": '["platform-smoke"]',
            "NEEDS_DEEP_WEB_BUILD": "false",
            "PLATFORM_SMOKE_RUNNER_STARTED": runner_started,
            "NEEDS_JSON": json.dumps(needs),
            "GITHUB_STEP_SUMMARY": str(summary_file),
        }
        return subprocess.run(  # noqa: S603 - checked-in workflow gate script
            [bash, "-c", script],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    s_starved = tmp_path / "starved.md"
    res_starved = _run_dg("cancelled", "", s_starved)
    assert res_starved.returncode != 0
    assert "INFRA_RUNNER_UNAVAILABLE" in res_starved.stdout
    assert "eligible_for_redispatch" not in res_starved.stdout
    assert "INFRA_RUNNER_UNAVAILABLE" in res_starved.stderr
    assert "INFRA_RUNNER_UNAVAILABLE" in s_starved.read_text("utf-8")

    s_real = tmp_path / "real.md"
    res_real = _run_dg("failure", "true", s_real)
    assert res_real.returncode != 0
    assert "TEST_OR_ENV_FAILURE" in res_real.stdout
    assert "TEST_OR_ENV_FAILURE" in res_real.stderr
    assert "TEST_OR_ENV_FAILURE" in s_real.read_text("utf-8")

    s_mid = tmp_path / "mid.md"
    res_mid = _run_dg("cancelled", "true", s_mid)
    assert res_mid.returncode != 0
    assert "TEST_OR_ENV_FAILURE" in res_mid.stdout
    assert "INFRA_RUNNER_UNAVAILABLE" not in res_mid.stdout

    # Routine main push without platform-smoke explicitly records non-scheduled note.
    s_push = tmp_path / "push-no-mac.md"
    needs_push = {
        "repository-policy": {"result": "success"},
        "platform-smoke": {"result": "skipped"},
        "deep-web-build": {"result": "skipped"},
        "system-e2e": {"result": "skipped"},
        "system-e2e-verify": {"result": "skipped"},
        "backend-capacity": {"result": "skipped"},
        "container-smoke": {"result": "skipped"},
        "security-full": {"result": "skipped"},
    }
    res_push = subprocess.run(  # noqa: S603 - checked-in workflow gate script
        [bash, "-c", script],
        env={
            **os.environ,
            "EVENT_NAME": "push",
            "DEEP_JOBS": "[]",
            "NEEDS_DEEP_WEB_BUILD": "false",
            "NEEDS_JSON": json.dumps(needs_push),
            "GITHUB_STEP_SUMMARY": str(s_push),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_push.returncode == 0
    assert "不构成平台发行证明" in s_push.read_text("utf-8")


def test_notify_workflow_classifies_starvation_mixed_failures_and_http_errors(
    tmp_path: Path,
) -> None:
    loaded = yaml.safe_load((ROOT / ".github/workflows/notify.yml").read_text("utf-8"))
    notify_steps = loaded["jobs"]["notify"]["steps"]
    script = next(
        s["run"]
        for s in notify_steps
        if s.get("name") == "Emit machine-readable event summary"
    )
    assert "tooling.ci.platform_smoke_diagnosis notify-event" in script
    assert loaded["jobs"]["notify"]["permissions"] == {
        "contents": "read",
        "actions": "read",
    }
    bash = shutil.which("bash")
    assert bash is not None
    sha_hex = "a" * 40
    wf_runs_ep = (
        f"/repos/Chevy7/ditto/actions/workflows/deep-ci.yml/runs"
        f"?head_sha={sha_hex}&per_page=50"
    )
    mac_wf_runs_ep = (
        f"/repos/Chevy7/ditto/actions/workflows/platform-macos.yml/runs"
        f"?head_sha={sha_hex}&per_page=50"
    )

    responses: dict[str, tuple[int, bytes]] = {
        wf_runs_ep: (
            200,
            json.dumps(
                {
                    "workflow_runs": [
                        {
                            "id": 100,
                            "name": "Deep CI",
                            "head_branch": "main",
                            "event": "push",
                            "status": "completed",
                            "conclusion": "success",
                            "run_attempt": 1,
                        },
                        {
                            "id": 101,
                            "name": "Deep CI",
                            "head_branch": "main",
                            "event": "schedule",
                            "status": "completed",
                            "conclusion": "failure",
                            "run_attempt": 1,
                        },
                    ]
                }
            ).encode("utf-8"),
        ),
        mac_wf_runs_ep: (
            200,
            json.dumps(
                {
                    "workflow_runs": [
                        {
                            "id": 106,
                            "name": "macOS Platform",
                            "head_branch": "main",
                            "event": "schedule",
                            "status": "completed",
                            "conclusion": "success",
                            "run_attempt": 1,
                        },
                        {
                            "id": 105,
                            "name": "macOS Platform",
                            "head_branch": "main",
                            "event": "schedule",
                            "status": "completed",
                            "conclusion": "failure",
                            "run_attempt": 3,
                        },
                    ]
                }
            ).encode("utf-8"),
        ),
        "/repos/Chevy7/ditto/actions/runs/100/jobs?per_page=100": (
            200,
            json.dumps(
                {
                    "jobs": [
                        {"name": "Repository policy (deep)", "conclusion": "success"},
                        {
                            "name": "Platform smoke (macos-arm64)",
                            "conclusion": "skipped",
                            "steps": [],
                        },
                        {"name": "Deep CI gate", "conclusion": "success"},
                    ]
                }
            ).encode("utf-8"),
        ),
        "/repos/Chevy7/ditto/actions/runs/106/jobs?per_page=100": (
            200,
            json.dumps(
                {
                    "jobs": [
                        {
                            "name": "Platform smoke (macos-arm64)",
                            "conclusion": "skipped",
                            "steps": [],
                        }
                    ]
                }
            ).encode("utf-8"),
        ),
        "/repos/Chevy7/ditto/actions/runs/101/jobs?per_page=100": (
            200,
            json.dumps(
                {
                    "jobs": [
                        {"name": "Repository policy (deep)", "conclusion": "success"},
                        {
                            "name": "Platform smoke (macos-arm64)",
                            "conclusion": "cancelled",
                            "steps": [],
                        },
                        {"name": "Deep CI gate", "conclusion": "failure"},
                    ]
                }
            ).encode("utf-8"),
        ),
        "/repos/Chevy7/ditto/actions/runs/102/jobs?per_page=100": (
            200,
            json.dumps(
                {
                    "jobs": [
                        {
                            "name": "Platform smoke (macos-arm64)",
                            "conclusion": "cancelled",
                            "steps": [],
                        },
                        {
                            "name": "Supervised backend-Web system test",
                            "conclusion": "failure",
                        },
                    ]
                }
            ).encode("utf-8"),
        ),
        "/repos/Chevy7/ditto/actions/runs/103/jobs?per_page=100": (
            200,
            json.dumps(
                {
                    "jobs": [
                        {
                            "name": "Platform smoke (macos-arm64)",
                            "conclusion": "cancelled",
                            "steps": None,
                        }
                    ]
                }
            ).encode("utf-8"),
        ),
        "/repos/Chevy7/ditto/actions/runs/104/jobs?per_page=100": (
            500,
            b"internal error",
        ),
        "/repos/Chevy7/ditto/actions/runs/105/jobs?per_page=100": (
            200,
            json.dumps(
                {
                    "jobs": [
                        {
                            "name": "Select macOS platform execution",
                            "conclusion": "success",
                        },
                        {
                            "name": "Platform smoke (macos-arm64)",
                            "conclusion": "cancelled",
                            "steps": [],
                        },
                        {"name": "macOS platform gate", "conclusion": "failure"},
                    ]
                }
            ).encode("utf-8"),
        ),
    }

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            status, body = responses.get(self.path, (404, b"{}"))
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            _ = (format, args)

    server = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:

        def _invoke_notify(
            run_id: int,
            branch: str = "main",
            wf_name: str = "Deep CI",
            attempt: int = 1,
        ) -> dict[str, object]:
            ev_path = tmp_path / f"event-{run_id}.json"
            ev_path.write_text(
                json.dumps(
                    {
                        "workflow_run": {
                            "id": run_id,
                            "name": wf_name,
                            "event": "schedule",
                            "status": "completed",
                            "head_branch": branch,
                            "conclusion": "failure",
                            "head_sha": sha_hex,
                            "run_attempt": attempt,
                            "pull_requests": [],
                            "html_url": f"https://example.invalid/runs/{run_id}",
                        }
                    }
                ),
                encoding="utf-8",
            )
            res = subprocess.run(  # noqa: S603 - checked-in workflow script
                [bash, "-c", script],
                cwd=ROOT,
                env={
                    **os.environ,
                    "PYTHONPATH": str(ROOT),
                    "GITHUB_EVENT_NAME": "workflow_run",
                    "GITHUB_EVENT_PATH": str(ev_path),
                    "GITHUB_STEP_SUMMARY": str(tmp_path / f"sum-{run_id}.md"),
                    "GITHUB_REPOSITORY": "Chevy7/ditto",
                    "GITHUB_API_URL": f"http://127.0.0.1:{port}",
                    "GH_TOKEN": "test-token",
                },
                capture_output=True,
                text=True,
                check=False,
            )
            assert res.returncode == 0, res.stderr
            return json.loads(res.stdout.strip())

        starved = _invoke_notify(101)
        assert starved["platform_smoke_classification"] == "INFRA_RUNNER_UNAVAILABLE"
        assert starved["platform_smoke_steps_executed"] == 0
        assert starved["infra_redispatch_eligible"] is True

        # Exhausted retry budget (attempt=3) on macOS Platform blocks redispatch!
        exhausted = _invoke_notify(105, wf_name="macOS Platform", attempt=3)
        assert exhausted["platform_smoke_classification"] == "INFRA_RUNNER_UNAVAILABLE"
        assert exhausted["infra_redispatch_eligible"] is False

        mixed = _invoke_notify(102)
        assert mixed["platform_smoke_classification"] == "INFRA_RUNNER_UNAVAILABLE"
        assert mixed["infra_redispatch_eligible"] is False

        malformed = _invoke_notify(103)
        assert malformed["platform_smoke_classification"] == "UNKNOWN"
        assert malformed["infra_redispatch_eligible"] is False

        err500 = _invoke_notify(104)
        assert err500["platform_smoke_classification"] == "UNKNOWN"
        assert err500["infra_redispatch_eligible"] is False
    finally:
        server.shutdown()
        server.server_close()
