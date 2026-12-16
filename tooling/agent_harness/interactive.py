#!/usr/bin/env python3
"""Fast interactive host hooks for Codex and ZCode (Py3.9+ stdlib)."""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from types import FrameType
from typing import Any, NamedTuple

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tooling.agent_harness import policy as pm
from tooling.agent_harness.lease import authorize_paths

MAX_FEEDBACK, MAX_HOOK_INPUT, FORMAT_TIMEOUT_SECONDS = 6_000, 1_048_576, 5


class FormatResult(NamedTuple):
    ok: bool
    summary: str


def _deny(reason: str) -> dict[str, Any]:
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }


def _repo_root_for(directory: Path, fallback: Path, cache: dict[Path, Path]) -> Path:
    if directory in cache:
        return cache[directory]
    try:
        resolved = pm.git_root(directory)
    except (OSError, subprocess.SubprocessError):
        resolved = fallback
    cache[directory] = resolved
    return resolved


def _pre_tool_result(
    payload: dict[str, Any], root: Path, branch: str, *, now: datetime | None = None
) -> tuple[dict[str, Any], str]:
    try:
        if payload.get("tool_name") == "Bash":
            root_cache: dict[Path, Path] = {root: root}
            branch_by_root: dict[Path, str] = {root: branch}
            for tokens, directory in pm.shell_commands(payload, root):
                gcmd = pm.git_command(tokens, directory)
                cmd_dir = gcmd[2] if gcmd is not None else directory
                repo_root = (
                    _repo_root_for(cmd_dir, root, root_cache)
                    if gcmd is not None
                    else root
                )
                if repo_root in branch_by_root:
                    cmd_branch = branch_by_root[repo_root]
                else:
                    cmd_branch = pm.current_branch(repo_root)
                    branch_by_root[repo_root] = cmd_branch
                if v := pm.segment_violation(tokens, cmd_branch):
                    return _deny(f"Bash cwd {cmd_dir}: {v}"), "bash-policy"
                if gcmd is not None:
                    branch_by_root[repo_root] = pm.branch_after_git_segment(
                        tokens, cmd_branch
                    )
        grouped = pm.group_targets(pm.extract_edited_paths(payload, root), root)
        for target_root, paths in grouped.items():
            if not (decision := authorize_paths(target_root, paths, now=now)).allowed:
                msg = f"Target worktree {target_root}: {decision.reason}"
                return _deny(msg), "integrator-lease"
        return {}, str(payload.get("tool_name") or "unknown")
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as err:
        return _deny(
            f"PreToolUse could not establish authorization: {err}"
        ), "pre-tool-error"


def pre_tool_decision(
    payload: dict[str, Any], root: Path, branch: str, *, now: datetime | None = None
) -> dict[str, Any]:
    return _pre_tool_result(payload, root, branch, now=now)[0]


def _kill_pg(proc: subprocess.Popen[str]) -> None:
    try:
        os.killpg(proc.pid, signal.SIGTERM)
        proc.communicate(timeout=0.5)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.communicate()
    except ProcessLookupError:
        proc.communicate()


def _run_fmt(cmd: Sequence[str], cwd: Path, timeout_msg: str) -> FormatResult:
    with tempfile.TemporaryFile(mode="w+t") as tr:
        try:
            proc = subprocess.Popen(
                list(cmd),
                cwd=cwd,
                stdout=tr,
                stderr=subprocess.STDOUT,
                text=True,
                start_new_session=True,
            )
        except OSError as err:
            return FormatResult(False, f"Automatic formatting unavailable: {err}")
        try:
            proc.wait(timeout=FORMAT_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            _kill_pg(proc)
            return FormatResult(False, timeout_msg)
        except BaseException:
            _kill_pg(proc)
            raise
        tr.seek(0)
        return FormatResult(proc.returncode == 0, tr.read(MAX_FEEDBACK))


def post_edit(payload: dict[str, Any], root: Path) -> FormatResult:
    resp = payload.get("tool_response")
    if payload.get("is_error") is True or (
        isinstance(resp, dict) and resp.get("is_error") is True
    ):
        return FormatResult(True, "Failed edit; formatting skipped.")
    py = [p for p in pm.extract_python_paths(payload, root) if p.is_file()]
    web = [p for p in pm.extract_web_format_paths(payload, root) if p.is_file()]
    if not py and not web:
        return FormatResult(True, "No reliably parsed Python or Web file; skipped.")
    fails: list[str] = []
    for paths, is_web in ((py, False), (web, True)):
        if not paths:
            continue
        try:
            grouped = pm.group_targets([str(p) for p in paths], root)
        except ValueError as err:
            return FormatResult(False, str(err))
        for tr, rel in grouped.items():
            if is_web:
                tgts = [p[9:] for p in rel if pm.is_web_format_target(p)]
                if not tgts:
                    continue
                b = str(tr / "apps/web/node_modules/.bin/biome")
                cmd = [b, "format", "--write", "--no-errors-on-unmatched", "--", *tgts]
                cwd, msg = tr / "apps/web", "Web formatting timed out; run lint:fix."
            else:
                cmd = [str(tr / ".venv/bin/ruff"), "format", "--", *rel]
                cwd, msg = tr, "Formatting exceeded time budget; run task fmt."
            if not (res := _run_fmt(cmd, cwd, msg)).ok:
                fails.append(res.summary)
    return (
        FormatResult(False, "\n".join(fails)[-MAX_FEEDBACK:])
        if fails
        else FormatResult(True, "Formatting completed.")
    )


def stop_feedback(payload: dict[str, Any], root: Path) -> dict[str, Any]:
    if payload.get("stop_hook_active") is True:
        return {}
    try:
        paths = pm.changed_paths(root)
    except (OSError, RuntimeError, subprocess.SubprocessError) as err:
        return {
            "systemMessage": f"Unable to inspect pending changes: {err}"[-MAX_FEEDBACK:]
        }
    if not paths:
        return {}
    cls = pm.classify_diff(paths, root=root)
    msg = (
        f"Worktree has {len(paths)} pending paths ({cls}); Stop does not run "
        "or certify quality gates. Run task check-changed explicitly."
    )
    return {"systemMessage": msg}


def emit(value: dict[str, Any]) -> None:
    print(json.dumps(value, ensure_ascii=False))


def _cancel(_sig: int, _frame: FrameType | None) -> None:
    raise TimeoutError("hook cancelled or event deadline exceeded")


def _run_event(event: str, host: str, state: dict[str, bool]) -> int:
    t0 = time.monotonic()
    try:
        raw = sys.stdin.read(MAX_HOOK_INPUT + 1)
        if len(raw) > MAX_HOOK_INPUT or not isinstance(loaded := json.loads(raw), dict):
            raise ValueError("hook input invalid or exceeds 1 MiB")
        root = pm.git_root(pm.effective_cwd(loaded, Path.cwd()))
    except (OSError, ValueError, subprocess.SubprocessError) as err:
        msg = f"Cannot establish hook input/worktree: {err}"
        state["emitted"] = True
        emit(_deny(msg) if event == "pre-tool" else {"systemMessage": msg})
        return 0
    if event == "pre-tool":
        try:
            tool, tool_input = loaded.get("tool_name"), loaded.get("tool_input")
            if tool not in {"Bash", "Edit", "Write", "apply_patch"} or not isinstance(
                tool_input, dict
            ):
                raise ValueError("missing or unsupported tool_name/tool_input")
            if tool == "Bash" and not pm.command_from_payload(loaded):
                raise ValueError("Bash command is missing")
            if tool != "Bash" and not pm.extract_edited_paths(loaded, root):
                raise ValueError("write target is missing; provide an explicit path")
            output, rule = _pre_tool_result(loaded, root, pm.current_branch(root))
            outcome = "deny" if output else "allow"
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as err:
            outcome, rule = "deny", "pre-tool-error"
            output = _deny(f"PreToolUse could not establish authorization: {err}")
    elif event == "post-tool":
        res = post_edit(loaded, root)
        outcome, rule = ("ok" if res.ok else "fail"), "format"
        ctx = f"Formatting failed:\n{res.summary}"
        post = {"hookEventName": "PostToolUse", "additionalContext": ctx}
        output = {} if res.ok else {"hookSpecificOutput": post}
    else:
        output = stop_feedback(loaded, root)
        outcome, rule = ("warn" if output else "clean"), "stop"
    ms = round((time.monotonic() - t0) * 1000)
    telemetry = {"source": "hook", "host": host, "event": event} | {
        "outcome": outcome,
        "rule": rule,
        "duration_ms": ms,
    }
    pm.record_telemetry(root, telemetry)
    state["emitted"] = True
    emit(output)
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--event", required=True, choices=("pre-tool", "post-tool", "stop"))
    p.add_argument("--host", choices=("codex", "zcode", "generic"), default="codex")
    args = p.parse_args(argv)
    pt = signal.signal(signal.SIGTERM, _cancel)
    pa = signal.signal(signal.SIGALRM, _cancel)
    prev_t = signal.setitimer(signal.ITIMER_REAL, 2.5 if args.event == "stop" else 8)
    state = {"emitted": False}
    try:
        return _run_event(args.event, args.host, state)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as err:
        if not state["emitted"]:
            msg = f"{args.event} hook did not complete: {err}"
            state["emitted"] = True
            emit(_deny(msg) if args.event == "pre-tool" else {"systemMessage": msg})
        return 0
    finally:
        signal.signal(signal.SIGTERM, pt)
        signal.setitimer(signal.ITIMER_REAL, *prev_t)
        signal.signal(signal.SIGALRM, pa)


if __name__ == "__main__":
    raise SystemExit(main())
