"""Executable repository delivery, single-package, pnpm, and security policy tests."""

from __future__ import annotations

import json
import os
import plistlib
import re
import shutil
import subprocess
import tomllib
import zipfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
import yaml

from tooling.ci.gitleaksignore import validate_gitleaksignore
from tooling.dev.system_tests import SYSTEM_E2E_GROUPS, validate_system_e2e_groups
from tooling.dev.toolchain import uv_requirement_satisfied
from tooling.release import artifact_gate

ROOT = Path(__file__).resolve().parents[3]
WORKFLOWS, LOCAL_ACTIONS = ROOT / ".github/workflows", ROOT / ".github/actions"
PINNED_ACTION = re.compile(r"^[^@\s]+@[0-9a-f]{40}$")


def _wf(name: str) -> dict[str, Any]:
    d = yaml.safe_load((WORKFLOWS / name).read_text("utf-8"))
    if True in d and "on" not in d:
        d["on"] = d.pop(True)
    return d


def _tasks() -> dict[str, Any]:
    return yaml.safe_load((ROOT / "Taskfile.yml").read_text("utf-8"))["tasks"]


def _deps(task: dict[str, Any]) -> set[str]:
    return {c["task"] for c in task["cmds"] if isinstance(c, dict)}


def _cmd(task: dict[str, Any]) -> str:
    return " && ".join(c for c in task["cmds"] if isinstance(c, str))


def _run_text(
    cmd: Sequence[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    check: bool = True,
    inp: str | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        cmd, cwd=cwd, env=env, input=inp, capture_output=True, text=True, check=check
    )


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    git = shutil.which("git")
    assert git is not None
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    return subprocess.run(  # noqa: S603
        [git, *args], cwd=cwd, env=env, capture_output=True, check=False
    )


def _go(cwd: Path, *args: str) -> str:
    p = _git(cwd, *args)
    assert p.returncode == 0, p.stderr.decode("utf-8", errors="replace")
    return p.stdout.decode("utf-8", errors="replace").strip()


def _gc(repo: Path, rel: str, text: str, msg: str) -> str:
    (repo / rel).write_text(text, "utf-8")
    _go(repo, "add", ".")
    _go(repo, "commit", "-qm", msg)
    return _go(repo, "rev-parse", "HEAD")


def _assert_ci_quick_and_deep_hygiene(
    jobs: dict[str, Any], djobs: dict[str, Any]
) -> None:
    assert jobs["security-quick"]["permissions"] == {"contents": "read"}
    assert "upload-artifact" not in str(jobs["web-build"]["steps"])
    assert jobs["web-quality"]["steps"][0]["with"]["fetch-depth"] == 0
    rp_steps_list = jobs["repository-policy"]["steps"]
    rp_steps = str(rp_steps_list)
    assert rp_steps_list[0]["with"]["fetch-depth"] == 0
    assert rp_steps_list[-1]["name"] == "Upload tested commit evidence"
    assert rp_steps_list[-1]["with"].get("overwrite") is True
    assert "tooling.ci.gitleaksignore --require-full-history" in rp_steps
    assert 'git diff --check "$base" "$GITHUB_SHA"' in rp_steps
    e2e_s = str(djobs["system-e2e"]["steps"])
    assert ("task web-build" in e2e_s, "backend-capacity" in djobs) == (False, True)
    assert "pytest -m capacity" not in e2e_s
    assert "tooling.ci.playwright_linux_deps" in e2e_s
    assert "~/.local/share/fonts/ditto-playwright" in e2e_s
    assert "steps.pw-ver.outputs.os_key" in e2e_s
    assert "steps.pw-ver.outputs.version" in e2e_s
    validate_system_e2e_groups()
    assert djobs["system-e2e"]["strategy"]["matrix"]["group"] == [
        g.name for g in SYSTEM_E2E_GROUPS
    ]
    assert "--group" in e2e_s
    e2e_att = "${{ matrix.group }}-${{ github.run_id }}-a${{ github.run_attempt }}"
    assert f"system-e2e-manifest-{e2e_att}" in e2e_s
    assert f"system-e2e-manifest-debug-{e2e_att}" in e2e_s
    assert "if-no-files-found" in e2e_s
    sev = djobs["system-e2e-verify"]
    assert set(sev["needs"]) >= {"repository-policy", "system-e2e"}
    sev_dl = next(
        s
        for s in sev["steps"]
        if str(s.get("uses", "")).startswith("actions/download-artifact@")
    )
    assert sev_dl["with"].get("merge-multiple") is False
    assert "tooling.ci.system_e2e_groups verify" in str(sev["steps"])
    assert "--attempts-dir" in str(sev["steps"])
    cap_s = str(djobs["backend-capacity"]["steps"])
    assert "pytest -m capacity" in cap_s
    assert "tooling.quality.required_suite_evidence" in cap_s
    assert "--marker capacity" in cap_s
    assert "needs-backend-capacity" not in str(djobs["repository-policy"])
    cs_s = str(djobs["container-smoke"]["steps"])
    assert all(
        f in cs_s for f in ("--buildx-cache-read-only", "refs/heads/main", '"push"')
    )


def test_ci_and_deep_ci_gate_wiring_and_job_dependencies() -> None:
    ci, deep = _wf("ci.yml"), _wf("deep-ci.yml")
    assert {"pull_request", "push", "merge_group"} <= set(ci["on"])
    assert "schedule" not in ci["on"]
    assert {"pull_request", "push", "schedule", "workflow_dispatch"} <= set(deep["on"])

    jobs, djobs = ci["jobs"], deep["jobs"]
    assert set(jobs["ci-gate"]["needs"]) == set(jobs) - {"ci-gate"}
    assert jobs["ci-gate"]["if"] == "${{ always() }}"
    assert jobs["ci-gate"]["name"] == "CI gate"
    assert jobs["ci-gate"]["permissions"] == {}
    assert jobs["ci-gate"]["timeout-minutes"] == 5
    assert "freeze-manager" not in djobs
    assert set(djobs["deep-gate"]["needs"]) == set(djobs) - {"deep-gate"}
    assert djobs["deep-gate"]["name"] == "Deep CI gate"
    assert djobs["deep-gate"]["permissions"] == {}
    assert djobs["deep-web-build"]["needs"] == "repository-policy"
    rp_s = json.dumps(djobs["repository-policy"]["steps"])
    assert ("tested-commit-deep-" in rp_s, "DEEP_EVIDENCE" in rp_s) == (True, True)
    skip_j = {"deep-gate", "repository-policy", "deep-web-build"}
    for n, j in djobs.items():
        if n not in skip_j:
            ns = {j["needs"]} if isinstance(j["needs"], str) else set(j["needs"])
            assert "repository-policy" in ns
            if n in {"system-e2e", "container-smoke"}:
                assert "deep-web-build" in ns
    _assert_ci_quick_and_deep_hygiene(jobs, djobs)
    for wf_name in ("ci.yml", "deep-ci.yml", "security.yml", "platform-macos.yml"):
        for jname, job in _wf(wf_name)["jobs"].items():
            for step in job.get("steps", ()):
                if str(step.get("uses", "")).startswith("actions/upload-artifact@"):
                    w = step.get("with", {})
                    aname = str(w.get("name", ""))
                    rerun_safe = (
                        "${{ github.run_attempt }}" in aname
                        or w.get("overwrite") is True
                    )
                    assert rerun_safe, f"{wf_name}:{jname}:{aname} is not rerun-safe"


def test_ci_backend_sharding_coverage_contract_and_web_gates() -> None:
    jobs, tasks = _wf("ci.yml")["jobs"], _tasks()
    assert jobs["backend-shards"]["strategy"]["matrix"]["index"] == [0, 1, 2, 3, 4, 5]
    be_s = str(jobs["backend-tests"]["steps"])
    be_req = (
        "--count 6|--attempts-dir|tooling.quality.coverage_gate|"
        "required_suite_evidence|--pit-marker|--contract-conformance|"
        "junit-snapshot.xml|--marker snapshot|markers.json"
    )
    assert all(f in be_s for f in be_req.split("|"))
    assert "test_openapi_conformance.py" not in be_s
    be_dl = next(
        s
        for s in jobs["backend-tests"]["steps"]
        if str(s.get("uses", "")).startswith("actions/download-artifact@")
    )
    assert be_dl["with"].get("merge-multiple") is False
    bs_upload = next(
        s
        for s in jobs["backend-shards"]["steps"]
        if str(s.get("uses", "")).startswith("actions/upload-artifact@")
    )
    assert bs_upload.get("if") == "${{ success() }}"
    assert "-a${{ github.run_attempt }}" in bs_upload["with"]["name"]
    assert "task test -- --snapshot" not in be_s
    assert ("backend-capacity-" in be_s, "slow_test_gate" in be_s) == (False, False)
    gs_s = str(jobs["golden-snapshot"]["steps"])
    assert all(f in gs_s for f in ("task test -- --snapshot", "junit-snapshot.xml"))
    assert set(jobs["backend-tests"]["needs"]) >= {
        "repository-policy",
        "backend-shards",
        "marker-dump",
        "golden-snapshot",
    }
    assert "--dump-to" in str(jobs["marker-dump"]["steps"])
    bt = {s.get("run") for s in jobs["backend-types"]["steps"]}
    assert {
        "task fmt-check",
        "task lint",
        "task type -- --all --clean",
    } <= bt
    assert "task harness-check" in str(jobs["architecture-harness"]["steps"])
    assert "platform-manifest-check" in _deps(tasks["harness-check"])
    assert "tooling-test" in _deps(tasks["harness-check"])
    assert "tooling/release/tests" in _cmd(tasks["tooling-test"])
    ac_s = str(jobs["api-contract"]["steps"])
    assert all(
        f in ac_s
        for f in (
            "task contract-static",
            "task contract-conformance",
            "--junitxml=",
            "tooling.quality.required_suite_evidence",
            "--junit-file",
            "--contract-conformance",
        )
    )
    assert "test_openapi_conformance.py" not in ac_s
    assert "cohort-compatibility-check" not in tasks
    assert not (ROOT / "contracts/cohorts").exists()
    assert jobs["web-shards"]["strategy"]["matrix"]["index"] == [1, 2, 3]
    ws_s = str(jobs["web-shards"]["steps"])
    assert all(
        f in ws_s
        for f in (
            "test:coverage:shard",
            "verify-web-shards.mjs record",
            "--results-file",
            "summarize-web-shard-failures.mjs",
            "web-shard-debug-",
            "--blobs-dir apps/web/.vitest-reports",
            "--manifests-dir apps/web/.vitest-manifests",
        )
    )
    ws_upload = next(
        s
        for s in jobs["web-shards"]["steps"]
        if str(s.get("uses", "")).startswith("actions/upload-artifact@")
    )
    assert ws_upload.get("if") == "${{ success() }}"
    assert "-a${{ github.run_attempt }}" in ws_upload["with"]["name"]
    assert ws_upload["with"].get("include-hidden-files") is True
    assert ws_upload["with"].get("if-no-files-found") == "error"
    assert set(jobs["web-quality"]["needs"]) >= {"repository-policy", "web-shards"}
    wq_dl = next(
        s
        for s in jobs["web-quality"]["steps"]
        if str(s.get("uses", "")).startswith("actions/download-artifact@")
    )
    assert wq_dl["with"].get("merge-multiple") is False
    web_s = str(jobs["web-quality"]["steps"])
    assert all(
        f in web_s
        for f in (
            "tooling.quality.coverage_gate",
            "verify-web-shards.mjs verify-shards",
            "--attempts-dir",
            "--blobs-dir apps/web/.vitest-reports",
            "--manifests-dir apps/web/.vitest-manifests",
            "test:coverage:merge",
            "verify-web-shards.mjs verify-coverage",
            "task web-static",
            "task web-scripts-test",
        )
    )
    assert "--shard" not in web_s


@pytest.mark.parametrize("workflow", ["deep-ci.yml", "platform-macos.yml"])
def test_deep_ci_platform_smoke_macos_only(workflow: str) -> None:
    job = _wf(workflow)["jobs"]["platform-smoke"]
    assert job["runs-on"] == "macos-15"
    assert "windows" not in json.dumps(job).lower()
    assert job["outputs"]["runner_started"] == "${{ steps.started.outputs.started }}"
    steps = job["steps"]
    started = steps[0]
    assert started["id"] == "started"
    assert started["run"] == 'echo "started=true" >> "$GITHUB_OUTPUT"'

    # A fresh runner cannot load any local action until this job checks out its SHA.
    checkouts = [s for s in steps if s.get("uses", "").startswith("actions/checkout@")]
    assert len(checkouts) == 1
    checkout = checkouts[0]
    assert PINNED_ACTION.fullmatch(checkout["uses"])
    assert checkout["with"] == {"persist-credentials": False}
    suite = next(s for s in steps if s.get("uses", "").startswith("./"))
    assert 0 < steps.index(checkout) < steps.index(suite)
    assert suite["uses"] == "./.github/actions/verify-macos-platform"
    assert suite["with"]["artifact-suffix"] == (
        "${{ github.run_id }}-a${{ github.run_attempt }}"
    )
    for step in (started, checkout, suite):
        assert "if" not in step
        assert "continue-on-error" not in step


def test_platform_macos_shared_suite_uses_caller_checkout() -> None:
    tasks = _tasks()
    action_raw = (LOCAL_ACTIONS / "verify-macos-platform/action.yml").read_text("utf-8")
    assert "actions/checkout@" not in action_raw
    assert all(
        x in action_raw
        for x in (
            "task verify-macos -- --receipt build/platform-macos/receipt.json",
            "devDependencies['@playwright/test']",
            "platform-macos-receipt-${{ inputs.artifact-suffix }}",
        )
    )
    assert not any(x in action_raw for x in ("task check-web", "task check-backend"))
    assert "libomp" not in action_raw.lower()
    assert "tooling.dev.platform_smoke" in _cmd(tasks["platform-api-smoke"])
    assert "tooling.dev.verify_macos" in _cmd(tasks["verify-macos"])
    assert "python-environment-check" in set(tasks["verify-macos"].get("deps", ()))
    assert "platform-webkit-smoke" not in tasks
    assert _wf("platform-macos.yml")["jobs"]["platform-gate"]["permissions"] == {}


def test_merge_freeze_retired_and_notify_optional_with_timeouts() -> None:
    for wf_path in sorted(WORKFLOWS.glob("*.yml")):
        raw = wf_path.read_text("utf-8")
        assert "DEEP_LAYER_MERGE_FREEZE" not in raw, wf_path.name
        assert "freeze-manager" not in raw, wf_path.name
    for wf_name in ("ci.yml", "deep-ci.yml", "release.yml", "platform-macos.yml"):
        raw = (WORKFLOWS / wf_name).read_text("utf-8")
        assert "DITTO_AGENT_PAT" not in raw, wf_name
    notify = _wf("notify.yml")
    notify_checkout = notify["jobs"]["notify"]["steps"][0]
    assert (
        notify_checkout["with"]["ref"]
        == "${{ github.event.repository.default_branch }}"
    )
    dispatch_step = next(
        s
        for s in notify["jobs"]["notify"]["steps"]
        if "dispatches" in str(s.get("run", ""))
    )
    assert dispatch_step.get("if") == "${{ env.DITTO_AGENT_PAT != '' }}"
    assert "--connect-timeout" in dispatch_step["run"]
    assert "--max-time" in dispatch_step["run"]


def test_workflows_pin_shas_read_only_and_pnpm_node24_toolchain() -> None:
    yfiles = sorted(WORKFLOWS.glob("*.yml")) + sorted(
        LOCAL_ACTIONS.glob("*/action.yml")
    )
    for p in yfiles:
        for no, ln in enumerate(p.read_text("utf-8").splitlines(), 1):
            s = ln.strip()
            if s.startswith(("uses:", "- uses:")):
                ref = s.split("uses:", 1)[1].strip().split()[0]
                assert ref.startswith("./") or PINNED_ACTION.fullmatch(ref), (
                    f"{p.name}:{no}:{ref}"
                )
    for p in sorted(WORKFLOWS.glob("*.yml")):
        wf, txt = _wf(p.name), p.read_text("utf-8")
        assert wf.get("permissions") == {"contents": "read"}
        for tr in wf.get("on", {}).values():
            if isinstance(tr, dict):
                assert ("paths" in tr, "paths-ignore" in tr) == (False, False)
        assert ("setup-bun" in txt, "oven-sh/setup-bun" in txt) == (False, False)

    assert not (LOCAL_ACTIONS / "setup-bun").exists()
    pkg = json.loads((ROOT / "package.json").read_text("utf-8"))
    assert (pkg["private"], "workspaces" in pkg) == (True, False)
    assert re.fullmatch(r"pnpm@10\.\d+\.\d+", str(pkg.get("packageManager", "")))
    ws = yaml.safe_load((ROOT / "pnpm-workspace.yaml").read_text("utf-8"))
    keys = ("packages", "onlyBuiltDependencies", "hoistPattern", "publicHoistPattern")
    assert tuple(ws[k] for k in keys) == (["apps/web"], [], [], [])
    assert (ROOT / "pnpm-lock.yaml").is_file()
    bad_l = "bun.lock bun.lockb bunfig.toml package-lock.json yarn.lock"
    assert all(not (ROOT / b).exists() for b in bad_l.split())

    st_p = LOCAL_ACTIONS / "setup-toolchain/action.yml"
    steps = yaml.safe_load(st_p.read_text("utf-8"))["runs"]["steps"]
    for pfx, cond in (
        ("pnpm/action-setup@", "${{ inputs.workspace != 'python' }}"),
        ("actions/setup-node@", "${{ inputs.workspace != 'python' }}"),
        ("astral-sh/setup-uv@", "${{ inputs.workspace != 'web' }}"),
    ):
        hit = next(s for s in steps if str(s.get("uses", "")).startswith(pfx))
        assert hit["if"] == cond
    runs = "\n".join(str(s.get("run", "")) for s in steps)
    assert "python3 tooling/dev/toolchain.py --workspace web" in runs
    assert "task pnpm-install" in runs
    tasks = _tasks()
    wsc = set(
        json.loads((ROOT / "apps/web/package.json").read_text("utf-8"))["scripts"]
    )
    assert not ({"check", "ci"} & wsc)
    assert "artifact-gate" in _deps(tasks["ci"])
    assert "web-ci" in _deps(tasks["artifact-gate"])


def test_security_gitleaksignore_liveness_and_incremental_guard(tmp_path: Path) -> None:
    sec, sq = _wf("security.yml"), _wf("security-quick.yml")
    assert sec["jobs"]["security-gate"]["timeout-minutes"] == 5
    assert sq["jobs"]["security-quick-gate"]["timeout-minutes"] == 5
    sec_inputs = sec["on"]["workflow_call"]["inputs"]
    default_langs = set(json.loads(sec_inputs["codeql-languages"]["default"]))
    assert default_langs == {"python", "javascript-typescript", "actions"}
    assert sec_inputs["use-production-config"]["default"] is False
    matrix_lang = str(sec["jobs"]["codeql"]["strategy"]["matrix"]["language"])
    assert "fromJSON(" in matrix_lang
    assert "inputs.codeql-languages" in matrix_lang
    cql_steps = sec["jobs"]["codeql"]["steps"]
    prod_init = next(
        s for s in cql_steps if s.get("name") == "Initialize CodeQL (production scope)"
    )
    full_init = next(
        s for s in cql_steps if s.get("name") == "Initialize CodeQL (full tree)"
    )
    assert prod_init["if"] == "${{ inputs.use-production-config }}"
    assert prod_init["with"]["config-file"] == "./.github/codeql/codeql-config.yml"
    assert full_init["if"] == "${{ !inputs.use-production-config }}"
    assert "config-file" not in full_init["with"]
    cql_cfg = yaml.safe_load(
        (ROOT / ".github/codeql/codeql-config.yml").read_text("utf-8")
    )
    ignored = list(cql_cfg.get("paths-ignore", ()))
    assert {"**/tests/**", "tests/**"} <= set(ignored)
    prod_samples = (
        "packages/kernel/src/ditto_kernel/identity.py",
        "apps/backend/src/ditto_apps/main.py",
        "apps/web/src/main.tsx",
        "apps/web/src/features/today/today-page.tsx",
        "tooling/ci/ci.py",
        "scripts/test.py",
        ".github/workflows/ci.yml",
    )
    for sample in prod_samples:
        p = Path(sample)
        assert not any(p.full_match(pat) for pat in ignored), sample
    sec_full_with = _wf("deep-ci.yml")["jobs"]["security-full"]["with"]
    assert (
        sec_full_with["use-production-config"]
        == "${{ github.event_name == 'pull_request' || github.event_name == 'push' }}"
    )
    assert (
        sec_full_with["codeql-languages"]
        == "${{ needs.repository-policy.outputs.codeql-languages }}"
    )
    txt = (
        (WORKFLOWS / "security.yml").read_text("utf-8")
        + (WORKFLOWS / "security-quick.yml").read_text("utf-8")
        + (ROOT / "tooling/release/artifact_gate.py").read_text("utf-8")
    ).lower()
    req_s = (
        "gitleaks|osv|trivy|spdx|security-gate|"
        "scan source --recursive|ghcr.io/gitleaks/gitleaks"
    )
    assert all(r in txt for r in req_s.split("|"))
    for b in ("continue-on-error", "command -v", "|| true", "/var/run/docker.sock"):
        assert b not in txt
    pc = yaml.safe_load((ROOT / ".pre-commit-config.yaml").read_text("utf-8"))["repos"]
    for repo in pc:
        if repo.get("repo") != "local":
            assert re.fullmatch(r"[0-9a-f]{40}", str(repo.get("rev", ""))), repo
    assert validate_gitleaksignore(ROOT, require_full_history=False) == []
    assert "commits =" not in (ROOT / ".gitleaks.toml").read_text("utf-8")
    assert {"state/", ".zcode/"} <= {
        ln.strip()
        for ln in (ROOT / ".dockerignore").read_text("utf-8").splitlines()
        if ln.strip()
    }
    web_insecure = [
        p.relative_to(ROOT).as_posix()
        for p in sorted((ROOT / "apps/web/src").rglob("*.ts*"))
        if not p.name.endswith((".test.ts", ".test.tsx"))
        and "Math.random(" in p.read_text("utf-8")
    ]
    assert web_insecure == [], f"insecure Math.random() in Web src: {web_insecure}"

    repo = tmp_path / "gl"
    repo.mkdir()
    for a in (
        ("init", "-b", "main"),
        ("config", "user.name", "T"),
        ("config", "user.email", "t@e"),
        ("config", "uploadpack.allowReachableSHA1InWant", "true"),
    ):
        _go(repo, *a)
    s0 = _gc(repo, "s.txt", "a\nb\n", "m0")
    assert (
        validate_gitleaksignore(
            repo,
            require_full_history=True,
            entries=[f"{s0}:s.txt:rule:2", "s.txt:rule:1"],
        )
        == []
    )
    bad_fps = [
        f"{'0' * 40}:s.txt:r:1",
        f"{s0}:x.txt:r:1",
        f"{s0}:s.txt:r:9",
        "x.txt:r:1",
        "s.txt:r:9",
    ]
    assert (
        len(validate_gitleaksignore(repo, require_full_history=True, entries=bad_fps))
        == 5
    )


def _run_gitleaks_prep(
    clone: Path,
    origin: Path,
    pr_number: str,
    prep_script: str,
    *,
    base_sha: str,
    head_sha: str,
    pr_commits: str,
) -> subprocess.CompletedProcess[str]:
    clone.mkdir(parents=True, exist_ok=True)
    ref_m = f"+refs/pull/{pr_number}/merge:refs/remotes/pull/{pr_number}/merge"
    for a in (
        ("init",),
        ("remote", "add", "origin", str(origin)),
        ("fetch", "--no-tags", "--depth=2", "origin", ref_m),
        ("checkout", "--force", f"refs/remotes/pull/{pr_number}/merge"),
    ):
        _go(clone, *a)
    bash = shutil.which("bash")
    assert bash is not None
    env = {
        **{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
        "EVENT_NAME": "pull_request",
        "FULL_HISTORY": "false",
        "BASE_SHA": base_sha,
        "HEAD_SHA": head_sha,
        "PR_NUMBER": pr_number,
        "PR_COMMITS": pr_commits,
        "GH_TOKEN": "stub",
    }
    return _run_text(
        [bash, "-euo", "pipefail", "-c", prep_script], cwd=clone, env=env, check=False
    )


def test_gitleaks_incremental_guard_unshallow_and_force_push_recovery(
    tmp_path: Path,
) -> None:
    """PR gitleaks guard triggers --unshallow on 25-commit drift and force-push."""
    sq = _wf("security-quick.yml")
    prep = (
        sq["jobs"]["gitleaks"]["steps"][1]["run"].split("docker run --rm", 1)[0]
        + '\necho "LOG_OPTS=$log_opts"\n'
    )
    origin = tmp_path / "origin"
    origin.mkdir()
    for a in (
        ("init", "-b", "main"),
        ("config", "user.name", "Test"),
        ("config", "user.email", "test@example.invalid"),
        ("config", "uploadpack.allowReachableSHA1InWant", "true"),
    ):
        _go(origin, *a)
    _gc(origin, "m0.txt", "m0\n", "m0")
    _go(origin, "checkout", "-b", "pr")
    c1 = _gc(origin, "c1.txt", "c1\n", "c1")

    _go(origin, "checkout", "main")
    m25 = ""
    for idx in range(1, 26):
        m25 = _gc(origin, f"m{idx}.txt", f"m{idx}\n", f"m{idx}")

    _go(origin, "checkout", "pr")
    _go(origin, "merge", "--no-ff", "main", "-m", "c2 merge main")
    c2 = _go(origin, "rev-parse", "HEAD")
    _go(origin, "update-ref", "refs/pull/42/head", c2)
    _go(origin, "checkout", "-b", "pr-merge", m25)
    _go(origin, "merge", "--no-ff", "pr", "-m", "synthetic merge")
    _go(origin, "update-ref", "refs/pull/42/merge", _go(origin, "rev-parse", "HEAD"))

    clone1 = tmp_path / "clone1"
    res1 = _run_gitleaks_prep(
        clone1, origin, "42", prep, base_sha=m25, head_sha=c2, pr_commits="2"
    )
    assert res1.returncode == 0, res1.stderr
    assert f"LOG_OPTS={m25}..{c2}" in res1.stdout
    assert set(_go(clone1, "rev-list", f"{m25}..{c2}").splitlines()) == {c1, c2}
    assert _go(clone1, "rev-list", "--max-parents=0", f"{m25}..{c2}") == ""

    # Force-push moves refs/pull/43/head to a2 after depth-2 checkout of Merge(m25, a1).
    _go(origin, "checkout", "-b", "pr-force", m25)
    a1 = _gc(origin, "a1.txt", "a1\n", "a1")
    _go(origin, "checkout", "-b", "pr-force-merge", m25)
    _go(origin, "merge", "--no-ff", "pr-force", "-m", "synthetic merge a1")
    _go(origin, "update-ref", "refs/pull/43/merge", _go(origin, "rev-parse", "HEAD"))
    _go(origin, "checkout", "-b", "pr-force-v2", m25)
    a2 = _gc(origin, "a2.txt", "a2\n", "a2 force pushed")
    _go(origin, "update-ref", "refs/pull/43/head", a2)

    clone2 = tmp_path / "clone2"
    res2 = _run_gitleaks_prep(
        clone2, origin, "43", prep, base_sha=m25, head_sha=a1, pr_commits="1"
    )
    assert res2.returncode == 0, res2.stderr
    assert set(_go(clone2, "rev-list", f"{m25}..{a1}").splitlines()) == {a1}


def test_release_publish_isolation_and_expose_gha_cache_ordering() -> None:
    rel = _wf("release.yml")
    build, plat_proof, pub_img, pub = (
        rel["jobs"][k] for k in ("build", "platform-proof", "publish-image", "publish")
    )
    assert build["permissions"] == {"actions": "read", "contents": "read"}
    assert plat_proof["permissions"] == {"actions": "read", "contents": "read"}
    assert plat_proof["uses"] == "./.github/workflows/platform-macos.yml"
    assert plat_proof["with"] == {"mode": "if-unproven"}
    assert set(pub_img["needs"]) >= {"build", "platform-proof"}
    assert set(pub["needs"]) >= {"build", "platform-proof", "publish-image"}
    base_p = {"actions": "read", "attestations": "write", "id-token": "write"}
    assert pub_img["permissions"] == {**base_p, "contents": "read", "packages": "write"}
    assert pub["permissions"] == {**base_p, "contents": "write"}
    assert "actions/checkout@" not in str(pub["steps"])
    publish_cmd_lines: list[str] = []
    for step in pub["steps"]:
        in_heredoc = False
        for ln in str(step.get("run", "")).splitlines():
            stripped = ln.strip()
            if in_heredoc:
                if stripped == "EOF":
                    in_heredoc = False
                continue
            if "<<EOF" in stripped:
                in_heredoc = True
                continue
            publish_cmd_lines.append(stripped)
    publish_cmds = "\n".join(publish_cmd_lines)
    for forbidden in ("bun ", "pnpm ", "docker ", "pixi ", "python ", "uv "):
        assert forbidden not in publish_cmds

    # build job runs --web-only (no BuildKit cache mutation); publish-image orders
    # setup-buildx < expose-gha-cache < single-build push/verify & read-only rehearsals.
    bsteps = build["steps"]
    assert not any(
        str(s.get("uses", "")).startswith("docker/setup-buildx-action@") for s in bsteps
    )
    assert not any(
        s.get("uses") == "./.github/actions/expose-gha-cache" for s in bsteps
    )
    web_idx = next(
        i
        for i, s in enumerate(bsteps)
        if s.get("name") == "Build immutable Web release artifact"
    )
    gate_idx = next(
        i
        for i, s in enumerate(bsteps)
        if "-m tooling.release.artifact_gate" in str(s.get("run", ""))
    )
    assert web_idx < gate_idx
    assert "--web-only" in str(bsteps[gate_idx]["run"])
    web_upload = next(
        s
        for s in bsteps
        if str(s.get("uses", "")).startswith("actions/upload-artifact@")
    )
    assert web_upload["with"]["name"] == "ditto-web-staging-${{ github.sha }}"


def test_release_single_build_rehearsal_and_staging_policy() -> None:
    psteps = _wf("release.yml")["jobs"]["publish-image"]["steps"]
    buildx_idx = next(
        i
        for i, s in enumerate(psteps)
        if str(s.get("uses", "")).startswith("docker/setup-buildx-action@")
    )
    pub_expose_idx = next(
        i
        for i, s in enumerate(psteps)
        if s.get("uses") == "./.github/actions/expose-gha-cache"
    )
    build_push_steps = [
        (i, s)
        for i, s in enumerate(psteps)
        if str(s.get("uses", "")).startswith("docker/build-push-action@")
    ]
    assert len(build_push_steps) == 2
    assert {s["with"]["platforms"] for _, s in build_push_steps} == {
        "linux/amd64",
        "linux/arm64",
    }
    for idx, s in build_push_steps:
        assert buildx_idx < pub_expose_idx < idx
        assert s.get("if") == "${{ github.event_name == 'push' }}"
        assert "push-by-digest=true" in str(s["with"]["outputs"])

    verify_amd64_idx = next(
        i
        for i, s in enumerate(psteps)
        if "--image-ref" in str(s.get("run", ""))
        and "--platform linux/amd64" in str(s.get("run", ""))
    )
    verify_arm64_idx = next(
        i
        for i, s in enumerate(psteps)
        if "--image-ref" in str(s.get("run", ""))
        and "--platform linux/arm64" in str(s.get("run", ""))
    )
    merge_idx = next(i for i, s in enumerate(psteps) if s.get("id") == "merge-index")
    build_amd64_idx = next(
        i for i, s in build_push_steps if s["with"]["platforms"] == "linux/amd64"
    )
    build_arm64_idx = next(
        i for i, s in build_push_steps if s["with"]["platforms"] == "linux/arm64"
    )
    assert build_amd64_idx < verify_amd64_idx < merge_idx
    assert build_arm64_idx < verify_arm64_idx < merge_idx
    assert "--readiness-timeout 120" in str(psteps[verify_arm64_idx]["run"])
    assert "--backend-sbom-name ditto-backend-amd64.spdx.json" in str(
        psteps[verify_amd64_idx]["run"]
    )
    assert "--backend-sbom-name ditto-backend-arm64.spdx.json" in str(
        psteps[verify_arm64_idx]["run"]
    )

    rehearsal_steps = [
        s
        for s in psteps
        if s.get("if") == "${{ github.event_name != 'push' }}"
        and "-m tooling.release.artifact_gate" in str(s.get("run", ""))
    ]
    assert len(rehearsal_steps) == 2
    for rs in rehearsal_steps:
        run_txt = str(rs["run"])
        assert "--buildx-cache-read-only" in run_txt
        assert "--skip-web" in run_txt
    assert any(
        "--buildx-cache-scope ditto-ci" in str(rs["run"])
        and "--platform linux/amd64" in str(rs["run"])
        for rs in rehearsal_steps
    )
    assert any(
        "--buildx-cache-scope ditto-ci-arm64" in str(rs["run"])
        and "--platform linux/arm64" in str(rs["run"])
        and "--readiness-timeout 120" in str(rs["run"])
        for rs in rehearsal_steps
    )
    rel_upload = next(
        s
        for s in psteps
        if str(s.get("uses", "")).startswith("actions/upload-artifact@")
    )
    assert rel_upload["with"]["name"] == "ditto-release-staging-${{ github.sha }}"


def test_release_publish_and_oci_attestation_verification() -> None:
    rel = _wf("release.yml")
    pub_img, pub = rel["jobs"]["publish-image"], rel["jobs"]["publish"]
    expected_subjects = (
        "dist/ditto-image.tar",
        "dist/ditto-backend-amd64.spdx.json",
        "dist/ditto-backend-arm64.spdx.json",
        "dist/ditto-web.tar",
        "dist/ditto-web.spdx.json",
        "dist/SHA256SUMS",
    )
    attest_step = next(
        s
        for s in pub["steps"]
        if str(s.get("uses", "")).startswith("actions/attest-build-provenance@")
    )
    for subject in expected_subjects:
        assert subject in str(attest_step["with"]["subject-path"])

    verify_step = next(
        s["run"]
        for s in pub["steps"]
        if s.get("name") == "Export and verify attestation bundle"
    )
    assert 'gh attestation verify "$subject"' in verify_step
    for subject in expected_subjects:
        assert subject in verify_step
    for flag in (
        "--repo",
        "--bundle dist/ditto-release.attestation.json",
        "--signer-workflow",
        "--source-digest",
        "--source-ref",
        "--deny-self-hosted-runners",
    ):
        assert flag in verify_step

    release_step = next(
        s["run"]
        for s in pub["steps"]
        if s.get("name") == "Publish long-lived release evidence"
    )
    for subject in (
        *expected_subjects,
        "dist/ditto-release.attestation.json",
    ):
        assert subject in release_step
    assert "Backend container image artifact" not in release_step

    oci_attest_digests = {
        str(s["with"]["subject-digest"])
        for s in pub_img["steps"]
        if str(s.get("uses", "")).startswith("actions/attest-build-provenance@")
        and s["with"].get("push-to-registry") is True
    }
    assert oci_attest_digests == {
        "${{ steps.merge-index.outputs.digest }}",
        "${{ steps.build-amd64.outputs.digest }}",
        "${{ steps.build-arm64.outputs.digest }}",
    }

    oci_verify_step = next(
        s
        for s in pub_img["steps"]
        if "Verify GHCR OCI attestation" in str(s.get("name", ""))
    )
    oci_verify = str(oci_verify_step["run"])
    assert 'gh attestation verify "oci://${IMAGE_NAME}@${digest}"' in oci_verify
    assert "$INDEX_DIGEST" in oci_verify
    assert "$AMD64_DIGEST" in oci_verify
    assert "$ARM64_DIGEST" in oci_verify
    for flag in (
        "--repo",
        "--signer-workflow",
        "--source-digest",
        "--source-ref",
        "--deny-self-hosted-runners",
    ):
        assert flag in oci_verify
    rtxt = (WORKFLOWS / "release.yml").read_text("utf-8")
    req = (
        "actions/attest-build-provenance@|assert_manifest_version_parity|"
        "dist/ditto-image.tar|dist/ditto-backend-amd64.spdx.json|"
        "dist/ditto-backend-arm64.spdx.json|dist/ditto-web.tar|dist/SHA256SUMS|"
        "gh release create|--generate-notes|--platform linux/amd64|"
        "--platform linux/arm64|env-lock-amd64|env-lock-arm64|"
        "docker buildx imagetools create|ghcr.io|--buildx-cache-scope ditto-ci|"
        "tooling.release.artifact_gate|--image-ref|--readiness-timeout 120"
    )
    assert all(f in rtxt for f in req.split("|"))


def test_release_provenance_jq_filter_and_expose_gha_cache_action(
    tmp_path: Path,
) -> None:
    build = _wf("release.yml")["jobs"]["build"]
    prov = next(
        s["run"]
        for s in build["steps"]
        if s.get("name") == "Verify release source provenance"
    )
    jq_bin, jq_f = (
        shutil.which("jq"),
        prov.split("jq --raw-output", 1)[1].split("'", 2)[1],
    )
    assert jq_bin is not None
    sha, ts = "a" * 40, "2026-12-11T01:00:05Z"
    tie = (
        '{"workflow_runs":['
        f'{{"id":200,"head_sha":"{sha}","head_branch":"main","event":"workflow_dispatch","created_at":"{ts}","run_started_at":null,"conclusion":null}},'
        f'{{"id":100,"head_sha":"{sha}","head_branch":"main","event":"push","created_at":"{ts}","run_started_at":"{ts}","conclusion":"success"}}'
        "]}"
    )
    evj = '["push","workflow_dispatch","schedule"]'
    jq_c = [
        jq_bin,
        "--raw-output",
        "--arg",
        "sha",
        sha,
        "--argjson",
        "events",
        evj,
        jq_f,
    ]
    assert _run_text(jq_c, inp=tie).stdout.strip() == ""

    act_d = LOCAL_ACTIONS / "expose-gha-cache"
    ay = yaml.safe_load((act_d / "action.yml").read_text("utf-8"))
    assert ay["runs"]["using"] == "node24"
    env_f, node = tmp_path / "gh_env", shutil.which("node")
    env_f.write_text("", "utf-8")
    assert node is not None
    env = {
        "PATH": os.environ.get("PATH", ""),
        "GITHUB_ENV": str(env_f),
        "ACTIONS_CACHE_URL": "https://c/",
        "ACTIONS_RUNTIME_TOKEN": "sec-tok",
        "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "no-leak",
    }
    nr = _run_text([node, str(act_d / ay["runs"]["main"])], env=env)
    assert "::add-mask::sec-tok" in nr.stdout
    et = env_f.read_text("utf-8")
    assert ("ACTIONS_CACHE_URL<<" in et, "no-leak" in et) == (True, False)


def test_single_package_manifest_and_offline_wheel_contents(tmp_path: Path) -> None:
    pyp = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))
    assert (
        artifact_gate.assert_manifest_version_parity(ROOT) == pyp["project"]["version"]
    )
    assert any(d.startswith("hatchling") for d in pyp["dependency-groups"]["build"])
    p_meta = (
        pyp["project"]["name"],
        pyp["project"]["requires-python"],
        pyp["build-system"]["build-backend"],
    )
    assert p_meta == ("ditto", ">=3.13,<3.14", "hatchling.build")
    assert not list(ROOT.glob("packages/*/pyproject.toml"))
    assert not (ROOT / "apps/backend/pyproject.toml").exists()

    uv, wdir = shutil.which("uv"), tmp_path / "wheels"
    assert uv is not None
    b_s = "build --wheel --offline --no-build-isolation --out-dir"
    _run_text([uv, *b_s.split(), str(wdir)], cwd=ROOT)
    wheels = sorted(wdir.glob("*.whl"))
    assert (len(wheels), wheels[0].name.startswith("ditto-")) == (1, True)
    with zipfile.ZipFile(wheels[0]) as zf:
        names = set(zf.namelist())
    p_s = (
        "analysis application apps backtest data execution "
        "features kernel platform portfolio risk strategy"
    )
    assert all(f"ditto_{p}/py.typed" in names for p in p_s.split())
    assert {
        "ditto_data/reference/reference_schema.sql",
        "ditto_data/catalog/catalog_schema.sql",
        "ditto_apps/registry/infra/workstation_schema.sql",
    } <= names
    assert {
        "ditto_data/reference/reference_v2_schema.sql",
        "ditto_data/reference/reference_v3_schema.sql",
        "ditto_data/catalog/catalog_v2_schema.sql",
        "ditto_apps/registry/infra/workstation_v5_schema.sql",
        "ditto_apps/registry/infra/workstation_v6_schema.sql",
        "ditto_apps/registry/infra/workstation_v7_schema.sql",
    }.isdisjoint(names)
    tdir = ROOT / "apps/backend/src/ditto_apps/registry/infra/notification_templates"
    assert not tdir.exists()
    assert not [name for name in names if name.endswith(".j2")]


def test_dockerfile_compose_digests_codeowners_and_renovate_scanners() -> None:
    pyp = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))
    df = (ROOT / "deploy/docker/Dockerfile").read_text("utf-8")
    f_lns = [ln for ln in df.splitlines() if ln.startswith("FROM ")]
    assert all(re.search(r"@sha256:[0-9a-f]{64}", ln) for ln in f_lns)
    df_req = (
        "--no-install-project|--only-group build|"
        "uv build --wheel --offline --no-build-isolation|"
        "uv pip install --offline --no-deps|rm -rf /tmp/dist /opt/build-venv"
    )
    assert all(s in df for s in df_req.split("|"))
    assert ("--no-install-workspace" in df, "TUSHARE_TOKEN" in df) == (False, False)
    assert re.search(r"^USER (?!root|0(?:\D|$))", df, re.MULTILINE)
    assert 'org.opencontainers.image.source="https://github.com/Chevy7/ditto"' in df
    uv_rx = r"^FROM\s+ghcr\.io/astral-sh/uv:(?P<v>\d+\.\d+\.\d+)@sha256:[0-9a-f]{64}"
    uv_m = re.search(uv_rx, df, re.MULTILINE)
    assert uv_m is not None
    uv_req = pyp["tool"]["uv"]["required-version"]
    assert uv_requirement_satisfied(uv_m.group("v"), uv_req)

    for cp in sorted((ROOT / "deploy").rglob("docker-compose.yml")):
        raw = cp.read_text("utf-8")
        assert "/bin/sh" not in raw
        parsed = yaml.safe_load(raw)
        for svc in parsed["services"].values():
            assert svc.get("cap_drop") == ["ALL"]
            assert svc["healthcheck"]["start_period"] == "20s"
        for ln in (
            x.strip() for x in raw.splitlines() if x.strip().startswith("image:")
        ):
            if not ln.removeprefix("image:").strip().startswith("${DITTO_IMAGE:"):
                assert re.search(r"@sha256:[0-9a-f]{64}$", ln)

    assert "@Chevy7" in (ROOT / ".github/CODEOWNERS").read_text("utf-8")
    assert not (ROOT / ".github/dependabot.yml").exists()
    ren = json.loads((ROOT / ".github/renovate.json").read_text("utf-8"))
    assert (ren["automerge"], ren.get("pre-commit")) == (False, {"enabled": True})
    mgr = next(
        m for m in ren["customManagers"] if m.get("datasourceTemplate") == "docker"
    )
    matched: set[str] = set()
    rel_ps = (
        ".github/workflows/security.yml",
        ".github/workflows/security-quick.yml",
        "tooling/release/artifact_gate.py",
    )
    for pat in mgr["matchStrings"]:
        rx = re.compile(re.sub(r"\(\?<([A-Za-z_]\w*)>", r"(?P<\1>", pat))
        for rel_p in rel_ps:
            for m in rx.finditer((ROOT / rel_p).read_text("utf-8")):
                assert re.fullmatch(r"sha256:[0-9a-f]{64}", m.group("currentDigest"))
                matched.add(m.group("depName"))
    exp_s = (
        "ghcr.io/gitleaks/gitleaks ghcr.io/google/osv-scanner "
        "docker.io/lycheeverse/lychee ghcr.io/aquasecurity/trivy ghcr.io/anchore/syft"
    )
    assert matched == set(exp_s.split())


def test_renovate_groups_mise_toolchain_manifests_and_bounds_uv() -> None:
    ren = json.loads((ROOT / ".github/renovate.json").read_text("utf-8"))
    rules: list[dict[str, Any]] = ren["packageRules"]
    major_idx = next(
        idx
        for idx, rule in enumerate(rules)
        if rule.get("matchUpdateTypes") == ["major"] and rule.get("groupName") is None
    )
    by_group = {
        rule.get("groupName"): (idx, rule)
        for idx, rule in enumerate(rules)
        if isinstance(rule.get("groupName"), str)
    }
    expected_groups = {
        "toolchain-python": (
            {"mise", "pyenv", "dockerfile"},
            {"python", "docker.io/library/python"},
        ),
        "toolchain-node": ({"mise", "nodenv"}, {"node"}),
        "toolchain-task": ({"mise", "custom.regex"}, {"task", "go-task/task"}),
        "toolchain-pnpm": ({"mise", "npm"}, {"pnpm"}),
        "toolchain-uv": (
            {"mise", "custom.regex", "dockerfile"},
            {"uv", "astral-sh/uv", "ghcr.io/astral-sh/uv"},
        ),
    }
    for group_name, (req_managers, req_pkgs) in expected_groups.items():
        assert group_name in by_group, f"missing Renovate group {group_name}"
        idx, rule = by_group[group_name]
        assert idx > major_idx, f"{group_name} must follow major ungroup rule"
        assert req_managers <= set(rule.get("matchManagers", ())), group_name
        assert req_pkgs <= set(rule.get("matchPackageNames", ())), group_name

    _, uv_rule = by_group["toolchain-uv"]
    allowed_raw = uv_rule.get("allowedVersions")
    assert allowed_raw == "/^0\\.(?:[0-9]|1[0-2])\\./"
    allowed_rx = re.compile(allowed_raw.strip("/"))
    assert allowed_rx.search("0.11.7") is not None
    assert allowed_rx.search("0.12.9") is not None
    assert allowed_rx.search("0.13.0") is None
    assert allowed_rx.search("1.0.0") is None
    docker_uv_rules = [
        rule
        for rule in rules
        if "dockerfile" in set(rule.get("matchManagers", ()))
        and "ghcr.io/astral-sh/uv" in set(rule.get("matchPackageNames", ()))
        and rule.get("versioning") == "semver"
    ]
    assert docker_uv_rules, "dockerfile ghcr.io/astral-sh/uv rule must set semver"

    uv_mgr = next(
        m for m in ren["customManagers"] if m.get("depNameTemplate") == "astral-sh/uv"
    )
    assert len(uv_mgr["matchStrings"]) == 1
    uv_pat = uv_mgr["matchStrings"][0]
    assert "<0\\.13" in uv_pat
    rx = re.compile(re.sub(r"\(\?<([A-Za-z_]\w*)>", r"(?P<\1>", uv_pat))
    pyp_text = (ROOT / "pyproject.toml").read_text("utf-8")
    hit = rx.search(pyp_text)
    assert hit is not None
    assert uv_requirement_satisfied(
        hit.group("currentValue"),
        tomllib.loads(pyp_text)["tool"]["uv"]["required-version"],
    )


def test_mise_launchd_and_release_docker_build_args() -> None:
    pyp = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))
    mise = tomllib.loads((ROOT / "mise.toml").read_text("utf-8"))["tools"]
    pkg = json.loads((ROOT / "package.json").read_text("utf-8"))
    for k, f in (
        ("python", ".python-version"),
        ("node", ".node-version"),
        ("task", ".task-version"),
    ):
        assert mise[k] == (ROOT / f).read_text("utf-8").strip()
    assert mise["pnpm"] == str(pkg["packageManager"]).removeprefix("pnpm@")
    assert uv_requirement_satisfied(mise["uv"], pyp["tool"]["uv"]["required-version"])
    pl = plistlib.loads(
        (ROOT / "deploy/macos/org.ditto.workstation.plist.template").read_bytes()
    )
    assert (pl["Label"], pl["KeepAlive"], pl["RunAtLoad"]) == (
        "org.ditto.workstation",
        True,
        True,
    )
    args_exp = ["serve", "--host", "127.0.0.1", "--port", "8100", "--workers", "1"]
    assert pl["ProgramArguments"][1:8] == args_exp
    assert pl["ProcessType"] == "Interactive"
    assert pl["SoftResourceLimits"]["NumberOfFiles"] >= 4096
    assert pl["EnvironmentVariables"]["LOG_TO_CONSOLE"] == "false"
    ci_wf = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text("utf-8"))
    wq_steps = str(ci_wf["jobs"]["web-quality"]["steps"])
    assert "git diff --exit-code -- apps/web/src/routes" in wq_steps
    assert "routes:check" in wq_steps
    web_pkg = json.loads((ROOT / "apps/web/package.json").read_text("utf-8"))
    assert str(web_pkg["devDependencies"]["@types/node"]).startswith("^24.")
    rc = artifact_gate.ReleaseCoordinates("1.2.3", "a" * 40, "v1", "b" * 64)
    bargs = artifact_gate._docker_build_arguments(
        "docker",
        image_tag="ditto-release:" + "a" * 40,
        image_id_file=Path("/tmp/i.txt"),
        release=rc,
        environment_lock_sha="e" * 64,
        buildx_cache=artifact_gate.BuildxCache("ditto-ci"),
    )
    assert f"DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH={'e' * 64}" in bargs


def test_uv_lock_has_no_cross_platform_version_splits() -> None:
    lock = tomllib.loads((ROOT / "uv.lock").read_text("utf-8"))
    required_markers = lock.get("required-markers", [])
    assert len(required_markers) == 3
    assert any("linux" in m and "x86_64" in m for m in required_markers)
    assert any("linux" in m and "aarch64" in m for m in required_markers)
    assert any("darwin" in m and "arm64" in m for m in required_markers)

    by_name: dict[str, list[str]] = {}
    for pkg in lock["package"]:
        by_name.setdefault(str(pkg["name"]), []).append(str(pkg.get("version", "")))

    splits = {name: versions for name, versions in by_name.items() if len(versions) > 1}
    assert splits == {}, (
        f"uv.lock must not split package versions across platforms: {splits!r}"
    )
