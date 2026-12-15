"""Tests for full-history and tree-level .gitleaksignore liveness validation."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from tooling.ci.gitleaksignore import main, validate_gitleaksignore

ROOT = Path(__file__).resolve().parents[3]


def _git(cwd: Path, *args: str) -> str:
    git = shutil.which("git")
    assert git is not None
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    proc = subprocess.run(  # noqa: S603 - test git helper
        [git, *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _init_repo(repo: Path) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "T")
    _git(repo, "config", "user.email", "t@e")
    (repo / "sample.txt").write_text("line1\nline2\n", "utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "init")
    return _git(repo, "rev-parse", "HEAD")


def test_validate_gitleaksignore_accepts_live_entries_and_rejects_stale_ones(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    sha = _init_repo(repo)
    (repo / ".gitleaksignore").write_text(
        f"# header\n{sha}:sample.txt:generic-api-key:2\nsample.txt:generic-api-key:1\n",
        "utf-8",
    )
    assert validate_gitleaksignore(repo, require_full_history=True) == []

    bad_entries = [
        f"{'0' * 40}:sample.txt:rule:1",
        f"{sha}:missing.txt:rule:1",
        f"{sha}:sample.txt:rule:9",
        "missing.txt:rule:1",
        "sample.txt:rule:9",
        "not-a-valid-entry",
        "sample.txt:rule:1",
        "sample.txt:rule:1",
    ]
    errors = validate_gitleaksignore(
        repo, require_full_history=True, entries=bad_entries
    )
    assert any("orphan commit" in e for e in errors)
    assert any("commit blob/line" in e and "missing.txt" in e for e in errors)
    assert any("commit blob/line" in e and ":9" in e for e in errors)
    assert any("tree" in e and "missing.txt" in e for e in errors)
    assert any("tree" in e and ":9" in e for e in errors)
    assert any("syntax" in e for e in errors)
    assert any("duplicate" in e for e in errors)


def test_validate_gitleaksignore_fails_closed_on_shallow_repo_when_required(
    tmp_path: Path,
) -> None:
    origin = tmp_path / "origin"
    sha0 = _init_repo(origin)
    (origin / "sample.txt").write_text("line1\nline2\nline3\n", "utf-8")
    _git(origin, "add", ".")
    _git(origin, "commit", "-qm", "second")

    shallow = tmp_path / "shallow"
    _git(tmp_path, "clone", "--depth=1", f"file://{origin}", str(shallow))
    (shallow / ".gitleaksignore").write_text(
        f"{sha0}:sample.txt:generic-api-key:1\nsample.txt:generic-api-key:1\n",
        "utf-8",
    )
    errors = validate_gitleaksignore(shallow, require_full_history=True)
    assert any("shallow" in e for e in errors)
    assert validate_gitleaksignore(shallow, require_full_history=False) == []


def test_gitleaksignore_cli_exit_codes_and_live_repo(tmp_path: Path) -> None:
    repo = tmp_path / "cli"
    sha = _init_repo(repo)
    (repo / ".gitleaksignore").write_text(
        f"{sha}:sample.txt:generic-api-key:1\n", "utf-8"
    )
    assert main(["--root", str(repo), "--require-full-history"]) == 0

    (repo / ".gitleaksignore").write_text(
        f"{'f' * 40}:sample.txt:generic-api-key:1\n", "utf-8"
    )
    assert main(["--root", str(repo), "--require-full-history"]) == 1

    is_shallow = _git(ROOT, "rev-parse", "--is-shallow-repository") == "true"
    cli_args = [sys.executable, "-m", "tooling.ci.gitleaksignore"]
    if not is_shallow:
        cli_args.append("--require-full-history")
    proc = subprocess.run(  # noqa: S603 - test CLI invocation
        cli_args,
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    if is_shallow:
        strict = subprocess.run(
            [
                sys.executable,
                "-m",
                "tooling.ci.gitleaksignore",
                "--require-full-history",
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        assert strict.returncode == 1
        assert "shallow" in strict.stderr


def test_validate_gitleaksignore_rejects_tree_objects_and_non_canonical_paths(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "canon"
    _init_repo(repo)
    (repo / "docs").mkdir()
    (repo / "docs/README.md").write_text("line1\nline2\n", "utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "add docs")
    sha = _git(repo, "rev-parse", "HEAD")

    assert (
        validate_gitleaksignore(
            repo,
            require_full_history=True,
            entries=[f"{sha}:docs/README.md:rule:1", "docs/README.md:rule:2"],
        )
        == []
    )

    rejected = [
        f"{sha}:docs:rule:1",
        f"{sha}:.:rule:1",
        f"{sha}:./sample.txt:rule:1",
        f"{sha}:docs/../sample.txt:rule:1",
        f"{repo / 'sample.txt'}:rule:1",
        "./sample.txt:rule:1",
        "../sample.txt:rule:1",
        "docs/../sample.txt:rule:1",
        "docs/./README.md:rule:1",
        "docs//README.md:rule:1",
        "docs\\README.md:rule:1",
        "docs:rule:1",
    ]
    for entry in rejected:
        errs = validate_gitleaksignore(repo, require_full_history=True, entries=[entry])
        assert errs, f"expected rejection for {entry!r}"
