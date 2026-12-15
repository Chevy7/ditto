#!/usr/bin/env python3
"""Local, non-blocking trajectory-level Agent Eval runner for Ditto (local-186 T5.4)."""

from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
import tempfile
import time
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_MANIFEST = Path(__file__).with_name("tasks.json")


def load_tasks(path: Path = DEFAULT_MANIFEST) -> list[dict[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("schema_version") != 1 or not isinstance(data.get("tasks"), list):
        raise ValueError(f"invalid eval manifest: {path}")
    return list(data["tasks"])


def _git_commit_exists(root: Path, sha: str) -> bool:
    res = subprocess.run(
        ["git", "cat-file", "-e", f"{sha}^{{commit}}"],
        cwd=root,
        capture_output=True,
        check=False,
    )
    return res.returncode == 0


def _git_path_exists(root: Path, rev: str, rel_path: str) -> bool:
    res = subprocess.run(
        ["git", "cat-file", "-e", f"{rev}:{rel_path}"],
        cwd=root,
        capture_output=True,
        check=False,
    )
    return res.returncode == 0


def _verifier_test_paths(commands: Sequence[Sequence[str]]) -> list[str]:
    paths: list[str] = []
    for cmd in commands:
        for tok in cmd:
            if tok.endswith(".py") and "/tests/" in tok and tok not in paths:
                paths.append(tok)
    return paths


def _sync_verifier_tests(root: Path, worktree: Path, task: dict[str, Any]) -> None:
    """Restore canonical read-only verifier tests from fixed_commit before grading."""
    fixed = task["fixed_commit"]
    for rel in _verifier_test_paths(task["verify_commands"]):
        blob = subprocess.check_output(["git", "show", f"{fixed}:{rel}"], cwd=root)
        dst = worktree / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(blob)


def _git_head(root: Path) -> str:
    return subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=root, text=True
    ).strip()


def _run_verifiers(
    worktree: Path, commands: Sequence[Sequence[str]], env: dict[str, str]
) -> tuple[bool, float, list[dict[str, Any]]]:
    t0 = time.monotonic()
    steps: list[dict[str, Any]] = []
    all_ok = True
    for cmd in commands:
        st0 = time.monotonic()
        proc = subprocess.run(
            list(cmd),
            cwd=worktree,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        dt = round(time.monotonic() - st0, 2)
        tail = "\n".join((proc.stdout + "\n" + proc.stderr).strip().splitlines()[-12:])
        steps.append(
            {
                "command": shlex.join(cmd),
                "exit_code": proc.returncode,
                "duration_s": dt,
                "output_tail": tail,
            }
        )
        if proc.returncode != 0:
            all_ok = False
            break
    return all_ok, round(time.monotonic() - t0, 2), steps


def _eval_env(worktree: Path, root: Path) -> dict[str, str]:
    env = {
        **os.environ,
        "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring",
        "_TYPER_FORCE_DISABLE_TERMINAL": "1",
    }
    if worktree.resolve() != root.resolve():
        root_venv = root / ".venv"
        if root_venv.is_dir() and not (worktree / ".venv").is_dir():
            env.setdefault("UV_PROJECT_ENVIRONMENT", str(root_venv))
        src_paths = [str(worktree), str(worktree / "apps" / "backend" / "src")]
        src_paths.extend(str(p) for p in sorted(worktree.glob("packages/*/src")))
        existing = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = os.pathsep.join(
            [*src_paths, *([existing] if existing else [])]
        )
    return env


def _load_metrics(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return raw if isinstance(raw, dict) else {}


def run_baseline(root: Path, tasks: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Verify commit provenance and run every task's read-only verifier on HEAD."""
    head = _git_head(root)
    env = _eval_env(root, root)
    results: list[dict[str, Any]] = []
    for task in tasks:
        base_ok = _git_commit_exists(root, task["base_commit"])
        fixed_ok = _git_commit_exists(root, task["fixed_commit"])
        files_ok = fixed_ok and all(
            _git_path_exists(root, task["fixed_commit"], rel)
            for rel in _verifier_test_paths(task["verify_commands"])
        )
        ver_ok, ver_s, steps = _run_verifiers(root, task["verify_commands"], env)
        passed = base_ok and fixed_ok and files_ok and ver_ok
        results.append(
            {
                "id": task["id"],
                "title": task["title"],
                "category": task["category"],
                "skill": task["skill"],
                "base_commit": task["base_commit"],
                "fixed_commit": task["fixed_commit"],
                "commits_verified": base_ok and fixed_ok and files_ok,
                "pass_at_1": 1 if passed else 0,
                "turns": 0,
                "agent_duration_s": 0.0,
                "verify_duration_s": ver_s,
                "token_cost_usd": 0.0,
                "steps": steps,
            }
        )
    passed_count = sum(r["pass_at_1"] for r in results)
    return {
        "schema_version": 1,
        "mode": "baseline-verifier-audit",
        "evaluated_at_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "head_commit": head,
        "task_count": len(results),
        "passed_count": passed_count,
        "pass_at_1_rate": round(passed_count / len(results), 4) if results else 0.0,
        "total_verify_duration_s": round(
            sum(r["verify_duration_s"] for r in results), 2
        ),
        "results": results,
    }


def run_trajectory(
    root: Path, tasks: Sequence[dict[str, Any]], run_cmd_template: str
) -> dict[str, Any]:
    """Run an agent command in an isolated git worktree at each task's base_commit."""
    results: list[dict[str, Any]] = []
    for task in tasks:
        if not _git_commit_exists(root, task["base_commit"]):
            raise ValueError(
                f"task {task['id']} base_commit not found: {task['base_commit']}"
            )
        with tempfile.TemporaryDirectory(prefix=f"ditto-eval-{task['id']}-") as td:
            wt = Path(td) / "worktree"
            prompt_file = Path(td) / "prompt.txt"
            metrics_file = Path(td) / "agent_metrics.json"
            prompt_file.write_text(task["prompt"] + "\n", encoding="utf-8")
            subprocess.run(
                ["git", "worktree", "add", "--detach", str(wt), task["base_commit"]],
                cwd=root,
                check=True,
                capture_output=True,
                text=True,
            )
            try:
                env = _eval_env(wt, root)
                mapping = {
                    "worktree": str(wt),
                    "prompt": task["prompt"],
                    "prompt_file": str(prompt_file),
                    "metrics_file": str(metrics_file),
                    "task_id": task["id"],
                }
                agent_argv = [
                    tok.format(**mapping) for tok in shlex.split(run_cmd_template)
                ]
                at0 = time.monotonic()
                agent_proc = subprocess.run(
                    agent_argv,
                    cwd=wt,
                    env=env,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                agent_s = round(time.monotonic() - at0, 2)
                _sync_verifier_tests(root, wt, task)
                ver_ok, ver_s, steps = _run_verifiers(wt, task["verify_commands"], env)
                meta = _load_metrics(metrics_file)
                passed = agent_proc.returncode == 0 and ver_ok
                results.append(
                    {
                        "id": task["id"],
                        "title": task["title"],
                        "category": task["category"],
                        "skill": task["skill"],
                        "base_commit": task["base_commit"],
                        "fixed_commit": task["fixed_commit"],
                        "commits_verified": True,
                        "pass_at_1": 1 if passed else 0,
                        "turns": int(meta.get("turns", 1)),
                        "agent_duration_s": agent_s,
                        "verify_duration_s": ver_s,
                        "token_cost_usd": float(meta.get("token_cost_usd", 0.0)),
                        "agent_exit_code": agent_proc.returncode,
                        "steps": steps,
                    }
                )
            finally:
                subprocess.run(
                    ["git", "worktree", "remove", "--force", str(wt)],
                    cwd=root,
                    capture_output=True,
                    check=False,
                )
    passed_count = sum(r["pass_at_1"] for r in results)
    return {
        "schema_version": 1,
        "mode": "agent-trajectory-run",
        "evaluated_at_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "head_commit": _git_head(root),
        "task_count": len(results),
        "passed_count": passed_count,
        "pass_at_1_rate": round(passed_count / len(results), 4) if results else 0.0,
        "total_verify_duration_s": round(
            sum(r["verify_duration_s"] for r in results), 2
        ),
        "results": results,
    }


def render_markdown(report: dict[str, Any]) -> str:
    lines = [
        "# Ditto Local Trajectory-Level Agent Eval Report",
        "",
        f"- Mode: `{report['mode']}`",
        f"- Evaluated at (UTC): `{report['evaluated_at_utc']}`",
        f"- Repository HEAD: `{report['head_commit']}`",
        f"- Pass@1: **{report['passed_count']}/{report['task_count']}** "
        f"({report['pass_at_1_rate']:.1%})",
        f"- Total verify duration: **{report['total_verify_duration_s']:.2f}s**",
        "",
        "| Task ID | Category | Skill | Base -> Fixed | Pass@1 | Turns | "
        "Verify (s) | Token Cost ($) |",
        "| --- | --- | --- | --- | ---: | ---: | ---: | ---: |",
    ]
    for r in report["results"]:
        pair = f"`{r['base_commit'][:9]}` -> `{r['fixed_commit'][:9]}`"
        lines.append(
            f"| `{r['id']}` | `{r['category']}` | `{r['skill']}` | {pair} "
            f"| {r['pass_at_1']} | {r['turns']} | {r['verify_duration_s']:.2f} "
            f"| {r['token_cost_usd']:.4f} |"
        )
    lines.append("")
    lines.append("## Verification Commands & Provenance")
    lines.append("")
    for r in report["results"]:
        status = "PASS" if r["pass_at_1"] else "FAIL"
        lines.append(f"### `{r['id']}` — {r['title']} ({status})")
        lines.append("")
        for step in r["steps"]:
            lines.append(
                f"- `{step['command']}` -> exit `{step['exit_code']}` "
                f"in `{step['duration_s']:.2f}s`"
            )
        lines.append("")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    p.add_argument("--task", action="append", default=[], help="Filter by task ID")
    p.add_argument("--list", action="store_true", help="List tasks and exit")
    p.add_argument(
        "--verify-baseline",
        action="store_true",
        help="Verify git provenance and run read-only verifiers on current HEAD",
    )
    p.add_argument(
        "--run-cmd",
        default=None,
        help="Run local agent CLI command template inside isolated worktree",
    )
    p.add_argument("--json-out", type=Path, default=None)
    p.add_argument("--md-out", type=Path, default=None)
    args = p.parse_args(argv)

    tasks = load_tasks(args.manifest)
    if args.task:
        wanted = set(args.task)
        tasks = [t for t in tasks if t["id"] in wanted]
        if not tasks:
            print(f"No matching tasks for: {sorted(wanted)}", file=sys.stderr)
            return 2

    if args.list:
        for t in tasks:
            print(
                f"{t['id']:38s} [{t['category']}] "
                f"{t['base_commit'][:9]}..{t['fixed_commit'][:9]}  {t['title']}"
            )
        return 0

    if not args.verify_baseline and not args.run_cmd:
        p.error("specify one of --list, --verify-baseline, or --run-cmd")

    report = (
        run_trajectory(REPO_ROOT, tasks, args.run_cmd)
        if args.run_cmd
        else run_baseline(REPO_ROOT, tasks)
    )
    md = render_markdown(report)
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    if args.md_out:
        args.md_out.parent.mkdir(parents=True, exist_ok=True)
        args.md_out.write_text(md, encoding="utf-8")
    print(md)
    return 0 if report["passed_count"] == report["task_count"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
