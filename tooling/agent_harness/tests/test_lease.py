"""Tests for cross-worktree single-writer integrator leases and pending changes."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from tooling.agent_harness.lease import (
    LeaseConflict,
    LeaseError,
    acquire_lease,
    authorize_paths,
    lease_paths,
    protected_resources,
    read_status,
    release_lease,
)
from tooling.agent_harness.policy import changed_paths
from tooling.agent_harness.runner import VerificationResult, verification_decision
from tooling.agent_harness.tests._git_helpers import git as _git
from tooling.agent_harness.tests._git_helpers import init_repo

_NOW = datetime(2030, 1, 1, tzinfo=UTC)


def test_protected_resources() -> None:
    cases = {
        "contracts/openapi/v1.json": ("contract",),
        "apps/web/src/api/generated/schema.d.ts": ("contract",),
        "pnpm-lock.yaml": ("lockfile",),
        "uv.lock": ("lockfile",),
        "packages/analysis/src/ditto_analysis/storage/migration_v1_to_v2.sql": (
            "migration",
        ),
        ".redocly.yaml": ("generator-config",),
        "tooling/contracts/export_openapi.py": ("generator-config",),
        "apps/web/scripts/gen-api.sh": ("generator-config",),
        "apps/web/scripts/generate-route-tree.mjs": ("generator-config",),
        "apps/web/scripts/export-tokens.ts": ("generator-config",),
        "apps/web/src/routeTree.gen.ts": ("generator-config",),
        "apps/web/dist/tokens/base.json": ("generator-config",),
        "tooling/agent_harness/runner.py": (),
        "docs/migrations/2026-09-04/README.md": (),
    }
    for path, exp in cases.items():
        assert protected_resources((path,)) == exp


def test_shared_lease_lifecycle_conflicts_expiry_concurrency_and_corrupt_fail_closed(
    tmp_path: Path,
) -> None:
    main, sec = tmp_path / "main", tmp_path / "sec"
    init_repo(main, empty_commit=True)
    _git(main, "worktree", "add", "--detach", str(sec), "HEAD")
    mp, sp = lease_paths(main), lease_paths(sec)
    assert mp.git_dir != sp.git_dir
    assert mp.identity_path != sp.identity_path
    assert (mp.common_dir, mp.lease_path) == (sp.common_dir, sp.lease_path)

    rec = acquire_lease(main, owner="agent-1", task="t1", ttl_seconds=600, now=_NOW)
    assert rec.worktree == main.resolve().as_posix()
    assert authorize_paths(main, ("contracts/openapi/v1.json",), now=_NOW).allowed
    with pytest.raises(LeaseConflict):
        acquire_lease(sec, owner="worker", task="t2", ttl_seconds=600, now=_NOW)
    with pytest.raises(LeaseConflict):
        acquire_lease(main, owner="agent-2", task="t1", ttl_seconds=600, now=_NOW)
    with pytest.raises(LeaseConflict):
        acquire_lease(main, owner="agent-1", task="t2", ttl_seconds=600, now=_NOW)
    denied = authorize_paths(sec, ("pnpm-lock.yaml",), now=_NOW)
    assert not denied.allowed
    assert "agent-1" in denied.reason

    later = _NOW + timedelta(seconds=601)
    rep = acquire_lease(sec, owner="rep", task="t3", ttl_seconds=300, now=later)
    assert rep.owner == "rep"
    assert not authorize_paths(main, ("uv.lock",), now=later).allowed
    assert authorize_paths(sec, ("uv.lock",), now=later).allowed
    assert release_lease(sec, now=later) == rep

    bar = threading.Barrier(2)

    def attempt(r: Path, o: str) -> str:
        bar.wait()
        try:
            acquire_lease(r, owner=o, task="c", ttl_seconds=300, now=_NOW)
        except LeaseConflict:
            return "conflict"
        return "acquired"

    with ThreadPoolExecutor(max_workers=2) as ex:
        assert sorted(ex.map(attempt, (main, sec), ("one", "two"))) == [
            "acquired",
            "conflict",
        ]
    mp.lease_path.write_text("{}\n", "utf-8")
    bad = authorize_paths(main, ("pnpm-lock.yaml",), now=_NOW)
    assert not bad.allowed
    assert "invalid" in bad.reason.lower()


def test_lease_crash_safe_write_order_and_guarded_authorize(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import tooling.agent_harness.lease as lm

    main = tmp_path / "main"
    init_repo(main, empty_commit=True)
    mp = lease_paths(main)
    leg = mp.lease_path.with_suffix(".guard")
    leg.mkdir(parents=True)
    assert not authorize_paths(main, ("uv.lock",), now=_NOW).allowed
    leg.rmdir()
    orig_w = lm._atomic_write

    def _fail_lease(p: Path, d: dict[str, object]) -> None:
        if p == mp.lease_path:
            raise OSError("disk full")
        orig_w(p, d)

    monkeypatch.setattr(lm, "_atomic_write", _fail_lease)
    with pytest.raises(OSError, match="disk full"):
        acquire_lease(main, owner="crash", task="t", now=_NOW)
    monkeypatch.undo()
    assert not mp.lease_path.exists()
    first = acquire_lease(main, owner="retry", task="t", now=_NOW)
    assert first.owner == "retry"
    # Renewal wrote a new identity, but the shared record still has the old term.
    with monkeypatch.context() as m:
        m.setattr(lm, "_atomic_write", _fail_lease)
        with pytest.raises(OSError, match="disk full"):
            acquire_lease(
                main, owner="retry", task="t", now=_NOW + timedelta(seconds=1)
            )
    assert not read_status(main, now=_NOW)["owned_by_this_worktree"]
    assert not authorize_paths(main, ("uv.lock",), now=_NOW).allowed
    with pytest.raises(LeaseConflict):
        release_lease(main, now=_NOW)
    recovered = acquire_lease(main, owner="next", task="t", now=first.expires_at)
    assert recovered.lease_id != first.lease_id
    assert authorize_paths(main, ("uv.lock",), now=first.expires_at).allowed


def test_authorization_checks_expiry_after_reading_locked_pair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import tooling.agent_harness.lease as lm

    init_repo(tmp_path, empty_commit=True)
    rec = acquire_lease(tmp_path, owner="a", task="t", ttl_seconds=1, now=_NOW)
    clock = _NOW
    read_pair = lm._pair

    def delayed_pair(
        paths: lm.GitLeasePaths,
    ) -> tuple[lm.LeaseRecord | None, lm.LeaseRecord | None]:
        nonlocal clock
        result = read_pair(paths)
        clock = rec.expires_at
        return result

    monkeypatch.setattr(lm, "_utc_now", lambda now: clock)
    monkeypatch.setattr(lm, "_pair", delayed_pair)
    assert not authorize_paths(tmp_path, ("uv.lock",)).allowed


def test_concurrent_renewal_and_authorize_has_zero_false_conflicts(
    tmp_path: Path,
) -> None:
    main = tmp_path / "main"
    init_repo(main, empty_commit=True)
    acquire_lease(main, owner="int", task="r", ttl_seconds=300, now=_NOW)
    stop, errs = threading.Event(), []

    def renew() -> None:
        for i in range(40):
            acquire_lease(main, owner="int", task="r", ttl_seconds=300 + i, now=_NOW)
        stop.set()

    def auth() -> None:
        while not stop.is_set():
            d = authorize_paths(main, ("contracts/openapi/v1.json",), now=_NOW)
            if not d.allowed:
                errs.append(d.reason)

    ts = [threading.Thread(target=renew), threading.Thread(target=auth)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert errs == []


@pytest.mark.skipif(os.name != "posix", reason="POSIX flock probe")
def test_lease_guard_survives_old_mtime_and_releases_after_crash(
    tmp_path: Path,
) -> None:
    root = tmp_path / "repo"
    init_repo(root, empty_commit=True)
    guard = lease_paths(root).guard_path
    guard.parent.mkdir(parents=True)
    code = (
        "import fcntl,sys,time; f=open(sys.argv[1],'a+b'); "
        "fcntl.flock(f,fcntl.LOCK_EX); print('ready',flush=True); time.sleep(30)"
    )
    with subprocess.Popen(
        [sys.executable, "-c", code, str(guard)], stdout=subprocess.PIPE, text=True
    ) as h:
        try:
            assert h.stdout is not None
            assert h.stdout.readline().strip() == "ready"
            os.utime(guard, (0, 0))
            with pytest.raises(LeaseError, match="timed out"):
                acquire_lease(root, owner="f", task="t")
        finally:
            h.kill()
            h.wait(timeout=2)
    acquire_lease(root, owner="f", task="t")
    release_lease(root)


@pytest.mark.parametrize(
    ("path", "change"),
    [
        ("uv.lock", "unstaged"),
        ("contracts/openapi/v1.json", "staged"),
        ("migrations/0002.sql", "untracked"),
        (".redocly.yaml", "delete"),
        ("apps/web/src/api/generated/schema.d.ts", "rename"),
    ],
)
def test_pending_protected_changes_require_current_worktree_lease(
    tmp_path: Path,
    path: str,
    change: str,
) -> None:
    owner, peer = tmp_path / "owner", tmp_path / "peer"
    init_repo(owner, empty_commit=True)
    if change != "untracked":
        target = owner / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("original\n", "utf-8")
        _git(owner, "add", path)
        _git(owner, "commit", "-qm", "base")
    _git(owner, "worktree", "add", "--detach", str(peer), "HEAD")
    target = peer / path
    target.parent.mkdir(parents=True, exist_ok=True)
    if change == "rename":
        _git(peer, "mv", path, "ordinary.txt")
    elif change == "delete":
        target.unlink()
    else:
        target.write_text("pending\n", "utf-8")
        if change == "staged":
            _git(peer, "add", path)

    paths = changed_paths(peer)
    assert path in paths
    verified: list[str] = []

    def check(_root: Path, _level: str, pending: Sequence[str]) -> VerificationResult:
        verified.extend(pending)
        return VerificationResult(False, "quality failure")

    def check_peer() -> str:
        result = verification_decision(
            peer, changed_paths(peer), verifier=check, now=_NOW
        )
        assert result["decision"] == "block"
        return result["reason"]

    assert "require lease" in check_peer()
    acquire_lease(owner, owner="first", task="task", now=_NOW)
    assert "lease held by first" in check_peer()
    assert not verified
    assert changed_paths(peer) == paths
    release_lease(owner, now=_NOW)
    acquire_lease(peer, owner="second", task="task", now=_NOW)
    assert "quality failure" in check_peer()
    assert verified == paths
    _git(peer, "add", "-A")
    _git(peer, "commit", "-qm", "fixture")
    release_lease(peer, now=_NOW)
    assert (
        verification_decision(peer, changed_paths(peer), verifier=check, now=_NOW) == {}
    )
    assert verified == paths


@pytest.mark.parametrize(
    ("field", "other"),
    [
        ("owner", "b"),
        ("task", "t2"),
        ("lease_id", "0" * 32),
        ("acquired_at", (_NOW - timedelta(seconds=1)).isoformat()),
        ("expires_at", (_NOW + timedelta(seconds=1)).isoformat()),
    ],
)
def test_expired_or_mismatched_lease_fails_closed(
    tmp_path: Path, field: str, other: str
) -> None:
    root = tmp_path / "owner"
    init_repo(root, empty_commit=True)
    rec = acquire_lease(root, owner="a", task="t", ttl_seconds=60, now=_NOW)
    assert not authorize_paths(root, ["uv.lock"], now=rec.expires_at).allowed
    local = lease_paths(root).identity_path
    local.write_text(json.dumps({**rec.to_json(), field: other}), "utf-8")
    status = read_status(root, now=_NOW)
    assert status["active"]
    assert not status["owned_by_this_worktree"]
    with pytest.raises(LeaseConflict):
        release_lease(root, now=_NOW)
    assert not authorize_paths(root, ["uv.lock"], now=_NOW).allowed
    assert authorize_paths(root, ["README.md"], now=_NOW).allowed


def test_foreign_git_environment_cannot_lend_or_release_another_lease(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner, peer = tmp_path / "owner", tmp_path / "peer"
    init_repo(owner, empty_commit=True)
    _git(owner, "worktree", "add", "--detach", str(peer), "HEAD")
    lease = acquire_lease(owner, owner="first", task="task", now=_NOW)
    (peer / "uv.lock").write_text("pending\n", "utf-8")
    monkeypatch.setenv("GIT_DIR", str(owner / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(owner))
    monkeypatch.setenv("GIT_INDEX_FILE", str(owner / ".git/index"))
    paths = changed_paths(peer)
    assert paths == ["uv.lock"]
    decision = verification_decision(
        peer, paths, verifier=lambda *_: VerificationResult(True, "ok"), now=_NOW
    )
    assert decision.get("decision") == "block"
    status = read_status(peer, now=_NOW)
    assert status["worktree"] == str(peer.resolve())
    assert not status["owned_by_this_worktree"]
    with pytest.raises(LeaseConflict):
        release_lease(peer, now=_NOW)
    assert release_lease(owner, now=_NOW) == lease


@pytest.mark.parametrize("version", [True, 1.0])
def test_lease_rejects_non_integer_version(tmp_path: Path, version: object) -> None:
    init_repo(tmp_path, empty_commit=True)
    rec = acquire_lease(tmp_path, owner="a", task="t", now=_NOW)
    path = lease_paths(tmp_path).lease_path
    path.write_text(json.dumps({**rec.to_json(), "schema_version": version}), "utf-8")
    assert not authorize_paths(tmp_path, ["uv.lock"], now=_NOW).allowed
    with pytest.raises(LeaseError):
        release_lease(tmp_path, now=_NOW)
