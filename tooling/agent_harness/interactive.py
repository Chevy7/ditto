#!/usr/bin/env python3
"""Fast interactive host hooks (PreToolUse, PostToolUse, Stop) for Codex and ZCode.

Strictly Python 3.9+ stdlib only so macOS system Python (/usr/bin/python3) runs
with <30ms cold start and zero third-party dependencies.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import signal
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from types import FrameType
from typing import Any

try:
    from .lease import authorize_paths
    from .policy import (
        changed_paths,
        classify_diff,
        command_from_payload,
        current_branch,
        effective_cwd,
        extract_edited_paths,
        extract_python_paths,
        extract_web_format_paths,
        git_directory,
        git_invocation,
        git_root,
        group_targets,
        is_web_format_target,
        policy_violation,
        shell_commands,
    )
except ImportError:  # Direct script execution.
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from tooling.agent_harness.lease import authorize_paths
    from tooling.agent_harness.policy import (
        changed_paths,
        classify_diff,
        command_from_payload,
        current_branch,
        effective_cwd,
        extract_edited_paths,
        extract_python_paths,
        extract_web_format_paths,
        git_directory,
        git_invocation,
        git_root,
        group_targets,
        is_web_format_target,
        policy_violation,
        shell_commands,
    )

MAX_FEEDBACK = 6_000
MAX_HOOK_INPUT = 1_048_576
FORMAT_TIMEOUT_SECONDS = 5


@dataclass(frozen=True)
class FormatResult:
    """Result of a non-blocking PostToolUse formatting invocation."""

    ok: bool
    summary: str


def _deny(reason: str) -> dict[str, Any]:
    """Emit the standard PreToolUse deny response supported by Codex and ZCode."""
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }


def pre_tool_decision(
    payload: dict[str, Any],
    root: Path,
    branch: str,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Apply command policy and protected-path lease policy before a tool runs."""
    if payload.get("tool_name") == "Bash":
        for tokens, directory in shell_commands(payload, root):
            command_directory = git_directory(tokens, directory)
            command_branch = branch
            if command_directory != root and git_invocation(tokens) is not None:
                command_branch = current_branch(command_directory)
            if violation := policy_violation(shlex.join(tokens), command_branch):
                return _deny(f"Bash cwd {command_directory}: {violation}")
    grouped = group_targets(extract_edited_paths(payload, root), root)
    for target_root, paths in grouped.items():
        decision = authorize_paths(target_root, paths, now=now)
        if not decision.allowed:
            return _deny(f"Target worktree {target_root}: {decision.reason}")
    return {}


def _terminate_formatter(process: subprocess.Popen[str]) -> None:
    """Reap this formatter and its POSIX descendants before returning to the host."""
    try:
        if os.name == "posix":
            os.killpg(process.pid, signal.SIGTERM)
        else:
            subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=0.5,
                check=False,
            )
            process.terminate()
        process.communicate(timeout=0.5)
    except subprocess.TimeoutExpired:
        if os.name == "posix":
            os.killpg(process.pid, signal.SIGKILL)
        else:
            process.kill()
        process.communicate()
    except ProcessLookupError:
        process.communicate()


def _run_formatter(
    command: Sequence[str], cwd: Path, *, timeout_message: str
) -> FormatResult:
    with tempfile.TemporaryFile(mode="w+t") as transcript:
        try:
            process = subprocess.Popen(
                list(command),
                cwd=cwd,
                stdout=transcript,
                stderr=subprocess.STDOUT,
                text=True,
                start_new_session=True,
            )
        except OSError as error:
            return FormatResult(False, f"Automatic formatting unavailable: {error}")
        try:
            process.wait(timeout=FORMAT_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            _terminate_formatter(process)
            return FormatResult(False, timeout_message)
        except BaseException:
            _terminate_formatter(process)
            raise
        transcript.seek(0)
        output = transcript.read(MAX_FEEDBACK)
    return FormatResult(process.returncode == 0, output)


def _format_python_repository(root: Path, relative: Sequence[str]) -> FormatResult:
    ruff = root / ".venv" / ("Scripts/ruff.exe" if os.name == "nt" else "bin/ruff")
    return _run_formatter(
        [str(ruff), "format", "--", *relative],
        root,
        timeout_message="Formatting exceeded time budget; run task fmt explicitly.",
    )


def _format_web_repository(root: Path, relative: Sequence[str]) -> FormatResult:
    web_targets = [
        path.removeprefix("apps/web/")
        for path in relative
        if is_web_format_target(path)
    ]
    if not web_targets:
        return FormatResult(True, "No Biome-managed Web file; formatting skipped.")
    biome_name = "biome.cmd" if os.name == "nt" else "biome"
    biome = root / "apps/web/node_modules/.bin" / biome_name
    return _run_formatter(
        [
            str(biome),
            "format",
            "--write",
            "--no-errors-on-unmatched",
            "--",
            *web_targets,
        ],
        root / "apps/web",
        timeout_message=(
            "Web formatting exceeded time budget; run bun run lint:fix in apps/web."
        ),
    )


def _format_grouped_paths(
    paths: Sequence[Path],
    root: Path,
    formatter: Any,
    failures: list[str],
) -> FormatResult | None:
    if not paths:
        return None
    try:
        grouped = group_targets([str(path) for path in paths], root)
    except ValueError as error:
        return FormatResult(False, str(error))
    for target_root, relative in grouped.items():
        result = formatter(target_root, relative)
        if not result.ok:
            failures.append(result.summary)
    return None


def post_edit(payload: dict[str, Any], root: Path) -> FormatResult:
    """Format exact edited Python and Web files without installing an environment."""
    if payload.get("is_error") is True or (
        isinstance(payload.get("tool_response"), dict)
        and payload["tool_response"].get("is_error") is True
    ):
        return FormatResult(True, "Failed edit; formatting skipped.")

    py_paths = [path for path in extract_python_paths(payload, root) if path.is_file()]
    web_paths = [
        path for path in extract_web_format_paths(payload, root) if path.is_file()
    ]
    if not py_paths and not web_paths:
        return FormatResult(
            True, "No reliably parsed Python or Web file; automatic formatting skipped."
        )

    failures: list[str] = []
    for paths, formatter in (
        (py_paths, _format_python_repository),
        (web_paths, _format_web_repository),
    ):
        if error_result := _format_grouped_paths(paths, root, formatter, failures):
            return error_result

    if failures:
        return FormatResult(False, "\n".join(failures)[-MAX_FEEDBACK:])
    return FormatResult(True, "Formatting completed.")


def stop_feedback(payload: dict[str, Any], root: Path) -> dict[str, Any]:
    """Keep conversation completion independent of project tooling and CI."""
    if payload.get("stop_hook_active") is True:
        return {}
    try:
        paths = changed_paths(root)
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        return {
            "systemMessage": f"Unable to inspect pending changes: {error}"[
                -MAX_FEEDBACK:
            ]
        }
    if not paths:
        return {}
    return {
        "systemMessage": (
            f"Worktree has {len(paths)} pending paths "
            + f"({classify_diff(paths, root=root)}); "
            + "these may predate this task. Stop does not run or certify quality "
            + "gates. For code changes, run task check-changed explicitly "
            + "and report actual results."
        )
    }


def emit(value: dict[str, Any]) -> None:
    print(json.dumps(value, ensure_ascii=False))


def _emit_pre_tool(payload: dict[str, Any], root: Path) -> None:
    try:
        tool = payload.get("tool_name")
        if tool not in {"Bash", "Edit", "Write", "apply_patch"}:
            raise ValueError("missing or unsupported tool_name")
        tool_input = payload.get("tool_input")
        if not isinstance(tool_input, dict):
            raise ValueError("tool_input must be an object")
        if tool == "Bash" and not command_from_payload(payload):
            raise ValueError("Bash command is missing")
        if tool in {"Edit", "Write", "apply_patch"} and not extract_edited_paths(
            payload, root
        ):
            raise ValueError("write target is missing; provide an explicit path")
        emit(pre_tool_decision(payload, root, current_branch(root)))
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        emit(_deny(f"PreToolUse could not establish authorization: {error}"))


def _cancel_hook(_signal: int, _frame: FrameType | None) -> None:
    raise TimeoutError("hook cancelled or event deadline exceeded")


def _run_event(event: str) -> int:
    try:
        raw = sys.stdin.read(MAX_HOOK_INPUT + 1)
        if len(raw) > MAX_HOOK_INPUT:
            raise ValueError("hook input exceeds 1 MiB")
        loaded = json.loads(raw)
        if not isinstance(loaded, dict):
            raise ValueError("hook payload must be an object")
        payload: dict[str, Any] = loaded
        root = git_root(effective_cwd(payload, Path.cwd()))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        message = f"Cannot establish hook input/worktree: {error}"
        emit(_deny(message) if event == "pre-tool" else {"systemMessage": message})
        return 0

    if event == "pre-tool":
        _emit_pre_tool(payload, root)
        return 0

    if event == "post-tool":
        result = post_edit(payload, root)
        if result.ok:
            emit({})
        else:
            emit(
                {
                    "hookSpecificOutput": {
                        "hookEventName": "PostToolUse",
                        "additionalContext": (
                            f"Automatic formatting did not complete:\n{result.summary}"
                        ),
                    },
                }
            )
        return 0

    emit(stop_feedback(payload, root))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--event",
        required=True,
        choices=("pre-tool", "post-tool", "stop"),
    )
    parser.add_argument("--host", choices=("codex", "zcode"), default="codex")
    args = parser.parse_args(argv)

    previous = signal.signal(signal.SIGTERM, _cancel_hook)
    previous_alarm = None
    previous_timer = None
    if os.name == "posix":
        previous_alarm = signal.signal(signal.SIGALRM, _cancel_hook)
        previous_timer = signal.setitimer(
            signal.ITIMER_REAL, 2.5 if args.event == "stop" else 8
        )
    try:
        return _run_event(args.event)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        message = f"{args.event} hook did not complete: {error}"
        emit(_deny(message) if args.event == "pre-tool" else {"systemMessage": message})
        return 0
    finally:
        signal.signal(signal.SIGTERM, previous)
        if previous_alarm is not None and previous_timer is not None:
            signal.setitimer(signal.ITIMER_REAL, *previous_timer)
            signal.signal(signal.SIGALRM, previous_alarm)


if __name__ == "__main__":
    raise SystemExit(main())
