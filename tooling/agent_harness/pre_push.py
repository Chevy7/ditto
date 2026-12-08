"""Verify push identity and report the explicit verification owed for the range.

The synchronous push path carries identity and scope checks only (#340).
``task verify-push`` runs what the change can reach: the tests that import the
changed modules, however indirectly, with lint, types and architecture over
the changed files and their importers (ADR 0011, 2026-12-08). ``--full`` runs
the whole ladder instead, and PR CI remains the authoritative merge gate.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from tooling.agent_harness.hook import (
    AffectedPlan,
    affected_plan,
    classify_diff,
    needs_full_check_fallback,
    prepare_fast_lane,
    run_affected,
    verification_commands,
)

_FULL_CHECK = [["task", "check"]]


@dataclass(frozen=True)
class PushScope:
    """Identity-checked facts of a push: what changed and against what."""

    level: str
    base: str
    paths: list[str]
    notes: list[str]


def _scan_push_paths(raw: list[str]) -> tuple[list[str], str | None]:
    """Parse ``diff --raw -z`` records; return (paths, mode-anomaly path)."""
    paths: list[str] = []
    for index in range(0, len(raw) - 1, 2):
        header, path = raw[index : index + 2]
        if any(
            mode.lstrip(":") not in {"100644", "000000"} for mode in header.split()[:2]
        ):
            return [], path
        paths.append(path)
    return paths, None


def _push_scope(
    root: Path,
    base: str,
    target: str,
    local_branch: str = "",
    *,
    default_target: str = "",
) -> PushScope:
    """Identity-check a push and return its changed paths and base.

    Raises ValueError on identity violations (dirty worktree, target not
    checked out). Missing history and mode anomalies fail closed inside the
    plan: they report no paths, and the caller owes the full gate.
    """
    git = _git_reader(root)
    if git("status", "--porcelain"):
        raise ValueError(
            "pre-push requires a clean worktree; commit or stash pending changes"
        )
    if not target and not base and local_branch:
        target = local_branch
    if not target and default_target:
        target = default_target
    if not target or git("rev-parse", target) != git("rev-parse", "HEAD"):
        raise ValueError("pre-push requires the pushed commit to be checked out")
    notes: list[str] = []
    if not base or not base.strip("0"):
        # New branch: no remote ref yet, so diff against the fork point with
        # the remote default branch instead of degrading to the full gate.
        try:
            base = git("merge-base", target, "origin/main")
        except subprocess.CalledProcessError:
            notes.append("no remote default branch to fork from; full gate required")
            return PushScope("missing-history", base, [], notes)
    try:
        raw = git("diff", "--raw", "-z", "--no-renames", base, target).split("\0")
    except subprocess.CalledProcessError:
        notes.append("push range not derivable from history; full gate required")
        return PushScope("missing-history", base, [], notes)
    paths, anomaly = _scan_push_paths(raw)
    if anomaly is not None:
        notes.append(f"non-plain file mode on {anomaly}; full gate required")
        return PushScope("mode-anomaly", base, [], notes)
    return PushScope(classify_diff(paths, root=root), base, paths, notes)


def _git_reader(root: Path):
    def git(*args: str) -> str:
        return subprocess.check_output(["git", *args], cwd=root, text=True).strip()

    return git


def push_verification_plan(
    root: Path,
    base: str,
    target: str,
    local_branch: str = "",
    *,
    default_target: str = "",
    resolve_usage: bool = True,
) -> tuple[str, list[list[str]], list[str]]:
    """Identity-check a push and return (level, explicit commands, notes).

    The commands are the whole ladder: what the developer owes before
    requesting review when the affected ladder does not apply. The hook itself
    only prints them. Missing history and mode anomalies fail closed to the
    full gate inside the plan. ``resolve_usage=False`` keeps planning side
    effect free (no AST usage scan): test-usage additions and the fast-lane
    completeness proof are then resolved by the explicit ``--verify`` entry.
    """
    scope = _push_scope(root, base, target, local_branch, default_target=default_target)
    # A range that cannot be classified owes the full gate; an empty one owes nothing.
    commands = (
        _FULL_CHECK
        if scope.level in {"missing-history", "mode-anomaly"}
        else verification_commands(
            scope.level, scope.paths, root=root, resolve_usage=resolve_usage
        )
    )
    return (
        scope.level,
        commands,
        [
            *scope.notes,
            *_deferred_scope_note(scope.level, resolve_usage),
        ],
    )


def affected_push_plan(
    root: Path,
    base: str,
    target: str,
    local_branch: str = "",
    *,
    default_target: str = "",
) -> AffectedPlan | None:
    """The affected plan for an identity-checked push, or None for the full ladder."""
    scope = _push_scope(root, base, target, local_branch, default_target=default_target)
    return affected_plan(scope.level, scope.paths, root=root, base=scope.base)


def _deferred_scope_note(level: str, resolve_usage: bool) -> list[str]:
    """Escalation note for scan-free backend plans (hook mode, #340/#317-C)."""
    if resolve_usage or level not in {"backend", "high-risk"}:
        return []
    return [
        "test-usage scan deferred to task verify-push: the plan lists the",
        "static closure only; verify may widen it and an owner without fast",
        "cases escalates to task check there",
    ]


def _sanitized_environment() -> dict[str, str]:
    # Git exports repository selectors to hooks; the check subprocesses must
    # not inherit them. Tests create foreign repositories.
    environment = {
        **os.environ,
        "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring",
    }
    for name in subprocess.check_output(
        ["git", "rev-parse", "--local-env-vars"], cwd=Path.cwd(), text=True
    ).splitlines():
        environment.pop(name, None)
    return environment


def _run_explicit_verification(
    commands: list[list[str]], root: Path, environment: dict[str, str]
) -> int:
    """Execute the owed commands; fail-closed escalation keeps completeness."""
    for command in commands:
        run_command, junit_path, scope_dirs = prepare_fast_lane(command)
        print("verify:", " ".join(run_command), flush=True)
        result = subprocess.run(run_command, cwd=root, env=environment, check=False)
        escalate = needs_full_check_fallback(
            command, result.returncode, junit_path, scope_dirs, root
        )
        if escalate and result.returncode == 0:
            print(
                "verify: fast-lane evidence incomplete "
                + "(a scope owner executed no case); running task check",
                flush=True,
            )
        if junit_path is not None:
            junit_path.unlink(missing_ok=True)
        if escalate:
            fallback = ["task", "check"]
            print("verify:", " ".join(fallback), flush=True)
            subprocess.run(fallback, cwd=root, env=environment, check=True)
            continue
        if result.returncode != 0:
            raise SystemExit(result.returncode)
    return 0


def main(argv: list[str] | None = None) -> int:
    """Print the identity-checked plan; ``--verify`` additionally runs it."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--verify",
        action="store_true",
        help="run the planned checks explicitly (pre-review verification)",
    )
    parser.add_argument(
        "--full",
        action="store_true",
        help="with --verify, run the whole ladder instead of the affected one",
    )
    args = parser.parse_args(argv)
    root = Path.cwd()
    from_ref = os.environ.get("PRE_COMMIT_FROM_REF", "")
    to_ref = os.environ.get("PRE_COMMIT_TO_REF", "")
    local_branch = os.environ.get("PRE_COMMIT_LOCAL_BRANCH", "")

    def report(message: str) -> None:
        # pre-commit hides a passing hook's stdout, but Git streams pre-push
        # stderr straight to the developer: the owed-verification plan must
        # stay visible on every successful push.
        print(message, file=sys.stderr, flush=True)

    try:
        if args.verify and not args.full:
            plan = affected_push_plan(
                root, from_ref, to_ref, local_branch, default_target="HEAD"
            )
            if plan is not None:
                return run_affected(root, plan, _sanitized_environment())
        level, commands, notes = push_verification_plan(
            root,
            from_ref,
            to_ref,
            local_branch,
            default_target="HEAD" if args.verify else "",
            resolve_usage=args.verify,
        )
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        report(f"pre-push: {error}")
        return 1
    for note in notes:
        report(f"pre-push: {note}")
    if not commands:
        report(
            f"pre-push: identity verified; scope '{level}' owes no local verification"
        )
        return 0
    report(f"pre-push: identity verified; scope '{level}'")
    report("pre-push: explicit verification owed before review:")
    for command in commands:
        report(f"pre-push:    {' '.join(command)}")
    if not args.verify:
        report("pre-push: run `task verify-push` for the tests the change can reach")
        report("pre-push: `task verify-push --full` runs every command above")
        report("pre-push: PR CI remains the authoritative merge gate")
        return 0
    return _run_explicit_verification(commands, root, _sanitized_environment())


if __name__ == "__main__":
    raise SystemExit(main())
