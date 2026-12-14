#!/usr/bin/env python3
"""Changed-scope and unified native-tach affected-ladder verification runner."""

from __future__ import annotations

import argparse
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import Any, NamedTuple

from tooling.agent_harness import impact_scope
from tooling.agent_harness import policy as pm
from tooling.agent_harness.lease import authorize_paths
from tooling.quality.slow_test_gate import parse_junit
from tooling.quality.test_selection import FAST_LANE_EXPR

MAX_FEEDBACK, _PYTEST_NO_TESTS, _WORKERS, _TAIL = 6_000, 5, 4, 120
_AFFECTED = frozenset({"backend", "backend-tests", "high-risk", "contract", "web"})
_EVIDENCE_LANES = frozenset({"fast", "pit", "tooling"})
_WEB_TEST = re.compile(r"\.(?:test\.tsx?|type-test\.ts)$")
_PY_S = "uv run --no-sync pytest -q -n 0 --no-cov -m"
_PY_BASE = _PY_S.split()
_WEB_CHECKS = (
    ("web-env", "task web-environment-check", ""),
    ("web-lint", "task web-lint", ""),
    ("web-type", "pnpm exec tsc -b", "apps/web"),
    ("web-product", "task web-product-check", ""),
    ("web-tokens", "task web-token-check", ""),
    ("web-arch", "task web-architecture", ""),
)


class VerificationResult(NamedTuple):
    ok: bool
    summary: str


class AffectedStep(NamedTuple):
    label: str
    command: list[str]
    lane: str = ""
    directory: str = ""


class AffectedPlan(NamedTuple):
    level: str
    steps: tuple[AffectedStep, ...]
    notes: tuple[str, ...]
    selected: tuple[str, ...]


def _git_run(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args], cwd=root, capture_output=True, text=True, check=False
    )


def sanitized_environment(root: Path | None = None) -> dict[str, str]:
    env = {
        **os.environ,
        "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring",
        "_TYPER_FORCE_DISABLE_TERMINAL": "1",
    }
    cwd = root if root is not None and root.is_dir() else Path.cwd()
    if (res := _git_run(cwd, "rev-parse", "--local-env-vars")).returncode == 0:
        for name in res.stdout.splitlines():
            env.pop(name, None)
    return env


def _web_plan(root: Path, paths: Sequence[str]) -> AffectedPlan | None:
    if any(not p.startswith("apps/web/src/") for p in paths):
        return None
    gen, rdir = root / "apps/web/src/routeTree.gen.ts", root / "apps/web/src/routes"
    fresh = (
        gen.is_file()
        and rdir.is_dir()
        and all(
            e.stat().st_mtime_ns <= gen.stat().st_mtime_ns
            for e in (rdir, *rdir.rglob("*"))
        )
    )
    if not fresh:
        msg = "apps/web/src/routeTree.gen.ts stale; run routes:generate"
        cmd = ["python3", "-c", f"import sys; sys.exit({msg!r})"]
        step = AffectedStep("route-tree-freshness", cmd)
        return AffectedPlan("web", (step,), ("stale routeTree.gen.ts",), ())
    rel = [p.removeprefix("apps/web/") for p in paths]
    if any(p.startswith("src/routes/") for p in rel):
        return None
    cmd = ["node", "scripts/related-unit-tests.mjs", "--related", *rel]
    proc = subprocess.run(
        cmd, cwd=root / "apps/web", capture_output=True, text=True, check=False
    )
    if proc.returncode != 0:
        return None
    related = [ln for ln in proc.stdout.splitlines() if _WEB_TEST.search(ln)]
    steps = [
        AffectedStep(lbl, [str(x) for x in c.split()], "", d)
        for lbl, c, d in _WEB_CHECKS
    ]
    if related:
        cmd_t = ["pnpm", "exec", "vitest", "run", *related]
        steps.append(AffectedStep("web-tests", cmd_t, "web-test", "apps/web"))
    note = f"web affected: {len(related)} file(s)"
    return AffectedPlan("web", tuple(steps), (note,), tuple(related))


def _backend_plan(
    level: str,
    paths: Sequence[str],
    *,
    root: Path,
    graph: impact_scope.ModuleGraph | None,
) -> AffectedPlan | None:
    if any(p.startswith("tests/") for p in paths):
        return None
    g = graph or impact_scope.load_module_graph(root)
    sel = impact_scope.select_affected_tests(g, paths)
    if sel.incomplete:
        return None
    t_only = level == "backend-tests" and all(
        pm.is_test(p) and p.endswith(".py") for p in paths
    )
    t_cmd = ["task", "type", "--", "--tests"] if t_only else ["task", "type-all"]
    steps = [
        AffectedStep("format", ["task", "fmt-check"]),
        AffectedStep("lint", ["task", "lint"]),
        AffectedStep("types", t_cmd),
    ]
    if not t_only:
        steps.append(AffectedStep("arch", ["task", "arch-check"]))
    if level == "contract":
        steps.append(AffectedStep("contract", ["task", "check-contract"]))
    if sel.selected:
        cmd = ["task", "test", "--", "--fast", *sel.selected]
        steps.append(AffectedStep("fast-tests", cmd, "fast"))
    if sel.pit_selected:
        cmd = [*_PY_BASE, f"pit and not ({FAST_LANE_EXPR})", *sel.pit_selected]
        steps.append(AffectedStep("pit-tests", cmd, "pit"))
    if sel.tooling_selected:
        cmd = [*_PY_BASE, f"({FAST_LANE_EXPR}) or pit", *sel.tooling_selected]
        steps.append(AffectedStep("tooling-tests", cmd, "tooling"))
    all_sel = (*sel.selected, *sel.tooling_selected)
    n_p, n_t = len(sel.pit_selected), len(sel.tooling_selected)
    notes = [f"affected: {len(all_sel)} files ({n_p} pit, {n_t} tooling)"]
    if sel.widened_trees:
        notes.append(f"widened: {', '.join(sel.widened_trees)}")
    return AffectedPlan(level, tuple(steps), tuple(notes), all_sel)


def affected_plan(
    level: str,
    paths: Sequence[str],
    *,
    root: Path,
    base: str | None = None,
    graph: impact_scope.ModuleGraph | None = None,
    worktree: Path | None = None,
) -> AffectedPlan | None:
    del base, worktree
    if level not in _AFFECTED or not paths:
        return None
    if level == "web":
        return _web_plan(root, paths)
    return _backend_plan(level, paths, root=root, graph=graph)


def verification_commands(
    level: str,
    paths: Sequence[str],
    *,
    root: Path | None = None,
    resolve_usage: bool = True,
) -> list[list[str]]:
    del resolve_usage
    ws = root if root is not None else pm.git_root(Path.cwd())
    direct = {
        "none": [],
        "docs": [],
        "skills": [["task", "harness-validate"]],
        "web": [["task", "check-web"]],
    }
    if level in direct:
        return direct[level]
    if level == "backend-tests":
        ex = [
            p
            for p in paths
            if pm.is_test(p) and p.endswith(".py") and (ws / p).is_file()
        ]
        tgts = {p for p in ex if Path(p).name.startswith("test_")} | {
            own
            for p in paths
            if pm.is_test(p) and (own := pm.test_owner(p)) and p not in ex
        }
        rf = ["uv", "run", "--no-sync", "ruff"]
        cmds = [[*rf, "format", "--check", *ex], [*rf, "check", *ex]] if ex else []
        cmds.append(["task", "type", "--", "--tests"])
        if tgts:
            pt = ["uv", "run", "--no-sync", "pytest", "-q", "--import-mode=importlib"]
            cmds.append([*pt, *sorted(tgts)])
        return cmds
    if level in {"backend", "high-risk"}:
        dirs, inc = impact_scope.plan_backend_scope(ws, paths)
        cmds = (
            [["task", "check"]]
            if inc
            else [["task", "backend-static"], ["task", "test", "--", "--fast", *dirs]]
        )
        return [*cmds, ["task", "pit"]] if level == "high-risk" else cmds
    cmds = [["task", "check"]]
    sys_lvls = {"contract", "contract-high-risk", "cross-stack"}
    if level in sys_lvls or any(p.startswith("tests/") for p in paths):
        cmds.append(["task", "test-system"])
    if level in {"contract-high-risk", "high-risk"} or "high-risk" in pm.path_classes(
        paths, root=ws
    ):
        cmds.append(["task", "pit"])
    return cmds


def _run_group(
    pool: ThreadPoolExecutor,
    root: Path,
    steps: Sequence[AffectedStep],
    env: dict[str, str],
    junits: dict[str, Path],
) -> list[tuple[AffectedStep, int, str, float]]:
    def _one(s: AffectedStep, j: Path | None) -> tuple[AffectedStep, int, str, float]:
        cmd = [*s.command, f"--junitxml={j}"] if j else list(s.command)
        cwd = root / s.directory if s.directory else root
        t0 = time.monotonic()
        r = subprocess.run(
            cmd, cwd=cwd, env=env, capture_output=True, text=True, check=False
        )
        return s, r.returncode, f"{r.stdout}\n{r.stderr}".strip(), time.monotonic() - t0

    futs = []
    for s in steps:
        j: Path | None = None
        if s.lane in _EVIDENCE_LANES:
            fd, name = tempfile.mkstemp(prefix=f"affected-{s.lane}-", suffix=".xml")
            os.close(fd)
            j = junits[s.lane] = Path(name)
        print(f"verify: start {s.label}: {' '.join(s.command)}", flush=True)
        futs.append(pool.submit(_one, s, j))
    out = []
    for fut in as_completed(futs):
        step, code, text, sec = fut.result()
        st = "passed" if code == 0 else f"FAILED ({code})"
        print(f"verify: {step.label}: {st} in {sec:.1f}s", flush=True)
        if code != 0:
            print("\n".join(text.splitlines()[-_TAIL:]), flush=True)
        out.append((step, code, text, sec))
    return out


def run_affected(root: Path, plan: AffectedPlan, environment: dict[str, str]) -> int:
    t0, junits, outcomes = time.monotonic(), {}, []
    print(f"verify: affected ladder for scope '{plan.level}'", flush=True)
    for note in plan.notes:
        print(f"verify: {note}", flush=True)
    try:
        with ThreadPoolExecutor(max_workers=_WORKERS) as pool:
            for grp in (
                [s for s in plan.steps if not s.lane],
                [s for s in plan.steps if s.lane],
            ):
                if grp:
                    outcomes.extend(_run_group(pool, root, grp, environment, junits))
        ok_empty = {"pit", "tooling"}
        failed = [
            o
            for o in outcomes
            if o[1] != 0 and not (o[0].lane in ok_empty and o[1] == _PYTEST_NO_TESTS)
        ]
        escalate = bool(failed) and all(
            o[0].lane == "fast" and o[1] == _PYTEST_NO_TESTS for o in failed
        )
        if failed and not escalate:
            return 1
        passed = {
            o[0].lane for o in outcomes if o[0].lane in _EVIDENCE_LANES and o[1] == 0
        }
        if not escalate and (
            checked := [p for ln, p in junits.items() if ln in passed]
        ):
            try:
                parse_junit(checked, root)
            except (SystemExit, OSError, SyntaxError, ValueError):
                escalate = True
        if escalate:
            print("verify: escalating to task check", flush=True)
            return subprocess.run(
                ["task", "check"], cwd=root, env=environment, check=False
            ).returncode
        top = sorted(outcomes, key=lambda o: -o[3])
        summ = ", ".join(f"{o[0].label} {o[3]:.0f}s" for o in top)
        print(
            f"verify: affected finished in {time.monotonic() - t0:.0f}s: {summ}",
            flush=True,
        )
        return 0
    finally:
        for p in junits.values():
            p.unlink(missing_ok=True)


def execute_commands(
    commands: Sequence[Sequence[str]], root: Path, env: dict[str, str]
) -> VerificationResult:
    logs: list[str] = []
    for cmd in commands:
        print(f"$ {shlex.join(cmd)}", flush=True)
        res = subprocess.run(list(cmd), cwd=root, check=False, env=env)
        logs.append(f"$ {shlex.join(cmd)}\nexit code: {res.returncode}")
        if res.returncode == _PYTEST_NO_TESTS and list(cmd[:2]) == ["task", "test"]:
            print("$ task check", flush=True)
            fb = subprocess.run(["task", "check"], cwd=root, check=False, env=env)
            logs.append(f"$ task check\nexit code: {fb.returncode}")
            if fb.returncode != 0:
                return VerificationResult(False, "\n\n".join(logs)[-MAX_FEEDBACK:])
        elif res.returncode != 0:
            return VerificationResult(False, "\n\n".join(logs)[-MAX_FEEDBACK:])
    return VerificationResult(True, "\n\n".join(logs)[-MAX_FEEDBACK:])


def run_verification(
    root: Path, level: str, paths: Sequence[str]
) -> VerificationResult:
    cmds = verification_commands(level, paths, root=root)
    if not cmds:
        return VerificationResult(True, f"{level}: no verification")
    return execute_commands(cmds, root, sanitized_environment(root))


def run_affected_verification(
    root: Path, level: str, paths: Sequence[str]
) -> VerificationResult:
    if (plan := affected_plan(level, paths, root=root)) is None:
        return run_verification(root, level, paths)
    code = run_affected(root, plan, sanitized_environment(root))
    msg = (
        "affected ladder passed"
        if code == 0
        else f"Affected ladder ({level}) failed ({code})."
    )
    return VerificationResult(code == 0, msg)


def verification_decision(
    root: Path,
    paths: Sequence[str],
    verifier: Callable[
        [Path, str, Sequence[str]], VerificationResult
    ] = run_verification,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    if v := pm.forbidden_package_manager_paths(root):
        msg = f"pnpm-only policy failed; remove: {', '.join(v)}"
        return {"decision": "block", "reason": msg[-MAX_FEEDBACK:]}
    if not paths:
        return {}
    if not (dec := authorize_paths(root, paths, now=now)).allowed:
        return {"decision": "block", "reason": dec.reason[-MAX_FEEDBACK:]}
    level = pm.classify_diff(paths, root=root)
    res = verifier(root, level, paths)
    if res.ok:
        return {}
    msg = f"Verification ({level}) failed.\n\n{res.summary}"
    return {"decision": "block", "reason": msg[-MAX_FEEDBACK:]}


ZERO_SHA = "0" * 40


def _git_out(root: Path, *args: str) -> list[str]:
    r = _git_run(root, *args)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip() or f"git {' '.join(args)} failed")
    return [ln for ln in r.stdout.splitlines() if ln]


def default_base_ref(root: Path) -> str:
    for ref in ("origin/main", "main"):
        if _git_run(root, "rev-parse", "--verify", "--quiet", ref).returncode == 0:
            return ref
    raise RuntimeError("neither origin/main nor main exists locally")


def branch_changed_paths(root: Path, base_ref: str, head: str = "HEAD") -> list[str]:
    if not (mb := _git_out(root, "merge-base", base_ref, head)):
        raise RuntimeError(f"cannot find merge-base between {base_ref} and {head}")
    return sorted(set(impact_scope.diff_paths(root, mb[0], head)))


def _push_commits(root: Path, stdin_text: str, base_ref: str) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for line in stdin_text.splitlines():
        ps = line.split()
        if len(ps) < _WORKERS or ps[1] == ZERO_SHA:
            continue
        ls, rs = ps[1], ps[3]
        ok_r = (
            rs != ZERO_SHA
            and _git_run(root, "cat-file", "-e", f"{rs}^{{commit}}").returncode == 0
        )
        if ok_r:
            pairs.append((rs, ls))
        else:
            mb = _git_out(root, "merge-base", base_ref, ls)
            pairs.append((mb[0] if mb else f"{ls}~1", ls))
    return pairs


def verify_paths(
    root: Path, paths: list[str], *, full: bool = False, dry_run: bool = False
) -> int:
    if not paths:
        print("pre-push: no changed paths; skipping.")
        return 0
    level = pm.classify_diff(paths, root=root)
    plan = None if full else affected_plan(level, paths, root=root)
    if dry_run:
        lines = (
            [f"  {s.label}: {' '.join(s.command)}" for s in plan.steps]
            if plan
            else [
                f"  {' '.join(c)}"
                for c in verification_commands(level, paths, root=root)
            ]
        )
        kind = "affected" if plan else "full"
        hdr = f"pre-push dry-run ({level}, {kind}): {len(lines)} step(s)"
        print(hdr + "\n" + "\n".join(lines))
        return 0
    res = (run_verification if full else run_affected_verification)(root, level, paths)
    if not res.ok:
        print(res.summary, file=sys.stderr)
    return int(not res.ok)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--event",
        choices=("check-changed", "pre-push", "verify-push"),
        default="check-changed",
    )
    p.add_argument("--base", default=None)
    p.add_argument("--full", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    a = p.parse_args(argv)
    try:
        root = pm.git_root(Path.cwd())
        if a.event in {"pre-push", "verify-push"}:
            if os.environ.get("DITTO_SKIP_PRE_PUSH") == "1":
                print("pre-push: skipped via DITTO_SKIP_PRE_PUSH=1", file=sys.stderr)
                return 0
            base = a.base or default_base_ref(root)
            if a.event == "verify-push":
                paths = sorted(
                    set(branch_changed_paths(root, base)) | set(pm.changed_paths(root))
                )
            else:
                pairs = _push_commits(
                    root, sys.stdin.read() if not sys.stdin.isatty() else "", base
                )
                paths = (
                    sorted(
                        {
                            pt
                            for b, h in pairs
                            for pt in impact_scope.diff_paths(root, b, h)
                        }
                    )
                    if pairs
                    else branch_changed_paths(root, base)
                )
            return verify_paths(root, paths, full=a.full, dry_run=a.dry_run)
        paths = pm.changed_paths(root)
        resp = verification_decision(
            root,
            paths,
            verifier=run_verification if a.full else run_affected_verification,
        )
        if resp.get("decision") == "block":
            print(resp["reason"])
            return 1
        print("Changed-scope verification passed." if paths else "No pending changes.")
        return 0
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as err:
        print(f"Harness verification failed closed: {err}"[-MAX_FEEDBACK:])
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
