"""Build, inspect, scan, and smoke the two independently deployable artifacts."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from typing import NamedTuple

from tooling.release.environment_identity import environment_identity

_SYFT = "ghcr.io/anchore/syft:v1.51.1@sha256:95fe0835e5bebc6f8b1f8acef68d47d63d594ef4c0f25c097ff853b23cbac74c"  # noqa: E501
_TRIVY = "ghcr.io/aquasecurity/trivy:0.74.0@sha256:62b1e65e8869bc4b4c6aa4fa2b21595256c7c2f6018a9d9ad61caf87187c1969"  # noqa: E501
_CACHE_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_WEB_SBOM, _WEB_META = "/work/ditto-web.spdx.json", "ditto-build-metadata.json"
_WEB_ID = "SPDXRef-Ditto-Web-Artifact"
_GIT_SHA_LEN, _HTTP_OK, _WEB_MAX = 40, 200, 64 * 1024
_T_PROBE, _T_CTRL, _T_BUILD, _T_EXPORT, _T_SCAN = 30, 60, 1800, 600, 1200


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


def _run(cmd: list[str], *, cwd: Path, timeout: int, capture: bool = False) -> str:
    try:
        res = subprocess.run(  # noqa: S603 - pinned docker/git commands
            cmd,
            cwd=cwd,
            check=False,
            capture_output=capture,
            text=capture,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as err:
        raise ArtifactGateError(f"timed out ({timeout}s): {shlex.join(cmd)}") from err
    if res.returncode != 0:
        tail = f"\n{res.stderr.strip()}" if capture and res.stderr.strip() else ""
        raise ArtifactGateError(f"failed ({res.returncode}): {shlex.join(cmd)}{tail}")
    return res.stdout.strip() if capture else ""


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
        _run(
            [docker, "run", "--name", name, "--cidfile", str(cid), *args],
            cwd=root,
            timeout=_T_SCAN,
        )


def _syft_sandbox_arguments() -> list[str]:
    base = _tok(
        "--network none --tmpfs /scratch:rw,nosuid,nodev,mode=1777"
        " --env TMPDIR=/scratch --env HOME=/scratch"
        " --env XDG_CACHE_HOME=/scratch/.cache --env SYFT_CHECK_FOR_APP_UPDATE=false"
    )
    ids = ["--user", f"{os.getuid()}:{os.getgid()}"] if hasattr(os, "getuid") else []
    return [*base, *ids]


def _trivy_args(out: Path, ws: Path, sub: str, rep: str, *tgt: str) -> list[str]:
    flags = _tok(
        "--format json --exit-code 1 --severity HIGH,CRITICAL"
        " --ignore-unfixed --ignorefile /work/.trivyignore"
    )
    vols = (
        "ditto-trivy-cache:/root/.cache/trivy",
        f"{out}:/work",
        f"{ws / '.trivyignore'}:/work/.trivyignore:ro",
    )
    v = [x for m in vols for x in ("--volume", m)]
    return [*v, _TRIVY, sub, *flags, "--output", f"/work/{rep}", *tgt]


def _trivy_backend_arguments(output: Path, workspace: Path) -> list[str]:
    return _trivy_args(
        output,
        workspace,
        "image",
        "trivy-backend.json",
        "--input",
        "/work/ditto-image.tar",
    )


def _trivy_web_sbom_arguments(output: Path, workspace: Path) -> list[str]:
    return _trivy_args(
        output, workspace, "sbom", "trivy-web.json", "--list-all-pkgs", _WEB_SBOM
    )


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
    ok = rep.get("ArtifactName") == _WEB_SBOM and rep.get("ArtifactType") == "spdx"
    _need(ok, f"trivy web subject invalid: {rep.get('ArtifactName')!r}")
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
    buildx_cache_scope: str | None,
) -> list[str]:
    _need(bool(image_tag) and not any(c.isspace() for c in image_tag), "invalid tag")
    if buildx_cache_scope is not None:
        _need(bool(_CACHE_RE.fullmatch(buildx_cache_scope)), "invalid cache scope")
        s = buildx_cache_scope
        head = _tok(
            "buildx build --platform linux/amd64 --pull --load --provenance=false"
            f" --sbom=false --cache-from type=gha,scope={s}"
            f" --cache-to type=gha,mode=max,scope={s}"
        )
    else:
        head = _tok("build --platform linux/amd64 --pull")
    bargs = {
        "DITTO_PRODUCT_VERSION": release.product_version,
        "DITTO_GIT_SHA": release.git_sha,
        "DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH": environment_lock_sha,
        "DITTO_API_CONTRACT_VERSION": release.api_contract_version,
        "DITTO_API_CONTRACT_SHA256": release.api_contract_sha256,
    }
    bf = [x for k, v in bargs.items() for x in ("--build-arg", f"{k}={v}")]
    base = [
        "--iidfile",
        str(image_id_file),
        *_tok("--file deploy/docker/Dockerfile --tag"),
        image_tag,
    ]
    return [docker, *head, *base, *bf, "."]


def _release_identity(root: Path) -> tuple[str, str, str]:
    git = _exe("git")
    st_cmd = [git, "status", "--porcelain=v1", "--untracked-files=all"]
    _need(not _run(st_cmd, cwd=root, timeout=_T_PROBE, capture=True), "tree is dirty")
    ver = _json_obj((root / "package.json").read_bytes(), "package.json").get("version")
    if not isinstance(ver, str) or not ver:
        raise ArtifactGateError("root package.json requires string version")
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


def _check_fields(
    doc: Mapping[str, object], pairs: Sequence[tuple[str, str]], lbl: str
) -> None:
    for k, exp in pairs:
        _need(doc.get(k) == exp, f"{lbl} {k} mismatch")


def _verify_web_artifact_metadata(
    web_tar: Path, *, release: ReleaseCoordinates
) -> None:
    try:
        with tarfile.open(web_tar, mode="r:") as tar:
            ms = [m for m in tar.getmembers() if m.name == _WEB_META]
            _need(len(ms) == 1, f"Web metadata missing/duplicate: {_WEB_META}")
            m = ms[0]
            if (
                not m.isfile()
                or m.size > _WEB_MAX
                or (fh := tar.extractfile(m)) is None
            ):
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
    _check_fields(
        doc,
        (
            ("apiContractSha256", release.api_contract_sha256),
            ("apiContractVersion", release.api_contract_version),
            ("gitSha", release.git_sha),
            ("productVersion", release.product_version),
        ),
        "Web build metadata",
    )


def _wjson(path: Path, doc: object) -> None:
    path.write_text(
        json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=True) + "\n", "utf-8"
    )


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
    _need(
        direct <= set(dep_ids),
        f"Web SBOM missing direct deps: {sorted(direct - set(dep_ids))}",
    )
    _need(_WEB_ID not in seen, "Web SBOM has reserved artifact SPDXID")
    pkgs.append(
        {
            **dict.fromkeys(
                (
                    "copyrightText",
                    "downloadLocation",
                    "licenseConcluded",
                    "licenseDeclared",
                ),
                "NOASSERTION",
            ),
            "SPDXID": _WEB_ID,
            "checksums": [{"algorithm": "SHA256", "checksumValue": _sha256(web_tar)}],
            "filesAnalyzed": False,
            "name": f"{pkg_name}-artifact",
            "versionInfo": pkg_ver,
        }
    )
    doc["documentDescribes"] = [_WEB_ID]
    rels = doc.setdefault("relationships", [])
    if not isinstance(rels, list):
        raise ArtifactGateError("Web SBOM relationships must be an array")
    rels.extend(
        {
            "relatedSpdxElement": dep_ids[n],
            "relationshipType": "DEPENDS_ON",
            "spdxElementId": _WEB_ID,
        }
        for n in sorted(dep_ids)
    )
    _wjson(sbom, doc)


def _probe_http(
    docker: str, root: Path, name: str, port: int, rel: ReleaseCoordinates
) -> None:
    deadline, last_err = time.monotonic() + 60, None
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/readyz", timeout=2
            ) as r:
                if r.status == _HTTP_OK:
                    break
        except (OSError, urllib.error.URLError) as err:
            last_err = err
        time.sleep(1)
    else:
        logs = _run([docker, "logs", name], cwd=root, timeout=_T_CTRL, capture=True)
        raise ArtifactGateError(f"readiness timed out: {last_err}; logs={logs[-2000:]}")
    try:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/api/v1/status", timeout=5
        ) as r:
            _need(r.status == _HTTP_OK, "status endpoint did not return HTTP 200")
            st = _json_obj(r.read(), "container status")
    except (OSError, urllib.error.URLError) as err:
        raise ArtifactGateError("container status request failed") from err
    _check_fields(st, list(rel._asdict().items()), "container status")


def _smoke_container(
    docker: str, root: Path, image: str, *, release: ReleaseCoordinates
) -> None:
    insp = [docker, "image", "inspect", "--format", "{{.Config.User}}", image]
    user = _run(insp, cwd=root, timeout=_T_PROBE, capture=True)
    _need(user == "65532:65532", f"container user not non-root: {user!r}")
    smoke_t = _tok(
        "--env TUSHARE_TOKEN=ci-smoke-offline-credential --publish 127.0.0.1::8000"
    )
    with _ctr(docker, root, "backend-smoke") as (name, cidfile):
        cmd = [docker, "run", "--detach", "--name", name, "--cidfile", str(cidfile)]
        cid = _run([*cmd, *smoke_t, image], cwd=root, timeout=_T_CTRL, capture=True)
        ok_cid = cidfile.is_file() and cidfile.read_text("utf-8").strip() == cid
        _need(ok_cid, "cidfile mismatch")
        p_out = _run(
            [docker, "port", name, "8000/tcp"], cwd=root, timeout=_T_CTRL, capture=True
        )
        try:
            port = int(p_out.rsplit(":", maxsplit=1)[1])
        except (IndexError, ValueError) as err:
            raise ArtifactGateError(f"invalid port mapping: {p_out!r}") from err
        _probe_http(docker, root, name, port, release)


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


def _generate_and_scan_sboms(
    docker: str, ws: Path, out: Path, *, config_digest: str, web_tar: Path
) -> None:
    be_t = _tok(
        "docker-archive:/work/ditto-image.tar"
        " --output spdx-json=/work/ditto-backend.spdx.json"
        " --output syft-json=/work/ditto-backend.syft.json"
    )
    _ephemeral(
        docker,
        ws,
        "syft-backend",
        [*_syft_sandbox_arguments(), "--volume", f"{out}:/work", _SYFT, *be_t],
    )
    _verify_scanner_subject(
        out / "ditto-backend.syft.json", image=config_digest, scanner="syft"
    )
    bdoc, _ = _load_spdx(out / "ditto-backend.spdx.json", "backend SPDX SBOM")
    _wjson(out / "ditto-backend.spdx.json", bdoc)
    with tempfile.TemporaryDirectory(prefix="ditto-web-sbom-") as tmp:
        src = Path(tmp).resolve(strict=True)
        for rel in ("package.json", "apps/web/package.json", "pnpm-lock.yaml"):
            s_p = ws / rel
            _need(not s_p.is_symlink() and s_p.is_file(), f"invalid input: {s_p}")
            (src / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(s_p.resolve(strict=True), src / rel)
        s_web = [
            *_syft_sandbox_arguments(),
            *_tok(f"--volume {src}:/web-source:ro --volume {out}:/work"),
            _SYFT,
            *_tok("dir:/web-source --output spdx-json=/work/ditto-web.spdx.json"),
        ]
        _ephemeral(docker, ws, "syft-web", s_web)
    pkg = ws / "apps/web/package.json"
    _bind_and_verify_web_sbom(
        out / "ditto-web.spdx.json", web_tar=web_tar, package_manifest=pkg
    )
    _ephemeral(docker, ws, "trivy-web", _trivy_web_sbom_arguments(out, ws))
    _verify_web_trivy_report(out / "trivy-web.json", package_manifest=pkg)


def run_artifact_gate(
    root: Path,
    *,
    expected_version: str | None = None,
    output_dir: Path | None = None,
    image_tag: str | None = None,
    buildx_cache_scope: str | None = None,
    prune_scanner_reports: bool = False,
) -> None:
    """Build both artifacts, generate SBOMs, scan, and prove readiness."""
    ws = root.expanduser().resolve(strict=True)
    _need((ws / ".trivyignore").is_file(), ".trivyignore is missing (#378)")
    assert_suppressions_current(ws / ".trivyignore")
    docker = _exe("docker")
    _run(
        [docker, "version", "--format", "{{.Server.Version}}"], cwd=ws, timeout=_T_PROBE
    )
    ver, sha, csha = _release_identity(ws)
    if expected_version is not None:
        ok_v = bool(expected_version.strip()) and ver == expected_version
        _need(ok_v, f"expected version {expected_version!r} != {ver!r}")
    rel, web_dist = ReleaseCoordinates(ver, sha, "v1", csha), ws / "apps/web/dist"
    rt = _json_obj((web_dist / "ditto-runtime-config.json").read_bytes(), "Web config")
    exp_rt = {
        "schemaVersion": 1,
        "runtime": "live",
        "apiOrigin": "http://127.0.0.1:8000",
    }
    _need(rt == exp_rt, "unsafe Web runtime config")
    out = (ws / output_dir.expanduser()).resolve() if output_dir else ws / "dist"
    out.mkdir(parents=True, exist_ok=True)
    for fn in _OUTS:
        (out / fn).unlink(missing_ok=True)
    iid = out / "image-id.txt"
    bcmd = _docker_build_arguments(
        docker,
        image_tag=image_tag or f"ditto-ci:{sha[:12]}",
        image_id_file=iid,
        release=rel,
        environment_lock_sha=environment_identity(ws),
        buildx_cache_scope=buildx_cache_scope,
    )
    _run(bcmd, cwd=ws, timeout=_T_BUILD)
    image = iid.read_text("utf-8").strip()
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", image):
        raise ValueError("Docker build did not produce an immutable image ID")
    sys.stdout.write(f"Artifact subject: {image}\n")
    image_tar, web_tar = out / "ditto-image.tar", out / "ditto-web.tar"
    _run([docker, "save", "--output", str(image_tar), image], cwd=ws, timeout=_T_EXPORT)
    cfg_digest = _archive_image_config(image_tar)
    ts = int(
        _run(
            [_exe("git"), "show", "-s", "--format=%ct", sha],
            cwd=ws,
            timeout=_T_PROBE,
            capture=True,
        )
    )
    _normalized_web_tar(web_dist, web_tar, timestamp=ts)
    _verify_web_artifact_metadata(web_tar, release=rel)
    _generate_and_scan_sboms(docker, ws, out, config_digest=cfg_digest, web_tar=web_tar)
    _smoke_container(docker, ws, image, release=rel)
    _ephemeral(docker, ws, "trivy-backend", _trivy_backend_arguments(out, ws))
    _verify_scanner_subject(
        out / "trivy-backend.json", image=cfg_digest, scanner="trivy"
    )
    ev = (
        image_tar,
        web_tar,
        out / "ditto-backend.spdx.json",
        out / "ditto-web.spdx.json",
    )
    (out / "SHA256SUMS").write_text(
        "".join(f"{_sha256(p)}  {p.name}\n" for p in ev), "utf-8"
    )
    if prune_scanner_reports:
        for fn in _TEMPS:
            (out / fn).unlink(missing_ok=True)


def main(argv: Sequence[str] | None = None) -> int:
    """Run the root-local or release-configured artifact gate."""
    p = argparse.ArgumentParser(prog="python -m tooling.release.artifact_gate")
    for f in ("--expected-version", "--image-tag", "--buildx-cache-scope"):
        p.add_argument(f, default=None)
    p.add_argument("--output", type=Path, default=None)
    p.add_argument("--prune-scanner-reports", action="store_true")
    a = p.parse_args(list(argv) if argv is not None else None)
    try:
        run_artifact_gate(
            Path(__file__).resolve().parents[2],
            expected_version=a.expected_version,
            output_dir=a.output,
            image_tag=a.image_tag,
            buildx_cache_scope=a.buildx_cache_scope,
            prune_scanner_reports=bool(a.prune_scanner_reports),
        )
    except (ArtifactGateError, OSError, ValueError, json.JSONDecodeError) as err:
        sys.stderr.write(f"artifact-gate: FAIL: {err}\n")
        return 1
    sys.stdout.write("artifact-gate: PASS\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
