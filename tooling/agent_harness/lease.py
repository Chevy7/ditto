"""Cross-worktree single-writer lease for protected repository paths (Py3.9+ stdlib)."""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Any, NamedTuple

try:
    from datetime import UTC as _UTC
except ImportError:
    from datetime import timezone

    _UTC = timezone.utc  # noqa: UP017

LEASE_SCHEMA_VERSION = 1
DEFAULT_TTL, MAX_TTL = timedelta(minutes=30), timedelta(hours=4)
_GUARD_TIMEOUT, _LEASE_SCOPE = 5.0, "protected-write"
_LEASE_ID = re.compile(r"[0-9a-f]{32}")
_LOCKFILES = frozenset({"pnpm-lock.yaml", "uv.lock"})
_REC_S = "acquired_at,expires_at,lease_id,owner,schema_version,scope,task,worktree"
_RECORD_KEYS = frozenset(_REC_S.split(","))
_GEN_EXACT_S = (
    ".redocly.yaml,apps/web/scripts/generate-route-tree.mjs,"
    "apps/web/src/routeTree.gen.ts,apps/web/scripts/export-tokens.ts,"
    "apps/web/dist/tokens"
)
_GEN_EXACT = frozenset(_GEN_EXACT_S.split(","))
_GEN_PREF = (
    "tooling/contracts/",
    "apps/web/scripts/gen-api",
    "apps/web/scripts/export-tokens/",
    "apps/web/dist/tokens/",
)
_GEN_SPEC = (
    "export_openapi|1|0|contracts/openapi/v1.json;"
    "contract:codegen,gen:api,gen-api.sh,generate_web_schema|1|0|"
    "apps/web/src/api/generated/operation-contracts.ts,"
    "apps/web/src/api/generated/schema.d.ts;"
    "routes:generate,generate-route-tree.mjs|0|1|apps/web/src/routeTree.gen.ts;"
    "build:tokens,export-tokens.ts|0|1|apps/web/dist/tokens"
)


class LeaseError(RuntimeError):
    pass


class LeaseConflict(LeaseError):
    pass


class GitLeasePaths(NamedTuple):
    worktree: Path
    git_dir: Path
    common_dir: Path
    identity_path: Path
    lease_path: Path
    guard_path: Path


class LeaseRecord(NamedTuple):
    schema_version: int
    scope: str
    lease_id: str
    owner: str
    task: str
    worktree: str
    acquired_at: datetime
    expires_at: datetime

    def is_expired(self, now: datetime) -> bool:
        return self.expires_at <= now

    def to_json(self) -> dict[str, Any]:
        d = self._asdict()
        d["acquired_at"] = self.acquired_at.astimezone(_UTC).isoformat()
        d["expires_at"] = self.expires_at.astimezone(_UTC).isoformat()
        return d


class LeaseDecision(NamedTuple):
    allowed: bool
    reason: str
    protected_classes: tuple[str, ...] = ()
    record: LeaseRecord | None = None


def _utc_now(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(_UTC)
    if now.tzinfo is None:
        raise LeaseError("timestamp must be timezone-aware")
    return now.astimezone(_UTC)


def _git_path(root: Path, flag: str) -> Path:
    cmd = ["git", "rev-parse", flag]
    res = subprocess.run(cmd, cwd=root, capture_output=True, text=True, check=False)
    if res.returncode != 0 or not res.stdout.strip():
        raise LeaseError(f"git rev-parse {flag} failed in {root}")
    raw = Path(res.stdout.strip())
    return (raw if raw.is_absolute() else root / raw).resolve()


def lease_paths(root: Path) -> GitLeasePaths:
    wt = _git_path(root, "--show-toplevel")
    gd, cd = _git_path(wt, "--git-dir"), _git_path(wt, "--git-common-dir")
    sh, lo = cd / "ditto-agent-harness", gd / "ditto-agent-harness"
    id_p, lp, gp = (
        lo / "integrator-identity.json",
        sh / "integrator-lease.json",
        sh / "integrator-lease.lock",
    )
    return GitLeasePaths(wt, gd, cd, id_p, lp, gp)


def protected_resources(paths: Sequence[str]) -> tuple[str, ...]:
    classes: set[str] = set()
    for raw in paths:
        p = PurePosixPath(raw.replace("\\", "/")).as_posix().lstrip("/")
        if not p or p == ".":
            continue
        parts = PurePosixPath(p).parts
        if p.startswith(("contracts/", "apps/web/src/api/generated/")):
            classes.add("contract")
        if p in _LOCKFILES:
            classes.add("lockfile")
        is_mig = any(pt in {"migration", "migrations"} for pt in parts[:-1]) or parts[
            -1
        ].startswith("migration_")
        if not p.startswith("docs/") and is_mig:
            classes.add("migration")
        if p in _GEN_EXACT or p.startswith(_GEN_PREF):
            classes.add("generator-config")
    return tuple(sorted(classes))


def generator_write_targets(tokens: Sequence[str]) -> tuple[str, ...]:
    tset = set(tokens)
    has_w, has_ro = "--write" in tset, bool(tset & {"-h", "--help", "--check"})
    targets: list[str] = []
    for row in _GEN_SPEC.split(";"):
        m_csv, rw, hr, o_csv = row.split("|")
        marks = m_csv.split(",")
        hit = any(any(m in t.replace("\\", "/") for m in marks) for t in tokens)
        if (rw == "0" or has_w) and not (hr == "1" and has_ro) and hit:
            targets.extend(o_csv.split(","))
    return tuple(dict.fromkeys(targets))


def _parse_record(path: Path) -> LeaseRecord | None:
    if not path.exists():
        return None
    try:
        raw = json.loads(path.read_text("utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise LeaseError(f"corrupt lease metadata ({path.name}): {exc}") from exc
    if not isinstance(raw, dict) or set(raw) != _RECORD_KEYS:
        raise LeaseError(f"invalid lease keys in {path.name}")
    ok_hdr = (
        raw["schema_version"] == LEASE_SCHEMA_VERSION
        and raw["scope"] == _LEASE_SCOPE
        and isinstance(lid := raw["lease_id"], str)
        and bool(_LEASE_ID.fullmatch(lid))
        and all(
            isinstance(raw[k], str) and raw[k].strip()
            for k in ("owner", "task", "worktree")
        )
    )
    if not ok_hdr:
        raise LeaseError(f"invalid lease fields in {path.name}")
    try:
        acq = datetime.fromisoformat(str(raw["acquired_at"]))
        exp = datetime.fromisoformat(str(raw["expires_at"]))
    except ValueError as exc:
        raise LeaseError(f"invalid lease timestamp in {path.name}") from exc
    if acq.tzinfo is None or exp.tzinfo is None or exp <= acq or exp - acq > MAX_TTL:
        raise LeaseError(f"invalid lease TTL in {path.name}")
    vals = (
        LEASE_SCHEMA_VERSION,
        _LEASE_SCOPE,
        lid,
        raw["owner"],
        raw["task"],
        raw["worktree"],
    )
    return LeaseRecord(*vals, acq.astimezone(_UTC), exp.astimezone(_UTC))


def _atomic_write(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, sort_keys=True)
            fh.write("\n")
        Path(tmp).replace(path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


@contextmanager
def _lease_guard(paths: GitLeasePaths) -> Generator[None]:
    if (leg := paths.lease_path.with_suffix(".guard")).exists():
        raise LeaseError(f"legacy lease guard exists: {leg}")
    paths.guard_path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + _GUARD_TIMEOUT
    with paths.guard_path.open("a+", encoding="utf-8") as fh:
        while True:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise LeaseError("timed out waiting for lease guard lock") from None
                time.sleep(0.02)
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def _owns(
    shared: LeaseRecord,
    local: LeaseRecord | None,
    worktree: Path,
    *,
    owner: str | None = None,
    task: str | None = None,
) -> bool:
    same_actor = (owner is None or shared.owner == owner) and (
        task is None or shared.task == task
    )
    return (
        local is not None
        and local.lease_id == shared.lease_id
        and local.scope == shared.scope
        and local.worktree == shared.worktree == str(worktree)
        and same_actor
    )


def _pair(paths: GitLeasePaths) -> tuple[LeaseRecord | None, LeaseRecord | None]:
    return _parse_record(paths.lease_path), _parse_record(paths.identity_path)


def acquire_lease(
    root: Path,
    *,
    owner: str,
    task: str,
    ttl_seconds: int = int(DEFAULT_TTL.total_seconds()),
    now: datetime | None = None,
) -> LeaseRecord:
    if not owner.strip() or not task.strip():
        raise LeaseError("owner and task must be non-empty")
    max_s = int(MAX_TTL.total_seconds())
    if not 0 < ttl_seconds <= max_s:
        raise LeaseError(f"ttl_seconds must be in 1..{max_s}")
    paths, ts = lease_paths(root), _utc_now(now)
    with _lease_guard(paths):
        shared, local = _pair(paths)
        own_s, task_s = owner.strip(), task.strip()
        if shared is not None and not shared.is_expired(ts):
            if not _owns(shared, local, paths.worktree, owner=own_s, task=task_s):
                exp_s = shared.expires_at.isoformat()
                who = f"{shared.owner} ({shared.worktree})"
                raise LeaseConflict(f"active lease held by {who} until {exp_s}")
            lid = shared.lease_id
        else:
            lid = uuid.uuid4().hex
        vals = (
            LEASE_SCHEMA_VERSION,
            _LEASE_SCOPE,
            lid,
            own_s,
            task_s,
            str(paths.worktree),
        )
        rec = LeaseRecord(*vals, ts, ts + timedelta(seconds=ttl_seconds))
        payload = rec.to_json()
        _atomic_write(paths.identity_path, payload)
        _atomic_write(paths.lease_path, payload)
        return rec


def release_lease(root: Path, *, now: datetime | None = None) -> LeaseRecord | None:
    paths, ts = lease_paths(root), _utc_now(now)
    with _lease_guard(paths):
        shared, local = _pair(paths)
        if shared is None:
            paths.identity_path.unlink(missing_ok=True)
            return None
        if not shared.is_expired(ts) and not _owns(shared, local, paths.worktree):
            raise LeaseConflict(f"cannot release lease owned by {shared.worktree}")
        paths.lease_path.unlink(missing_ok=True)
        paths.identity_path.unlink(missing_ok=True)
        return shared


def read_status(root: Path, *, now: datetime | None = None) -> dict[str, Any]:
    paths, ts = lease_paths(root), _utc_now(now)
    shared, local = _pair(paths)
    active = shared is not None and not shared.is_expired(ts)
    owned = active and shared is not None and _owns(shared, local, paths.worktree)
    return {
        "active": active,
        "owned_by_this_worktree": owned,
        "worktree": str(paths.worktree),
        "lease": shared.to_json() if shared else None,
        "local_identity": local.to_json() if local else None,
    }


def authorize_paths(
    root: Path, paths_to_check: Sequence[str], *, now: datetime | None = None
) -> LeaseDecision:
    if not (classes := protected_resources(paths_to_check)):
        return LeaseDecision(True, "no protected paths touched")
    try:
        paths, ts = lease_paths(root), _utc_now(now)
        with _lease_guard(paths):
            shared, local = _pair(paths)
    except LeaseError as exc:
        return LeaseDecision(False, f"integrator lease error: {exc}", classes)
    if shared is None:
        hint = "run `task integrator-lease -- acquire --owner <id> --task <task>`"
        msg = f"protected ({', '.join(classes)}) require lease; {hint}"
        return LeaseDecision(False, msg, classes)
    if shared.is_expired(ts):
        msg = f"lease expired at {shared.expires_at.isoformat()}; re-acquire"
        return LeaseDecision(False, msg, classes, shared)
    if not _owns(shared, local, paths.worktree):
        msg = (
            f"lease held by {shared.owner} in {shared.worktree} (not {paths.worktree})"
        )
        return LeaseDecision(False, msg, classes, shared)
    return LeaseDecision(True, "authorized by active integrator lease", classes, shared)


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=("acquire", "status", "release"))
    p.add_argument("--owner", default="")
    p.add_argument("--task", default="")
    p.add_argument("--ttl-seconds", type=int, default=int(DEFAULT_TTL.total_seconds()))
    a, root = p.parse_args(argv), Path.cwd()
    try:
        if a.action == "acquire":
            rec = acquire_lease(
                root, owner=a.owner, task=a.task, ttl_seconds=a.ttl_seconds
            )
            out: object = rec.to_json()
        elif a.action == "release":
            rel = release_lease(root)
            out = rel.to_json() if rel else {"released": False}
        else:
            out = read_status(root)
        print(json.dumps(out, sort_keys=True))
    except LeaseError as exc:
        print(f"integrator-lease error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
