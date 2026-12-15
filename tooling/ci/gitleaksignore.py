"""Fail-closed .gitleaksignore liveness validator (pure stdlib; runs before .venv)."""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path, PurePosixPath

_ENTRY_RE = re.compile(
    r"^(?:(?P<sha>[0-9a-f]{40}):)?(?P<path>.+):(?P<rule>[a-z0-9-]+):(?P<line>[1-9][0-9]*)$"
)
_GIT_TIMEOUT_SECONDS = 60


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    git = shutil.which("git") or "git"
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    return subprocess.run(  # noqa: S603 - fixed git executable
        [git, *args],
        cwd=root,
        env=env,
        capture_output=True,
        timeout=_GIT_TIMEOUT_SECONDS,
        check=False,
    )


def load_gitleaksignore_entries(root: Path) -> list[str]:
    """Return active non-comment entries from ``root/.gitleaksignore``."""
    path = root / ".gitleaksignore"
    return [
        line.strip()
        for line in path.read_text("utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]


def _resolve_active_entries(
    resolved_root: Path, entries: Sequence[str] | None
) -> tuple[list[str], list[str]]:
    if entries is None:
        ignore_file = resolved_root / ".gitleaksignore"
        if not ignore_file.is_file():
            return [], ["missing .gitleaksignore"]
        active = load_gitleaksignore_entries(resolved_root)
    else:
        active = [e.strip() for e in entries if e.strip()]
    if not active:
        return [], ["empty .gitleaksignore"]
    seen: set[str] = set()
    dups = [
        f"duplicate: {entry}"
        for entry in active
        if entry in seen or seen.add(entry) is not None
    ]
    return active, dups


def _load_reachable_commits(
    resolved_root: Path, *, require_full_history: bool
) -> tuple[set[str] | None, str | None]:
    shallow = _git(resolved_root, "rev-parse", "--is-shallow-repository")
    if shallow.returncode != 0:
        return None, "git rev-parse --is-shallow-repository failed"
    if shallow.stdout.decode(errors="replace").strip() != "false":
        if require_full_history:
            return (
                None,
                "shallow repository cannot verify commit-level .gitleaksignore entries",
            )
        return None, None
    rev_list = _git(resolved_root, "rev-list", "--all")
    if rev_list.returncode != 0:
        return None, "git rev-list --all failed"
    return set(rev_list.stdout.decode(errors="replace").splitlines()), None


def _is_canonical_rel_posix(rel: str) -> bool:
    """Return True iff ``rel`` is a normalized repo-relative POSIX path."""
    if (
        not rel
        or "\\" in rel
        or "\x00" in rel
        or rel.startswith("/")
        or rel.endswith("/")
    ):
        return False
    parts = rel.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        return False
    return PurePosixPath(rel).as_posix() == rel


def _validate_commit_entry(
    resolved_root: Path,
    entry: str,
    sha: str,
    rel: str,
    line_no: int,
    reachable: set[str] | None,
    blob_lines: dict[tuple[str, str], int | None],
) -> str | None:
    if reachable is None:
        return None
    if sha not in reachable:
        return f"orphan commit: {entry}"
    key = (sha, rel)
    if key not in blob_lines:
        shown = _git(resolved_root, "cat-file", "blob", f"{sha}:{rel}")
        blob_lines[key] = (
            len(shown.stdout.splitlines()) if shown.returncode == 0 else None
        )
    count = blob_lines[key]
    return (
        None
        if count is not None and 1 <= line_no <= count
        else f"commit blob/line: {entry}"
    )


def _validate_entry(
    resolved_root: Path,
    entry: str,
    reachable: set[str] | None,
    blob_lines: dict[tuple[str, str], int | None],
) -> str | None:
    match = _ENTRY_RE.fullmatch(entry)
    if match is None:
        return f"syntax: {entry}"
    sha, rel, line_no = (
        match.group("sha"),
        match.group("path"),
        int(match.group("line")),
    )
    if not _is_canonical_rel_posix(rel):
        return f"non-canonical path: {entry}"
    if sha is None:
        target = (resolved_root / rel).resolve()
        valid = (
            target.is_relative_to(resolved_root)
            and target.is_file()
            and 1 <= line_no <= len(target.read_bytes().splitlines())
        )
        return None if valid else f"tree: {entry}"
    return _validate_commit_entry(
        resolved_root, entry, sha, rel, line_no, reachable, blob_lines
    )


def validate_gitleaksignore(
    root: Path,
    *,
    require_full_history: bool = True,
    entries: Sequence[str] | None = None,
) -> list[str]:
    """Verify every .gitleaksignore entry is live on tree and reachable history."""
    resolved_root = root.resolve()
    active, errors = _resolve_active_entries(resolved_root, entries)
    if not active:
        return errors

    reachable, history_err = _load_reachable_commits(
        resolved_root, require_full_history=require_full_history
    )
    if history_err is not None:
        return [*errors, history_err]

    blob_lines: dict[tuple[str, str], int | None] = {}
    for entry in active:
        if err := _validate_entry(resolved_root, entry, reachable, blob_lines):
            errors.append(err)
    return errors


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for .gitleaksignore liveness verification."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--require-full-history", action="store_true")
    args = parser.parse_args(argv)
    errors = validate_gitleaksignore(
        args.root, require_full_history=args.require_full_history
    )
    if errors:
        sys.stderr.write(
            "stale or invalid .gitleaksignore entries:\n" + "\n".join(errors) + "\n"
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
