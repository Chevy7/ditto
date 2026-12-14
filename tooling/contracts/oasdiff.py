"""Run a pinned, checksum-verified, offline oasdiff compatibility check."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.request
from collections.abc import Generator, Hashable
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import Any, Literal, NamedTuple

import yaml
from ditto_platform.foundation.util.io import atomic_bytes_write

from tooling.contracts.generate_web_schema import (
    assert_local_only_references,
    load_local_schema,
)

_CONTRACT_REL = Path("contracts/openapi/v1.json")
OASDIFF_VERSION = "1.28.0"
OASDIFF_CHECKSUMS_SHA256 = (
    "98d24bf37e5f8d6935765aa3bdd2402c05ca291af236e7825aa4a8bc4f0be589"
)
_ROOT_URL = f"https://github.com/oasdiff/oasdiff/releases/download/v{OASDIFF_VERSION}"
_MAX_MANIFEST, _MAX_ARCHIVE, _HTTP_OK = 1024 * 1024, 128 * 1024 * 1024, 200
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_OID_RE = re.compile(r"[0-9a-fA-F]{40,64}")
_CHECKSUM_FIELDS = 2
_GIT = shutil.which("git")
_TAG_S = "tag --merged HEAD --sort=-version:refname --list v[0-9]*"
_TAG_ARGS = _TAG_S.split()
_REV_ARGS = ["rev-parse", "--verify", "--end-of-options"]
REGISTRY_SCHEMA = "ditto.approved-breaks.v1"
_FP_RE = re.compile(r"^[0-9a-f]{6,32}$")
_RULE_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)+$")
_REQ_KEYS = ("fingerprint", "id", "approved-by", "added")
_ALLOWED_KEYS = frozenset((*_REQ_KEYS, "note"))


class _UniqueKeyLoader(yaml.SafeLoader):
    def construct_mapping(
        self, node: yaml.MappingNode, deep: bool = False
    ) -> dict[Hashable, Any]:
        seen: set[Hashable] = set()
        for kn, _ in node.value:
            key: Any = self.construct_object(kn, deep=deep)
            try:
                dup = key in seen
            except TypeError as err:
                raise yaml.constructor.ConstructorError(
                    None, node.start_mark, f"unhashable {key!r}", kn.start_mark
                ) from err
            if dup:
                raise yaml.constructor.ConstructorError(
                    None, node.start_mark, f"duplicate {key!r}", kn.start_mark
                )
            seen.add(key)
        return super().construct_mapping(node, deep)


class ApprovedBreaksError(RuntimeError):
    """The approved-breaks registry is malformed."""


class ApprovedBreak(NamedTuple):
    """One registered exemption: an exact (rule id, fingerprint) pair."""

    fingerprint: str
    rule_id: str
    approved_by: str
    added: str
    note: str


class Finding(NamedTuple):
    """One oasdiff breaking/warning finding subject to approval matching."""

    rule_id: str
    fingerprint: str
    text: str


def _parse_entry(raw: object, pos: int) -> ApprovedBreak:
    if not isinstance(raw, dict):
        raise ApprovedBreaksError(f"entry #{pos} must be a mapping")
    if unk := frozenset(raw) - _ALLOWED_KEYS:
        raise ApprovedBreaksError(f"entry #{pos} unknown keys: {sorted(unk)}")
    if any(not isinstance(raw.get(k), str) or not raw[k].strip() for k in _REQ_KEYS):
        raise ApprovedBreaksError(f"entry #{pos} missing required string fields")
    fp, rid, added = raw["fingerprint"], raw["id"], raw["added"]
    if not (_FP_RE.fullmatch(fp) and _RULE_RE.fullmatch(rid)):
        raise ApprovedBreaksError(f"entry #{pos} bad fp/id: {fp!r}/{rid!r}")
    try:
        if date.fromisoformat(added).isoformat() != added:
            raise ValueError(added)
    except ValueError:
        raise ApprovedBreaksError(f"entry #{pos} bad date: {added!r}") from None
    if not isinstance(note := raw.get("note", ""), str):
        raise ApprovedBreaksError(f"entry #{pos} note must be a string")
    return ApprovedBreak(fp, rid, raw["approved-by"], added, note)


def parse_registry(payload: str) -> list[ApprovedBreak]:
    """Parse and strictly validate the approved-breaks YAML registry."""
    try:
        doc = yaml.load(payload, Loader=_UniqueKeyLoader)  # noqa: S506 - SafeLoader
    except yaml.YAMLError as err:
        raise ApprovedBreaksError(f"registry invalid YAML: {err}") from err
    if (
        not isinstance(doc, dict)
        or frozenset(map(str, doc)) - {"schema", "breaks"}
        or doc.get("schema") != REGISTRY_SCHEMA
    ):
        raise ApprovedBreaksError(f"registry schema invalid ({REGISTRY_SCHEMA!r})")
    if (raw_list := doc.get("breaks")) is None:
        return []
    if not isinstance(raw_list, list):
        raise ApprovedBreaksError("registry 'breaks' must be a list")
    entries, seen = [], set()
    for pos, raw in enumerate(raw_list):
        entry = _parse_entry(raw, pos)
        if (key := (entry.rule_id, entry.fingerprint)) in seen:
            raise ApprovedBreaksError(f"entry #{pos} duplicates {key}")
        seen.add(key)
        entries.append(entry)
    return entries


def load_registry(path: Path) -> list[ApprovedBreak]:
    """Load the registry; a missing file means no exemptions exist."""
    if not path.is_file():
        return []
    try:
        return parse_registry(path.read_bytes().decode("utf-8"))
    except UnicodeDecodeError as err:
        raise ApprovedBreaksError(f"registry invalid UTF-8: {err}") from err


def unapproved(findings: list[Finding], entries: list[ApprovedBreak]) -> list[Finding]:
    """Return findings not covered exactly by a registry entry (injective)."""
    rem = {(e.rule_id, e.fingerprint) for e in entries}
    return [
        f
        for f in findings
        if (k := (f.rule_id, f.fingerprint)) not in rem or bool(rem.discard(k))
    ]


def approval_line(entry: ApprovedBreak) -> str:
    """Render one consumed exemption for gate output (auditable)."""
    note = f" — {entry.note}" if entry.note else ""
    return (
        f"approved versioned break: {entry.rule_id} fingerprint={entry.fingerprint} "
        f"approved-by={entry.approved_by} added={entry.added}{note}"
    )


class OasdiffError(RuntimeError):
    """The offline compatibility gate could not execute correctly."""


class SupplyChainError(OasdiffError):
    """Pinned release material failed integrity verification."""


class BaselineResolution(NamedTuple):
    """A found contract baseline or an explicit first-introduction result."""

    kind: Literal["merge-base", "release"]
    status: Literal["found", "no-baseline"]
    ref: str | None
    commit: str | None
    reason: str
    contract_bytes: bytes | None

    def public_result(self) -> dict[str, str | None]:
        """Return stable JSON-safe fields without embedding the contract."""
        return {k: v for k, v in self._asdict().items() if k != "contract_bytes"}


def _need(cond: bool, msg: str, *, supply: bool = False) -> None:
    if not cond:
        raise (SupplyChainError if supply else OasdiffError)(msg)


def _git(
    repo_root: Path, *args: str, check: bool = True
) -> subprocess.CompletedProcess[bytes]:
    if _GIT is None:
        raise OasdiffError("git is required to resolve OpenAPI baselines")
    return subprocess.run(  # noqa: S603 - fixed git path
        [_GIT, *args], cwd=repo_root, check=check, capture_output=True
    )


def _resolve_commit(repo_root: Path, ref: str) -> str:
    _need(
        bool(ref) and not ref.startswith("-") and "\0" not in ref,
        f"unsafe ref: {ref!r}",
    )
    res = _git(repo_root, *_REV_ARGS, f"{ref}^{{commit}}", check=False)
    _need(
        res.returncode == 0,
        f"cannot resolve {ref!r}: {res.stderr.decode(errors='replace').strip()}",
    )
    commit = res.stdout.decode().strip()
    _need(bool(_OID_RE.fullmatch(commit)), f"non-object id for {ref!r}: {commit!r}")
    return commit


def _baseline(
    kind: Literal["merge-base", "release"], repo_root: Path, ref: str, commit: str
) -> BaselineResolution:
    rel = _CONTRACT_REL.as_posix()
    obj = f"{commit}:{rel}"
    if _git(repo_root, "cat-file", "-e", obj, check=False).returncode == 0:
        blob = _git(repo_root, "cat-file", "blob", obj).stdout
        return BaselineResolution(
            kind, "found", ref, commit, f"{kind} contract at {rel}", blob
        )
    msg = f"no approved OpenAPI contract at {kind} {commit}"
    return BaselineResolution(kind, "no-baseline", ref, commit, msg, None)


def resolve_merge_base(*, repo_root: Path, base_ref: str) -> BaselineResolution:
    """Resolve the canonical contract at HEAD's merge base with ``base_ref``."""
    head, tip = _resolve_commit(repo_root, "HEAD"), _resolve_commit(repo_root, base_ref)
    res = _git(repo_root, "merge-base", head, tip, check=False)
    detail = res.stderr.decode(errors="replace").strip() or "no common ancestor"
    _need(res.returncode == 0, f"merge-base failed ({head}, {base_ref!r}): {detail}")
    commit = res.stdout.decode().strip()
    _need(
        bool(_OID_RE.fullmatch(commit)),
        f"git merge-base returned non-object id: {commit!r}",
    )
    return _baseline("merge-base", repo_root, base_ref, commit)


def resolve_release(
    *, repo_root: Path, release_ref: str | None = None
) -> BaselineResolution:
    """Resolve an explicit release or the newest reachable ``v*`` contract."""
    ref = release_ref
    if ref is None:
        tags = _git(repo_root, *_TAG_ARGS).stdout.decode().splitlines()
        ref = next((ln for ln in tags if ln), None)
    if ref is None:
        return BaselineResolution(
            "release",
            "no-baseline",
            None,
            None,
            "no reachable v* release tag exists",
            None,
        )
    return _baseline("release", repo_root, ref, _resolve_commit(repo_root, ref))


def release_asset_name(*, system: str, machine: str) -> str:
    """Return the exact upstream archive name for macOS or Linux."""
    arch = {
        "x86_64": "amd64",
        "amd64": "amd64",
        "aarch64": "arm64",
        "arm64": "arm64",
    }.get(machine.lower())
    _need(arch is not None, f"unsupported oasdiff architecture: {machine}")
    if system == "Darwin":
        return f"oasdiff_{OASDIFF_VERSION}_darwin_all.tar.gz"
    _need(system == "Linux", f"unsupported oasdiff operating system: {system}")
    return f"oasdiff_{OASDIFF_VERSION}_linux_{arch}.tar.gz"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify_release_archive(
    *,
    dist_dir: Path,
    asset_name: str,
    expected_manifest_sha256: str | None = None,
) -> Path:
    """Verify the pinned upstream manifest, then its selected release archive."""
    exp_sha = expected_manifest_sha256 or OASDIFF_CHECKSUMS_SHA256
    manifest, archive = dist_dir / "checksums.txt", dist_dir / asset_name
    _need(
        manifest.is_file(), f"missing pinned checksum manifest: {manifest}", supply=True
    )
    actual = _sha256(manifest)
    _need(
        actual == exp_sha,
        f"checksums.txt mismatch: {actual}",
        supply=True,
    )
    sums: dict[str, str] = {}
    for line in manifest.read_text("utf-8").splitlines():
        fields = line.split(maxsplit=1)
        ok_f = len(fields) == _CHECKSUM_FIELDS and bool(_SHA256_RE.fullmatch(fields[0]))
        _need(ok_f, f"malformed checksums.txt line: {line!r}", supply=True)
        name = fields[1].lstrip("*")
        _need(name not in sums, f"duplicate checksum entry: {name}", supply=True)
        sums[name] = fields[0]
    _need(asset_name in sums, f"checksum manifest missing {asset_name}", supply=True)
    _need(archive.is_file(), f"missing pinned archive: {archive}", supply=True)
    _need(
        _sha256(archive) == sums[asset_name],
        f"archive mismatch: {asset_name}",
        supply=True,
    )
    return archive


@contextmanager
def verified_oasdiff(dist_dir: Path) -> Generator[Path]:
    """Yield the verified pinned binary from a temporary extraction directory."""
    asset = release_asset_name(system=platform.system(), machine=platform.machine())
    archive = verify_release_archive(dist_dir=dist_dir, asset_name=asset)
    _need(archive.name.endswith(".tar.gz"), f"bad archive: {archive}", supply=True)
    with tarfile.open(archive, mode="r:gz") as tar:
        ms = [
            m for m in tar.getmembers() if m.isfile() and Path(m.name).name == "oasdiff"
        ]
        if len(ms) != 1 or (stream := tar.extractfile(ms[0])) is None:
            raise SupplyChainError(f"archive must contain one binary: {archive}")
        payload = stream.read()
    with tempfile.TemporaryDirectory(prefix="ditto-oasdiff-") as td:
        binary = Path(td) / "oasdiff"
        binary.write_bytes(payload)
        binary.chmod(binary.stat().st_mode | stat.S_IXUSR)
        ver = subprocess.run(  # noqa: S603 - verified archive binary
            [str(binary), "--version"], check=False, capture_output=True, text=True
        )
        out = f"{ver.stdout}\n{ver.stderr}".strip()
        ok = ver.returncode == 0 and OASDIFF_VERSION in out
        _need(ok, f"binary did not report {OASDIFF_VERSION}: {out}", supply=True)
        yield binary


def _run_breaking(
    resolution: BaselineResolution,
    current_path: Path,
    dist_dir: Path,
    fmt: Literal["text", "json"],
) -> subprocess.CompletedProcess[bytes]:
    if resolution.status != "found" or resolution.contract_bytes is None:
        raise OasdiffError("cannot run oasdiff without a found baseline")
    load_local_schema(current_path)
    try:
        base_obj = json.loads(resolution.contract_bytes)
    except json.JSONDecodeError as err:
        raise OasdiffError(f"invalid baseline OpenAPI JSON: {err}") from err
    _need(isinstance(base_obj, dict), "baseline OpenAPI root must be an object")
    assert_local_only_references(base_obj)
    with tempfile.TemporaryDirectory(prefix="ditto-oasdiff-baseline-") as td:
        baseline = Path(td) / "v1.json"
        baseline.write_bytes(resolution.contract_bytes)
        cur = str(current_path.resolve(strict=True))
        with verified_oasdiff(dist_dir) as binary:
            cmd = [
                str(binary),
                "breaking",
                str(baseline),
                cur,
                "--fail-on",
                "WARN",
                "--format",
                fmt,
            ]
            return subprocess.run(  # noqa: S603 - verified archive binary
                cmd, cwd=baseline.parent, check=False, capture_output=True
            )


def run_breaking_check(
    *, resolution: BaselineResolution, current_path: Path, dist_dir: Path
) -> int:
    """Run ``oasdiff breaking`` on local files after all integrity checks."""
    res = _run_breaking(resolution, current_path, dist_dir, "text")
    if res.returncode != 0:
        for stream, data in (
            (sys.stdout.buffer, res.stdout),
            (sys.stderr.buffer, res.stderr),
        ):
            if data:
                stream.write(data)
    return res.returncode


def collect_breaking_findings(
    *, resolution: BaselineResolution, current_path: Path, dist_dir: Path
) -> list[Finding]:
    """Enumerate flagged changes as structured findings (JSON mode)."""
    res = _run_breaking(resolution, current_path, dist_dir, "json")
    _need(res.returncode != 0, "oasdiff JSON passed while text gate failed")
    try:
        payload = json.loads(res.stdout.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as err:
        raise OasdiffError(f"oasdiff JSON invalid: {err}") from err
    if not isinstance(payload, list):
        raise OasdiffError("oasdiff JSON output must be a list")
    findings: list[Finding] = []
    for raw in payload:
        if not isinstance(raw, dict):
            raise OasdiffError(f"oasdiff finding must be object: {raw!r}")
        rid, fp, txt = raw.get("id"), raw.get("fingerprint"), raw.get("text")
        if not (isinstance(rid, str) and isinstance(fp, str) and isinstance(txt, str)):
            raise OasdiffError(f"oasdiff finding lacks id/fingerprint/text: {raw!r}")
        findings.append(Finding(rid, fp, txt))
    return findings


def _download(url: str, *, limit: int = _MAX_ARCHIVE) -> bytes:
    _need(
        url.startswith(f"{_ROOT_URL}/"),
        "oasdiff download URL is outside pinned release",
        supply=True,
    )
    req = urllib.request.Request(  # noqa: S310 - pinned HTTPS prefix
        url, headers={"User-Agent": "ditto-oasdiff-bootstrap/1"}, method="GET"
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:  # noqa: S310 - pinned URL
            _need(
                resp.status == _HTTP_OK,
                f"HTTP {resp.status} downloading {url}",
                supply=True,
            )
            payload = resp.read(limit + 1)
    except (OSError, urllib.error.URLError) as exc:
        raise SupplyChainError(f"cannot download oasdiff: {url}") from exc
    _need(
        len(payload) <= limit,
        f"oasdiff material exceeds {limit} bytes: {url}",
        supply=True,
    )
    return payload


def _default_cache_root() -> Path:
    if cfg := os.environ.get("DITTO_TOOL_CACHE_ROOT"):
        return Path(cfg).expanduser().resolve() / "oasdiff"
    if sys.platform == "darwin":
        return Path.home() / "Library/Caches/ditto/tools/oasdiff"
    base = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
    return base / "ditto/tools/oasdiff"


def prepared_distribution(*, system: str, machine: str) -> Path:
    """Require previously bootstrapped release bytes without downloading anything."""
    target = _default_cache_root() / f"v{OASDIFF_VERSION}" / OASDIFF_CHECKSUMS_SHA256
    asset = release_asset_name(system=system, machine=machine)
    verify_release_archive(dist_dir=target, asset_name=asset)
    return target


def ensure_distribution(
    *,
    cache_root: Path | None = None,
    system: str | None = None,
    machine: str | None = None,
) -> Path:
    """Return a locally verified distribution, downloading only missing bytes."""
    root = cache_root or _default_cache_root()
    asset = release_asset_name(
        system=system or platform.system(), machine=machine or platform.machine()
    )
    target = root / f"v{OASDIFF_VERSION}" / OASDIFF_CHECKSUMS_SHA256
    manifest = target / "checksums.txt"
    mbytes = manifest.read_bytes() if manifest.is_file() else b""
    if hashlib.sha256(mbytes).hexdigest() != OASDIFF_CHECKSUMS_SHA256:
        mbytes = _download(f"{_ROOT_URL}/checksums.txt", limit=_MAX_MANIFEST)
        if (act := hashlib.sha256(mbytes).hexdigest()) != OASDIFF_CHECKSUMS_SHA256:
            raise SupplyChainError(
                f"checksums.txt mismatch: {OASDIFF_CHECKSUMS_SHA256} != {act}"
            )
        atomic_bytes_write(mbytes, manifest)
    try:
        verify_release_archive(dist_dir=target, asset_name=asset)
        return target
    except SupplyChainError:
        pass
    arc = target / asset
    atomic_bytes_write(_download(f"{_ROOT_URL}/{asset}"), arc)
    try:
        verify_release_archive(dist_dir=target, asset_name=asset)
    except SupplyChainError:
        arc.unlink(missing_ok=True)
        raise
    return target


def main() -> int:
    """Materialize and print the verified oasdiff distribution directory."""
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cache-root", type=Path)
    try:
        target = ensure_distribution(cache_root=p.parse_args().cache_root)
    except OasdiffError as err:
        p.exit(1, f"{err}\n")
    sys.stdout.write(f"{target}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
