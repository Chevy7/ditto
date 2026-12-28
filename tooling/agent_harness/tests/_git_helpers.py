"""Shared git fixture helpers for agent harness tests (isolating GIT_* env vars)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest


def clean_git_env() -> dict[str, str]:
    """Return a copy of the process environment without ``GIT_*`` overrides."""
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def isolate_git_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Isolate in-process CLI and replay calls just like fixture git commands."""
    for name in os.environ.keys() - clean_git_env().keys():
        monkeypatch.delenv(name)


def git(root: Path, *arguments: str) -> None:
    """Run git in ``root`` with inherited ``GIT_*`` environment variables stripped."""
    subprocess.run(
        ["git", *arguments],
        cwd=root,
        env=clean_git_env(),
        check=True,
        capture_output=True,
    )


def git_output(root: Path, *arguments: str) -> str:
    """Run git in ``root`` without ``GIT_*`` overrides and return stripped stdout."""
    return subprocess.check_output(
        ["git", *arguments],
        cwd=root,
        env=clean_git_env(),
        text=True,
    ).strip()


def init_repo(root: Path, branch: str = "main", *, empty_commit: bool = False) -> None:
    """Create a fresh git repository with deterministic author config."""
    root.mkdir(parents=True, exist_ok=True)
    git(root, "init", "-q", "-b", branch)
    git(root, "config", "user.email", "test@example.invalid")
    git(root, "config", "user.name", "Test")
    if empty_commit:
        git(root, "commit", "--allow-empty", "-qm", "fixture")
