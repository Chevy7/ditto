#!/usr/bin/env python3
"""Changed-scope and unified native-tach affected-ladder verification runner."""

from __future__ import annotations

import argparse
import json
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
from functools import partial
from pathlib import Path
from typing import Any, NamedTuple

from tooling.agent_harness import impact_scope
from tooling.agent_harness import policy as pm
from tooling.agent_harness.lease import authorize_paths
from tooling.quality.test_selection import FAST_LANE_EXPR
from tooling.quality.test_shards import parse_junit

MAX_FEEDBACK, _PYTEST_NO_TESTS, _WORKERS, _TAIL = 6_000, 5, 4, 16
_PYTEST_FAIL_RE = re.compile(r"^(?:FAILED|ERROR)\s+(\S+::\S+)")
_STATIC_LOC_RE = re.compile(
    r"(?:^-->\s*|^)([A-Za-z0-9_./-]+\.(?:py|ts|tsx|js|mjs|json|toml|md):\d+(?::\d+)?)"
)
_ROOT_CAUSE_RE = re.compile(
    r"^(?:E\s{2,}\S.*|error\[[^\]]+\]:.*|Found \d+ diagnostic.*|"
    r".*(?:Error|Exception):.*)"
)
_PRE_PUSH_REF_FIELDS = 4
_AFFECTED = frozenset({"backend", "backend-tests", "high-risk", "web"})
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
    command: Sequence[str]
    lane: str = ""
    directory: str = ""


class AffectedPlan(NamedTuple):
    level: str
    steps: tuple[AffectedStep, ...]
    notes: tuple[str, ...]
    selected: tuple[str, ...]
    total_tests: int = 0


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
    ts = gen.stat().st_mtime_ns if gen.is_file() else -1
    stale = (
        ts < 0
        or not rdir.is_dir()
        or any(e.stat().st_mtime_ns > ts for e in (rdir, *rdir.rglob("*")))
    )
    if stale:
        msg = "apps/web/src/routeTree.gen.ts stale; run routes:generate"
        step = AffectedStep(
            "route-tree-freshness", ["python3", "-c", f"import sys; sys.exit({msg!r})"]
        )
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
    steps = [AffectedStep(lbl, c.split(), "", d) for lbl, c, d in _WEB_CHECKS]
    if related:
        steps.append(
            AffectedStep(
                "web-tests",
                ["pnpm", "exec", "vitest", "run", *related],
                "web-test",
                "apps/web",
            )
        )
    return AffectedPlan(
        "web", tuple(steps), (f"web affected: {len(related)} file(s)",), tuple(related)
    )


def _backend_plan(
    level: str,
    paths: Sequence[str],
    *,
    root: Path,
    graph: impact_scope.ModuleGraph | None,
) -> AffectedPlan | None:
    ok_p = ("packages/", "apps/backend/")
    if any(not (p.startswith(ok_p) or p.endswith((".md", ".rst"))) for p in paths):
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
        *([] if t_only else [AffectedStep("arch", ["task", "arch-check"])]),
    ]
    pit_e, tool_e = f"pit and not ({FAST_LANE_EXPR})", f"({FAST_LANE_EXPR}) or pit"
    f_cmd = ["task", "test", "--", "--fast", "--dist=worksteal"]
    lanes = (
        ("fast-tests", "fast", f_cmd, sel.selected),
        ("pit-tests", "pit", [*_PY_BASE, pit_e], sel.pit_selected),
        ("tooling-tests", "tooling", [*_PY_BASE, tool_e], sel.tooling_selected),
    )
    for lbl, lane, base_cmd, items in lanes:
        if items:
            steps.append(AffectedStep(lbl, [*base_cmd, *items], lane))
    all_sel = (*sel.selected, *sel.tooling_selected)
    total_t = sum(1 for f in g.files if impact_scope.is_test_path(f))
    np, nt = len(sel.pit_selected), len(sel.tooling_selected)
    notes = [f"affected: {len(all_sel)} files ({np} pit, {nt} tooling)"]
    if sel.widened_trees:
        notes.append(f"widened: {', '.join(sel.widened_trees)}")
    return AffectedPlan(level, tuple(steps), tuple(notes), all_sel, total_t)


def affected_plan(
    level: str,
    paths: Sequence[str],
    *,
    root: Path,
    graph: impact_scope.ModuleGraph | None = None,
) -> AffectedPlan | None:
    if level not in _AFFECTED or not paths:
        return None
    if level == "web":
        return _web_plan(root, paths)
    return _backend_plan(level, paths, root=root, graph=graph)


def verification_commands(
    level: str, paths: Sequence[str], *, root: Path | None = None
) -> list[list[str]]:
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
            cmds.append([*_PY_BASE[:5], "--import-mode=importlib", *sorted(tgts)])
        return cmds
    if level in {"backend", "high-risk"}:
        dirs, inc = impact_scope.plan_backend_scope(ws, paths)
        base = (
            [["task", "check"]]
            if inc
            else [["task", "backend-static"], ["task", "test", "--", "--fast", *dirs]]
        )
        return [*base, ["task", "pit"]] if level == "high-risk" else base
    cmds = [["task", "check"]]
    if level in {"contract", "contract-high-risk", "cross-stack"} or any(
        p.startswith("tests/") for p in paths
    ):
        cmds.append(["task", "test-system"])
    if level in {"contract-high-risk", "high-risk"} or "high-risk" in pm.path_classes(
        paths, root=ws
    ):
        cmds.append(["task", "pit"])
    return cmds


def summarize_failure(step: AffectedStep, code: int, text: str) -> dict[str, Any]:
    """Extract failure targets, root cause, and minimal repro command."""
    lines = [ln.rstrip() for ln in text.splitlines() if ln.strip()]
    py_ids, locs, cause = [], [], ""
    for s in (ln.strip() for ln in lines):
        if (m := _PYTEST_FAIL_RE.match(s)) and m.group(1) not in py_ids:
            py_ids.append(m.group(1))
        elif (m := _STATIC_LOC_RE.search(s)) and m.group(1) not in locs:
            locs.append(m.group(1))
        if not cause and _ROOT_CAUSE_RE.match(s):
            cause = s[:240]
    tgts = (py_ids or locs)[:12]
    base = shlex.join([*_PY_BASE[:-1], *py_ids[:5]] if py_ids else step.command)
    d = step.directory
    repro = f"cd {shlex.quote(d)} && {base}" if (not py_ids and d) else base
    rc = cause or (lines[-1].strip()[:240] if lines else "")
    exc = lines[-min(_TAIL, 6 if tgts else _TAIL) :]
    return {
        "step": step.label,
        "exit_code": code,
        "targets": tgts,
        "root_cause": rc,
        "repro_cmd": repro,
        "excerpt": exc,
    }


def format_failure_summary(s: dict[str, Any]) -> str:
    """Render a compact terminal failure summary."""
    out = [f"verify: FAILURE [{s['step']}] (exit {s['exit_code']})"]
    if s["targets"]:
        out.append("  targets: " + ", ".join(s["targets"][:6]))
    if s["root_cause"]:
        out.append(f"  cause: {s['root_cause']}")
    out.append(f"  repro: {s['repro_cmd']}")
    if not s["targets"]:
        out.extend(f"  | {ln}" for ln in s["excerpt"][-6:])
    return "\n".join(out)


def _out(fmt: str, text: str, ok: bool, ev: str, raw: str = "", **kw: Any) -> None:
    if fmt != "json":
        if text:
            err = not ok and ev == "verify-push"
            print(text, file=sys.stderr if err else sys.stdout)
        return
    try:
        json.loads(raw)
        print(raw)
    except json.JSONDecodeError:
        pl = {"ok": ok, "event": ev, **kw, "failures": []}
        print(json.dumps(pl, ensure_ascii=False))


def _run_group(
    pool: ThreadPoolExecutor,
    root: Path,
    steps: Sequence[AffectedStep],
    env: dict[str, str],
    junits: dict[str, Path],
    out_s: Any = None,
) -> list[tuple[AffectedStep, int, str, float]]:
    out_s = out_s or sys.stdout

    def _one(s: AffectedStep, j: Path | None) -> tuple[AffectedStep, int, str, float]:
        cmd = [*s.command, f"--junitxml={j}"] if j else list(s.command)
        t0, cwd = time.monotonic(), root / s.directory if s.directory else root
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
        print(f"verify: start {s.label}: {' '.join(s.command)}", file=out_s, flush=True)
        futs.append(pool.submit(_one, s, j))
    out = []
    for fut in as_completed(futs):
        step, code, text, sec = fut.result()
        st = "passed" if code == 0 else f"FAILED ({code})"
        print(f"verify: {step.label}: {st} in {sec:.1f}s", file=out_s, flush=True)
        if code and not (step.lane in {"pit", "tooling"} and code == _PYTEST_NO_TESTS):
            msg = format_failure_summary(summarize_failure(step, code, text))
            print(msg, file=out_s, flush=True)
        out.append((step, code, text, sec))
    return out


def run_affected(
    root: Path,
    plan: AffectedPlan,
    environment: dict[str, str],
    *,
    out_format: str = "text",
    event: str = "affected",
    failures_out: list[dict[str, Any]] | None = None,
) -> int:
    t0, junits, outcomes, rc_final = time.monotonic(), {}, [], 0
    log_to = sys.stderr if out_format == "json" else sys.stdout
    for line in (f"affected ladder for scope '{plan.level}'", *plan.notes):
        print(f"verify: {line}", file=log_to, flush=True)
    try:
        with ThreadPoolExecutor(max_workers=_WORKERS) as pool:
            for grp in (
                [s for s in plan.steps if not s.lane],
                [s for s in plan.steps if s.lane],
            ):
                if grp:
                    outcomes.extend(
                        _run_group(pool, root, grp, environment, junits, log_to)
                    )
        failed = [
            o
            for o in outcomes
            if o[1]
            and not (o[0].lane in {"pit", "tooling"} and o[1] == _PYTEST_NO_TESTS)
        ]
        esc = bool(failed) and all(
            o[0].lane == "fast" and o[1] == _PYTEST_NO_TESTS for o in failed
        )
        if failed and not esc:
            if failures_out is not None:
                failures_out.extend(summarize_failure(o[0], o[1], o[2]) for o in failed)
            rc_final = 1
            return 1
        passed = {
            o[0].lane for o in outcomes if o[0].lane in _EVIDENCE_LANES and o[1] == 0
        }
        if not esc and (chk := [p for ln, p in junits.items() if ln in passed]):
            try:
                parse_junit(chk, root)
            except (SystemExit, OSError, SyntaxError, ValueError):
                esc = True
        if esc:
            print("verify: escalating to task check", file=log_to, flush=True)
            so = sys.stderr if out_format == "json" else None
            rc_final = subprocess.run(
                ["task", "check"], cwd=root, env=environment, stdout=so, check=False
            ).returncode
            return rc_final
        summ = ", ".join(
            f"{o[0].label} {o[3]:.0f}s" for o in sorted(outcomes, key=lambda o: -o[3])
        )
        dt = time.monotonic() - t0
        print(
            f"verify: affected finished in {dt:.0f}s: {summ}", file=log_to, flush=True
        )
        return 0
    finally:
        for p in junits.values():
            p.unlink(missing_ok=True)
        ns, nt = len(plan.selected), plan.total_tests
        ratio = round(ns / nt, 4) if nt else None
        out_s = "ok" if rc_final == 0 else "fail"
        dt_ms = round((time.monotonic() - t0) * 1000)
        pm.record_telemetry(
            root,
            {
                "source": "runner",
                "event": event,
                "outcome": out_s,
                "rule": plan.level,
                "selected_count": ns,
                "total_tests": nt or None,
                "selection_ratio": ratio,
                "duration_ms": dt_ms,
            },
        )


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
    root: Path,
    level: str,
    paths: Sequence[str],
    *,
    out_format: str = "text",
    event: str = "check-changed",
) -> VerificationResult:
    if (plan := affected_plan(level, paths, root=root)) is None:
        return run_verification(root, level, paths)
    fails, t0 = [], time.monotonic()
    env = sanitized_environment(root)
    code = run_affected(
        root, plan, env, out_format=out_format, event=event, failures_out=fails
    )
    if out_format == "json":
        pl = {
            "ok": code == 0,
            "event": event,
            "scope": level,
            "duration_s": round(time.monotonic() - t0, 2),
            "selected_count": len(plan.selected),
            "total_tests": plan.total_tests,
            "failures": fails,
        }
        return VerificationResult(code == 0, json.dumps(pl, ensure_ascii=False))
    if code == 0:
        return VerificationResult(True, "affected ladder passed")
    detail = "\n".join(format_failure_summary(f) for f in fails)
    return VerificationResult(
        False, detail or f"Affected ladder ({level}) failed ({code})."
    )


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


def _push_pairs(
    root: Path, stdin_text: str, base_ref: str
) -> tuple[list[tuple[str, str]], bool]:
    pairs, saw = [], False
    for ps in (ln.split() for ln in stdin_text.splitlines()):
        if len(ps) < _PRE_PUSH_REF_FIELDS:
            continue
        saw, ls, rs = True, ps[1], ps[3]
        if ls == ZERO_SHA:
            continue
        has_r = (
            rs != ZERO_SHA
            and _git_run(root, "cat-file", "-e", f"{rs}^{{commit}}").returncode == 0
        )
        mb = () if has_r else _git_out(root, "merge-base", base_ref, ls)
        pairs.append((rs if has_r else (mb[0] if mb else f"{ls}~1"), ls))
    return pairs, saw


def _resolve_pre_push_pairs(
    root: Path, stdin_text: str, base_ref: str, head_sha: str
) -> tuple[list[tuple[str, str]], list[str], bool]:
    ks = ("PRE_COMMIT_FROM_REF", "PRE_COMMIT_TO_REF", "PRE_COMMIT_LOCAL_BRANCH")
    from_ref, to_ref, local_br = (os.environ.get(k, "").strip() for k in ks)
    if from_ref or to_ref or local_br:
        if to_ref == ZERO_SHA:
            return [], [], True
        tgt = to_ref or local_br
        if not tgt or _git_out(root, "rev-parse", tgt)[0] != head_sha:
            raise ValueError("requires the pushed commit to be checked out")
        if not from_ref or not from_ref.strip("0"):
            mb = _git_run(root, "merge-base", tgt, base_ref)
            if mb.returncode != 0 or not mb.stdout.strip():
                return [], ["no remote default branch; full gate required"], False
            return [(mb.stdout.strip(), tgt)], [], False
        return [(from_ref, tgt)], [], False
    pairs, saw = _push_pairs(root, stdin_text, base_ref)
    if saw and not pairs:
        return [], [], True
    if not saw:
        pairs = [(_git_out(root, "merge-base", base_ref, "HEAD")[0], head_sha)]
    if any(_git_out(root, "rev-parse", ls)[0] != head_sha for _, ls in pairs):
        raise ValueError("requires the pushed commit to be checked out")
    return pairs, [], False


def _collect_push_paths(
    root: Path, pairs: Sequence[tuple[str, str]], notes: list[str]
) -> list[str]:
    paths: set[str] = set()
    for b, h in pairs:
        raw = _git_run(root, "diff", "--raw", "-z", "--no-renames", b, h)
        if raw.returncode != 0:
            err = raw.stderr.strip() or "push range not derivable"
            notes.append(f"{err}; full gate required")
            return []
        parts = raw.stdout.split("\0")
        for i in range(0, len(parts) - 1, 2):
            hdr, path = parts[i : i + 2]
            if any(m.lstrip(":") not in {"100644", "000000"} for m in hdr.split()[:2]):
                notes.append(f"non-plain file mode on {path}; full gate required")
                return []
            paths.add(path)
    return sorted(paths)


def _run_pre_push(root: Path, stdin_text: str, base_ref: str) -> int:
    def report(msg: str) -> None:
        print(f"pre-push: {msg}", file=sys.stderr, flush=True)

    if _git_out(root, "status", "--porcelain"):
        report("requires a clean worktree; commit or stash pending changes")
        return 1
    try:
        pairs, notes, is_del = _resolve_pre_push_pairs(
            root, stdin_text, base_ref, _git_out(root, "rev-parse", "HEAD")[0]
        )
    except ValueError as err:
        report(str(err))
        return 1
    if is_del:
        report("branch deletion; no verification owed.")
        return 0
    paths = _collect_push_paths(root, pairs, notes)
    cmds = (
        [["task", "check"]]
        if notes
        else verification_commands(pm.classify_diff(paths, root=root), paths, root=root)
    )
    for note in notes:
        report(note)
    if not cmds:
        report("no explicit verification owed for this range.")
        return 0
    for cmd in cmds:
        report(f"   {' '.join(cmd)}")
    report("run `task verify-push` before requesting review")
    return 0


def verify_paths(
    root: Path,
    paths: list[str],
    *,
    full: bool = False,
    dry_run: bool = False,
    out_format: str = "text",
) -> int:
    if not paths:
        msg = "pre-push: no changed paths; skipping."
        _out(out_format, msg, True, "verify-push", scope="none")
        return 0
    level = pm.classify_diff(paths, root=root)
    if dry_run:
        plan = None if full else affected_plan(level, paths, root=root)
        cmds = (
            [(s.label, s.command) for s in plan.steps]
            if plan
            else [("", c) for c in verification_commands(level, paths, root=root)]
        )
        lines = [f"  {f'{lb}: ' if lb else ''}{' '.join(c)}" for lb, c in cmds]
        hdr = f"pre-push dry-run ({level}, {'affected' if plan else 'full'})"
        print("\n".join([f"{hdr}: {len(lines)} step(s)", *lines]))
        return 0
    res = (
        run_verification(root, level, paths)
        if full
        else run_affected_verification(
            root, level, paths, out_format=out_format, event="verify-push"
        )
    )
    txt = "" if res.ok else res.summary
    _out(
        out_format,
        txt,
        res.ok,
        "verify-push",
        res.summary,
        scope=level,
        summary=res.summary,
    )
    return int(not res.ok)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    evts = ("check-changed", "pre-push", "verify-push")
    p.add_argument("--event", choices=evts, default="check-changed")
    p.add_argument("--base", default=None)
    for flag in ("--full", "--dry-run"):
        p.add_argument(flag, action="store_true")
    p.add_argument("--format", choices=("text", "json"), default="text")
    a = p.parse_args(argv)
    try:
        root = pm.git_root(Path.cwd())
        if a.event in {"pre-push", "verify-push"}:
            if os.environ.get("DITTO_SKIP_PRE_PUSH") == "1":
                print("pre-push: skipped via DITTO_SKIP_PRE_PUSH=1", file=sys.stderr)
                return 0
            base = a.base or default_base_ref(root)
            if a.event == "pre-push":
                stdin_t = "" if sys.stdin.isatty() else sys.stdin.read()
                return _run_pre_push(root, stdin_t, base)
            all_p = set(branch_changed_paths(root, base)) | set(pm.changed_paths(root))
            return verify_paths(
                root, sorted(all_p), full=a.full, dry_run=a.dry_run, out_format=a.format
            )
        paths = pm.changed_paths(root)
        af = (
            run_affected_verification
            if a.format == "text"
            else partial(
                run_affected_verification, out_format="json", event="check-changed"
            )
        )
        fn: Callable[[Path, str, Sequence[str]], VerificationResult] = (
            run_verification if a.full else af
        )
        resp = verification_decision(root, paths, verifier=fn)
        if resp.get("decision") == "block":
            r = resp["reason"]
            _out(a.format, r, False, "check-changed", r.split("\n\n", 1)[-1], reason=r)
            return 1
        msg = "Changed-scope verification passed." if paths else "No pending changes."
        _out(a.format, msg, True, "check-changed")
        return 0
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as err:
        print(f"Harness verification failed closed: {err}"[-MAX_FEEDBACK:])
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
