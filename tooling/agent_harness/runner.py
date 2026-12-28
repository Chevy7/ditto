#!/usr/bin/env python3
"""Changed-scope and unified native-tach affected-ladder verification runner."""

from __future__ import annotations

import argparse
import contextvars
import json
import os
import re
import shlex
import shutil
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

from tooling.agent_harness import impact_scope, shadow_receipt
from tooling.agent_harness import policy as pm
from tooling.agent_harness.lease import authorize_paths
from tooling.quality import coverage_gate as cg
from tooling.quality.required_suite_evidence import (
    EvidenceError,
    JUnitReport,
    file_path_to_junit_prefix,
    missing_required_files,
    verify_junit_report,
)
from tooling.quality.test_selection import FAST_LANE_EXPR

MAX_FEEDBACK, _PYTEST_NO_TESTS, _WORKERS, _TAIL = 6_000, 5, 4, 16
FROZEN_PATHS_ENV = "DITTO_VERIFICATION_FROZEN_PATHS"
_PYTEST_FAIL_RE = re.compile(
    r"^(?:FAILED|ERROR)\s+(?:collecting\s+)?"
    r"([^\s:]+\.py(?:::(?:[^\[\s]+(?:\[[^\]]*\])?))?)"
)
_STATIC_LOC_RE = re.compile(
    r"(?:^-->\s*|^)([A-Za-z0-9_./-]+\.(?:py|ts|tsx|js|mjs|json|toml|md):\d+(?::\d+)?)"
)
_ROOT_CAUSE_RE = re.compile(
    r"^(?:E\s{2,}\S.*|error\[[^\]]+\]:.*|Found \d+ diagnostic.*|"
    r".*(?:Error|Exception):(?:\s+.*|$))"
)
_NESTED_FAIL_RE = re.compile(r"^verify:\s+FAILURE\s+\[([^\]]+)\]\s+\(exit\s+(-?\d+)\)$")
_PRE_PUSH_REF_FIELDS = 4
_MIN_SRC_PARTS = 4
_AFFECTED = frozenset({"backend", "backend-tests", "high-risk", "web"})
_EVIDENCE_LANES = frozenset({"fast", "pit", "contract", "tooling"})
_OPTIONAL_LANES = frozenset({"pit", "contract", "tooling"})
_WEB_TEST = re.compile(r"\.(?:test\.tsx?|type-test\.ts)$")
_PY_BASE = ["uv", "run", "--no-sync", "pytest", "-q", "-n", "0", "--no-cov", "-m"]
_WEB_CHECKS = (
    ("route-tree-freshness", "pnpm run routes:check", "apps/web"),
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
    failures: tuple[dict[str, Any], ...] = ()
    scope: str = ""
    duration_s: float = 0.0
    selected_count: int = 0
    total_tests: int = 0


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
    pit_files: tuple[str, ...] = ()
    cov_targets: tuple[str, ...] = ()


_Outcome = tuple[AffectedStep, int, str, float]
# Only Git's hook owns an inherited repository and index. Explicit commands
# resolve refs against the same worktree as policy.changed_paths.
_IN_PRE_PUSH = contextvars.ContextVar("in_pre_push", default=False)


def _git_run(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=root,
        env=None if _IN_PRE_PUSH.get() else pm.clean_git_env(),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def sanitized_environment(root: Path | None = None) -> dict[str, str]:
    env = {
        **os.environ,
        "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring",
        "_TYPER_FORCE_DISABLE_TERMINAL": "1",
    }
    env.pop(FROZEN_PATHS_ENV, None)
    cwd = root if root is not None and root.is_dir() else Path.cwd()
    if (res := _git_run(cwd, "rev-parse", "--local-env-vars")).returncode == 0:
        for name in res.stdout.splitlines():
            env.pop(name, None)
    return env


def _web_plan(
    root: Path,
    paths: Sequence[str],
    *,
    obligations: pm.VerificationObligations | None = None,
) -> AffectedPlan | None:
    code_paths = [p for p in paths if not pm.is_doc_or_skill_path(p)]
    if not code_paths or any(not p.startswith("apps/web/src/") for p in code_paths):
        return None
    rel = [p.removeprefix("apps/web/") for p in code_paths]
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
    if obligations is not None and obligations.harness_validate:
        steps.append(AffectedStep("harness-validate", ["task", "harness-validate"]))
    if related:
        vcmd = ["pnpm", "exec", "vitest", "run", *related]
        steps.append(AffectedStep("web-tests", vcmd, "web-test", "apps/web"))
    note = f"web affected: {len(related)} file(s)"
    return AffectedPlan("web", tuple(steps), (note,), tuple(related))


def _cov_targets_for_backend_paths(paths: Sequence[str]) -> tuple[str, ...]:
    targets: set[str] = set()
    for raw in paths:
        if not impact_scope.is_production_source(raw):
            continue
        parts = Path(raw).parts
        if (
            len(parts) >= _MIN_SRC_PARTS
            and parts[0] == "packages"
            and parts[2] == "src"
        ):
            if len(parts) == _MIN_SRC_PARTS and parts[3].endswith(".py"):
                targets.add(f"packages/{parts[1]}/src")
            else:
                targets.add(f"packages/{parts[1]}/src/{parts[3]}")
        elif len(parts) >= _MIN_SRC_PARTS and parts[:3] == ("apps", "backend", "src"):
            if len(parts) == _MIN_SRC_PARTS and parts[3].endswith(".py"):
                targets.add("apps/backend/src")
            else:
                targets.add(f"apps/backend/src/{parts[3]}")
    return tuple(sorted(targets))


def _resolve_base_graph_for_deletions(
    root: Path,
    graph: impact_scope.ModuleGraph,
    code_paths: Sequence[str],
    base_ref: str | None,
) -> impact_scope.ModuleGraph | None:
    if not any(p.endswith(".py") and p not in graph.files for p in code_paths):
        return None
    if base_ref is None:
        try:
            mb = _git_out(root, "merge-base", default_base_ref(root), "HEAD")
            ref = mb[0] if mb else "HEAD"
        except RuntimeError:
            ref = "HEAD"
    else:
        try:
            ref = validate_git_ref(root, base_ref)
        except RuntimeError:
            return None
        if base_ref != "HEAD":
            mb_res = _git_run(root, "merge-base", ref, "HEAD")
            if mb_res.returncode == 0 and mb_res.stdout.strip():
                ref = mb_res.stdout.strip()
    base_g = impact_scope.load_module_graph_for_ref(root, ref)
    return None if base_g.incomplete else base_g


def _backend_plan(
    level: str,
    paths: Sequence[str],
    root: Path,
    graph: impact_scope.ModuleGraph | None,
    *,
    obligations: pm.VerificationObligations | None = None,
    base_ref: str | None = None,
) -> AffectedPlan | None:
    ok_p = ("packages/", "apps/backend/")
    code_paths = [p for p in paths if not pm.is_doc_or_skill_path(p)]
    if not code_paths or any(not p.startswith(ok_p) for p in code_paths):
        return None
    g = graph or impact_scope.load_module_graph(root)
    base_g = _resolve_base_graph_for_deletions(root, g, code_paths, base_ref)
    sel = impact_scope.select_affected_tests(g, code_paths, base_graph=base_g)
    if sel.incomplete:
        return None
    t_only = level == "backend-tests" and all(
        pm.is_test(p) and p.endswith(".py") for p in code_paths
    )
    t_cmd = ["task", "type", "--", "--tests"] if t_only else ["task", "type-all"]
    steps = [
        AffectedStep("format", ["task", "fmt-check"]),
        AffectedStep("lint", ["task", "lint"]),
        AffectedStep("types", t_cmd),
        *([] if t_only else [AffectedStep("arch", ["task", "arch-check"])]),
        *(
            [AffectedStep("harness-validate", ["task", "harness-validate"])]
            if (obligations is not None and obligations.harness_validate)
            else []
        ),
    ]
    pit_e, tool_e = f"pit and not ({FAST_LANE_EXPR})", f"({FAST_LANE_EXPR}) or pit"
    contract_e = (
        f"not ({FAST_LANE_EXPR}) and not snapshot and not sandbox_live and not capacity"
    )
    contract_sel = tuple(
        p for p in sel.selected if p.startswith("apps/backend/tests/contract/")
    )
    f_cmd = ["task", "test", "--", "--fast", "--dist=worksteal"]
    lanes = (
        ("fast-tests", "fast", f_cmd, sel.selected),
        ("pit-tests", "pit", [*_PY_BASE, pit_e], sel.pit_selected),
        ("contract-tests", "contract", [*_PY_BASE, contract_e], contract_sel),
        ("tooling-tests", "tooling", [*_PY_BASE, tool_e], sel.tooling_selected),
    )
    for lbl, lane, base, items in lanes:
        if items:
            steps.append(AffectedStep(lbl, [*base, *items], lane))
    all_sel = (*sel.selected, *sel.tooling_selected)
    total_t = sum(1 for f in g.files if impact_scope.is_test_path(f))
    np, nt = len(sel.pit_selected), len(sel.tooling_selected)
    notes = [f"affected: {len(all_sel)} files ({np} pit, {nt} tooling)"]
    if sel.widened_trees:
        notes.append(f"widened: {', '.join(sel.widened_trees)}")
    cov_targets = () if t_only else _cov_targets_for_backend_paths(code_paths)
    return AffectedPlan(
        level,
        tuple(steps),
        tuple(notes),
        all_sel,
        total_t,
        tuple(sel.pit_selected),
        cov_targets,
    )


def affected_plan(
    level: str,
    paths: Sequence[str],
    *,
    root: Path,
    graph: impact_scope.ModuleGraph | None = None,
    base_ref: str | None = None,
) -> AffectedPlan | None:
    if level not in _AFFECTED or not paths:
        return None
    ob = pm.compute_obligations(paths, root=root)
    if ob.full_check_escalation or ob.contract_gate or ob.system_e2e:
        return None
    if level == "web":
        return _web_plan(root, paths, obligations=ob)
    return _backend_plan(level, paths, root, graph, obligations=ob, base_ref=base_ref)


def _web_fallback_commands(
    paths: Sequence[str], ob: pm.VerificationObligations
) -> list[list[str]]:
    cmds = [["task", "web-static-check"]]
    if ob.harness_validate:
        cmds.append(["task", "harness-validate"])
    if "frontend-gates" in ob.tooling_tests or any(
        p.startswith("apps/web/scripts/")
        or p in {"apps/web/package.json", "apps/web/vitest.config.ts"}
        or (p.startswith("apps/web/tsconfig") and p.endswith(".json"))
        or p.startswith("apps/web/dependency-cruiser.config.")
        for p in paths
    ):
        cmds.append(["task", "web-scripts-test"])
    cmds.append(["task", "web-test"])
    return cmds


def _check_cmd(
    task_name: str, *, include_pit: bool = False, base_ref: str | None = None
) -> list[str]:
    extra: list[str] = []
    if include_pit:
        extra.append("--include-pit")
    if base_ref is not None:
        extra.extend(["--base", base_ref])
    return ["task", task_name, "--", *extra] if extra else ["task", task_name]


def verification_commands(
    level: str,
    paths: Sequence[str],
    *,
    root: Path | None = None,
    base_ref: str | None = None,
) -> list[list[str]]:
    ws = root if root is not None else pm.git_root(Path.cwd())
    ob = (
        pm.compute_obligations(paths, root=ws)
        if paths
        else pm.VerificationObligations()
    )
    direct = {
        "none": [],
        "docs": [],
        "skills": [["task", "harness-validate"]],
        "full": [
            ["task", "check-static"],
            _check_cmd("check-tests", include_pit=True, base_ref=base_ref),
            ["task", "test-system"],
        ],
    }
    if level in direct:
        return direct[level]
    if level == "web" and not ob.full_check_escalation and not ob.system_e2e:
        return _web_fallback_commands(paths, ob)
    if level == "backend-tests" and not ob.full_check_escalation and not ob.system_e2e:
        ex = [
            p
            for p in paths
            if pm.is_test(p) and p.endswith(".py") and (ws / p).is_file()
        ]
        ex_set = set(ex)
        tgts = {p for p in ex if Path(p).name.startswith("test_")} | {
            own
            for p in paths
            if pm.is_test(p) and p not in ex_set and (own := pm.test_owner(p))
        }
        rf = ["uv", "run", "--no-sync", "ruff"]
        cmds = [[*rf, "format", "--check", *ex], [*rf, "check", *ex]] if ex else []
        cmds.append(["task", "type", "--", "--tests"])
        if ob.harness_validate:
            cmds.append(["task", "harness-validate"])
        if tgts:
            cmds.append([*_PY_BASE[:5], "--import-mode=importlib", *sorted(tgts)])
        return cmds
    if level in {"backend", "high-risk"} and not ob.full_check_escalation:
        code_paths = [p for p in paths if not pm.is_doc_or_skill_path(p)]
        dirs, inc = impact_scope.plan_backend_scope(ws, code_paths)
        need_pit = level == "high-risk" or ob.pit_gate
        if inc:
            return [_check_cmd("check", include_pit=need_pit, base_ref=base_ref)]
        base = [["task", "backend-static"], ["task", "test", "--", "--fast", *dirs]]
        if ob.harness_validate:
            base.append(["task", "harness-validate"])
        return [*base, ["task", "pit"]] if need_pit else base
    need_pit = ob.pit_gate or level in {"contract-high-risk", "high-risk"}
    cmds = [_check_cmd("check", include_pit=need_pit, base_ref=base_ref)]
    if ob.system_e2e or level in {"contract", "contract-high-risk", "cross-stack"}:
        cmds.append(["task", "test-system"])
    return cmds


def _extract_nested_block(
    lines: Sequence[str], start: int, inner_step: str, inner_code: int
) -> dict[str, Any] | None:
    targets: list[str] = []
    cause, repro = "", ""
    excerpt: list[str] = []
    for nxt in lines[start:]:
        stripped = nxt.strip()
        if _NESTED_FAIL_RE.match(stripped) or stripped.startswith("verify: "):
            break
        if stripped.startswith("targets: "):
            targets = [t.strip() for t in stripped[9:].split(",") if t.strip()]
        elif stripped.startswith("cause: "):
            cause = stripped[7:].strip()[:240]
        elif stripped.startswith("repro: "):
            repro = stripped[7:].strip()
        elif stripped.startswith("| "):
            excerpt.append(stripped[2:])
    if not repro:
        return None
    return {
        "step": inner_step,
        "exit_code": inner_code,
        "targets": targets[:12],
        "root_cause": cause,
        "repro_cmd": repro,
        "excerpt": excerpt or list(lines[start - 1 : start + 5]),
    }


def _parse_nested_failure(lines: Sequence[str]) -> dict[str, Any] | None:
    """Recover structured failure details emitted by a nested full_check phase."""
    for idx, raw in enumerate(lines):
        if m := _NESTED_FAIL_RE.match(raw.strip()):
            parsed = _extract_nested_block(lines, idx + 1, m.group(1), int(m.group(2)))
            if parsed is not None:
                return parsed
    return None


def summarize_failure(step: AffectedStep, code: int, text: str) -> dict[str, Any]:
    """Extract failure targets, root cause, and minimal repro command."""
    lines = [ln.rstrip() for ln in text.splitlines() if ln.strip()]
    if nested := _parse_nested_failure(lines):
        return nested
    py_ids, locs, cause = [], [], ""
    for line in (ln.strip() for ln in lines):
        if (m := _PYTEST_FAIL_RE.match(line)) and m.group(1) not in py_ids:
            py_ids.append(m.group(1))
        elif (m := _STATIC_LOC_RE.search(line)) and m.group(1) not in locs:
            locs.append(m.group(1))
        if not cause and _ROOT_CAUSE_RE.match(line):
            cause = line[:240]
    targets = (py_ids or locs)[:12]
    base = shlex.join([*_PY_BASE[:-1], *py_ids[:5]] if py_ids else step.command)
    repro = (
        f"cd {shlex.quote(step.directory)} && {base}"
        if not py_ids and step.directory
        else base
    )
    cause = cause or (lines[-1].strip()[:240] if lines else "")
    excerpt = lines[-min(_TAIL, 6 if targets else _TAIL) :]
    head = {"step": step.label, "exit_code": code, "targets": targets}
    return head | {"root_cause": cause, "repro_cmd": repro, "excerpt": excerpt}


def format_failure_summary(summary: dict[str, Any]) -> str:
    """Render a compact terminal failure summary."""
    out = [f"verify: FAILURE [{summary['step']}] (exit {summary['exit_code']})"]
    if summary["targets"]:
        out.append("  targets: " + ", ".join(summary["targets"][:6]))
    if summary["root_cause"]:
        out.append(f"  cause: {summary['root_cause']}")
    out.append(f"  repro: {summary['repro_cmd']}")
    if not summary["targets"]:
        out.extend(f"  | {ln}" for ln in summary["excerpt"][-6:])
    return "\n".join(out)


def _emit(
    fmt: str, payload: dict[str, Any], text: str = "", stderr: bool = False
) -> None:
    if fmt == "json":
        print(json.dumps(payload, ensure_ascii=False))
    elif text:
        print(text, file=sys.stderr if stderr else sys.stdout)


def _emit_res(
    fmt: str, event: str, res: VerificationResult, text: str = "", **kw: Any
) -> None:
    data = {k: v for k, v in res._asdict().items() if k != "summary"}
    data.update(event=event, scope=res.scope or "none", failures=list(res.failures))
    if kw.get("reason") and not res.ok:
        data["reason"] = str(kw["reason"])[:MAX_FEEDBACK]
    _emit(fmt, data, text, bool(kw.get("stderr")))


def _utc_now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _candidate_identity(root: Path) -> tuple[str | None, bool | None]:
    sha_res = _git_run(root, "rev-parse", "--short=12", "HEAD")
    head_sha = sha_res.stdout.strip() if sha_res.returncode == 0 else ""
    st_res = _git_run(root, "status", "--porcelain")
    dirty: bool | None = bool(st_res.stdout.strip()) if st_res.returncode == 0 else None
    return (head_sha or None), dirty


def _sanitize_command_label(cmd: Sequence[str]) -> str:
    if not cmd:
        return "command"
    head = Path(cmd[0]).name
    rest = cmd[1:]
    if head == "task" and rest and not rest[0].startswith("-"):
        return f"task:{rest[0]}"
    if head == "uv" and "ruff" in rest:
        idx = rest.index("ruff") + 1
        sub = rest[idx] if idx < len(rest) else ""
        return f"ruff-{sub}" if sub in {"format", "check"} else "ruff"
    if head == "uv" and "pytest" in rest:
        return "pytest"
    if head == "pnpm" and rest[:1] == ["run"] and rest[1:]:
        return f"pnpm:{rest[1]}"
    return head


def _log_telemetry(
    root: Path, entry: dict[str, Any], t0: float, plan: AffectedPlan | None = None
) -> None:
    ms = round((time.monotonic() - t0) * 1000)
    rec: dict[str, Any] = {"source": "runner", "duration_ms": ms, **entry}
    if rec.get("outcome") == "ok":
        rec.setdefault("evidence_ready_at", _utc_now_iso())
    if plan is not None:
        sel, tot = len(plan.selected), plan.total_tests
        ratio = round(sel / tot, 4) if tot else None
        rec.update(selected_count=sel, total_tests=tot or None, selection_ratio=ratio)
    pm.record_telemetry(root, rec)


def _run_cmd(
    cmd: Sequence[str], root: Path, env: dict[str, str], cap: bool
) -> tuple[int, str]:
    p = subprocess.run(
        list(cmd), cwd=root, env=env, capture_output=cap, text=cap, check=False
    )
    return p.returncode, f"{p.stdout or ''}\n{p.stderr or ''}".strip()


class _RunTelemetry:
    __slots__ = ("first_failure", "run_t0", "stage_durations_ms")

    def __init__(self, run_t0: float) -> None:
        self.run_t0 = run_t0
        self.stage_durations_ms: dict[str, int] = {}
        self.first_failure: dict[str, Any] = {}

    def record_stage(self, label: str, elapsed_s: float) -> None:
        self.stage_durations_ms[label] = round(elapsed_s * 1000)

    def record_failure(self, stage: str) -> None:
        if not self.first_failure:
            self.first_failure.update(
                failed_stage=stage,
                first_actionable_ms=round((time.monotonic() - self.run_t0) * 1000),
                first_actionable_at=_utc_now_iso(),
            )


_ACTIVE_TELEMETRY: contextvars.ContextVar[_RunTelemetry | None] = (
    contextvars.ContextVar("_active_telemetry", default=None)
)
_ACTIVE_FROZEN_PATHS: contextvars.ContextVar[tuple[str, ...] | None] = (
    contextvars.ContextVar("_active_frozen_paths", default=None)
)


class _PatchCovConfig(NamedTuple):
    targets: tuple[str, ...] = ()
    json_path: Path | None = None
    data_path: Path | None = None


def _run_group(
    pool: ThreadPoolExecutor,
    root: Path,
    steps: Sequence[AffectedStep],
    env: dict[str, str],
    junits: dict[str, Path],
    out_s: Any,
    *,
    telemetry: _RunTelemetry | None = None,
    patch_cov: _PatchCovConfig | None = None,
) -> list[_Outcome]:
    def _one(s: AffectedStep, j: Path | None) -> _Outcome:
        cmd = [*s.command, f"--junitxml={j}"] if j else list(s.command)
        step_env = env
        if (
            s.lane == "fast"
            and patch_cov is not None
            and patch_cov.targets
            and patch_cov.json_path is not None
            and patch_cov.data_path is not None
        ):
            cov_flags = [f"--cov={t}" for t in patch_cov.targets]
            cmd.extend(
                [
                    *cov_flags,
                    "--cov-branch",
                    f"--cov-report=json:{patch_cov.json_path}",
                ]
            )
            step_env = {**env, "COVERAGE_FILE": str(patch_cov.data_path)}
        t0, cwd = time.monotonic(), root / s.directory if s.directory else root
        code, text = _run_cmd(cmd, cwd, step_env, True)
        return s, code, text, time.monotonic() - t0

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
        if telemetry is not None:
            telemetry.record_stage(step.label, sec)
        st = "passed" if code == 0 else f"FAILED ({code})"
        print(f"verify: {step.label}: {st} in {sec:.1f}s", file=out_s, flush=True)
        is_optional_no_tests = step.lane in _OPTIONAL_LANES and code == _PYTEST_NO_TESTS
        if code and not is_optional_no_tests:
            msg = format_failure_summary(summarize_failure(step, code, text))
            print(msg, file=out_s, flush=True)
            is_fast_no_tests = step.lane == "fast" and code == _PYTEST_NO_TESTS
            if telemetry is not None and not is_fast_no_tests:
                telemetry.record_failure(step.label)
        out.append((step, code, text, sec))
    return out


def _verify_lane_junits(
    passed_lanes: set[str],
    junits: dict[str, Path],
    plan: AffectedPlan,
    *,
    failed_non5_lanes: set[str] | frozenset[str] = frozenset(),
    escalating_fast: bool = False,
) -> tuple[list[str], bool]:
    """Strictly validate every passed test lane JUnit and report PIT coverage."""
    contract_files = tuple(
        p for p in plan.selected if p.startswith("apps/backend/tests/contract/")
    )
    mandatory_files = tuple(dict.fromkeys((*plan.pit_files, *contract_files)))
    mandatory_prefixes = tuple(file_path_to_junit_prefix(p) for p in mandatory_files)
    errors: list[str] = []
    reports: dict[str, JUnitReport] = {}
    for lane in sorted(passed_lanes):
        junit_path = junits.get(lane)
        if junit_path is None:
            errors.append(f"{lane}: missing junit artifact")
            continue
        try:
            reports[lane] = verify_junit_report(
                junit_path,
                label=lane,
                allow_skips=(lane not in {"pit", "contract"}),
                disallow_skipped_class_prefixes=(
                    mandatory_prefixes if lane == "fast" else ()
                ),
                disallow_duplicate_cases=True,
            )
        except EvidenceError as err:
            errors.append(str(err))
    pit_fully_verified = (
        "pit" in reports
        and not errors
        and not missing_required_files([reports["pit"]], plan.pit_files)
    )
    if (
        not escalating_fast
        and not ({"fast", "pit"} & failed_non5_lanes)
        and plan.pit_files
    ):
        pit_reps = [reports[k] for k in ("fast", "pit") if k in reports]
        if miss_pit := missing_required_files(pit_reps, plan.pit_files):
            joined = ", ".join(miss_pit[:10])
            errors.append(
                f"pit: mandatory planned file(s) missing from junit: {joined}"
            )
    if (
        not escalating_fast
        and not ({"fast", "contract"} & failed_non5_lanes)
        and contract_files
    ):
        con_reps = [reports[k] for k in ("fast", "contract") if k in reports]
        if miss_con := missing_required_files(con_reps, contract_files):
            joined = ", ".join(miss_con[:10])
            errors.append(
                f"contract: mandatory planned file(s) missing from junit: {joined}"
            )
    return errors, pit_fully_verified


def _needs_escalation(
    outcomes: list[_Outcome], junits: dict[str, Path], plan: AffectedPlan
) -> tuple[bool, list[_Outcome], list[str], bool]:
    no_t = _PYTEST_NO_TESTS
    failed = [
        o
        for o in outcomes
        if o[1] and not (o[0].lane in _OPTIONAL_LANES and o[1] == no_t)
    ]
    failed_non5_lanes = {
        o[0].lane
        for o in outcomes
        if o[0].lane in _EVIDENCE_LANES and o[1] not in {0, no_t}
    }
    passed = {o[0].lane for o in outcomes if o[0].lane in _EVIDENCE_LANES and o[1] == 0}
    will_escalate = bool(failed) and all(
        o[0].lane == "fast" and o[1] == no_t for o in failed
    )
    has_evidence_lane = any(o[0].lane in _EVIDENCE_LANES for o in outcomes)
    pit_fully_verified = False
    if passed or (has_evidence_lane and not will_escalate):
        evidence_errors, pit_fully_verified = _verify_lane_junits(
            passed,
            junits,
            plan,
            failed_non5_lanes=failed_non5_lanes,
            escalating_fast=will_escalate,
        )
        if evidence_errors:
            return False, [], evidence_errors, False
    if failed:
        return will_escalate, failed, [], pit_fully_verified
    return False, [], [], pit_fully_verified


def _record_evidence_failure(
    evidence_errors: Sequence[str],
    log_to: Any,
    failures_out: list[dict[str, Any]] | None,
) -> None:
    ev_step = AffectedStep("junit-evidence", ["task", "check"])
    summary = summarize_failure(ev_step, 1, "\n".join(evidence_errors))
    summary["root_cause"] = evidence_errors[0][:240]
    print(format_failure_summary(summary), file=log_to, flush=True)
    if failures_out is not None:
        failures_out.append(summary)


def _run_escalation(
    plan: AffectedPlan,
    root: Path,
    env: dict[str, str],
    *,
    pit_fully_verified: bool,
    out_format: str,
    log_to: Any,
    failures_out: list[dict[str, Any]] | None,
    telemetry: _RunTelemetry | None = None,
    base_ref: str | None = None,
) -> int:
    need_pit = (
        plan.level == "high-risk" or bool(plan.pit_files)
    ) and not pit_fully_verified
    esc_cmd = _check_cmd("check", include_pit=need_pit, base_ref=base_ref)
    escalation_steps = [AffectedStep("check", esc_cmd)]
    for esc in escalation_steps:
        print(
            f"verify: escalating to {' '.join(esc.command)}",
            file=log_to,
            flush=True,
        )
        esc_t0 = time.monotonic()
        rc, text = _run_cmd(esc.command, root, env, out_format == "json")
        if telemetry is not None:
            telemetry.record_stage(f"escalate:{esc.label}", time.monotonic() - esc_t0)
        if rc != 0:
            if telemetry is not None:
                telemetry.record_failure(f"escalate:{esc.label}")
            if failures_out is not None:
                failures_out.append(summarize_failure(esc, rc, text))
            return rc
    return 0


def _emit_patch_coverage_preview(
    root: Path, cov_json_path: Path, log_to: Any, *, base_ref: str | None = None
) -> None:
    if not cov_json_path.is_file():
        return
    resolved_base = base_ref
    if resolved_base is None:
        try:
            resolved_base = default_base_ref(root)
        except RuntimeError:
            resolved_base = None
    try:
        diff_lines = cg.collect_working_tree_diff_lines(resolved_base, root)
        preview = cg.evaluate_local_patch_preview(
            root=root, backend_json=cov_json_path, diff_lines=diff_lines
        )
    except (cg.CoverageGateError, OSError, ValueError) as err:
        print(f"[patch-coverage-preview] skipped: {err}", file=log_to, flush=True)
        return
    if preview.executable_lines > 0 or preview.unmeasured_files:
        print(cg.format_local_patch_preview(preview), file=log_to, flush=True)


def _make_patch_cov(
    plan: AffectedPlan, env: dict[str, str]
) -> tuple[Path | None, _PatchCovConfig | None]:
    if not plan.cov_targets or env.get("DITTO_LOCAL_PATCH_COV_PREVIEW", "1") == "0":
        return None, None
    cov_dir = Path(tempfile.mkdtemp(prefix="ditto-patch-cov-"))
    return cov_dir, _PatchCovConfig(
        targets=plan.cov_targets,
        json_path=cov_dir / "coverage.json",
        data_path=cov_dir / ".coverage",
    )


def _execute_affected_phases(
    root: Path,
    plan: AffectedPlan,
    env: dict[str, str],
    junits: dict[str, Path],
    log_to: Any,
    tel: _RunTelemetry,
    patch_cov: _PatchCovConfig | None,
) -> list[_Outcome]:
    outcomes: list[_Outcome] = []
    with ThreadPoolExecutor(max_workers=_WORKERS) as pool:
        for has_lane in (False, True):
            if grp := [s for s in plan.steps if bool(s.lane) is has_lane]:
                outcomes.extend(
                    _run_group(
                        pool,
                        root,
                        grp,
                        env,
                        junits,
                        log_to,
                        telemetry=tel,
                        patch_cov=patch_cov if has_lane else None,
                    )
                )
            if not has_lane and any(o[1] != 0 for o in outcomes):
                # Phase 1 pure-static fail-fast: do not launch heavy test lanes.
                break
    return outcomes


def run_affected(
    root: Path,
    plan: AffectedPlan,
    env: dict[str, str],
    *,
    out_format: str = "text",
    event: str = "affected",
    failures_out: list[dict[str, Any]] | None = None,
    base_ref: str | None = None,
    patch_base_ref: str | None = None,
    frozen_paths: Sequence[str] | None = None,
) -> int:
    t0, junits, rc_final = time.monotonic(), {}, 1
    completed, escalated = False, False
    candidate_frozen_at = _utc_now_iso()
    head_sha, dirty = _candidate_identity(root)
    tel = _RunTelemetry(t0)
    log_to = sys.stderr if out_format == "json" else sys.stdout
    cov_dir, patch_cov = _make_patch_cov(plan, env)
    step_specs = tuple((s.label, tuple(s.command), s.directory) for s in plan.steps)
    shadow_obs = shadow_receipt.ShadowObserver.begin(
        root, scope=plan.level, steps=step_specs, event=event, env=env
    )
    for line in (f"affected ladder for scope '{plan.level}'", *plan.notes):
        print(f"verify: {line}", file=log_to, flush=True)
    try:
        outcomes = _execute_affected_phases(
            root, plan, env, junits, log_to, tel, patch_cov
        )
        escalate, failed, evidence_errors, pit_fully_verified = _needs_escalation(
            outcomes, junits, plan
        )
        if evidence_errors:
            completed = True
            tel.record_failure("junit-evidence")
            _record_evidence_failure(evidence_errors, log_to, failures_out)
            return 1
        if failed and not escalate:
            completed = not any(o[1] in {-2, -15, 130, 143} for o in failed)
            tel.record_failure(failed[0][0].label)
            if failures_out is not None:
                failures_out.extend(summarize_failure(o[0], o[1], o[2]) for o in failed)
            return 1
        if escalate:
            escalated = True
            esc_env = (
                {**env, FROZEN_PATHS_ENV: json.dumps(list(frozen_paths))}
                if frozen_paths is not None
                else env
            )
            rc_final = _run_escalation(
                plan,
                root,
                esc_env,
                pit_fully_verified=pit_fully_verified,
                out_format=out_format,
                log_to=log_to,
                failures_out=failures_out,
                telemetry=tel,
                base_ref=base_ref,
            )
            completed = rc_final not in {-2, -15, 130, 143}
            return rc_final
        if patch_cov is not None and patch_cov.json_path is not None:
            eff_patch_base = patch_base_ref if patch_base_ref is not None else base_ref
            _emit_patch_coverage_preview(
                root, patch_cov.json_path, log_to, base_ref=eff_patch_base
            )
        top = sorted(outcomes, key=lambda o: -o[3])
        summ = ", ".join(f"{o[0].label} {o[3]:.0f}s" for o in top)
        dt = time.monotonic() - t0
        print(
            f"verify: affected finished in {dt:.0f}s: {summ}", file=log_to, flush=True
        )
        rc_final = 0
        completed = True
        return 0
    finally:
        for p in junits.values():
            p.unlink(missing_ok=True)
        if cov_dir is not None:
            shutil.rmtree(cov_dir, ignore_errors=True)
        rec: dict[str, Any] = {
            "event": event,
            "command": event,
            "rule": plan.level,
            "outcome": "ok" if rc_final == 0 else "fail",
            "head_sha": head_sha,
            "dirty": dirty,
            "candidate_frozen_at": candidate_frozen_at,
            "stage_durations_ms": tel.stage_durations_ms or None,
            **tel.first_failure,
        }
        _log_telemetry(root, rec, t0, plan)
        shadow_obs.finish(
            ok=rc_final == 0,
            completed=completed,
            escalated=escalated,
            duration_ms=round((time.monotonic() - t0) * 1000),
            head_sha=head_sha,
            dirty=dirty,
        )


def execute_commands(
    commands: Sequence[Sequence[str]],
    root: Path,
    env: dict[str, str],
    *,
    out_format: str = "text",
    base_ref: str | None = None,
) -> VerificationResult:
    logs, t0, cap = [], time.monotonic(), out_format == "json"
    tel = _ACTIVE_TELEMETRY.get()
    frozen_paths = _ACTIVE_FROZEN_PATHS.get()
    log_to = sys.stderr if cap else sys.stdout
    skip_trailing_pit = False
    for idx, cmd in enumerate(commands):
        if skip_trailing_pit and list(cmd) == ["task", "pit"]:
            continue
        active = cmd
        for _ in range(2):
            label = shlex.join(active)
            stage_key = _sanitize_command_label(active)
            cmd_t0 = time.monotonic()
            print(f"$ {label}", file=log_to, flush=True)
            step_env = env
            if (
                list(active[:2]) == ["task", "test-system"]
                and "DITTO_REUSE_WEB_BUILD" not in step_env
            ):
                step_env = {**step_env, "DITTO_REUSE_WEB_BUILD": "auto"}
            if frozen_paths is not None and list(active[:2]) in (
                ["task", "check"],
                ["task", "check-tests"],
            ):
                step_env = {
                    **step_env,
                    FROZEN_PATHS_ENV: json.dumps(list(frozen_paths)),
                }
            code, text = _run_cmd(active, root, step_env, cap)
            if tel is not None:
                tel.record_stage(stage_key, time.monotonic() - cmd_t0)
            logs.append(f"$ {label}\nexit code: {code}")
            if not (code == _PYTEST_NO_TESTS and list(active[:2]) == ["task", "test"]):
                break
            has_trailing_pit = any(
                list(rem) == ["task", "pit"] for rem in commands[idx + 1 :]
            )
            skip_trailing_pit = skip_trailing_pit or has_trailing_pit
            active = _check_cmd(
                "check", include_pit=has_trailing_pit, base_ref=base_ref
            )
        if code != 0:
            if tel is not None:
                tel.record_failure(stage_key)
            fail = summarize_failure(AffectedStep(label, active), code, text)
            msg = format_failure_summary(fail) if cap else "\n\n".join(logs)
            dur = round(time.monotonic() - t0, 2)
            return VerificationResult(False, msg[-MAX_FEEDBACK:], (fail,), "", dur)
    dur = round(time.monotonic() - t0, 2)
    return VerificationResult(True, "\n\n".join(logs)[-MAX_FEEDBACK:], (), "", dur)


def run_verification(
    root: Path,
    level: str,
    paths: Sequence[str],
    *,
    out_format: str = "text",
    event: str = "verify",
    full: bool = False,
    base_ref: str | None = None,
) -> VerificationResult:
    t0, ok, completed, escalated = time.monotonic(), False, False, False
    candidate_frozen_at = _utc_now_iso()
    head_sha, dirty = _candidate_identity(root)
    eff_scope = "full" if full else level
    tel = _RunTelemetry(t0)
    token = _ACTIVE_TELEMETRY.set(tel)
    fp_token = _ACTIVE_FROZEN_PATHS.set(tuple(paths))
    shadow_obs: shadow_receipt.ShadowObserver | None = None
    try:
        if not (
            cmds := verification_commands(
                eff_scope, paths, root=root, base_ref=base_ref
            )
        ):
            ok = True
            return VerificationResult(
                True, f"{eff_scope}: no verification", (), eff_scope
            )
        env = sanitized_environment(root)
        step_specs = tuple((_sanitize_command_label(c), tuple(c), "") for c in cmds)
        shadow_obs = shadow_receipt.ShadowObserver.begin(
            root, scope=eff_scope, steps=step_specs, event=event, env=env
        )
        exec_kw: dict[str, Any] = {"out_format": out_format}
        if base_ref is not None:
            exec_kw["base_ref"] = base_ref
        res = execute_commands(cmds, root, env, **exec_kw)
        ok = res.ok
        escalated = "task:check" in tel.stage_durations_ms and not any(
            list(c[:2]) == ["task", "check"] for c in cmds
        )
        sig_exit = any(f.get("exit_code") in {-2, -15, 130, 143} for f in res.failures)
        completed = not sig_exit
        return res._replace(scope=eff_scope)
    finally:
        _ACTIVE_FROZEN_PATHS.reset(fp_token)
        _ACTIVE_TELEMETRY.reset(token)
        outcome = "ok" if ok else "fail"
        cmd_name = f"{event} --full" if (full or level == "full") else event
        _log_telemetry(
            root,
            {
                "event": event,
                "command": cmd_name,
                "rule": level,
                "outcome": outcome,
                "head_sha": head_sha,
                "dirty": dirty,
                "candidate_frozen_at": candidate_frozen_at,
                "stage_durations_ms": tel.stage_durations_ms or None,
                **tel.first_failure,
            },
            t0,
        )
        if shadow_obs is not None:
            shadow_obs.finish(
                ok=ok,
                completed=completed,
                escalated=escalated,
                duration_ms=round((time.monotonic() - t0) * 1000),
                head_sha=head_sha,
                dirty=dirty,
            )


def run_affected_verification(
    root: Path,
    level: str,
    paths: Sequence[str],
    *,
    out_format: str = "text",
    event: str = "check-changed",
    base_ref: str | None = None,
) -> VerificationResult:
    deletion_base = (
        base_ref
        if base_ref is not None
        else ("HEAD" if event == "check-changed" else None)
    )
    if (plan := affected_plan(level, paths, root=root, base_ref=deletion_base)) is None:
        return run_verification(
            root, level, paths, out_format=out_format, event=event, base_ref=base_ref
        )
    fails, t0, env = [], time.monotonic(), sanitized_environment(root)
    code = run_affected(
        root,
        plan,
        env,
        out_format=out_format,
        event=event,
        failures_out=fails,
        base_ref=base_ref,
        patch_base_ref=deletion_base,
        frozen_paths=paths,
    )
    err = "\n".join(format_failure_summary(f) for f in fails)
    msg = (
        "affected ladder passed"
        if code == 0
        else (err or f"Affected ({level}) failed ({code}).")
    )
    dur = round(time.monotonic() - t0, 2)
    return VerificationResult(
        code == 0, msg, tuple(fails), level, dur, len(plan.selected), plan.total_tests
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


def validate_git_ref(root: Path, ref: str) -> str:
    """Resolve ``ref`` to a commit SHA, rejecting empty, unknown, or option refs."""
    cleaned = ref.strip()
    if not cleaned or cleaned.startswith("-"):
        raise RuntimeError(f"invalid git ref: {ref!r}")
    res = _git_run(
        root,
        "rev-parse",
        "--verify",
        "--quiet",
        "--end-of-options",
        f"{cleaned}^{{commit}}",
    )
    sha = res.stdout.strip()
    if res.returncode != 0 or not sha:
        raise RuntimeError(f"cannot resolve git commit ref: {ref!r}")
    return sha


def default_base_ref(root: Path) -> str:
    for ref in ("origin/main", "main"):
        if _git_run(root, "rev-parse", "--verify", "--quiet", ref).returncode == 0:
            return ref
    raise RuntimeError("neither origin/main nor main exists locally")


def branch_changed_paths(root: Path, base_ref: str, head: str = "HEAD") -> list[str]:
    base_sha = validate_git_ref(root, base_ref)
    head_sha = validate_git_ref(root, head)
    if not (mb := _git_out(root, "merge-base", base_sha, head_sha)):
        raise RuntimeError(f"cannot find merge-base between {base_ref} and {head}")
    return sorted(set(impact_scope.diff_paths(root, mb[0], head_sha)))


def _effective_pre_push_base(root: Path, base_ref: str | None) -> str | None:
    if base_ref is not None:
        return validate_git_ref(root, base_ref)
    try:
        return default_base_ref(root)
    except RuntimeError:
        return None


def _merge_base_pair(
    root: Path,
    base_ref: str | None,
    target: str,
    *,
    allow_parent_fallback: bool = False,
) -> tuple[list[tuple[str, str]], list[str]]:
    eff_base = _effective_pre_push_base(root, base_ref)
    if eff_base is None:
        return [], ["no remote default branch; full gate required"]
    mb = _git_run(root, "merge-base", eff_base, target)
    mb_sha = mb.stdout.strip() if mb.returncode == 0 else ""
    if mb_sha:
        return [(mb_sha, target)], []
    if base_ref is not None:
        raise RuntimeError(f"cannot find merge-base between {base_ref} and {target}")
    if (
        allow_parent_fallback
        and _git_run(root, "cat-file", "-e", f"{target}~1^{{commit}}").returncode == 0
    ):
        return [(f"{target}~1", target)], []
    return [], ["no remote default branch; full gate required"]


def _push_pairs(
    root: Path, stdin_text: str, base_ref: str | None, head_sha: str
) -> tuple[list[tuple[str, str]], list[str], bool]:
    pairs: list[tuple[str, str]] = []
    notes: list[str] = []
    saw_ref = False
    for ps in (ln.split() for ln in stdin_text.splitlines()):
        if len(ps) < _PRE_PUSH_REF_FIELDS:
            continue
        saw_ref, ls, rs = True, ps[1], ps[3]
        if ls == ZERO_SHA:
            continue
        ls_res = _git_run(root, "rev-parse", "--verify", "--quiet", f"{ls}^{{commit}}")
        if ls_res.returncode != 0 or ls_res.stdout.strip() != head_sha:
            raise ValueError("requires the pushed commit to be checked out")
        has_r = (
            rs != ZERO_SHA
            and _git_run(root, "cat-file", "-e", f"{rs}^{{commit}}").returncode == 0
        )
        if has_r:
            pairs.append((rs, ls))
            continue
        mb_pairs, mb_notes = _merge_base_pair(
            root, base_ref, ls, allow_parent_fallback=True
        )
        pairs.extend(mb_pairs)
        notes.extend(mb_notes)
    return pairs, notes, saw_ref


def _resolve_pre_push_pairs(
    root: Path, stdin_text: str, base_ref: str | None, head_sha: str
) -> tuple[list[tuple[str, str]], list[str], bool]:
    ks = ("PRE_COMMIT_FROM_REF", "PRE_COMMIT_TO_REF", "PRE_COMMIT_LOCAL_BRANCH")
    from_ref, to_ref, local_br = (os.environ.get(k, "").strip() for k in ks)
    if from_ref or to_ref or local_br:
        if to_ref == ZERO_SHA:
            return [], [], True
        target = to_ref or local_br
        if not target or _git_out(root, "rev-parse", target)[0] != head_sha:
            raise ValueError("requires the pushed commit to be checked out")
        if not from_ref or not from_ref.strip("0"):
            mb_pairs, mb_notes = _merge_base_pair(root, base_ref, target)
            return mb_pairs, mb_notes, False
        return [(from_ref, target)], [], False
    pairs, notes, saw_ref = _push_pairs(root, stdin_text, base_ref, head_sha)
    if saw_ref:
        return ([], [], True) if (not pairs and not notes) else (pairs, notes, False)
    mb_pairs, mb_notes = _merge_base_pair(root, base_ref, head_sha)
    return mb_pairs, mb_notes, False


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
            paths.add(path)
    return sorted(paths)


def _pre_push_escalated_commands(
    root: Path, paths: Sequence[str], *, base_ref: str | None = None
) -> list[list[str]]:
    ob = pm.compute_obligations(paths, root=root) if paths else None
    need_pit = ob is not None and ob.pit_gate
    cmds = [_check_cmd("check", include_pit=need_pit, base_ref=base_ref)]
    if ob is not None and ob.system_e2e:
        cmds.append(["task", "test-system"])
    return cmds


def _run_pre_push(
    root: Path,
    stdin_text: str,
    base_ref: str | None = None,
) -> int:
    def report(msg: str) -> None:
        print(f"pre-push: {msg}", file=sys.stderr, flush=True)

    if base_ref is not None:
        validate_git_ref(root, base_ref)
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
        _pre_push_escalated_commands(root, paths, base_ref=base_ref)
        if notes
        else verification_commands(
            pm.classify_diff(paths, root=root),
            paths,
            root=root,
            base_ref=base_ref,
        )
    )
    for note in notes:
        report(note)
    if not cmds:
        if not paths and not notes:
            report(
                "no changed paths; no checks were run "
                "(use `task verify-push -- --full` to run the full ladder)."
            )
        else:
            report(
                "no explicit verification owed for this range "
                "(use `task verify-push -- --full` to run the full ladder)."
            )
        return 0
    for cmd in cmds:
        report(f"   {' '.join(cmd)}")
    report(
        "run `task verify-push` before requesting review "
        "(or `task verify-push -- --full` for the full ladder)"
    )
    return 0


def verify_paths(
    root: Path,
    paths: list[str],
    *,
    full: bool = False,
    dry_run: bool = False,
    out_format: str = "text",
    base_ref: str | None = None,
) -> int:
    if not paths and not full:
        msg = (
            "pre-push: no changed paths; no checks were run "
            "(run `task verify-push -- --full` to execute the full ladder)."
        )
        if dry_run:
            dry_payload: dict[str, Any] = {
                "ok": True,
                "event": "verify-push",
                "dry_run": True,
                "scope": "none",
                "mode": "skipped",
                "steps": [],
                "failures": [],
            }
            _emit(out_format, dry_payload, msg)
        else:
            res = VerificationResult(True, "", (), "none")
            _emit_res(out_format, "verify-push", res, msg)
        return 0
    scope = pm.classify_diff(paths, root=root) if paths else "full"
    run_level = "full" if full else scope
    if dry_run:
        ob = (
            pm.compute_obligations(paths, root=root)
            if paths
            else pm.VerificationObligations()
        )
        if full:
            ob = ob.union(
                pm.VerificationObligations(
                    full_check_escalation=True,
                    escalation_reasons=("explicit --full flag",),
                )
            )
        plan = (
            None if full else affected_plan(scope, paths, root=root, base_ref=base_ref)
        )
        cmds = (
            [(s.label, s.command) for s in plan.steps]
            if plan
            else [
                ("", c)
                for c in verification_commands(
                    run_level, paths, root=root, base_ref=base_ref
                )
            ]
        )
        mode = "affected" if plan else "full"
        esc_reasons = list(ob.escalation_reasons)
        if (
            mode == "full"
            and not esc_reasons
            and scope not in {"none", "docs", "skills"}
        ):
            esc_reasons.append(f"scope '{scope}' requires non-affected fallback ladder")
        steps = [{"label": lb, "command": list(c)} for lb, c in cmds]
        head: dict[str, Any] = {"ok": True, "event": "verify-push", "dry_run": True}
        payload = head | {
            "scope": scope,
            "mode": mode,
            "steps": steps,
            "obligations": ob.to_dict(),
            "trigger_paths": list(ob.trigger_paths),
            "escalation_reasons": esc_reasons,
            "failures": [],
        }
        lines = [f"  {f'{lb}: ' if lb else ''}{' '.join(c)}" for lb, c in cmds]
        hdr = f"pre-push dry-run ({scope}, {mode}): {len(lines)} step(s)"
        extra: list[str] = []
        if ob.trigger_paths:
            extra.append(f"  triggers: {', '.join(ob.trigger_paths[:10])}")
        if esc_reasons:
            extra.append(f"  escalation: {'; '.join(esc_reasons)}")
        _emit(out_format, payload, "\n".join([hdr, *extra, *lines]))
        return 0
    if full:
        res = run_verification(
            root,
            run_level,
            paths,
            out_format=out_format,
            event="verify-push",
            full=True,
            base_ref=base_ref,
        )
    else:
        res = run_affected_verification(
            root,
            run_level,
            paths,
            out_format=out_format,
            event="verify-push",
            base_ref=base_ref,
        )
    msg = "" if res.ok else res.summary
    _emit_res(out_format, "verify-push", res, msg, stderr=not res.ok)
    return int(not res.ok)


def _resolve_verify_push_paths(
    root: Path, base_arg: str | None, *, full: bool
) -> list[str]:
    worktree_paths = set(pm.changed_paths(root))
    if base_arg is not None:
        return sorted(set(branch_changed_paths(root, base_arg)) | worktree_paths)
    try:
        default_base = default_base_ref(root)
        branch_paths = branch_changed_paths(root, default_base)
    except RuntimeError:
        if not full:
            raise
        return sorted(worktree_paths)
    return sorted(set(branch_paths) | worktree_paths)


def _main_push(root: Path, args: argparse.Namespace) -> int:
    if args.event == "pre-push":
        if os.environ.get("DITTO_SKIP_PRE_PUSH") == "1":
            payload = {"ok": True, "event": args.event, "skipped": True, "failures": []}
            _emit(
                args.format,
                payload,
                "pre-push: skipped via DITTO_SKIP_PRE_PUSH=1",
                True,
            )
            return 0
        token = _IN_PRE_PUSH.set(True)
        try:
            return _run_pre_push(
                root,
                "" if sys.stdin.isatty() else sys.stdin.read(),
                args.base,
            )
        finally:
            _IN_PRE_PUSH.reset(token)
    paths = _resolve_verify_push_paths(root, args.base, full=args.full)
    return verify_paths(
        root,
        paths,
        full=args.full,
        dry_run=args.dry_run,
        out_format=args.format,
        base_ref=args.base,
    )


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    evts = ("check-changed", "pre-push", "verify-push")
    p.add_argument("--event", choices=evts, default="check-changed")
    p.add_argument("--base", default=None)
    p.add_argument("--full", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--format", choices=("text", "json"), default="text")
    args = p.parse_args(argv)
    if args.dry_run and args.event != "verify-push":
        p.error(
            f"{args.event} does not support --dry-run. Use "
            "'task verify-push -- --dry-run' to preview branch and worktree changes. "
            "check-changed checks only the worktree. "
            "pre-push checks push identity and scope."
        )
    try:
        root = pm.git_root(Path.cwd())
        if args.event in {"pre-push", "verify-push"}:
            return _main_push(root, args)
        if args.base is not None:
            validate_git_ref(root, args.base)
        paths = pm.changed_paths(root)
        target_fn = run_verification if args.full else run_affected_verification
        extra_kw: dict[str, Any] = {"full": True} if args.full else {}
        if args.base is not None:
            extra_kw["base_ref"] = args.base
        inner = partial(
            target_fn, out_format=args.format, event="check-changed", **extra_kw
        )
        captured: list[VerificationResult] = []

        def _capture(r: Path, lv: str, ps: Sequence[str]) -> VerificationResult:
            captured.append(res := inner(r, lv, ps))
            return res

        _capture.__name__ = target_fn.__name__
        resp = verification_decision(root, paths, verifier=_capture)
        if not resp and args.full and not paths:
            full_res = _capture(root, "full", ())
            if not full_res.ok:
                resp = {
                    "decision": "block",
                    "reason": f"Verification (full) failed.\n\n{full_res.summary}"[
                        -MAX_FEEDBACK:
                    ],
                }
        blocked = resp.get("decision") == "block"
        if blocked:
            msg = resp["reason"]
            fail = summarize_failure(AffectedStep("check-changed", []), 1, msg)
            fallback = VerificationResult(False, msg, (fail,))
        else:
            msg = (
                "Changed-scope verification passed."
                if (paths or args.full)
                else "No pending changes."
            )
            fallback = VerificationResult(True, "", (), "none")
        res = captured[-1] if captured else fallback
        _emit_res(args.format, "check-changed", res, msg, reason=msg if blocked else "")
        return int(blocked)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as err:
        msg = f"Harness verification failed closed: {err}"[-MAX_FEEDBACK:]
        fail = summarize_failure(AffectedStep(args.event, []), 1, str(err))
        err_doc = {"ok": False, "event": args.event, "error": msg, "failures": [fail]}
        _emit(args.format, err_doc, msg)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
