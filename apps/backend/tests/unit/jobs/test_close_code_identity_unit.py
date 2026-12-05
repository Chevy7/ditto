"""A close release is published only from the checkout its identity names.

Flow processes import the checkout afresh at every run while their identity is
fixed when the worker starts. Without this check a worker that outlives a merge
would stamp the release with the previous commit.
"""

import os
import shutil
import subprocess
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from dishka import Container
from ditto_application.processes.ingestion.eod_readiness import EodReadinessReport
from ditto_apps.jobs import close_session
from ditto_apps.jobs.close_session import CloseSessionEvidence, _run_locked_close
from ditto_apps.models.close_session import ClosePublicationReceipt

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
    def __init__(self, prior: ClosePublicationReceipt | None) -> None:
        self.prior = prior
        self.recorded: list[tuple[object, ClosePublicationReceipt]] = []
        self.written: list[ClosePublicationReceipt] = []

    def read(self, day: date) -> ClosePublicationReceipt | None:
        return (
            self.prior
            if self.prior is not None and self.prior.trade_date == day
            else None
        )

    def record_publication(
        self, prior: ClosePublicationReceipt | None, receipt: ClosePublicationReceipt
    ) -> ClosePublicationReceipt:
        self.recorded.append((prior, receipt))
        return receipt

    def write(self, receipt: ClosePublicationReceipt) -> None:
        self.written.append(receipt)


def _stub_session(
    monkeypatch: pytest.MonkeyPatch,
    *,
    prior: ClosePublicationReceipt | None,
    repair: Callable[..., bool] | None = None,
) -> _RecordingStore:
    """A ready session whose only inputs are the prior receipt and a repair hook."""

    def verify(*, trade_date: date, **_: object) -> EodReadinessReport:
        return EodReadinessReport(trade_date, "open", datetime.now(UTC), (), ())

    monkeypatch.setattr(
        close_session,
        "build_eod_readiness_verifier",
        lambda container: SimpleNamespace(verify=verify),
    )
    monkeypatch.setattr(
        close_session,
        "_observe_committed_publication",
        lambda container, store, day, **_: (prior, None),
    )
    if repair is not None:
        monkeypatch.setattr(
            close_session, "_read_release_reference", lambda *_, **__: None
        )
        monkeypatch.setattr(close_session, "repair_missing_close_inputs", repair)
        monkeypatch.setattr(close_session, "_reconcile_after_repair", lambda *_: None)
    return _RecordingStore(prior)


def _close(
    store: _RecordingStore,
    day: date,
    repair_attempts: int | None,
    *,
    reconcile: bool = False,
) -> ClosePublicationReceipt:
    return _run_locked_close(
        cast(Container, object()),
        cast(CloseSessionEvidence, store),
        day,
        repair_attempts,
        reconcile_publication=reconcile,
    )


# A day whose publication time has passed: before 15:00 the session waits.
_PAST_DAY = date(2026, 11, 20)


def test_stale_identity_blocks_the_publication_but_not_the_repair(
    checkout: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Repairing missing inputs does not depend on which commit a release would
    # name, so a stale worker must still be allowed to fetch.
    monkeypatch.setenv(_IDENTITY, "a" * 40)
    repaired: list[int | None] = []

    def repair(
        container: object,
        report: object,
        attempts: int,
        through: str | None,
        *,
        etf_limits_pending: bool,
    ) -> bool:
        assert etf_limits_pending
        repaired.append(attempts)
        return False

    store = _stub_session(monkeypatch, prior=None, repair=repair)

    receipt = _close(store, _PAST_DAY, 2)

    assert repaired == [2]
    assert receipt.status == "blocked"
    assert receipt.trade_date == _PAST_DAY
    assert "a" * 40 in (receipt.reason or "")
    assert [prior for prior, _ in store.recorded] == [None]


@pytest.mark.parametrize("spelling", ["padded", "tilde"])
def test_config_root_spelled_as_the_runtime_reads_it_is_still_verified(
    checkout: Path, monkeypatch: pytest.MonkeyPatch, spelling: str
) -> None:
    # The runtime strips and expands the root; read raw, the check was skipped.
    monkeypatch.setenv(_IDENTITY, "a" * 40)
    root = f"  {checkout}  " if spelling == "padded" else f"~/{checkout.name}"
    monkeypatch.setenv("DITTO_CONFIG_ROOT", root)
    if spelling == "tilde":
        monkeypatch.setenv("HOME", str(checkout.parent))

    reason = close_session._stale_code_identity()

    assert reason is not None
    assert "a" * 40 in reason


def test_an_identity_that_cannot_be_verified_blocks_with_a_receipt(
    checkout: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # An exception here left no receipt, so the overdue mail quoted the reason
    # of whatever receipt was already on file.
    monkeypatch.setenv(_IDENTITY, "a" * 40)
    monkeypatch.setattr(close_session.shutil, "which", lambda name: None)

    receipt = _close(_stub_session(monkeypatch, prior=None), _PAST_DAY, None)

    assert receipt.status == "blocked"
    assert receipt.trade_date == _PAST_DAY
    assert (receipt.reason or "").startswith(
        f"code identity cannot be verified against {checkout}:"
    )


def test_a_checkout_git_cannot_read_is_a_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    orphan = tmp_path / "removed-worktree"
    orphan.mkdir()
    (orphan / ".git").write_text(
        "gitdir: /nonexistent/worktrees/removed\n", encoding="utf-8"
    )
    monkeypatch.setenv("DITTO_CONFIG_ROOT", str(orphan))
    monkeypatch.setenv(_IDENTITY, "a" * 40)

    reason = close_session._stale_code_identity()

    assert reason is not None
    assert reason.startswith("code identity cannot be verified")
    assert "git rev-parse failed:" in reason


def test_a_stale_identity_keeps_the_recovery_record(
    checkout: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(_IDENTITY, "a" * 40)
    invalidated_at = datetime(2026, 11, 20, 8, tzinfo=UTC)
    prior = ClosePublicationReceipt(
        trade_date=_PAST_DAY,
        checked_at=invalidated_at,
        status="blocked",
        reason="PUBLICATION_SCOPE_INVALIDATED",
        data_version_id="a" * 64,
        etf_data_version_id="b" * 64,
        scope_issues={close_session.CLOSE_ETF_HISTORY: "membership changed"},
        invalidated_at=invalidated_at,
    )

    receipt = _close(
        _stub_session(monkeypatch, prior=prior), _PAST_DAY, None, reconcile=True
    )

    assert receipt.status == "blocked"
    assert "a" * 40 in (receipt.reason or "")
    assert receipt.scope_issues == prior.scope_issues
    assert receipt.data_version_id == prior.data_version_id
    assert receipt.etf_data_version_id == prior.etf_data_version_id
    assert receipt.invalidated_at == invalidated_at


def _published() -> ClosePublicationReceipt:
    return ClosePublicationReceipt(
        trade_date=_PAST_DAY,
        checked_at=datetime.now(UTC),
        status="published",
        data_version_id="a" * 64,
        etf_data_version_id="b" * 64,
    )


def test_a_stale_identity_leaves_close_factors_to_a_fresh_process(
    checkout: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Factor manifests carry the process's code identity, so computing them
    # with newer code would stamp them with a commit that did not produce them.
    monkeypatch.setenv(_IDENTITY, "a" * 40)
    finished: list[ClosePublicationReceipt] = []
    monkeypatch.setattr(
        close_session,
        "_finish_factors",
        lambda receipt: finished.append(receipt) or receipt,
    )
    store = _stub_session(monkeypatch, prior=_published())

    receipt = _close(store, _PAST_DAY, None)

    assert finished == []
    assert receipt.status == "published"
    assert receipt.factor_status == "waiting"
    assert "a" * 40 in (receipt.reason or "")
    assert store.written == [receipt]


def test_a_current_identity_still_finishes_close_factors(
    checkout: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    published = _published()
    finished: list[ClosePublicationReceipt] = []
    monkeypatch.setattr(
        close_session,
        "_finish_factors",
        lambda receipt: finished.append(receipt) or receipt,
    )
    store = _stub_session(monkeypatch, prior=published)

    receipt = _close(store, _PAST_DAY, None)

    assert finished == [published]
    assert receipt is published
