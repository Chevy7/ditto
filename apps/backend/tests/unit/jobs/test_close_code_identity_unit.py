"""A close release is published only from the checkout its identity names.

Flow processes import the checkout afresh at every run while their identity is
fixed when the worker starts. Without this check a worker that outlives a merge
would stamp the release with the previous commit.
"""

import os
import shutil
import subprocess
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from dishka import Container
from ditto_apps.jobs import close_session
from ditto_apps.jobs.close_session import CloseSessionEvidence, _run_locked_close
from ditto_apps.models.close_session import ClosePublicationReceipt

_DAY = date(2026, 11, 25)
_GIT = shutil.which("git") or "git"
_IDENTITY = "DITTO_RESEARCH_CODE_VERSION"


def _git(root: Path, *arguments: str) -> str:
    completed = subprocess.run(  # noqa: S603 - isolated throwaway repository
        [_GIT, *arguments],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
        env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
    )
    return completed.stdout.strip()


def _commit_everything(root: Path, message: str) -> None:
    _git(root, "add", "-A")
    _git(
        root,
        "-c",
        "user.name=close",
        "-c",
        "user.email=close@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "-c",
        f"core.hooksPath={root / 'no-hooks'}",
        "commit",
        "-q",
        "-m",
        message,
    )


@pytest.fixture
def checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A Git checkout holding runtime sources and documentation, all committed."""
    (tmp_path / "packages/data/src").mkdir(parents=True)
    (tmp_path / "packages/data/src/module.py").write_text("value = 1\n")
    (tmp_path / "apps/backend/src").mkdir(parents=True)
    (tmp_path / "apps/backend/src/app.py").write_text("app = 1\n")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs/notes.md").write_text("notes\n")
    (tmp_path / "no-hooks").mkdir()
    _git(tmp_path, "init", "-q")
    _commit_everything(tmp_path, "init")
    monkeypatch.setenv("DITTO_CONFIG_ROOT", str(tmp_path))
    monkeypatch.setenv(_IDENTITY, _git(tmp_path, "rev-parse", "HEAD"))
    return tmp_path


def test_process_without_identity_demands_nothing(
    checkout: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(_IDENTITY)

    assert close_session._stale_code_identity() is None


def test_matching_clean_checkout_passes(checkout: Path) -> None:
    assert close_session._stale_code_identity() is None


def test_identity_behind_the_checkout_is_named(
    checkout: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stale = "a" * 40
    monkeypatch.setenv(_IDENTITY, stale)

    reason = close_session._stale_code_identity()

    assert reason is not None
    assert stale in reason
    assert _git(checkout, "rev-parse", "HEAD") in reason


def test_uncommitted_runtime_source_is_named(checkout: Path) -> None:
    (checkout / "packages/data/src/module.py").write_text("value = 2\n")

    reason = close_session._stale_code_identity()

    assert reason is not None
    assert "uncommitted" in reason


def test_untracked_runtime_module_is_named(checkout: Path) -> None:
    (checkout / "apps/backend/src/new_module.py").write_text("new = 1\n")

    assert close_session._stale_code_identity() is not None


def test_uncommitted_documentation_is_tolerated(checkout: Path) -> None:
    (checkout / "docs/notes.md").write_text("edited notes\n")

    assert close_session._stale_code_identity() is None


def test_directory_without_git_is_skipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DITTO_CONFIG_ROOT", str(tmp_path))
    monkeypatch.setenv(_IDENTITY, "a" * 40)

    assert close_session._stale_code_identity() is None


class _RecordingStore:
    def __init__(self) -> None:
        self.recorded: list[tuple[object, ClosePublicationReceipt]] = []

    def record_publication(
        self, prior: ClosePublicationReceipt | None, receipt: ClosePublicationReceipt
    ) -> None:
        self.recorded.append((prior, receipt))


def test_stale_identity_blocks_the_publication_but_not_the_repair(
    checkout: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Repairing missing inputs does not depend on which commit a release would
    # name, so a stale worker must still be allowed to fetch.
    monkeypatch.setenv(_IDENTITY, "a" * 40)

    def ready(**_: object) -> SimpleNamespace:
        return SimpleNamespace(calendar_status="open", status="ready")

    repaired: list[int | None] = []

    def repair(
        container: object, report: object, attempts: int, through: str | None
    ) -> bool:
        repaired.append(attempts)
        return False

    monkeypatch.setattr(
        close_session,
        "build_eod_readiness_verifier",
        lambda container: SimpleNamespace(verify=ready),
    )
    monkeypatch.setattr(
        close_session,
        "_observe_committed_publication",
        lambda container, store, day: (None, None),
    )
    monkeypatch.setattr(close_session, "_read_release_reference", lambda *_, **__: None)
    monkeypatch.setattr(close_session, "repair_missing_close_inputs", repair)
    monkeypatch.setattr(close_session, "_reconcile_after_repair", lambda *_: None)
    store = _RecordingStore()
    # A day whose publication time has passed: before 15:00 the session waits.
    day = date(2026, 11, 20)

    receipt = _run_locked_close(
        cast(Container, object()),
        cast(CloseSessionEvidence, store),
        day,
        2,
        reconcile_publication=False,
    )

    assert repaired == [2]
    assert receipt.status == "blocked"
    assert receipt.trade_date == day
    assert "a" * 40 in (receipt.reason or "")
    assert [prior for prior, _ in store.recorded] == [None]
