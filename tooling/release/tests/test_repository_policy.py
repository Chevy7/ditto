"""Executable repository delivery, single-package, pnpm, and security policy tests."""

from __future__ import annotations

import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import zipfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import yaml

from tooling.ci.ci import DEEP_JOBS
from tooling.dev.toolchain import uv_requirement_satisfied
from tooling.release import artifact_gate

ROOT = Path(__file__).resolve().parents[3]
WORKFLOWS, LOCAL_ACTIONS = ROOT / ".github/workflows", ROOT / ".github/actions"
PINNED_ACTION = re.compile(r"^[^@\s]+@[0-9a-f]{40}$")
_GL_FP = re.compile(
    r"^(?:(?P<sha>[0-9a-f]{40}):)?(?P<path>.+):(?P<rule>[a-z0-9-]+):(?P<line>[1-9][0-9]*)$"
)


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


_FREEZE_STUB = (
    "import json as _j,os as _o,time as _t,urllib.error,urllib.request\n"
    "_t.sleep=lambda _s:None;_S=_j.loads(_o.environ['STUB_STATES']);_V=None\n"
    "class _R:\n"
    " def __init__(s,c,p):s.status,s._p=c,_j.dumps(p).encode()\n"
    " def read(s):return s._p\n def __enter__(s):return s\n"
    " def __exit__(s,*a):return False\n"
    "def _seq(x):return isinstance(x,list) and x and isinstance(x[0],list)\n"
    "def _pop(k):\n e=_S.get(k)\n"
    " return (e.pop(0) if len(e)>1 else e[0]) if _seq(e) else e\n"
    "def _err(u,c):return urllib.error.HTTPError(u,c,'stub',{},None)\n"
    "def _op(req):\n global _V\n"
    " if '/compare/' in req.full_url:\n"
    "  e=_pop('GET /compare/'+req.full_url.split('/compare/',1)[1])\n"
    "  c,p=e if e else (404,{})\n"
    "  if c>=400:raise _err(req.full_url,c)\n  return _R(c,p)\n"
    " k=req.get_method()+' '+(req.full_url.split('/variables')[-1] or '/variables')\n"
    " e=_pop(k); gk='GET /DEEP_LAYER_MERGE_FREEZE'\n"
    " if e is None and k==gk and _V is not None:return _R(200,{'value':_V})\n"
    " c,p=e if e else (404,{})\n if c>=400:raise _err(req.full_url,c)\n"
    " if req.get_method() in ('POST','PATCH') and req.data:\n"
    "  _V=_j.loads(req.data.decode()).get('value')\n"
    "  if gk in _S and not _seq(_S.get(gk)):_S[gk]=[200,{'value':_V}]\n"
    " return _R(c,p)\n"
    "urllib.request.urlopen=_op\n"
)


def _run_freeze(
    needs: dict[str, str],
    dres: str,
    stubs: dict[str, Any],
    *,
    sel: list[str] | None = None,
    rid: str = "10",
    sha: str = "s" * 8,
) -> tuple[int, str]:
    sc = _wf("deep-ci.yml")["jobs"]["freeze-manager"]["steps"][0]["run"]
    body = sc.split("<<'PY'\n", 1)[1].rsplit("\n          PY", 1)[0]
    rn = {
        "repository-policy": {"result": "success"},
        **{k: {"result": v} for k, v in needs.items()},
    }
    s = (
        sel
        if sel is not None
        else sorted(
            k for k, v in rn.items() if k in DEEP_JOBS and v["result"] != "skipped"
        )
    )
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "fm.py"
        p.write_text(_FREEZE_STUB + body, "utf-8")
        base = {k: v for k, v in os.environ.items() if k != "GH_TOKEN"}
        env = {
            **base,
            "GH_TOKEN": "stub",
            "GITHUB_REPOSITORY": "o/r",
            "GITHUB_SERVER_URL": "https://example.invalid",
            "GITHUB_RUN_ID": rid,
            "GITHUB_SHA": sha,
            "STUB_STATES": json.dumps(stubs),
            "DEEP_RESULT": dres,
            "DEEP_JOBS": json.dumps(s),
            "ALL_DEEP_JOBS": json.dumps(sorted(DEEP_JOBS)),
            "NEEDS_JSON": json.dumps(rn),
        }
        r = subprocess.run(  # noqa: S603
            [sys.executable, str(p)],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
    return r.returncode, r.stdout + r.stderr


def _validate_gitleaksignore(fps: Sequence[str], *, root: Path) -> list[str]:
    viols: list[str] = ["duplicate"] if len(set(fps)) != len(fps) else []
    sp = _git(root, "rev-parse", "--is-shallow-repository")
    if sp.returncode != 0:
        return [*viols, "shallow check failed"]
    reach: set[str] | None = None
    if sp.stdout.decode(errors="replace").strip() == "false":
        rp = _git(root, "rev-list", "--all")
        if rp.returncode != 0:
            return [*viols, "rev-list failed"]
        reach = set(rp.stdout.decode(errors="replace").splitlines())
    cache: dict[tuple[str, str], int | None] = {}
    for entry in fps:
        if (m := _GL_FP.fullmatch(entry)) is None:
            viols.append(f"invalid: {entry}")
            continue
        sha, rel, ln = m.group("sha"), m.group("path"), int(m.group("line"))
        if sha is None:
            t = root / rel
            if not t.is_file() or not 1 <= ln <= len(t.read_bytes().splitlines()):
                viols.append(f"tree: {entry}")
        elif reach is not None:
            if sha not in reach:
                viols.append(f"unreach: {entry}")
                continue
            if (sha, rel) not in cache:
                sh = _git(root, "show", f"{sha}:{rel}")
                cache[(sha, rel)] = (
                    len(sh.stdout.splitlines()) if sh.returncode == 0 else None
                )
            bl = cache[(sha, rel)]
            if bl is None or not 1 <= ln <= bl:
                viols.append(f"commit: {entry}")
    return viols


def _assert_ci_quick_and_deep_hygiene(
    jobs: dict[str, Any], djobs: dict[str, Any]
) -> None:
    assert jobs["security-quick"]["permissions"] == {"contents": "read"}
    assert "upload-artifact" not in json.dumps(jobs["web-build"]["steps"])
    wq_co = next(
        s
        for s in jobs["web-quality"]["steps"]
        if str(s.get("uses", "")).startswith("actions/checkout@")
    )
    assert (
        wq_co["with"]["fetch-depth"]
        == "${{ github.event_name == 'pull_request' && 0 || 1 }}"
    )
    dh = next(
        s["run"]
        for s in jobs["repository-policy"]["steps"]
        if s.get("name") == "Diff hygiene"
    )
    assert 'git diff --check "$base" "$GITHUB_SHA"' in dh
    assert not any(
        s.get("run") == "task web-build" for s in djobs["system-e2e"]["steps"]
    )
    assert "backend-capacity" not in djobs
    assert "pytest -m capacity" in json.dumps(djobs["system-e2e"]["steps"])
    assert "--buildx-cache-read-only" in json.dumps(djobs["container-smoke"]["steps"])


def test_ci_deep_ci_structure_sharding_coverage_pit_and_platform_smoke() -> None:
    ci, deep, tasks = _wf("ci.yml"), _wf("deep-ci.yml"), _tasks()
    assert {"pull_request", "push", "merge_group"} <= set(ci["on"])
    assert "schedule" not in ci["on"]
    assert {"pull_request", "push", "schedule", "workflow_dispatch"} <= set(deep["on"])

    jobs, djobs = ci["jobs"], deep["jobs"]
    assert set(jobs["ci-gate"]["needs"]) == set(jobs) - {"ci-gate"}
    assert jobs["ci-gate"]["if"] == "${{ always() }}"
    assert set(djobs["deep-gate"]["needs"]) == set(djobs) - {
        "deep-gate",
        "freeze-manager",
    }
    assert djobs["deep-web-build"]["needs"] == "repository-policy"
    rp_s = json.dumps(djobs["repository-policy"]["steps"])
    assert ("tested-commit-deep-" in rp_s, "DEEP_EVIDENCE" in rp_s) == (True, True)
    skip_j = {"deep-gate", "freeze-manager", "repository-policy", "deep-web-build"}
    for n, j in djobs.items():
        if n not in skip_j:
            ns = {j["needs"]} if isinstance(j["needs"], str) else set(j["needs"])
            assert "repository-policy" in ns
            if n in {"system-e2e", "container-smoke"}:
                assert "deep-web-build" in ns

    fc = next(
        s["run"]
        for s in jobs["ci-gate"]["steps"]
        if "Merge freeze" in str(s.get("name", ""))
    )
    assert ("DEEP_LAYER_MERGE_FREEZE" in fc, "::warning::" in fc) == (True, False)
    assert ("--connect-timeout 10" in fc, "--max-time 20" in fc) == (True, True)
    assert jobs["ci-gate"]["timeout-minutes"] == 5
    assert "exit 1" in fc.split("403)", 1)[1].split(";;", 1)[0]
    _assert_ci_quick_and_deep_hygiene(jobs, djobs)

    assert jobs["backend-shards"]["strategy"]["matrix"]["index"] == [0, 1, 2, 3, 4, 5]
    be_s = json.dumps(jobs["backend-tests"]["steps"])
    be_req = (
        "--count 6",
        "tooling.quality.coverage_gate",
        "required_suite_evidence",
        "--pit-marker",
        "test_openapi_conformance.py",
        "task test -- --snapshot",
        "markers.json",
    )
    assert all(f in be_s for f in be_req)
    assert ("backend-capacity-" in be_s, "slow_test_gate" in be_s) == (False, False)
    assert "--dump-to" in json.dumps(jobs["marker-dump"]["steps"])
    bt = {s.get("run") for s in jobs["backend-types"]["steps"]}
    assert {"task fmt-check", "task lint", "task type -- --all --clean"} <= bt
    assert "task harness-check" in json.dumps(jobs["architecture-harness"]["steps"])
    assert "tooling-test" in _deps(tasks["harness-check"])
    assert "tooling/release/tests" in _cmd(tasks["tooling-test"])
    ac_s = json.dumps(jobs["api-contract"]["steps"])
    assert ("task contract-static" in ac_s, "task contract-conformance" in ac_s) == (
        True,
        True,
    )
    assert "tooling.release.compatibility_policy" in _cmd(
        tasks["cohort-compatibility-check"]
    )
    assert "cohort-compatibility-check" in _deps(tasks["check-contract"])
    web_s = json.dumps(jobs["web-quality"]["steps"])
    assert ("tooling.quality.coverage_gate" in web_s, "task web-quality" in web_s) == (
        True,
        True,
    )
    plat = djobs["platform-smoke"]
    plat_s = json.dumps(plat["steps"])
    assert (plat["runs-on"], "windows" in json.dumps(plat).lower()) == (
        "macos-15",
        False,
    )
    assert all(
        x in plat_s
        for x in (
            "task platform-native-test",
            "task platform-backend-unit",
            "task platform-api-smoke",
            "devDependencies['@playwright/test']",
        )
    )
    assert not any(x in plat_s for x in ("task check-web", "task check-backend"))
    assert "tooling.dev.platform_smoke" in _cmd(tasks["platform-api-smoke"])


def test_merge_freeze_state_machine_ordering_and_403_fail_closed() -> None:
    def _v(lanes: str, rid: int = 5, sha: str = "ssssssss") -> dict[str, str]:
        u = f"https://example.invalid/o/r/actions/runs/{rid}"
        return {"value": f"deep layer red on main; lanes={lanes}; run={u}; sha={sha}"}

    g, p, d = (f"{m} /DEEP_LAYER_MERGE_FREEZE" for m in ("GET", "PATCH", "DELETE"))
    nw, cl = (
        _v("security-full", 20, "mmmm2222"),
        _v("container-smoke,system-e2e", 21, "mmmm2222"),
    )
    mg = _v("container-smoke,security-full,system-e2e", 21, "mmmm2222")
    cs, bc, ps, se = "container-smoke", "security-full", "platform-smoke", "system-e2e"
    ok, fl, sk, pv = "success", "failure", "skipped", {"POST /variables": [201, {}]}
    cb, ca = "GET /compare/mmmm2222...mmmm1111", "GET /compare/mmmm2222...mmmm3333"
    m1, m3 = {"rid": "21", "sha": "mmmm1111"}, {"rid": "22", "sha": "mmmm3333"}
    rows: list[tuple[dict[str, str], str, dict[str, Any], int, str, dict[str, Any]]] = [
        ({ps: ok, cs: fl, se: sk}, fl, pv, 0, f"created|lanes={cs};", {}),
        (
            {bc: fl, cs: sk},
            fl,
            {g: [200, _v(cs)], p: [204, {}]},
            0,
            f"lanes={cs},{bc};",
            {},
        ),
        (
            {"deep-web-build": fl, se: sk, cs: sk},
            fl,
            pv,
            0,
            f"lanes={cs},deep-web-build,{se};",
            {"sel": [cs, se]},
        ),
        ({"repository-policy": fl}, fl, pv, 0, "lanes=repository-policy;", {"sel": []}),
        ({ps: ok, cs: sk}, ok, {g: [200, _v(cs)]}, 0, "kept", {}),
        ({cs: ok}, ok, {g: [200, _v(cs)], d: [204, {}]}, 0, "cleared", {}),
        ({cs: ok}, ok, {g: [200, _v(cs)], d: [500, {}]}, 1, "delete failed", {}),
        ({cs: fl}, fl, {g: [403, {}]}, 1, "403, fail-closed", {}),
        ({bc: ok}, ok, {g: [200, nw]}, 0, "kept", {"rid": "15", "sha": "mmmm1111"}),
        (
            {bc: ok},
            ok,
            {g: [200, nw], cb: [200, {"status": "behind"}]},
            0,
            "kept|not ahead",
            m1,
        ),
        (
            {bc: ok},
            ok,
            {g: [200, nw], ca: [200, {"status": "ahead"}], d: [204, {}]},
            0,
            "cleared",
            m3,
        ),
        (
            {bc: fl},
            fl,
            {g: [[200, nw], [200, cl], [200, cl], [200, mg]], p: [204, {}]},
            0,
            "clobbered",
            m3,
        ),
        (
            {bc: ok},
            ok,
            {g: [200, {"value": "manual freeze"}]},
            0,
            "kept|without lanes=",
            {"rid": "99", "sha": "mmmm9999"},
        ),
    ]
    for needs, dres, stubs, ec, frags, kw in rows:
        c, o = _run_freeze(needs, dres, stubs, **kw)
        assert c == ec, (frags, o)
        assert all(f in o for f in frags.split("|")), (frags, o)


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
    langs = set(sec["jobs"]["codeql"]["strategy"]["matrix"]["language"])
    assert langs == {"python", "javascript-typescript", "actions"}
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
    fps = [
        ln.strip()
        for ln in (ROOT / ".gitleaksignore").read_text("utf-8").splitlines()
        if ln.strip() and not ln.lstrip().startswith("#")
    ]
    assert fps
    assert _validate_gitleaksignore(fps, root=ROOT) == []
    assert "commits =" not in (ROOT / ".gitleaks.toml").read_text("utf-8")
    assert {"state/", ".zcode/"} <= {
        ln.strip()
        for ln in (ROOT / ".dockerignore").read_text("utf-8").splitlines()
        if ln.strip()
    }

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
        _validate_gitleaksignore([f"{s0}:s.txt:rule:2", "s.txt:rule:1"], root=repo)
        == []
    )
    bad_fps = [
        f"{'0' * 40}:s.txt:r:1",
        f"{s0}:x.txt:r:1",
        f"{s0}:s.txt:r:9",
        "x.txt:r:1",
        "s.txt:r:9",
    ]
    assert len(_validate_gitleaksignore(bad_fps, root=repo)) == 5

    _go(repo, "checkout", "-b", "pr")
    _gc(repo, "c1.txt", "c1\n", "c1")
    _go(repo, "checkout", "main")
    m1 = _gc(repo, "m1.txt", "m1\n", "m1")
    _go(repo, "checkout", "pr")
    _go(repo, "merge", "--no-ff", "main", "-m", "merge")
    c2 = _go(repo, "rev-parse", "HEAD")
    _go(repo, "update-ref", "refs/pull/42/head", c2)
    _go(repo, "checkout", "-b", "pm", m1)
    _go(repo, "merge", "--no-ff", "pr", "-m", "syn")
    _go(repo, "update-ref", "refs/pull/42/merge", _go(repo, "rev-parse", "HEAD"))
    cl = tmp_path / "cl"
    cl.mkdir()
    for a in (
        ("init",),
        ("remote", "add", "origin", str(repo)),
        (
            "fetch",
            "--no-tags",
            "--depth=2",
            "origin",
            "+refs/pull/42/merge:refs/remotes/pull/42/merge",
        ),
        ("checkout", "--force", "refs/remotes/pull/42/merge"),
    ):
        _go(cl, *a)
    prep = (
        sq["jobs"]["gitleaks"]["steps"][1]["run"].split("docker run --rm", 1)[0]
        + '\necho "LOG_OPTS=$log_opts"\n'
    )
    bash = shutil.which("bash")
    assert bash is not None
    env = {
        **os.environ,
        "EVENT_NAME": "pull_request",
        "FULL_HISTORY": "false",
        "BASE_SHA": m1,
        "HEAD_SHA": c2,
        "PR_NUMBER": "42",
        "PR_COMMITS": "2",
        "GH_TOKEN": "stub",
    }
    r = subprocess.run(  # noqa: S603
        [bash, "-euo", "pipefail", "-c", prep],
        cwd=cl,
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert r.returncode == 0, r.stderr
    assert f"LOG_OPTS={m1}..{c2}" in r.stdout


def test_release_attestation_provenance_jq_and_expose_gha_cache(tmp_path: Path) -> None:
    rel = _wf("release.yml")
    build, pub_img, pub = (
        rel["jobs"]["build"],
        rel["jobs"]["publish-image"],
        rel["jobs"]["publish"],
    )
    assert build["permissions"] == {"actions": "read", "contents": "read"}
    assert pub_img["permissions"] == {
        "actions": "read",
        "attestations": "write",
        "contents": "read",
        "id-token": "write",
        "packages": "write",
    }
    assert pub["permissions"] == {
        "actions": "read",
        "attestations": "write",
        "contents": "write",
        "id-token": "write",
    }
    assert not any(
        str(s.get("uses", "")).startswith("actions/checkout@") for s in pub["steps"]
    )
    rtxt = (WORKFLOWS / "release.yml").read_text("utf-8")
    req = (
        "actions/attest-build-provenance@",
        "dist/ditto-image.tar",
        "dist/ditto-web.tar",
        "dist/SHA256SUMS",
        "gh release create",
        "--generate-notes",
        "linux/amd64,linux/arm64",
        "ghcr.io",
        "--buildx-cache-scope ditto-ci",
        "tooling.release.artifact_gate",
    )
    assert all(f in rtxt for f in req)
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
    r = subprocess.run(  # noqa: S603
        [jq_bin, "--raw-output", "--arg", "sha", sha, "--argjson", "events", evj, jq_f],
        input=tie,
        capture_output=True,
        text=True,
        check=True,
    )
    assert r.stdout.strip() == ""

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
    nr = subprocess.run(  # noqa: S603
        [node, str(act_d / ay["runs"]["main"])],
        capture_output=True,
        text=True,
        check=True,
        env=env,
    )
    assert "::add-mask::sec-tok" in nr.stdout
    et = env_f.read_text("utf-8")
    assert ("ACTIONS_CACHE_URL<<" in et, "no-leak" in et) == (True, False)


def test_single_package_wheel_dockerfile_compose_codeowners_and_renovate(
    tmp_path: Path,
) -> None:
    pyp = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))
    vers = {
        pyp["project"]["version"],
        *(
            json.loads((ROOT / f).read_text("utf-8"))["version"]
            for f in ("package.json", "apps/web/package.json")
        ),
    }
    assert len(vers) == 1
    assert any(d.startswith("hatchling") for d in pyp["dependency-groups"]["build"])
    assert (
        pyp["project"]["name"],
        pyp["project"]["requires-python"],
        pyp["build-system"]["build-backend"],
    ) == ("ditto", ">=3.13,<3.14", "hatchling.build")
    assert not list(ROOT.glob("packages/*/pyproject.toml"))
    assert not (ROOT / "apps/backend/pyproject.toml").exists()

    df = (ROOT / "deploy/docker/Dockerfile").read_text("utf-8")
    assert all(
        re.search(r"@sha256:[0-9a-f]{64}", ln)
        for ln in df.splitlines()
        if ln.startswith("FROM ")
    )
    assert all(
        s in df
        for s in (
            "--no-install-project",
            "--only-group build",
            "uv build --wheel --offline --no-build-isolation",
            "uv pip install --offline --no-deps",
            "rm -rf /tmp/dist /opt/build-venv",
        )
    )
    assert ("--no-install-workspace" in df, "TUSHARE_TOKEN" in df) == (False, False)
    assert re.search(r"^USER (?!root|0(?:\D|$))", df, re.MULTILINE)
    uv_m = re.search(
        r"^FROM\s+ghcr\.io/astral-sh/uv:(?P<v>\d+\.\d+\.\d+)@sha256:[0-9a-f]{64}",
        df,
        re.MULTILINE,
    )
    assert uv_m is not None
    assert uv_requirement_satisfied(
        uv_m.group("v"), pyp["tool"]["uv"]["required-version"]
    )

    uv, wdir = shutil.which("uv"), tmp_path / "wheels"
    assert uv is not None
    b_s = "build --wheel --offline --no-build-isolation --out-dir"
    subprocess.run(  # noqa: S603
        [uv, *b_s.split(), str(wdir)],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    wheels = sorted(wdir.glob("*.whl"))
    assert len(wheels) == 1
    assert wheels[0].name.startswith("ditto-")
    with zipfile.ZipFile(wheels[0]) as zf:
        names = set(zf.namelist())
    p_s = (
        "analysis application apps backtest data execution "
        "features kernel platform portfolio risk strategy"
    )
    assert all(f"ditto_{p}/py.typed" in names for p in p_s.split())
    assert {"ditto_data/scripts/schema.sql", "ditto_data/state/schema_v2.sql"} <= names
    tdir = ROOT / "apps/backend/src/ditto_apps/registry/infra/notification_templates"
    j2 = {
        p.relative_to(ROOT / "apps/backend/src").as_posix() for p in tdir.glob("*.j2")
    }
    assert len(j2) >= 10
    assert j2 <= names

    for cp in sorted((ROOT / "deploy").rglob("docker-compose.yml")):
        raw = cp.read_text("utf-8")
        assert "/bin/sh" not in raw
        for ln in raw.splitlines():
            s = ln.strip()
            if s.startswith("image:") and not s.removeprefix(
                "image:"
            ).strip().startswith("${DITTO_IMAGE:"):
                assert re.search(r"@sha256:[0-9a-f]{64}$", s)

    assert "@Chevy7" in (ROOT / ".github/CODEOWNERS").read_text("utf-8")
    assert not (ROOT / ".github/dependabot.yml").exists()
    ren = json.loads((ROOT / ".github/renovate.json").read_text("utf-8"))
    assert (ren["automerge"], ren.get("pre-commit")) == (False, {"enabled": True})
    mgr = next(
        m for m in ren["customManagers"] if m.get("datasourceTemplate") == "docker"
    )
    matched: set[str] = set()
    for pat in mgr["matchStrings"]:
        rx = re.compile(re.sub(r"\(\?<([A-Za-z_]\w*)>", r"(?P<\1>", pat))
        for rel_p in (
            ".github/workflows/security.yml",
            ".github/workflows/security-quick.yml",
            "tooling/release/artifact_gate.py",
        ):
            for m in rx.finditer((ROOT / rel_p).read_text("utf-8")):
                assert re.fullmatch(r"sha256:[0-9a-f]{64}", m.group("currentDigest"))
                matched.add(m.group("depName"))
    exp_s = (
        "ghcr.io/gitleaks/gitleaks ghcr.io/google/osv-scanner "
        "docker.io/lycheeverse/lychee ghcr.io/aquasecurity/trivy ghcr.io/anchore/syft"
    )
    assert matched == set(exp_s.split())


def test_mise_launchd_and_release_docker_build_args() -> None:
    pyp = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))
    mise = tomllib.loads((ROOT / "mise.toml").read_text("utf-8"))["tools"]
    pkg = json.loads((ROOT / "package.json").read_text("utf-8"))
    assert mise["python"] == (ROOT / ".python-version").read_text("utf-8").strip()
    assert mise["node"] == (ROOT / ".node-version").read_text("utf-8").strip()
    assert mise["task"] == (ROOT / ".task-version").read_text("utf-8").strip()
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
    assert pl["ProgramArguments"][1:8] == [
        "serve",
        "--host",
        "127.0.0.1",
        "--port",
        "8000",
        "--workers",
        "1",
    ]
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
