"""Tests for cross-worktree single-writer integrator leases and hook enforcement."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Never

import pytest

from tooling.agent_harness.interactive import pre_tool_decision
from tooling.agent_harness.lease import (
    LeaseConflict,
    LeaseError,
    acquire_lease,
    authorize_paths,
    lease_paths,
    protected_resources,
    release_lease,
)
from tooling.agent_harness.policy import extract_edited_paths
from tooling.agent_harness.runner import verification_decision

PROJECT_ROOT = Path(__file__).resolve().parents[3]
_NOW = datetime(2030, 1, 1, tzinfo=UTC)


def _deny_reason(resp: dict[str, object]) -> str:
    sp = resp.get("hookSpecificOutput")
    assert isinstance(sp, dict)
    assert sp.get("permissionDecision") == "deny"
    r = sp.get("permissionDecisionReason")
    assert isinstance(r, str)
    return r


def _git(root: Path, *args: str) -> None:
    subprocess.run(("git", *args), cwd=root, check=True, capture_output=True, text=True)


def _init_repo(root: Path) -> None:
    root.mkdir()
    for a in (
        ("init", "-q"),
        ("config", "user.email", "l@e"),
        ("config", "user.name", "L"),
    ):
        _git(root, *a)
    (root / "tracked.txt").write_text("fixture\n", "utf-8")
    _git(root, "add", "tracked.txt")
    _git(root, "commit", "-qm", "fixture")


def test_protected_resources_and_patch_extraction(tmp_path: Path) -> None:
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
        "tooling/agent_harness/interactive.py": (),
        "docs/migrations/2026-09-04/README.md": (),
    }
    for path, exp in cases.items():
        assert protected_resources((path,)) == exp
    cmd = (
        "*** Begin Patch\n*** Update File: contracts/openapi/v1.json\n"
        "*** Delete File: uv.lock\n*** Move to: migrations/0002.sql\n*** End Patch"
    )
    assert extract_edited_paths(
        {"tool_name": "apply_patch", "tool_input": {"command": cmd}}, tmp_path.resolve()
    ) == [
        "contracts/openapi/v1.json",
        "migrations/0002.sql",
        "uv.lock",
    ]


def test_shared_lease_lifecycle_conflicts_expiry_concurrency_and_corrupt_fail_closed(
    tmp_path: Path,
) -> None:
    main, sec = tmp_path / "main", tmp_path / "sec"
    _init_repo(main)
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
    _init_repo(main)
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
    assert acquire_lease(main, owner="retry", task="t", now=_NOW).owner == "retry"


def test_concurrent_renewal_and_authorize_has_zero_false_conflicts(
    tmp_path: Path,
) -> None:
    main = tmp_path / "main"
    _init_repo(main)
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
    _init_repo(root)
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


def test_hooks_enforce_lease_for_structured_bash_env_chdir_and_stop_gate(
    tmp_path: Path,
) -> None:
    root, other = tmp_path / "main", tmp_path / "other"
    _init_repo(root)
    _init_repo(other)
    w_pay = {
        "tool_name": "Write",
        "tool_input": {"file_path": "contracts/openapi/v1.json"},
    }
    assert (
        "lease"
        in _deny_reason(pre_tool_decision(w_pay, root, "feat", now=_NOW)).lower()
    )
    ok_edit = {
        "tool_name": "Edit",
        "tool_input": {"file_path": "tooling/agent_harness/interactive.py"},
    }
    assert pre_tool_decision(ok_edit, Path("/not/a/repo"), "feat") == {}

    def _bash(cmd: str) -> dict[str, object]:
        pay = {"tool_name": "Bash", "tool_input": {"command": cmd}}
        return pre_tool_decision(pay, root, "feat", now=_NOW)

    for cmd in (
        "uv run --no-sync python -m tooling.contracts.export_openapi --write",
        "python3 -m tooling.contracts.generate_web_schema --write",
        "pnpm run contract:codegen -- --write",
        "pnpm run routes:generate",
        "node apps/web/scripts/generate-route-tree.mjs",
        "pnpm run build:tokens",
        "node apps/web/scripts/export-tokens.ts",
        "pnpm install",
        "pnpm add react",
        "uv lock",
        "uv sync",
        "uv add polars",
        "printf x > pnpm-lock.yaml",
    ):
        assert "lease" in _deny_reason(_bash(cmd)).lower(), cmd
    for ro in (
        "task check-contract",
        "node apps/web/scripts/export-tokens.ts --help",
        "node apps/web/scripts/export-tokens.ts --check",
        "node apps/web/scripts/generate-route-tree.mjs --check",
        "pnpm run routes:check",
        "pnpm run type:check",
        "pnpm install --frozen-lockfile",
    ):
        assert _bash(ro) == {}, ro

    acquire_lease(root, owner="int", task="t", ttl_seconds=300, now=_NOW)
    assert pre_tool_decision(w_pay, root, "feat", now=_NOW) == {}
    assert "lease" in _deny_reason(_bash(f"env -C {other} uv lock")).lower()

    def no_run(_r: Path, _l: str, _p: object) -> Never:
        raise AssertionError("verifier must not run")

    blk = verification_decision(
        other, ("contracts/openapi/v1.json",), verifier=no_run, now=_NOW
    )
    assert blk["decision"] == "block"
    assert "lease" in blk["reason"].lower()

    ptxt = "*** Begin Patch\n*** Update File: contracts/openapi/v1.json\n*** End Patch"
    patch_p = json.dumps({"tool_name": "apply_patch", "tool_input": {"command": ptxt}})
    hook_py = str(PROJECT_ROOT / "tooling/agent_harness/interactive.py")
    cli = (sys.executable, hook_py, "--host", "codex", "--event", "pre-tool")

    def run_cli() -> dict[str, object]:
        r = subprocess.run(
            cli, cwd=other, input=patch_p, capture_output=True, text=True, check=True
        )
        return json.loads(r.stdout)

    assert "lease" in _deny_reason(run_cli()).lower()
    acquire_lease(other, owner="int", task="cli")
    assert run_cli() == {}
