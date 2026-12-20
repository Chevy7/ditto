"""Build, inspect, scan, and smoke the two independently deployable artifacts."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import tomllib
import urllib.error
import urllib.request
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from typing import NamedTuple

from tooling.release.environment_identity import (
    environment_identity,
    native_container_platform,
)

_SYFT = "ghcr.io/anchore/syft:v1.51.1@sha256:95fe0835e5bebc6f8b1f8acef68d47d63d594ef4c0f25c097ff853b23cbac74c"  # noqa: E501
_TRIVY = "ghcr.io/aquasecurity/trivy:0.74.0@sha256:62b1e65e8869bc4b4c6aa4fa2b21595256c7c2f6018a9d9ad61caf87187c1969"  # noqa: E501
_CACHE_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_PLAT_RE = re.compile(r"^linux/(?:amd64|arm64)$")
_IMAGE_REF_RE = re.compile(r"^[^\s@]+@(sha256:[0-9a-f]{64})$")
_SBOM_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+\.spdx\.json$")
_DEFAULT_BACKEND_SBOM = "ditto-backend.spdx.json"
_WEB_SBOM, _WEB_META = "/input/ditto-web.spdx.json", "ditto-build-metadata.json"
_WEB_ID = "SPDXRef-Ditto-Web-Artifact"
_GIT_SHA_LEN, _HTTP_OK, _WEB_MAX = 40, 200, 64 * 1024
_T_PROBE, _T_CTRL, _T_BUILD, _T_EXPORT, _T_SCAN = 30, 60, 1800, 600, 1200
_DEFAULT_READINESS_TIMEOUT, _ARM64_READINESS_TIMEOUT = 60.0, 120.0


def _tok(s: str) -> list[str]:
    return s.split()


_TEMPS = tuple(
    _tok("image-id.txt ditto-backend.syft.json trivy-backend.json trivy-web.json")
)
_OUTS = (
    *_tok("SHA256SUMS ditto-image.tar ditto-web.tar ditto-backend.spdx.json"),
    "ditto-web.spdx.json",
    *_TEMPS,
)
_META_REQ = frozenset(
    _tok(
        "apiContractSha256 apiContractVersion gitSha productVersion"
        " schema schemaVersion"
    )
)


class ArtifactGateError(RuntimeError):
    """Raised when an artifact cannot be built or independently verified."""


class ReleaseCoordinates(NamedTuple):
    """Identity shared by every independently deployable release artifact."""

    product_version: str
    git_sha: str
    api_contract_version: str
    api_contract_sha256: str


class BuildxCache(NamedTuple):
    """BuildKit GHA cache scope and read-only toggle."""

    scope: str
    read_only: bool = False


class ContainerArtifacts(NamedTuple):
    """Exported container image archive and verified backend SBOM."""

    image: str
    image_tar: Path
    config_digest: str
    backend_sbom: Path


class WebArtifacts(NamedTuple):
    """Normalized web archive and verified web SBOM."""

    web_tar: Path
    web_sbom: Path


class GateConfig(NamedTuple):
    """Configuration for a single artifact-gate invocation."""

    expected_version: str | None = None
    output_dir: Path | None = None
    image_tag: str | None = None
    image_ref: str | None = None
    buildx_cache: BuildxCache | None = None
    platform: str | None = None
    web_only: bool = False
    skip_web: bool = False
    backend_sbom_name: str = _DEFAULT_BACKEND_SBOM
    readiness_timeout: float | None = None
    prune_scanner_reports: bool = False


def _need(cond: bool, msg: str) -> None:
    if not cond:
        raise ArtifactGateError(msg)


def _exe(name: str) -> str:
    if (path := shutil.which(name)) is None:
        raise ArtifactGateError(f"missing executable: {name}")
    return path


def _sha256(path: Path) -> str:
    with path.open("rb") as fh:
        return hashlib.file_digest(fh, "sha256").hexdigest()


def _run(
    cmd: list[str],
    *,
    cwd: Path,
    timeout: int,
    capture: bool = False,
    merge_stderr: bool = False,
) -> str:
    if merge_stderr and not capture:
        raise ValueError("merge_stderr requires capture=True")
    stdout = subprocess.PIPE if capture else None
    stderr = (
        (subprocess.STDOUT if merge_stderr else subprocess.PIPE) if capture else None
    )
    try:
        res = subprocess.run(  # noqa: S603 - pinned docker/git commands
            cmd,
            cwd=cwd,
            check=False,
            stdout=stdout,
            stderr=stderr,
            text=capture,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as err:
        raise ArtifactGateError(f"timed out ({timeout}s): {shlex.join(cmd)}") from err
    if res.returncode != 0:
        err_text = (res.stderr or res.stdout or "").strip() if capture else ""
        tail = f"\n{err_text}" if err_text else ""
        raise ArtifactGateError(f"failed ({res.returncode}): {shlex.join(cmd)}{tail}")
    return (res.stdout or "").strip() if capture else ""


def parse_suppression_expiries(path: Path) -> dict[str, date | None]:
    """Map each suppressed CVE id in `.trivyignore` to its `# exp:` date."""
    expiries: dict[str, date | None] = {}
    pending: date | None = None
    for raw in path.read_text(encoding="utf-8").splitlines():
        if not (ln := raw.strip()):
            continue
        if ln.startswith("#"):
            if (m := ln.removeprefix("#").strip().lower()).startswith("exp:"):
                pending = date.fromisoformat(m.removeprefix("exp:").strip())
            continue
        expiries.setdefault(ln, pending)
        pending = None
    return expiries


def assert_suppressions_current(path: Path, *, today: date | None = None) -> None:
    """Fail closed when any `.trivyignore` suppression lacks or passed `# exp:`."""
    cur, exps = today or datetime.now(UTC).date(), parse_suppression_expiries(path)
    if exp := sorted(c for c, d in exps.items() if d and d < cur):
        raise SystemExit(f"temporary trivy suppressions expired ({', '.join(exp)})")
    if un := sorted(c for c, d in exps.items() if d is None):
        raise SystemExit(f".trivyignore entries missing '# exp:' ({', '.join(un)})")


def _rm_ctr(docker: str, root: Path, name: str) -> None:
    try:
        _run([docker, "rm", "--force", name], cwd=root, timeout=_T_CTRL, capture=True)
    except ArtifactGateError as err:
        if "No such container" not in str(err):
            raise


@contextmanager
def _ctr(docker: str, root: Path, tag: str) -> Generator[tuple[str, Path]]:
    name = f"ditto-{tag}-{hashlib.sha256(str(root).encode()).hexdigest()[:12]}"
    _rm_ctr(docker, root, name)
    primary: BaseException | None = None
    with tempfile.TemporaryDirectory(prefix=f"{name}-") as tmp:
        try:
            yield name, Path(tmp) / "container.cid"
        except BaseException as err:
            primary = err
            raise
        finally:
            try:
                _rm_ctr(docker, root, name)
            except ArtifactGateError as ce:
                if primary is None:
                    raise
                primary.add_note(f"cleanup failed: {ce}")


def _ephemeral(docker: str, root: Path, tag: str, args: Sequence[str]) -> None:
    with _ctr(docker, root, tag) as (name, cid):
        cmd = [docker, "run", "--name", name, "--cidfile", str(cid), *args]
        _run(cmd, cwd=root, timeout=_T_SCAN)


def _host_user_args() -> list[str]:
    return ["--user", f"{os.getuid()}:{os.getgid()}"] if hasattr(os, "getuid") else []


def _syft_sandbox_arguments() -> list[str]:
    base = _tok(
        "--network none --tmpfs /scratch:rw,nosuid,nodev,mode=1777"
        " --env TMPDIR=/scratch --env HOME=/scratch"
        " --env XDG_CACHE_HOME=/scratch/.cache --env SYFT_CHECK_FOR_APP_UPDATE=false"
    )
    return [*base, *_host_user_args()]


def _trivy_args(
    out: Path, ws: Path, sub: str, report: str, mount: str, *target: str
) -> list[str]:
    cache, rdir = ws / ".cache/trivy", out / ".trivy-reports"
    cache.mkdir(parents=True, exist_ok=True)
    rdir.mkdir(parents=True, exist_ok=True)
    fl = _tok(
        "--format json --exit-code 1 --severity HIGH,CRITICAL"
        " --ignore-unfixed --ignorefile /input/.trivyignore"
    )
    sb = _tok(
        "--tmpfs /tmp:rw,nosuid,nodev,mode=1777"
        " --env HOME=/tmp --env TRIVY_CACHE_DIR=/trivy-cache"
    )
    vols = (
        f"{cache}:/trivy-cache",
        f"{mount}:ro",
        f"{ws / '.trivyignore'}:/input/.trivyignore:ro",
        f"{rdir}:/reports",
    )
    v = [x for m in vols for x in ("--volume", m)]
    out_f = ("--output", f"/reports/{report}")
    return [*sb, *_host_user_args(), *v, _TRIVY, sub, *fl, *out_f, *target]


def _trivy_backend_arguments(output: Path, workspace: Path) -> list[str]:
    t = "/input/ditto-image.tar"
    m = f"{output / 'ditto-image.tar'}:{t}"
    return _trivy_args(
        output, workspace, "image", "trivy-backend.json", m, "--input", t
    )


def _trivy_web_sbom_arguments(output: Path, workspace: Path) -> list[str]:
    m = f"{output / 'ditto-web.spdx.json'}:{_WEB_SBOM}"
    return _trivy_args(
        output, workspace, "sbom", "trivy-web.json", m, "--list-all-pkgs", _WEB_SBOM
    )


def _run_trivy(
    docker: str, ws: Path, out: Path, tag: str, args: list[str], report: str
) -> None:
    _ephemeral(docker, ws, tag, args)
    rdir = out / ".trivy-reports"
    if (staged := rdir / report).is_file():
        staged.replace(out / report)
    shutil.rmtree(rdir, ignore_errors=True)


def _json_obj(payload: bytes, label: str) -> dict[str, object]:
    try:
        val = json.loads(payload)
    except (json.JSONDecodeError, UnicodeDecodeError) as err:
        raise ArtifactGateError(f"{label} invalid UTF-8 JSON") from err
    if not isinstance(val, dict):
        raise ArtifactGateError(f"{label} must be a JSON object")
    return val


def _load_spdx(path: Path, label: str) -> tuple[dict[str, object], list[object]]:
    doc = _json_obj(path.read_bytes(), label)
    ver, pkgs = doc.get("spdxVersion"), doc.get("packages")
    ok = isinstance(ver, str) and ver.startswith("SPDX-2.") and isinstance(pkgs, list)
    if not (ok and pkgs):
        raise ArtifactGateError(f"{label} must be non-empty SPDX 2.x JSON")
    return doc, pkgs


def _web_pkg_meta(manifest: Path) -> tuple[str, str, set[str]]:
    m = _json_obj(manifest.read_bytes(), "Web package manifest")
    deps = m.get("dependencies")
    if not isinstance(deps, dict) or not deps:
        raise ArtifactGateError("Web package dependencies must be non-empty")
    direct = {
        k
        for k, v in deps.items()
        if isinstance(k, str) and k and isinstance(v, str) and v
    }
    _need(direct == set(deps), "Web package direct dependencies invalid")
    name, ver = m.get("name"), m.get("version")
    if not (isinstance(name, str) and name and isinstance(ver, str) and ver):
        raise ArtifactGateError("Web package name and version required")
    return name, ver, direct


def _verify_web_trivy_report(path: Path, *, package_manifest: Path) -> None:
    rep = _json_obj(path.read_bytes(), "trivy web report")
    _need(
        rep.get("ArtifactName") == _WEB_SBOM and rep.get("ArtifactType") == "spdx",
        f"trivy web subject invalid: {rep.get('ArtifactName')!r}",
    )
    res = rep.get("Results")
    if not isinstance(res, list) or not res:
        raise ArtifactGateError("trivy web report has zero SBOM results")
    scanned = {
        pkg["Name"]
        for e in res
        if isinstance(e, dict) and isinstance(e.get("Packages"), list)
        for pkg in e["Packages"]
        if isinstance(pkg, dict) and isinstance(pkg.get("Name"), str)
    }
    if miss := sorted(_web_pkg_meta(package_manifest)[2] - scanned):
        raise ArtifactGateError(
            f"trivy web missed direct runtime deps: {', '.join(miss)}"
        )
    sys.stdout.write(f"trivy web sbom verified: {_WEB_SBOM} ({len(scanned)})\n")


def _docker_build_arguments(
    docker: str,
    *,
    image_tag: str,
    image_id_file: Path,
    release: ReleaseCoordinates,
    environment_lock_sha: str,
    buildx_cache: BuildxCache | None = None,
    platform: str = "linux/amd64",
) -> list[str]:
    _need(bool(image_tag) and not any(c.isspace() for c in image_tag), "invalid tag")
    _need(bool(_PLAT_RE.fullmatch(platform)), f"unsupported platform: {platform!r}")
    if buildx_cache is not None:
        _need(bool(_CACHE_RE.fullmatch(buildx_cache.scope)), "invalid cache scope")
        s = buildx_cache.scope
        ct = (
            "" if buildx_cache.read_only else f" --cache-to type=gha,mode=max,scope={s}"
        )
        head = _tok(
            f"buildx build --platform {platform} --pull --load --provenance=false"
            f" --sbom=false --cache-from type=gha,scope={s}{ct}"
        )
    else:
        head = _tok(f"build --platform {platform} --pull")
    bargs = (
        ("ENVIRONMENT", "production"),
        ("DITTO_PRODUCT_VERSION", release.product_version),
        ("DITTO_GIT_SHA", release.git_sha),
        ("DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH", environment_lock_sha),
        ("DITTO_API_CONTRACT_VERSION", release.api_contract_version),
        ("DITTO_API_CONTRACT_SHA256", release.api_contract_sha256),
    )
    bf = [x for k, v in bargs for x in ("--build-arg", f"{k}={v}")]
    f_args = _tok("--file deploy/docker/Dockerfile --tag")
    return [
        docker,
        *head,
        "--iidfile",
        str(image_id_file),
        *f_args,
        image_tag,
        *bf,
        ".",
    ]


def assert_manifest_version_parity(root: Path, *, expected: str | None = None) -> str:
    """Verify pyproject.toml, package.json, and apps/web/package.json match."""
    vs = [
        _json_obj((root / f).read_bytes(), f).get("version")
        for f in ("package.json", "apps/web/package.json")
    ]
    vs.append(
        tomllib.loads((root / "pyproject.toml").read_text("utf-8"))
        .get("project", {})
        .get("version")
    )
    if not all(isinstance(v, str) and v for v in vs):
        raise ArtifactGateError("manifests require non-empty string versions")
    _need(len(set(vs)) == 1, f"manifest version mismatch: {vs}")
    ver = str(vs[0])
    if expected is not None:
        ok_v = bool(expected.strip()) and ver == expected
        _need(ok_v, f"expected version {expected!r} != {ver!r}")
    return ver


def _release_identity(root: Path) -> tuple[str, str, str]:
    git = _exe("git")
    st_cmd = [git, "status", "--porcelain=v1", "--untracked-files=all"]
    _need(not _run(st_cmd, cwd=root, timeout=_T_PROBE, capture=True), "tree is dirty")
    ver = assert_manifest_version_parity(root)
    sha = _run([git, "rev-parse", "HEAD"], cwd=root, timeout=_T_PROBE, capture=True)
    ok = len(sha) == _GIT_SHA_LEN and set(sha) <= set("0123456789abcdef")
    _need(ok, "Git HEAD is not a full lowercase SHA-1")
    return ver, sha, _sha256(root / "contracts/openapi/v1.json")


def _normalized_web_tar(web_dist: Path, output: Path, *, timestamp: int) -> None:
    _need(web_dist.is_dir(), "Web production build unavailable")

    def norm(info: tarfile.TarInfo) -> tarfile.TarInfo:
        info.uid, info.gid, info.uname, info.gname, info.mtime = 0, 0, "", "", timestamp
        return info

    with tarfile.open(output, mode="w", format=tarfile.GNU_FORMAT) as tar:
        for p in sorted(web_dist.rglob("*")):
            arc = p.relative_to(web_dist).as_posix()
            tar.add(p, arcname=arc, recursive=False, filter=norm)


def _verify_web_artifact_metadata(
    web_tar: Path, *, release: ReleaseCoordinates
) -> None:
    try:
        with tarfile.open(web_tar, mode="r:") as tar:
            ms = [m for m in tar.getmembers() if m.name == _WEB_META]
            _need(len(ms) == 1, f"Web metadata missing/duplicate: {_WEB_META}")
            m = ms[0]
            fh = tar.extractfile(m) if (m.isfile() and m.size <= _WEB_MAX) else None
            if fh is None:
                raise ArtifactGateError("Web metadata unreadable or oversized")
            payload = fh.read(_WEB_MAX + 1)
    except (OSError, tarfile.TarError) as err:
        raise ArtifactGateError("Web artifact tar unreadable") from err
    doc = _json_obj(payload, "Web build metadata")
    ok = (
        _META_REQ <= set(doc) <= (_META_REQ | {"compatibilityPolicy"})
        and doc["schema"] == "ditto.web-build-metadata"
        and type(doc["schemaVersion"]) is int
        and doc["schemaVersion"] == 1
    )
    _need(ok, "Web build metadata schema invalid")
    r = release
    pairs = (
        ("apiContractSha256", r.api_contract_sha256),
        ("apiContractVersion", r.api_contract_version),
        ("gitSha", r.git_sha),
        ("productVersion", r.product_version),
    )
    for k, exp in pairs:
        _need(doc.get(k) == exp, f"Web build metadata {k} mismatch")


def _wjson(path: Path, doc: object) -> None:
    txt = json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    path.write_text(txt, "utf-8")


def _bind_and_verify_web_sbom(
    sbom: Path, *, web_tar: Path, package_manifest: Path
) -> None:
    doc, pkgs = _load_spdx(sbom, "Web SPDX SBOM")
    pkg_name, pkg_ver, direct = _web_pkg_meta(package_manifest)
    dep_ids, seen = {}, set()
    for i, pkg in enumerate(pkgs):
        if (
            not isinstance(pkg, dict)
            or not isinstance(n := pkg.get("name"), str)
            or not isinstance(sid := pkg.get("SPDXID"), str)
        ):
            raise ArtifactGateError(f"Web SBOM package[{i}] invalid")
        _need(sid not in seen, f"duplicate SPDXID: {sid}")
        seen.add(sid)
        if n in direct and n not in dep_ids:
            dep_ids[n] = sid
    miss = sorted(direct - set(dep_ids))
    _need(not miss, f"Web SBOM missing direct deps: {miss}")
    _need(_WEB_ID not in seen, "Web SBOM has reserved artifact SPDXID")
    no_a = _tok("copyrightText downloadLocation licenseConcluded licenseDeclared")
    chk = [{"algorithm": "SHA256", "checksumValue": _sha256(web_tar)}]
    art = {
        **dict.fromkeys(no_a, "NOASSERTION"),
        "SPDXID": _WEB_ID,
        "checksums": chk,
        "filesAnalyzed": False,
        "name": f"{pkg_name}-artifact",
        "versionInfo": pkg_ver,
    }
    pkgs.append(art)
    doc["documentDescribes"] = [_WEB_ID]
    rels = doc.setdefault("relationships", [])
    if not isinstance(rels, list):
        raise ArtifactGateError("Web SBOM relationships must be an array")
    r_t = "DEPENDS_ON"
    for n in sorted(dep_ids):
        el = {"relatedSpdxElement": dep_ids[n], "relationshipType": r_t}
        rels.append({**el, "spdxElementId": _WEB_ID})
    _wjson(sbom, doc)


def _http_get(port: int, path: str) -> tuple[str, bytes]:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=5) as r:
            _need(r.status == _HTTP_OK, f"{path} did not return HTTP 200")
            return str(r.headers.get("Content-Type", "")), r.read()
    except (OSError, urllib.error.URLError) as err:
        raise ArtifactGateError(f"container request {path} failed") from err


def _probe_http(
    docker: str,
    root: Path,
    name: str,
    port: int,
    rel: ReleaseCoordinates,
    *,
    readiness_timeout: float = _DEFAULT_READINESS_TIMEOUT,
) -> None:
    _need(
        math.isfinite(readiness_timeout) and readiness_timeout >= 1,
        f"invalid readiness timeout: {readiness_timeout}",
    )
    deadline, last_err = time.monotonic() + readiness_timeout, None
    ready_url = f"http://127.0.0.1:{port}/readyz"
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(ready_url, timeout=2) as r:  # noqa: S310
                if r.status == _HTTP_OK:
                    break
        except (OSError, urllib.error.URLError) as err:
            last_err = err
        time.sleep(1)
    else:
        logs = _run(
            [docker, "logs", name],
            cwd=root,
            timeout=_T_CTRL,
            capture=True,
            merge_stderr=True,
        )
        raise ArtifactGateError(
            f"readiness timed out ({readiness_timeout}s): "
            f"{last_err}; logs={logs[-2000:]}"
        )
    st = _json_obj(_http_get(port, "/api/v1/system/status")[1], "container status")
    for k, exp in rel._asdict().items():
        _need(st.get(k) == exp, f"container status {k} mismatch")
    for pth in ("/", "/today"):
        ct, body = _http_get(port, pth)
        _need(
            "text/html" in ct and "<html" in body.decode("utf-8", "replace").lower(),
            f"container static Web smoke failed for {pth}",
        )
    cfg = _json_obj(_http_get(port, "/ditto-runtime-config.json")[1], "runtime config")
    _need(
        cfg == {"schemaVersion": 1, "runtime": "live", "apiOrigin": ""},
        f"container runtime config mismatch: {cfg!r}",
    )


def _smoke_container(
    docker: str,
    root: Path,
    image: str,
    *,
    release: ReleaseCoordinates,
    platform: str | None = None,
    readiness_timeout: float = _DEFAULT_READINESS_TIMEOUT,
) -> None:
    icmd = [docker, "image", "inspect", "--format", "{{.Config.User}}", image]
    user = _run(icmd, cwd=root, timeout=_T_PROBE, capture=True)
    _need(user == "65532:65532", f"container user not non-root: {user!r}")
    plat_args = ["--platform", platform] if platform is not None else []
    env_p = "--env TUSHARE_TOKEN=ci-smoke-offline-credential --publish 127.0.0.1::8000"
    with _ctr(docker, root, "backend-smoke") as (name, cidfile):
        head = [
            docker,
            "run",
            "--detach",
            *plat_args,
            "--name",
            name,
            "--cidfile",
            str(cidfile),
        ]
        cid = _run(
            [*head, *_tok(env_p), image], cwd=root, timeout=_T_CTRL, capture=True
        )
        ok = cidfile.is_file() and cidfile.read_text("utf-8").strip() == cid
        _need(ok, "cidfile mismatch")
        pcmd = [docker, "port", name, "8000/tcp"]
        p_out = _run(pcmd, cwd=root, timeout=_T_CTRL, capture=True)
        try:
            port = int(p_out.rsplit(":", maxsplit=1)[1])
        except (IndexError, ValueError) as err:
            raise ArtifactGateError(f"invalid port mapping: {p_out!r}") from err
        _probe_http(
            docker,
            root,
            name,
            port,
            release,
            readiness_timeout=readiness_timeout,
        )


def _archive_image_config(path: Path) -> str:
    with tarfile.open(path) as tar:
        if (mf := tar.extractfile("manifest.json")) is None:
            raise ArtifactGateError("image archive has no manifest")
        ms = json.load(mf)
        if not isinstance(ms, list) or len(ms) != 1 or not isinstance(ms[0], dict):
            raise ArtifactGateError("image archive must contain one image")
        cfg = ms[0].get("Config")
        if not isinstance(cfg, str) or (cf := tar.extractfile(cfg)) is None:
            raise ArtifactGateError("image archive has no valid config")
        return "sha256:" + hashlib.sha256(cf.read()).hexdigest()


def _verify_scanner_subject(path: Path, *, image: str, scanner: str) -> None:
    rep = _json_obj(path.read_bytes(), f"{scanner} report")
    src = rep.get("source") if scanner == "syft" else rep
    mk, ik = ("metadata", "imageID") if scanner == "syft" else ("Metadata", "ImageID")
    meta = src.get(mk) if isinstance(src, dict) else None
    actual = meta.get(ik) if isinstance(meta, dict) else None
    _need(actual == image, f"{scanner} subject mismatch: {actual!r} != {image}")
    sys.stdout.write(f"{scanner} subject verified: {image}\n")


def _canonical_digest_ref(image_ref: str) -> str:
    """Return lowercase ``repository@sha256:...`` with optional ``:tag`` stripped."""
    _need(
        _IMAGE_REF_RE.fullmatch(image_ref) is not None,
        f"image_ref must be an immutable digest reference: {image_ref!r}",
    )
    name, digest = image_ref.rsplit("@", 1)
    slash = name.rfind("/")
    colon = name.rfind(":")
    if colon > slash:
        _need(
            colon > slash + 1 and colon + 1 < len(name),
            f"invalid tagged digest reference: {image_ref!r}",
        )
        name = name[:colon]
    _need(bool(name), f"invalid digest reference: {image_ref!r}")
    return f"{name.lower()}@{digest.lower()}"


def _effective_readiness_timeout(cfg: GateConfig, *, platform: str) -> float:
    if cfg.readiness_timeout is not None:
        return float(cfg.readiness_timeout)
    return (
        _ARM64_READINESS_TIMEOUT
        if platform == "linux/arm64"
        else _DEFAULT_READINESS_TIMEOUT
    )


def _pull_and_verify_image_ref(
    docker: str,
    ws: Path,
    *,
    image_ref: str,
    platform: str,
    expected_env_lock: str,
) -> str:
    canon = _canonical_digest_ref(image_ref)
    _run([docker, "pull", "--platform", platform, image_ref], cwd=ws, timeout=_T_EXPORT)
    raw = _run(
        [docker, "image", "inspect", image_ref],
        cwd=ws,
        timeout=_T_PROBE,
        capture=True,
    )
    try:
        docs = json.loads(raw)
    except json.JSONDecodeError as err:
        raise ArtifactGateError("docker image inspect returned invalid JSON") from err
    if not isinstance(docs, list) or len(docs) != 1 or not isinstance(docs[0], dict):
        raise ArtifactGateError(f"docker image inspect invalid for {image_ref!r}")
    doc = docs[0]
    image_id = doc.get("Id")
    if not isinstance(image_id, str) or not re.fullmatch(
        r"sha256:[0-9a-f]{64}", image_id
    ):
        raise ArtifactGateError(f"pulled image lacks immutable ID: {image_id!r}")
    actual_plat = f"{doc.get('Os')}/{doc.get('Architecture')}"
    _need(
        actual_plat == platform,
        f"pulled image platform mismatch: {actual_plat!r} != {platform!r}",
    )
    repo_digests = doc.get("RepoDigests")
    digest_ok = isinstance(repo_digests, list) and any(
        isinstance(d, str) and (d.lower() == canon or d.lower().endswith(f"/{canon}"))
        for d in repo_digests
    )
    _need(
        digest_ok,
        f"pulled image RepoDigests mismatch for {image_ref!r}: {repo_digests!r}",
    )
    cfg = doc.get("Config")
    env_list = cfg.get("Env") if isinstance(cfg, dict) else None
    exp_env = f"DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH={expected_env_lock}"
    _need(
        isinstance(env_list, list) and exp_env in env_list,
        f"pulled image missing expected {exp_env}",
    )
    return image_id


def _generate_backend_sbom(
    docker: str,
    ws: Path,
    out: Path,
    *,
    config_digest: str,
    sbom_name: str = _DEFAULT_BACKEND_SBOM,
) -> Path:
    be_t = [
        "docker-archive:/work/ditto-image.tar",
        "--output",
        f"spdx-json=/work/{sbom_name}",
        "--output",
        "syft-json=/work/ditto-backend.syft.json",
    ]
    s_be = [*_syft_sandbox_arguments(), "--volume", f"{out}:/work", _SYFT, *be_t]
    _ephemeral(docker, ws, "syft-backend", s_be)
    _verify_scanner_subject(
        out / "ditto-backend.syft.json", image=config_digest, scanner="syft"
    )
    bspdx = out / sbom_name
    _wjson(bspdx, _load_spdx(bspdx, "backend SPDX SBOM")[0])
    return bspdx


def _generate_and_scan_web_sbom(
    docker: str, ws: Path, out: Path, *, web_tar: Path
) -> Path:
    with tempfile.TemporaryDirectory(prefix="ditto-web-sbom-") as tmp:
        src = Path(tmp).resolve(strict=True)
        for rel in ("package.json", "apps/web/package.json", "pnpm-lock.yaml"):
            s_p = ws / rel
            _need(not s_p.is_symlink() and s_p.is_file(), f"invalid input: {s_p}")
            (src / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(s_p.resolve(strict=True), src / rel)
        vols = ("--volume", f"{src}:/web-source:ro", "--volume", f"{out}:/work")
        w_t = _tok("dir:/web-source --output spdx-json=/work/ditto-web.spdx.json")
        _ephemeral(
            docker, ws, "syft-web", [*_syft_sandbox_arguments(), *vols, _SYFT, *w_t]
        )
    pkg = ws / "apps/web/package.json"
    web_sbom = out / "ditto-web.spdx.json"
    _bind_and_verify_web_sbom(web_sbom, web_tar=web_tar, package_manifest=pkg)
    _run_trivy(
        docker,
        ws,
        out,
        "trivy-web",
        _trivy_web_sbom_arguments(out, ws),
        "trivy-web.json",
    )
    _verify_web_trivy_report(out / "trivy-web.json", package_manifest=pkg)
    return web_sbom


def _validate_gate_options(cfg: GateConfig, *, platform: str) -> None:
    _need(bool(_PLAT_RE.fullmatch(platform)), f"unsupported platform: {platform!r}")
    _need(
        not (cfg.web_only and cfg.skip_web),
        "--web-only and --skip-web are mutually exclusive",
    )
    if cfg.image_ref is not None:
        _need(not cfg.web_only, "--image-ref cannot be combined with --web-only")
        _need(cfg.image_tag is None, "--image-ref cannot be combined with --image-tag")
        _need(
            cfg.buildx_cache is None,
            "--image-ref cannot be combined with --buildx-cache-scope",
        )
        _canonical_digest_ref(cfg.image_ref)
    if cfg.web_only:
        _need(cfg.image_tag is None, "--web-only cannot be combined with --image-tag")
        _need(
            cfg.buildx_cache is None,
            "--web-only cannot be combined with --buildx-cache-scope",
        )
    _need(
        bool(_SBOM_NAME_RE.fullmatch(cfg.backend_sbom_name))
        and cfg.backend_sbom_name != "ditto-web.spdx.json",
        f"invalid backend SBOM filename: {cfg.backend_sbom_name!r}",
    )
    if cfg.readiness_timeout is not None:
        _need(
            math.isfinite(cfg.readiness_timeout) and cfg.readiness_timeout >= 1,
            f"invalid readiness timeout: {cfg.readiness_timeout}",
        )


def _acquire_and_export_container(
    docker: str,
    ws: Path,
    out: Path,
    *,
    rel: ReleaseCoordinates,
    plat: str,
    cfg: GateConfig,
) -> ContainerArtifacts:
    env_lock = environment_identity(ws, platform=plat)
    if cfg.image_ref is not None:
        image = _pull_and_verify_image_ref(
            docker,
            ws,
            image_ref=cfg.image_ref,
            platform=plat,
            expected_env_lock=env_lock,
        )
    else:
        iid = out / "image-id.txt"
        bcmd = _docker_build_arguments(
            docker,
            image_tag=cfg.image_tag or f"ditto-ci:{rel.git_sha[:12]}",
            image_id_file=iid,
            release=rel,
            environment_lock_sha=env_lock,
            buildx_cache=cfg.buildx_cache,
            platform=plat,
        )
        _run(bcmd, cwd=ws, timeout=_T_BUILD)
        image = iid.read_text("utf-8").strip()
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", image):
            raise ValueError("Docker build did not produce an immutable image ID")
    sys.stdout.write(f"Artifact subject: {image}\n")
    image_tar = out / "ditto-image.tar"
    _run([docker, "save", "--output", str(image_tar), image], cwd=ws, timeout=_T_EXPORT)
    img_cfg = _archive_image_config(image_tar)
    backend_sbom = _generate_backend_sbom(
        docker, ws, out, config_digest=img_cfg, sbom_name=cfg.backend_sbom_name
    )
    return ContainerArtifacts(image, image_tar, img_cfg, backend_sbom)


def _package_and_verify_web(
    docker: str, ws: Path, out: Path, *, rel: ReleaseCoordinates
) -> WebArtifacts:
    web_dist = ws / "apps/web/dist"
    web_tar = out / "ditto-web.tar"
    gcmd = [_exe("git"), "show", "-s", "--format=%ct", rel.git_sha]
    ts = int(_run(gcmd, cwd=ws, timeout=_T_PROBE, capture=True))
    _normalized_web_tar(web_dist, web_tar, timestamp=ts)
    _verify_web_artifact_metadata(web_tar, release=rel)
    web_sbom = _generate_and_scan_web_sbom(docker, ws, out, web_tar=web_tar)
    return WebArtifacts(web_tar, web_sbom)


def _verify_web_runtime_config(ws: Path) -> None:
    web_dist = ws / "apps/web/dist"
    rt = _json_obj((web_dist / "ditto-runtime-config.json").read_bytes(), "Web config")
    exp_rt = {
        "schemaVersion": 1,
        "runtime": "live",
        "apiOrigin": "http://127.0.0.1:8100",
    }
    _need(rt == exp_rt, "unsafe Web runtime config")


def run_artifact_gate(root: Path, config: GateConfig | None = None) -> None:
    """Build or pull immutable artifacts, generate SBOMs, scan, and prove readiness."""
    cfg = config or GateConfig()
    ws = root.expanduser().resolve(strict=True)
    plat = cfg.platform or native_container_platform()
    _validate_gate_options(cfg, platform=plat)
    _need((ws / ".trivyignore").is_file(), ".trivyignore is missing (#378)")
    assert_suppressions_current(ws / ".trivyignore")
    docker = _exe("docker")
    _run(
        [docker, "version", "--format", "{{.Server.Version}}"],
        cwd=ws,
        timeout=_T_PROBE,
    )
    ver, sha, csha = _release_identity(ws)
    if cfg.expected_version is not None:
        ok_v = bool(cfg.expected_version.strip()) and ver == cfg.expected_version
        _need(ok_v, f"expected version {cfg.expected_version!r} != {ver!r}")
    rel = ReleaseCoordinates(ver, sha, "v1", csha)
    if not cfg.skip_web:
        _verify_web_runtime_config(ws)
    out = (
        (ws / cfg.output_dir.expanduser()).resolve() if cfg.output_dir else ws / "dist"
    )
    out.mkdir(parents=True, exist_ok=True)
    for fn in (*_OUTS, cfg.backend_sbom_name):
        (out / fn).unlink(missing_ok=True)

    ctr: ContainerArtifacts | None = (
        None
        if cfg.web_only
        else _acquire_and_export_container(docker, ws, out, rel=rel, plat=plat, cfg=cfg)
    )
    web: WebArtifacts | None = (
        None if cfg.skip_web else _package_and_verify_web(docker, ws, out, rel=rel)
    )
    if ctr is not None:
        _smoke_container(
            docker,
            ws,
            ctr.image,
            release=rel,
            platform=plat,
            readiness_timeout=_effective_readiness_timeout(cfg, platform=plat),
        )
        _run_trivy(
            docker,
            ws,
            out,
            "trivy-backend",
            _trivy_backend_arguments(out, ws),
            "trivy-backend.json",
        )
        _verify_scanner_subject(
            out / "trivy-backend.json", image=ctr.config_digest, scanner="trivy"
        )

    ev = [
        p
        for p in (
            ctr.image_tar if ctr else None,
            web.web_tar if web else None,
            ctr.backend_sbom if ctr else None,
            web.web_sbom if web else None,
        )
        if p is not None
    ]
    sums = "".join(f"{_sha256(p)}  {p.name}\n" for p in ev)
    (out / "SHA256SUMS").write_text(sums, "utf-8")
    if cfg.prune_scanner_reports:
        for fn in _TEMPS:
            (out / fn).unlink(missing_ok=True)


def main(argv: Sequence[str] | None = None) -> int:
    """Run the root-local or release-configured artifact gate."""
    p = argparse.ArgumentParser(prog="python -m tooling.release.artifact_gate")
    for f in _tok(
        "--expected-version --image-tag --image-ref --buildx-cache-scope --platform"
    ):
        p.add_argument(f, default=None)
    p.add_argument("--backend-sbom-name", default=_DEFAULT_BACKEND_SBOM)
    p.add_argument("--readiness-timeout", type=float, default=None)
    p.add_argument("--output", type=Path, default=None)
    for f in (
        "--buildx-cache-read-only",
        "--prune-scanner-reports",
        "--web-only",
        "--skip-web",
    ):
        p.add_argument(f, action="store_true")
    a = p.parse_args(list(argv) if argv is not None else None)
    try:
        if a.buildx_cache_read_only and a.buildx_cache_scope is None:
            raise ArtifactGateError(
                "--buildx-cache-read-only requires --buildx-cache-scope"
            )
        cache = (
            BuildxCache(a.buildx_cache_scope, read_only=bool(a.buildx_cache_read_only))
            if a.buildx_cache_scope is not None
            else None
        )
        run_artifact_gate(
            Path(__file__).resolve().parents[2],
            GateConfig(
                expected_version=a.expected_version,
                output_dir=a.output,
                image_tag=a.image_tag,
                image_ref=a.image_ref,
                buildx_cache=cache,
                platform=a.platform,
                web_only=bool(a.web_only),
                skip_web=bool(a.skip_web),
                backend_sbom_name=a.backend_sbom_name,
                readiness_timeout=a.readiness_timeout,
                prune_scanner_reports=bool(a.prune_scanner_reports),
            ),
        )
    except (ArtifactGateError, OSError, ValueError, json.JSONDecodeError) as err:
        sys.stderr.write(f"artifact-gate: FAIL: {err}\n")
        return 1
    sys.stdout.write("artifact-gate: PASS\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
