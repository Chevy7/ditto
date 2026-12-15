"""Shared git fixture helpers for agent harness tests (isolating GIT_* env vars)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path


def git(root: Path, *arguments: str) -> None:
    """Run git in ``root`` with inherited ``GIT_*`` environment variables stripped."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    subprocess.run(
        ["git", *arguments],
        cwd=root,
        env=env,
        check=True,
        capture_output=True,
    )


def init_repo(root: Path, branch: str = "main", *, empty_commit: bool = False) -> None:
    """Create a fresh git repository with deterministic author config."""
    root.mkdir(parents=True, exist_ok=True)
    git(root, "init", "-q", "-b", branch)
    git(root, "config", "user.email", "test@example.invalid")
    git(root, "config", "user.name", "Test")
    if empty_commit:
        git(root, "commit", "--allow-empty", "-qm", "fixture")
