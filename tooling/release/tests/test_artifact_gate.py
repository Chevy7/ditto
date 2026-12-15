"""Focused tests for release artifact build/scan/smoke and trivy ignore expiry."""

from __future__ import annotations

import hashlib
import io
import json
import shutil
import subprocess
import sys
import tarfile
from datetime import date, timedelta
from pathlib import Path
from typing import NoReturn

import pytest

from tooling.release import artifact_gate as ag

ROOT = Path(__file__).resolve().parents[3]
_IMG_ID, _CFG_ID = "sha256:" + "d" * 64, "sha256:" + "e" * 64


class _Resp:
    status = 200

    def __init__(
        self, payload: bytes = b"", content_type: str = "application/json"
    ) -> None:
        self._p = payload
        self.headers = {"Content-Type": content_type}

    def __enter__(self) -> _Resp:
        return self

    def __exit__(self, *_a: object) -> None:
        return None

    def read(self) -> bytes:
        return self._p


def _rel() -> ag.ReleaseCoordinates:
    return ag.ReleaseCoordinates("1.2.3", "a" * 40, "v1", "b" * 64)


def _install_stubs(
    mp: pytest.MonkeyPatch,
    *,
    purposes: list[str],
    builds: list[list[str]],
    fail_build: bool = False,
    fail_web_trivy: bool = False,
) -> None:
    def fake_run(cmd: list[str], **_kw: object) -> str:
        if "build" in cmd[:3]:
            builds.append(cmd)
            if fail_build:
                raise ag.ArtifactGateError("docker build failed")
            Path(cmd[cmd.index("--iidfile") + 1]).write_text(_IMG_ID, "utf-8")
            return ""
        if cmd[1] == "save":
            Path(cmd[cmd.index("--output") + 1]).write_bytes(b"image-tar")
            return ""
        return "1700000000" if cmd[0] == "git" else "27.0.0"

    def fake_eph(_d: str, _r: Path, tag: str, args: list[str]) -> None:
        purposes.append(tag)
        if tag == "trivy-web" and fail_web_trivy:
            raise ag.ArtifactGateError("artifact command failed (1): trivy sbom")
        out = Path(
            next(a for a in args if a.endswith((":/work", ":/reports"))).rsplit(":", 1)[
                0
            ]
        )
        blobs = {
            "syft-backend": (
                (
                    "ditto-backend.spdx.json",
                    '{"spdxVersion":"SPDX-2.3","packages":[{"name":"ditto","SPDXID":"SPDXRef-1"}]}',
                ),
                (
                    "ditto-backend.syft.json",
                    f'{{"source":{{"metadata":{{"imageID":"{_CFG_ID}"}}}}}}',
                ),
            ),
            "syft-web": (
                (
                    "ditto-web.spdx.json",
                    '{"spdxVersion":"SPDX-2.3","packages":[{"name":"react","SPDXID":"SPDXRef-r"}]}',
                ),
            ),
            "trivy-web": (
                (
                    "trivy-web.json",
                    '{"ArtifactName":"/input/ditto-web.spdx.json","ArtifactType":"spdx","Results":[{"Packages":[{"Name":"react"}]}]}',
                ),
            ),
            "trivy-backend": (
                ("trivy-backend.json", f'{{"Metadata":{{"ImageID":"{_CFG_ID}"}}}}'),
            ),
        }
        for fn, body in blobs.get(tag, ()):
            (out / fn).write_text(body, "utf-8")

    for attr, val in (
        ("_exe", str),
        ("_release_identity", lambda _r: ("1.2.3", "a" * 40, "b" * 64)),
        ("environment_identity", lambda _r, **_kw: "c" * 64),
        ("_archive_image_config", lambda _p: _CFG_ID),
        ("_run", fake_run),
        (
            "_normalized_web_tar",
            lambda _w, out, *, timestamp: out.write_bytes(b"web-tar"),
        ),
        ("_verify_web_artifact_metadata", lambda *_a, **_kw: None),
        ("_ephemeral", fake_eph),
        ("_smoke_container", lambda *_a, **_kw: None),
    ):
        mp.setattr(ag, attr, val)


def test_trivyignore_expiry_and_scanner_build_args(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = tmp_path / ".trivyignore"
    p.write_text("# r\n# exp: 2026-10-14\nCVE-1\n# exp: 2026-10-14\nCVE-2\n", "utf-8")
    assert ag.parse_suppression_expiries(p) == {
        "CVE-1": date(2026, 10, 14),
        "CVE-2": date(2026, 10, 14),
    }
    ag.assert_suppressions_current(p, today=date(2026, 10, 1))
    with pytest.raises(SystemExit, match="CVE-1"):
        ag.assert_suppressions_current(p, today=date(2026, 10, 15))
    p.write_text("CVE-9\n", "utf-8")
    with pytest.raises(SystemExit, match="missing '# exp:'"):
        ag.assert_suppressions_current(p, today=date(2026, 10, 1))
    ag.assert_suppressions_current(ROOT / ".trivyignore", today=date.today())
    horizon = date.today() + timedelta(days=60)
    exps = ag.parse_suppression_expiries(ROOT / ".trivyignore")
    assert not [c for c, d in exps.items() if d and d > horizon]

    monkeypatch.setattr(ag.os, "getuid", lambda: 501, raising=False)
    monkeypatch.setattr(ag.os, "getgid", lambda: 20, raising=False)
    syft = ag._syft_sandbox_arguments()
    assert syft[syft.index("--network") + 1] == "none"
    assert syft[syft.index("--user") + 1] == "501:20"
    be = ag._trivy_backend_arguments(tmp_path / "out", tmp_path)
    assert ("--ignore-unfixed" in be, be[be.index("--user") + 1]) == (True, "501:20")
    assert f"{tmp_path / 'out' / 'ditto-image.tar'}:/input/ditto-image.tar:ro" in be
    assert f"{tmp_path / 'out'}:/reports" not in be
    assert f"{tmp_path / 'out' / '.trivy-reports'}:/reports" in be
    assert be[be.index("--input") + 1] == "/input/ditto-image.tar"
    web = ag._trivy_web_sbom_arguments(tmp_path / "out", tmp_path)
    assert (web[web.index("--user") + 1], f"{tmp_path / 'out'}:/reports" in web) == (
        "501:20",
        False,
    )
    assert ("--list-all-pkgs" in web, web[-1]) == (True, "/input/ditto-web.spdx.json")

    def _ba(tag: str, sc: str | None, plat: str = "linux/amd64", ro: bool = False):
        c = ag.BuildxCache(sc, read_only=ro) if sc is not None else None
        return ag._docker_build_arguments(
            "docker",
            image_tag=tag,
            image_id_file=Path("/tmp/iid.txt"),
            release=_rel(),
            environment_lock_sha="c" * 64,
            buildx_cache=c,
            platform=plat,
        )

    arm = _ba("ditto-ci:a", None, "linux/arm64")
    assert (
        arm[:2],
        arm[arm.index("--platform") + 1],
        "ENVIRONMENT=production" in arm,
    ) == (
        ["docker", "build"],
        "linux/arm64",
        True,
    )
    bx = _ba("ditto-release:" + "a" * 40, "ditto-ci")
    assert (bx[:3], bx[bx.index("--cache-from") + 1], "--cache-to" in bx) == (
        ["docker", "buildx", "build"],
        "type=gha,scope=ditto-ci",
        True,
    )
    ro_bx = _ba("ditto-ci:pr", "ditto-ci", ro=True)
    assert ("--cache-from" in ro_bx, "--cache-to" in ro_bx) == (True, False)
    with pytest.raises(ag.ArtifactGateError, match="cache scope"):
        _ba("t", "bad,scope")
    with pytest.raises(ag.ArtifactGateError, match="platform"):
        _ba("t", None, "windows/amd64")


def test_run_timeout_container_smoke_and_dirty_worktree(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def boom(cmd: list[str], **_kw: object) -> NoReturn:
        raise subprocess.TimeoutExpired(cmd, timeout=17)

    with monkeypatch.context() as mp:
        mp.setattr(ag.subprocess, "run", boom)
        with pytest.raises(ag.ArtifactGateError, match=r"timed out.*17"):
            ag._run(["docker", "version"], cwd=tmp_path, timeout=17)

    cmds: list[list[str]] = []

    def fake_run(cmd: list[str], **_kw: object) -> str:
        cmds.append(cmd)
        if cmd[1:3] == ["image", "inspect"]:
            return "65532:65532"
        if cmd[1] == "run":
            Path(cmd[cmd.index("--cidfile") + 1]).write_text("cid-1\n", "utf-8")
            return "cid-1"
        return "127.0.0.1:18000" if cmd[1] == "port" else ""

    with monkeypatch.context() as mp:
        mp.setattr(ag, "_run", fake_run)
        good = json.dumps(_rel()._asdict()).encode()
        rt_ok = b'{"schemaVersion":1,"runtime":"live","apiOrigin":""}'
        html_ok = b'<!doctype html><html><body><div id="root"></div></body></html>'

        def _fake_open(u: str, **_k: object) -> _Resp:
            if u.endswith("/status"):
                return _Resp(good)
            if u.endswith("/ditto-runtime-config.json"):
                return _Resp(rt_ok)
            if u.endswith(("/", "/today")):
                return _Resp(html_ok, "text/html; charset=utf-8")
            return _Resp(b"{}")

        mp.setattr(ag.urllib.request, "urlopen", _fake_open)
        ag._smoke_container("docker", tmp_path, "ditto-ci:t", release=_rel())
        drun = next(c for c in cmds if c[1] == "run")
        assert "TUSHARE_TOKEN=ci-smoke-offline-credential" in drun
        assert any(c[1:3] == ["rm", "--force"] for c in cmds)
        bad = json.dumps({**_rel()._asdict(), "product_version": "9.9.9"}).encode()
        mp.setattr(
            ag.urllib.request,
            "urlopen",
            lambda u, **_k: (
                _Resp(bad) if str(u).endswith("/status") else _fake_open(str(u))
            ),
        )
        with pytest.raises(ag.ArtifactGateError, match="product_version"):
            ag._smoke_container("docker", tmp_path, "ditto-ci:t", release=_rel())


def test_run_merge_stderr_and_probe_http_readiness_timeout(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    merged = ag._run(
        [
            sys.executable,
            "-c",
            "import sys; print('stdout-line'); print('stderr-trace', file=sys.stderr)",
        ],
        cwd=tmp_path,
        timeout=10,
        capture=True,
        merge_stderr=True,
    )
    assert "stdout-line" in merged
    assert "stderr-trace" in merged

    with pytest.raises(ag.ArtifactGateError, match="boom-stderr"):
        ag._run(
            [
                sys.executable,
                "-c",
                "import sys; print('boom-stderr', file=sys.stderr); sys.exit(2)",
            ],
            cwd=tmp_path,
            timeout=10,
            capture=True,
            merge_stderr=True,
        )

    with pytest.raises(ValueError, match="merge_stderr"):
        ag._run(
            [sys.executable, "-c", "pass"], cwd=tmp_path, timeout=10, merge_stderr=True
        )

    seen_calls: list[tuple[list[str], dict[str, object]]] = []
    now = {"t": 0.0}

    def fake_monotonic() -> float:
        return now["t"]

    def fake_sleep(sec: float) -> None:
        now["t"] += sec

    def fake_urlopen(_url: str, **_kw: object) -> NoReturn:
        raise OSError("connection refused")

    def fake_run(cmd: list[str], **kw: object) -> str:
        seen_calls.append((cmd, kw))
        return "stdout ok\nTraceback (most recent call last):\nRuntimeError: qemu crash"

    with monkeypatch.context() as mp:
        mp.setattr(ag.time, "monotonic", fake_monotonic)
        mp.setattr(ag.time, "sleep", fake_sleep)
        mp.setattr(ag.urllib.request, "urlopen", fake_urlopen)
        mp.setattr(ag, "_run", fake_run)
        with pytest.raises(ag.ArtifactGateError) as exc_info:
            ag._probe_http(
                "docker",
                tmp_path,
                "ditto-smoke",
                18000,
                _rel(),
                readiness_timeout=5,
            )
    assert "RuntimeError: qemu crash" in str(exc_info.value)
    assert now["t"] == 5.0
    assert seen_calls == [
        (
            ["docker", "logs", "ditto-smoke"],
            {
                "cwd": tmp_path,
                "timeout": ag._T_CTRL,
                "capture": True,
                "merge_stderr": True,
            },
        )
    ]

    smoke_cmds: list[list[str]] = []
    probe_timeouts: list[int] = []

    def fake_smoke_run(cmd: list[str], **_kw: object) -> str:
        smoke_cmds.append(cmd)
        if cmd[1:3] == ["image", "inspect"]:
            return "65532:65532"
        if cmd[1] == "run":
            Path(cmd[cmd.index("--cidfile") + 1]).write_text("cid-arm\n", "utf-8")
            return "cid-arm"
        return "127.0.0.1:18001" if cmd[1] == "port" else ""

    with monkeypatch.context() as mp:
        mp.setattr(ag, "_run", fake_smoke_run)
        mp.setattr(
            ag,
            "_probe_http",
            lambda _d, _r, _n, _p, _rel, *, readiness_timeout=60: probe_timeouts.append(
                readiness_timeout
            ),
        )
        ag._smoke_container(
            "docker",
            tmp_path,
            "ditto-ci:arm64",
            release=_rel(),
            platform="linux/arm64",
            readiness_timeout=120,
        )
    drun = next(c for c in smoke_cmds if c[1] == "run")
    assert drun[drun.index("--platform") + 1] == "linux/arm64"
    assert probe_timeouts == [120]


def test_release_identity_and_dirty_worktree(tmp_path: Path) -> None:
    git, repo = shutil.which("git"), tmp_path / "repo"
    assert git is not None
    repo.mkdir()

    def _git(*a: str) -> None:
        subprocess.run([git, *a], cwd=repo, check=True)  # noqa: S603

    _git("init", "-q")
    _git("config", "user.email", "t@e")
    _git("config", "user.name", "T")
    c = repo / "contracts/openapi/v1.json"
    c.parent.mkdir(parents=True)
    (repo / "apps/web").mkdir(parents=True)
    for rel_p, txt in (
        ("contracts/openapi/v1.json", "{}\n"),
        ("package.json", '{"version":"1.2.3"}\n'),
        ("apps/web/package.json", '{"version":"1.2.3"}\n'),
        ("pyproject.toml", '[project]\nversion = "1.2.3"\n'),
        (".gitignore", "ignored\n"),
    ):
        (repo / rel_p).write_text(txt, "utf-8")
    _git("add", ".")
    _git("commit", "-qm", "init")
    (repo / "ignored").write_text("ok\n", "utf-8")
    assert ag._release_identity(repo)[0] == "1.2.3"
    assert ag.assert_manifest_version_parity(repo, expected="1.2.3") == "1.2.3"
    (repo / "pyproject.toml").write_text('[project]\nversion = "9.9.9"\n', "utf-8")
    _git("add", ".")
    _git("commit", "-qm", "drift")
    with pytest.raises(ag.ArtifactGateError, match="version mismatch"):
        ag._release_identity(repo)
    (repo / "pyproject.toml").write_text('[project]\nversion = "1.2.3"\n', "utf-8")
    _git("add", ".")
    _git("commit", "-qm", "align")
    (repo / "untracked.txt").write_text("u\n", "utf-8")
    with pytest.raises(ag.ArtifactGateError, match="dirty"):
        ag._release_identity(repo)
    (repo / "untracked.txt").unlink()
    c.write_text('{"x":1}\n', "utf-8")
    with pytest.raises(ag.ArtifactGateError, match="dirty"):
        ag._release_identity(repo)


def test_web_tar_sbom_trivy_and_archive_subject_checks(tmp_path: Path) -> None:
    wdist = tmp_path / "web"
    wdist.mkdir()
    (wdist / "index.html").write_text("<main>Ditto</main>\n", "utf-8")
    meta = {
        "apiContractSha256": "b" * 64,
        "apiContractVersion": "v1",
        "gitSha": "a" * 40,
        "productVersion": "1.2.3",
        "schema": "ditto.web-build-metadata",
        "schemaVersion": 1,
    }
    (wdist / "ditto-build-metadata.json").write_text(json.dumps(meta), "utf-8")
    wtar = tmp_path / "ditto-web.tar"
    ag._normalized_web_tar(wdist, wtar, timestamp=1)
    ag._verify_web_artifact_metadata(wtar, release=_rel())
    with tarfile.open(wtar, "a:") as arc:
        dup = tmp_path / "dup.json"
        dup.write_text('{"productVersion":"9.9.9"}\n', "utf-8")
        arc.add(dup, arcname="ditto-build-metadata.json")
    with pytest.raises(ag.ArtifactGateError, match=r"metadata.*duplicate"):
        ag._verify_web_artifact_metadata(wtar, release=_rel())

    pkg, sbom = tmp_path / "package.json", tmp_path / "web.spdx.json"
    pkg.write_text(
        '{"name":"@ditto/web","version":"1.2.3","dependencies":{"react":"19","zustand":"5"}}',
        "utf-8",
    )
    sbom.write_text(
        '{"SPDXID":"SPDXRef-DOC","spdxVersion":"SPDX-2.3","relationships":[],'
        '"packages":[{"SPDXID":"SPDXRef-r","name":"react"},{"SPDXID":"SPDXRef-z","name":"zustand"}]}',
        "utf-8",
    )
    ag._bind_and_verify_web_sbom(sbom, web_tar=wtar, package_manifest=pkg)
    doc = json.loads(sbom.read_text("utf-8"))
    assert doc["documentDescribes"] == ["SPDXRef-Ditto-Web-Artifact"]
    art = next(
        p for p in doc["packages"] if p["SPDXID"] == "SPDXRef-Ditto-Web-Artifact"
    )
    assert (
        art["checksums"][0]["checksumValue"]
        == hashlib.sha256(wtar.read_bytes()).hexdigest()
    )
    sbom.write_text(
        '{"SPDXID":"D","spdxVersion":"SPDX-2.3","packages":[{"SPDXID":"R","name":"react"}]}',
        "utf-8",
    )
    with pytest.raises(ag.ArtifactGateError, match=r"direct.*zustand"):
        ag._bind_and_verify_web_sbom(sbom, web_tar=wtar, package_manifest=pkg)

    rep = tmp_path / "trivy-web.json"
    hdr = (
        '{"ArtifactName":"/input/ditto-web.spdx.json","ArtifactType":"spdx","Results":'
    )
    for tail, err in (
        ('[{"Packages":[{"Name":"react"},{"Name":"zustand"}]}]}', None),
        ("[]}", "zero SBOM"),
        ('[{"Packages":[{"Name":"react"}]}]}', r"direct runtime.*zustand"),
    ):
        rep.write_text(hdr + tail, "utf-8")
        if err:
            with pytest.raises(ag.ArtifactGateError, match=err):
                ag._verify_web_trivy_report(rep, package_manifest=pkg)
        else:
            ag._verify_web_trivy_report(rep, package_manifest=pkg)

    img, cfg = tmp_path / "image.tar", b'{"architecture":"arm64"}'
    with tarfile.open(img, "w") as arc:
        for nm, data in (
            ("manifest.json", b'[{"Config":"cfg.json"}]'),
            ("cfg.json", cfg),
        ):
            ti = tarfile.TarInfo(nm)
            ti.size = len(data)
            arc.addfile(ti, io.BytesIO(data))
    assert ag._archive_image_config(img) == "sha256:" + hashlib.sha256(cfg).hexdigest()
    bad_s = tmp_path / "scan.json"
    bad_s.write_text(
        '{"source":{"metadata":{"imageID":"sha256:bad"}},"Metadata":{"ImageID":"sha256:bad"}}',
        "utf-8",
    )
    for sc in ("syft", "trivy"):
        with pytest.raises(ag.ArtifactGateError, match="subject"):
            ag._verify_scanner_subject(bad_s, image=_IMG_ID, scanner=sc)


def test_full_gate_cli_and_renovate_pins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = tmp_path / "ws"
    (ws / "apps/web/dist").mkdir(parents=True)
    exp_d = (date.today() + timedelta(days=7)).isoformat()
    for rel, txt in (
        (".trivyignore", f"# exp: {exp_d}\nCVE-0\n"),
        ("package.json", '{"name":"ditto","version":"1.2.3"}\n'),
        ("pnpm-lock.yaml", "lockfileVersion: '9.0'\n"),
        (
            "apps/web/package.json",
            '{"name":"@ditto/web","version":"1.2.3","dependencies":{"react":"19"}}',
        ),
        (
            "apps/web/dist/ditto-runtime-config.json",
            '{"schemaVersion":1,"runtime":"live","apiOrigin":"http://127.0.0.1:8100"}',
        ),
    ):
        (ws / rel).write_text(txt, "utf-8")
    purposes: list[str] = []
    _install_stubs(monkeypatch, purposes=purposes, builds=[])
    for bad_v in ("2.0.0", "  "):
        with pytest.raises(ag.ArtifactGateError, match="expected version"):
            ag.run_artifact_gate(ws, ag.GateConfig(expected_version=bad_v))
    pruned = tmp_path / "out with space"
    ag.run_artifact_gate(
        ws,
        ag.GateConfig(
            expected_version="1.2.3",
            output_dir=pruned,
            image_tag="ditto-release:" + "a" * 40,
            buildx_cache=ag.BuildxCache("ditto-release"),
            prune_scanner_reports=True,
        ),
    )
    assert purposes == ["syft-backend", "syft-web", "trivy-web", "trivy-backend"]
    exp_f = (
        "SHA256SUMS ditto-backend.spdx.json ditto-image.tar "
        "ditto-web.spdx.json ditto-web.tar"
    )
    assert sorted(x.name for x in pruned.iterdir()) == exp_f.split()
    for fb, fw, pat in (
        (True, False, "docker build failed"),
        (False, True, "trivy sbom"),
    ):
        _install_stubs(
            monkeypatch, purposes=[], builds=[], fail_build=fb, fail_web_trivy=fw
        )
        of = tmp_path / f"f-{fb}"
        of.mkdir()
        (of / "SHA256SUMS").write_text("stale", "utf-8")
        with pytest.raises(ag.ArtifactGateError, match=pat):
            ag.run_artifact_gate(
                ws, ag.GateConfig(expected_version="1.2.3", output_dir=of)
            )
        assert not (of / "SHA256SUMS").exists()

    seen: list[tuple[Path, ag.GateConfig | None]] = []
    monkeypatch.setattr(
        ag, "run_artifact_gate", lambda root, cfg=None: seen.append((root, cfg))
    )
    argv = "--expected-version 1.2.3 --output dist2 --prune-scanner-reports"
    assert ag.main(argv.split()) == 0
    assert seen[-1][1] is not None
    assert seen[-1][1].output_dir == Path("dist2")
    src = (ROOT / "tooling/release/artifact_gate.py").read_text("utf-8").splitlines()
    for pfx in (
        '_SYFT = "ghcr.io/anchore/syft:',
        '_TRIVY = "ghcr.io/aquasecurity/trivy:',
    ):
        assert any(ln.startswith(pfx) and "@sha256:" in ln for ln in src)


def _make_minimal_ws(root: Path, *, with_web_dist: bool = True) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    exp_d = (date.today() + timedelta(days=7)).isoformat()
    files = {
        ".trivyignore": f"# exp: {exp_d}\nCVE-0\n",
        "package.json": '{"name":"ditto","version":"1.2.3"}\n',
        "pnpm-lock.yaml": "lockfileVersion: '9.0'\n",
        "apps/web/package.json": (
            '{"name":"@ditto/web","version":"1.2.3","dependencies":{"react":"19"}}'
        ),
    }
    if with_web_dist:
        files["apps/web/dist/ditto-runtime-config.json"] = (
            '{"schemaVersion":1,"runtime":"live","apiOrigin":"http://127.0.0.1:8100"}'
        )
    for rel, txt in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(txt, "utf-8")
    return root


def _install_image_ref_stubs(
    mp: pytest.MonkeyPatch,
    *,
    inspect_doc: dict[str, object],
    cmds: list[list[str]],
    purposes: list[str],
    smoke_calls: list[dict[str, object]],
) -> None:
    def fake_run(cmd: list[str], **_kw: object) -> str:
        cmds.append(cmd)
        if cmd[1] == "pull":
            return ""
        if cmd[1:3] == ["image", "inspect"]:
            return json.dumps([inspect_doc])
        if cmd[1] == "save":
            Path(cmd[cmd.index("--output") + 1]).write_bytes(b"image-tar")
            return ""
        return "27.0.0"

    def fake_eph(_d: str, _r: Path, tag: str, args: list[str]) -> None:
        purposes.append(tag)
        out = Path(
            next(a for a in args if a.endswith((":/work", ":/reports"))).rsplit(":", 1)[
                0
            ]
        )
        if tag == "syft-backend":
            spdx_arg = next(a for a in args if a.startswith("spdx-json=/work/"))
            sbom_name = spdx_arg.removeprefix("spdx-json=/work/")
            (out / sbom_name).write_text(
                '{"spdxVersion":"SPDX-2.3","packages":[{"name":"ditto","SPDXID":"SPDXRef-1"}]}',
                "utf-8",
            )
            (out / "ditto-backend.syft.json").write_text(
                f'{{"source":{{"metadata":{{"imageID":"{_CFG_ID}"}}}}}}', "utf-8"
            )
        elif tag == "trivy-backend":
            (out / "trivy-backend.json").write_text(
                f'{{"Metadata":{{"ImageID":"{_CFG_ID}"}}}}', "utf-8"
            )

    for attr, val in (
        ("_exe", str),
        ("_release_identity", lambda _r: ("1.2.3", "a" * 40, "b" * 64)),
        ("environment_identity", lambda _r, **_kw: "c" * 64),
        ("_archive_image_config", lambda _p: _CFG_ID),
        ("_run", fake_run),
        ("_ephemeral", fake_eph),
        (
            "_smoke_container",
            lambda _d, _r, image, *, release, platform=None, readiness_timeout=60: (
                smoke_calls.append(
                    {
                        "image": image,
                        "platform": platform,
                        "readiness_timeout": readiness_timeout,
                    }
                )
            ),
        ),
    ):
        mp.setattr(ag, attr, val)


def test_image_ref_mode_pulls_verifies_digest_platform_env_lock_and_skips_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _make_minimal_ws(tmp_path / "ws", with_web_dist=False)
    digest = "sha256:" + "1" * 64
    ref = f"ghcr.io/chevy7/ditto@{digest}"
    inspect_doc: dict[str, object] = {
        "Id": _IMG_ID,
        "Os": "linux",
        "Architecture": "arm64",
        "RepoDigests": [ref],
        "Config": {"Env": [f"DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH={'c' * 64}"]},
    }
    cmds: list[list[str]] = []
    purposes: list[str] = []
    smoke_calls: list[dict[str, object]] = []
    _install_image_ref_stubs(
        monkeypatch,
        inspect_doc=inspect_doc,
        cmds=cmds,
        purposes=purposes,
        smoke_calls=smoke_calls,
    )

    out_dir = tmp_path / "dist-arm64"
    ag.run_artifact_gate(
        ws,
        ag.GateConfig(
            expected_version="1.2.3",
            output_dir=out_dir,
            image_ref=ref,
            platform="linux/arm64",
            skip_web=True,
            backend_sbom_name="ditto-backend-arm64.spdx.json",
            readiness_timeout=120,
            prune_scanner_reports=True,
        ),
    )
    assert not any("build" in c[:3] for c in cmds)
    assert ["docker", "pull", "--platform", "linux/arm64", ref] in cmds
    assert purposes == ["syft-backend", "trivy-backend"]
    assert smoke_calls == [
        {"image": _IMG_ID, "platform": "linux/arm64", "readiness_timeout": 120}
    ]
    assert sorted(p.name for p in out_dir.iterdir()) == [
        "SHA256SUMS",
        "ditto-backend-arm64.spdx.json",
        "ditto-image.tar",
    ]


def test_image_ref_and_option_validation_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _make_minimal_ws(tmp_path / "ws", with_web_dist=False)
    digest = "sha256:" + "1" * 64
    ref = f"ghcr.io/chevy7/ditto@{digest}"
    inspect_doc: dict[str, object] = {
        "Id": _IMG_ID,
        "Os": "linux",
        "Architecture": "arm64",
        "RepoDigests": [ref],
        "Config": {"Env": [f"DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH={'c' * 64}"]},
    }
    _install_image_ref_stubs(
        monkeypatch, inspect_doc=inspect_doc, cmds=[], purposes=[], smoke_calls=[]
    )

    with pytest.raises(ag.ArtifactGateError, match="digest"):
        ag.run_artifact_gate(
            ws, ag.GateConfig(image_ref="ghcr.io/chevy7/ditto:v1.2.3", skip_web=True)
        )

    inspect_doc["Architecture"] = "amd64"
    with pytest.raises(ag.ArtifactGateError, match="platform"):
        ag.run_artifact_gate(
            ws, ag.GateConfig(image_ref=ref, platform="linux/arm64", skip_web=True)
        )
    inspect_doc["Architecture"] = "arm64"

    inspect_doc["RepoDigests"] = ["ghcr.io/chevy7/ditto@sha256:" + "9" * 64]
    with pytest.raises(ag.ArtifactGateError, match="RepoDigests"):
        ag.run_artifact_gate(
            ws, ag.GateConfig(image_ref=ref, platform="linux/arm64", skip_web=True)
        )
    inspect_doc["RepoDigests"] = [ref]

    inspect_doc["Config"] = {"Env": ["DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH=wrong"]}
    with pytest.raises(
        ag.ArtifactGateError, match="DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH"
    ):
        ag.run_artifact_gate(
            ws, ag.GateConfig(image_ref=ref, platform="linux/arm64", skip_web=True)
        )

    for bad_cfg, pat in (
        (ag.GateConfig(web_only=True, skip_web=True), "mutually exclusive"),
        (
            ag.GateConfig(image_ref=ref, image_tag="ditto:x", skip_web=True),
            "--image-ref",
        ),
        (
            ag.GateConfig(
                image_ref=ref, buildx_cache=ag.BuildxCache("ditto-ci"), skip_web=True
            ),
            "--image-ref",
        ),
        (ag.GateConfig(backend_sbom_name="../escape.spdx.json", skip_web=True), "SBOM"),
        (ag.GateConfig(backend_sbom_name="ditto-web.spdx.json", skip_web=True), "SBOM"),
        (ag.GateConfig(readiness_timeout=0, skip_web=True), "readiness timeout"),
    ):
        with pytest.raises(ag.ArtifactGateError, match=pat):
            ag.run_artifact_gate(ws, bad_cfg)


def test_web_only_mode_and_cli_flags(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _make_minimal_ws(tmp_path / "ws", with_web_dist=True)
    purposes: list[str] = []
    builds: list[list[str]] = []
    _install_stubs(monkeypatch, purposes=purposes, builds=builds)
    out_dir = tmp_path / "web-dist"
    ag.run_artifact_gate(
        ws,
        ag.GateConfig(
            expected_version="1.2.3",
            output_dir=out_dir,
            web_only=True,
            prune_scanner_reports=True,
        ),
    )
    assert builds == []
    assert purposes == ["syft-web", "trivy-web"]
    assert sorted(p.name for p in out_dir.iterdir()) == [
        "SHA256SUMS",
        "ditto-web.spdx.json",
        "ditto-web.tar",
    ]

    seen: list[tuple[Path, ag.GateConfig | None]] = []
    monkeypatch.setattr(
        ag, "run_artifact_gate", lambda root, cfg=None: seen.append((root, cfg))
    )
    digest = "sha256:" + "2" * 64
    rc = ag.main(
        [
            "--expected-version",
            "1.2.3",
            "--platform",
            "linux/arm64",
            "--image-ref",
            f"ghcr.io/chevy7/ditto@{digest}",
            "--skip-web",
            "--backend-sbom-name",
            "ditto-backend-arm64.spdx.json",
            "--readiness-timeout",
            "120",
            "--output",
            "dist-arm64",
            "--prune-scanner-reports",
        ]
    )
    assert rc == 0
    cfg = seen[-1][1]
    assert cfg is not None
    assert cfg.image_ref == f"ghcr.io/chevy7/ditto@{digest}"
    assert cfg.skip_web is True
    assert cfg.web_only is False
    assert cfg.backend_sbom_name == "ditto-backend-arm64.spdx.json"
    assert cfg.readiness_timeout == 120

    assert ag.main(["--web-only", "--prune-scanner-reports"]) == 0
    assert seen[-1][1] is not None
    assert seen[-1][1].web_only is True
    assert ag.main(["--buildx-cache-read-only"]) == 1


def test_tagged_digest_ref_arm64_default_timeout_and_artifact_namedtuples(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _make_minimal_ws(tmp_path / "ws", with_web_dist=False)
    digest = "sha256:" + "3" * 64
    tagged_ref = f"ghcr.io/chevy7/ditto:v0.1.0@{digest}"
    stripped_repo_digest = f"ghcr.io/chevy7/ditto@{digest}"
    inspect_doc: dict[str, object] = {
        "Id": _IMG_ID,
        "Os": "linux",
        "Architecture": "arm64",
        "RepoDigests": [stripped_repo_digest],
        "Config": {"Env": [f"DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH={'c' * 64}"]},
    }
    cmds: list[list[str]] = []
    purposes: list[str] = []
    smoke_calls: list[dict[str, object]] = []
    _install_image_ref_stubs(
        monkeypatch,
        inspect_doc=inspect_doc,
        cmds=cmds,
        purposes=purposes,
        smoke_calls=smoke_calls,
    )

    # 1. Tagged digest ref matches Docker's tag-stripped RepoDigests AND arm64
    #    defaults readiness_timeout to 120.0 automatically when omitted.
    out_arm = tmp_path / "dist-arm64-default"
    ag.run_artifact_gate(
        ws,
        ag.GateConfig(
            expected_version="1.2.3",
            output_dir=out_arm,
            image_ref=tagged_ref,
            platform="linux/arm64",
            skip_web=True,
            prune_scanner_reports=True,
        ),
    )
    assert smoke_calls[-1] == {
        "image": _IMG_ID,
        "platform": "linux/arm64",
        "readiness_timeout": 120.0,
    }

    # 2. Registry port + tag keeps port, and amd64 defaults readiness timeout to 60.0
    port_tagged_ref = f"localhost:5000/chevy7/ditto:v0.1.0@{digest}"
    inspect_doc["Architecture"] = "amd64"
    inspect_doc["RepoDigests"] = [f"localhost:5000/chevy7/ditto@{digest}"]
    out_amd = tmp_path / "dist-amd64-default"
    ag.run_artifact_gate(
        ws,
        ag.GateConfig(
            expected_version="1.2.3",
            output_dir=out_amd,
            image_ref=port_tagged_ref,
            platform="linux/amd64",
            skip_web=True,
            prune_scanner_reports=True,
        ),
    )
    assert smoke_calls[-1] == {
        "image": _IMG_ID,
        "platform": "linux/amd64",
        "readiness_timeout": 60.0,
    }

    # 3. Empty tag before @sha256: fails closed
    with pytest.raises(ag.ArtifactGateError, match="digest"):
        ag.run_artifact_gate(
            ws,
            ag.GateConfig(
                image_ref=f"ghcr.io/chevy7/ditto:@{digest}",
                platform="linux/amd64",
                skip_web=True,
            ),
        )

    # 4. NamedTuple return types exist and preserve named field access
    ctr_out = tmp_path / "ctr-check"
    ctr_out.mkdir()
    ctr = ag._acquire_and_export_container(
        "docker",
        ws,
        ctr_out,
        rel=_rel(),
        plat="linux/amd64",
        cfg=ag.GateConfig(image_ref=port_tagged_ref, platform="linux/amd64"),
    )
    assert isinstance(ctr, ag.ContainerArtifacts)
    assert ctr.image == _IMG_ID
    assert ctr.image_tar == ctr_out / "ditto-image.tar"
    assert ctr.config_digest == _CFG_ID
    assert ctr.backend_sbom == ctr_out / "ditto-backend.spdx.json"
    assert hasattr(ag, "WebArtifacts")

    # 5. CLI omits --readiness-timeout -> GateConfig.readiness_timeout is None (auto)
    seen: list[tuple[Path, ag.GateConfig | None]] = []
    monkeypatch.setattr(
        ag, "run_artifact_gate", lambda root, cfg=None: seen.append((root, cfg))
    )
    assert ag.main(["--platform", "linux/arm64", "--skip-web"]) == 0
    assert seen[-1][1] is not None
    assert seen[-1][1].readiness_timeout is None
