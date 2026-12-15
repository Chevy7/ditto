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
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_MANIFEST = Path(__file__).with_name("tasks.json")
_LINK_REL_PATHS = ("node_modules", "apps/web/node_modules")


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


def _git_head(root: Path) -> str:
    return subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=root, text=True
    ).strip()


def _verifier_restore_paths(
    root: Path, rev: str, commands: Sequence[Sequence[str]]
) -> list[str]:
    """Collect all test files and `-m <module>` verifiers to restore read-only."""
    paths: list[str] = []
    for cmd in commands:
        for idx, tok in enumerate(cmd):
            if tok.endswith(".py") and "/tests/" in tok and tok not in paths:
                paths.append(tok)
            if tok == "-m" and idx + 1 < len(cmd):
                mod = cmd[idx + 1].replace(".", "/")
                for cand in (f"{mod}.py", f"{mod}/__init__.py"):
                    if _git_path_exists(root, rev, cand) and cand not in paths:
                        paths.append(cand)
                        break
    return paths


def _sync_verifier_files(root: Path, worktree: Path, task: dict[str, Any]) -> None:
    """Restore canonical read-only verifier files from base_commit before grading."""
    rev = task["base_commit"]
    for rel in _verifier_restore_paths(root, rev, task["verify_commands"]):
        blob = subprocess.check_output(["git", "show", f"{rev}:{rel}"], cwd=root)
        dst = worktree / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(blob)


def _eval_env(worktree: Path, root: Path, site_dir: Path) -> dict[str, str]:
    """Build isolated env that binds worktree src and strips root editable .pth."""
    env = {
        **os.environ,
        "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring",
        "_TYPER_FORCE_DISABLE_TERMINAL": "1",
    }
    shim_bin = root / ".cache" / "toolchains" / "bin"
    if shim_bin.is_dir():
        env["PATH"] = os.pathsep.join([str(shim_bin), env.get("PATH", "")])
    root_venv = root / ".venv"
    if root_venv.is_dir() and not (worktree / ".venv").is_dir():
        env["UV_PROJECT_ENVIRONMENT"] = str(root_venv)
    if worktree.resolve() != root.resolve():
        r_res = str(root.resolve())
        v_res = str(root_venv.resolve())
        (site_dir / "sitecustomize.py").write_text(
            "import os, sys\n"
            f"_R, _V = {r_res!r}, {v_res!r}\n"
            "def _keep(p):\n"
            "    if not p: return True\n"
            "    rp = os.path.realpath(p)\n"
            "    if rp == _V or rp.startswith(_V + os.sep): return True\n"
            "    return not (rp == _R or rp.startswith(_R + os.sep))\n"
            "sys.path[:] = [p for p in sys.path if _keep(p)]\n",
            encoding="utf-8",
        )
        src_paths = [
            str(site_dir),
            str(worktree),
            str(worktree / "apps" / "backend" / "src"),
            *(str(p) for p in sorted(worktree.glob("packages/*/src"))),
        ]
        existing = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = os.pathsep.join(
            [*src_paths, *([existing] if existing else [])]
        )
    return env


@contextmanager
def _isolated_worktree(
    root: Path, base_commit: str, task_id: str
) -> Iterator[tuple[Path, Path, dict[str, str]]]:
    with tempfile.TemporaryDirectory(prefix=f"ditto-eval-{task_id}-") as td:
        td_path = Path(td)
        wt = td_path / "worktree"
        site_dir = td_path / "site"
        site_dir.mkdir()
        subprocess.run(
            ["git", "worktree", "add", "--detach", str(wt), base_commit],
            cwd=root,
            check=True,
            capture_output=True,
            text=True,
        )
        linked: list[Path] = []
        try:
            for rel in _LINK_REL_PATHS:
                src, dst = root / rel, wt / rel
                if src.is_dir() and not dst.exists():
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    dst.symlink_to(src)
                    linked.append(dst)
            yield td_path, wt, _eval_env(wt, root, site_dir)
        finally:
            for dst in linked:
                if dst.is_symlink():
                    dst.unlink()
            subprocess.run(
                ["git", "worktree", "remove", "--force", str(wt)],
                cwd=root,
                capture_output=True,
                check=False,
            )


def _apply_patch(wt: Path, patch_file: Path, *, reverse: bool = False) -> None:
    cmd = ["git", "apply", *(["-R"] if reverse else []), str(patch_file)]
    subprocess.run(cmd, cwd=wt, check=True, capture_output=True, text=True)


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


def _load_metrics(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _build_report(
    root: Path, mode: str, results: list[dict[str, Any]]
) -> dict[str, Any]:
    count = len(results)
    if mode == "suite-integrity-audit":
        passed = sum(1 for r in results if r["suite_integrity_ok"])
        return {
            "schema_version": 1,
            "mode": mode,
            "evaluated_at_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "head_commit": _git_head(root),
            "task_count": count,
            "passed_count": passed,
            "faulty_fail_count": sum(1 for r in results if r["faulty_failed"]),
            "gold_pass_count": sum(1 for r in results if r["gold_passed"]),
            "pass_at_1_rate": None,
            "total_verify_duration_s": round(
                sum(r["verify_duration_s"] for r in results), 2
            ),
            "results": results,
        }
    passed = sum(int(r["pass_at_1"]) for r in results)
    return {
        "schema_version": 1,
        "mode": mode,
        "evaluated_at_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "head_commit": _git_head(root),
        "task_count": count,
        "passed_count": passed,
        "pass_at_1_rate": round(passed / count, 4) if count else 0.0,
        "total_verify_duration_s": round(
            sum(r["verify_duration_s"] for r in results), 2
        ),
        "results": results,
    }


def _patch_path(manifest: Path, task: dict[str, Any]) -> Path:
    return (manifest.parent / task["fault_patch"]).resolve()


def run_suite_audit(
    root: Path, manifest: Path, tasks: Sequence[dict[str, Any]]
) -> dict[str, Any]:
    """Prove each task fails on fault_patch and passes on gold in worktrees."""
    results: list[dict[str, Any]] = []
    for task in tasks:
        base_ok = _git_commit_exists(root, task["base_commit"])
        hist_ok = _git_commit_exists(root, task["historical_fix_commit"])
        patch_file = _patch_path(manifest, task)
        if not (base_ok and hist_ok and patch_file.is_file()):
            raise ValueError(f"invalid task provenance/patch for {task['id']}")
        with _isolated_worktree(root, task["base_commit"], task["id"]) as (
            _td,
            wt,
            env,
        ):
            _apply_patch(wt, patch_file)
            fault_ok, fault_s, fault_steps = _run_verifiers(
                wt, task["verify_commands"], env
            )
            _apply_patch(wt, patch_file, reverse=True)
            gold_ok, gold_s, gold_steps = _run_verifiers(
                wt, task["verify_commands"], env
            )
        faulty_failed = not fault_ok
        results.append(
            {
                "id": task["id"],
                "title": task["title"],
                "category": task["category"],
                "skill": task["skill"],
                "base_commit": task["base_commit"],
                "historical_fix_commit": task["historical_fix_commit"],
                "fault_patch": task["fault_patch"],
                "commits_verified": True,
                "faulty_failed": faulty_failed,
                "gold_passed": gold_ok,
                "suite_integrity_ok": faulty_failed and gold_ok,
                "verify_duration_s": round(fault_s + gold_s, 2),
                "fault_steps": fault_steps,
                "steps": gold_steps,
            }
        )
    return _build_report(root, "suite-integrity-audit", results)


def run_trajectory(
    root: Path, manifest: Path, tasks: Sequence[dict[str, Any]], run_cmd_template: str
) -> dict[str, Any]:
    """Run a local agent CLI in an isolated worktree with fault_patch applied."""
    results: list[dict[str, Any]] = []
    for task in tasks:
        if not _git_commit_exists(root, task["base_commit"]):
            raise ValueError(
                f"task {task['id']} base_commit not found: {task['base_commit']}"
            )
        patch_file = _patch_path(manifest, task)
        with _isolated_worktree(root, task["base_commit"], task["id"]) as (
            td,
            wt,
            env,
        ):
            _apply_patch(wt, patch_file)
            prompt_file = td / "prompt.txt"
            metrics_file = td / "agent_metrics.json"
            prompt_file.write_text(task["prompt"] + "\n", encoding="utf-8")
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
            _sync_verifier_files(root, wt, task)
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
                    "historical_fix_commit": task["historical_fix_commit"],
                    "fault_patch": task["fault_patch"],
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
    return _build_report(root, "agent-trajectory-run", results)


def render_markdown(report: dict[str, Any]) -> str:
    is_audit = report["mode"] == "suite-integrity-audit"
    lines = [
        "# Ditto Local Trajectory-Level Agent Eval Report",
        "",
        f"- Mode: `{report['mode']}`",
        f"- Evaluated at (UTC): `{report['evaluated_at_utc']}`",
        f"- Repository HEAD: `{report['head_commit']}`",
    ]
    dur_line = f"- Total verify duration: **{report['total_verify_duration_s']:.2f}s**"
    if is_audit:
        passed, total = report["passed_count"], report["task_count"]
        lines.extend(
            [
                f"- Suite Integrity: **{passed}/{total}**"
                f" (faulty_fail={report['faulty_fail_count']}/{total},"
                f" gold_pass={report['gold_pass_count']}/{total})",
                "- Live Agent Pass@1: `N/A` (use `--run-cmd` to benchmark a model)",
                dur_line,
                "",
                "| Task ID | Category | Skill | Historical Fix | Faulty Fails | "
                "Gold Passes | Verify (s) |",
                "| --- | --- | --- | --- | :---: | :---: | ---: |",
            ]
        )
        for r in report["results"]:
            lines.append(
                f"| `{r['id']}` | `{r['category']}` | `{r['skill']}` "
                f"| `{r['historical_fix_commit'][:9]}` "
                f"| {'PASS' if r['faulty_failed'] else 'FAIL'} "
                f"| {'PASS' if r['gold_passed'] else 'FAIL'} "
                f"| {r['verify_duration_s']:.2f} |"
            )
    else:
        lines.extend(
            [
                f"- Pass@1: **{report['passed_count']}/{report['task_count']}** "
                f"({report['pass_at_1_rate']:.1%})",
                dur_line,
                "",
                "| Task ID | Category | Skill | Historical Fix | Pass@1 | Turns | "
                "Verify (s) | Token Cost ($) |",
                "| --- | --- | --- | --- | ---: | ---: | ---: | ---: |",
            ]
        )
        for r in report["results"]:
            lines.append(
                f"| `{r['id']}` | `{r['category']}` | `{r['skill']}` "
                f"| `{r['historical_fix_commit'][:9]}` "
                f"| {r['pass_at_1']} | {r['turns']} | {r['verify_duration_s']:.2f} "
                f"| {r['token_cost_usd']:.4f} |"
            )
    lines.extend(["", "## Verification Commands & Provenance", ""])
    for r in report["results"]:
        ok = r["suite_integrity_ok"] if is_audit else bool(r["pass_at_1"])
        lines.append(f"### `{r['id']}` — {r['title']} ({'PASS' if ok else 'FAIL'})")
        lines.append("")
        if is_audit:
            for step in r["fault_steps"]:
                lines.append(
                    f"- [faulty] `{step['command']}` -> exit `{step['exit_code']}` "
                    f"in `{step['duration_s']:.2f}s`"
                )
        for step in r["steps"]:
            tag = "[gold] " if is_audit else ""
            lines.append(
                f"- {tag}`{step['command']}` -> exit `{step['exit_code']}` "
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
        help="Verify every task fails on fault_patch and passes on gold in worktrees",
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
                f"hist={t['historical_fix_commit'][:9]}  {t['title']}"
            )
        return 0

    if not args.verify_baseline and not args.run_cmd:
        p.error("specify one of --list, --verify-baseline, or --run-cmd")

    report = (
        run_trajectory(REPO_ROOT, args.manifest, tasks, args.run_cmd)
        if args.run_cmd
        else run_suite_audit(REPO_ROOT, args.manifest, tasks)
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
