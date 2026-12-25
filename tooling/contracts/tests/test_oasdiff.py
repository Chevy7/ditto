"""Contract tests for pinned offline oasdiff, bootstrap cache, and advisory diff."""

from __future__ import annotations

import hashlib
import shutil
import subprocess
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

import pytest
from tooling.contracts import check_contract, oasdiff

_FP = "695650e2a4fa"
_RULE = "response-property-enum-value-added"
_MIN_SCHEMA = b'{"openapi":"3.1.0","info":{"title":"T","version":"1"},"paths":{}}'


def _git(repo: Path, *args: str) -> str:
    git = shutil.which("git")
    assert git is not None
    return subprocess.run(  # noqa: S603 - test-only git
        [git, *args], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


def _init_repo(repo: Path) -> None:
    for a in (
        ("init", "-q"),
        ("config", "user.name", "T"),
        ("config", "user.email", "t@e"),
    ):
        _git(repo, *a)


def _commit(repo: Path, rel: str, content: bytes, msg: str) -> None:
    p = repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(content)
    _git(repo, "add", rel)
    _git(repo, "commit", "-qm", msg)


def _res(schema: bytes = _MIN_SCHEMA) -> oasdiff.BaselineResolution:
    return oasdiff.BaselineResolution(
        "merge-base", "found", "main", "a" * 40, "test", schema
    )


def test_merge_base_and_release_baseline_resolution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _init_repo(tmp_path)
    _commit(tmp_path, "docs/openapi/v1.json", b'{"openapi":"3.1.0"}\n', "legacy")
    _git(tmp_path, "tag", "v0.9.0")
    mb = oasdiff.resolve_merge_base(repo_root=tmp_path, base_ref="HEAD")
    assert (mb.status, mb.contract_bytes) == ("no-baseline", None)
    assert "no approved OpenAPI contract" in mb.reason
    rel_leg = oasdiff.resolve_release(repo_root=tmp_path)
    assert (rel_leg.status, rel_leg.ref) == ("no-baseline", "v0.9.0")

    _commit(tmp_path, "contracts/openapi/v1.json", b'{"openapi":"3.1.0"}\n', "v1")
    _git(tmp_path, "tag", "v1.0.0")
    (tmp_path / "contracts/openapi/v1.json").unlink()
    _git(repo := tmp_path, "add", "-u")
    _git(repo, "commit", "-qm", "drop")
    _git(repo, "tag", "v2.0.0")
    rel_cur = oasdiff.resolve_release(repo_root=tmp_path)
    assert (rel_cur.status, rel_cur.ref) == ("no-baseline", "v2.0.0")

    orig = oasdiff._git
    monkeypatch.setattr(
        oasdiff,
        "_git",
        lambda r, *a, check=True: (
            subprocess.CompletedProcess(["git", *a], 128, b"", b"shallow history\n")
            if a and a[0] == "merge-base"
            else orig(r, *a, check=check)
        ),
    )
    with pytest.raises(oasdiff.OasdiffError, match="shallow history"):
        oasdiff.resolve_merge_base(repo_root=tmp_path, base_ref="HEAD")

    orph = tmp_path / "orph"
    orph.mkdir()
    _init_repo(orph)
    _commit(orph, "b.txt", b"b\n", "base")
    _git(orph, "tag", "base-history")
    _git(orph, "switch", "--orphan", "unrelated")
    _commit(orph, "u.txt", b"u\n", "unrelated")
    with pytest.raises(oasdiff.OasdiffError, match="merge-base failed"):
        oasdiff.resolve_merge_base(repo_root=orph, base_ref="base-history")


def test_checksum_bootstrap_assets_and_isolated_breaking_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for s, m, exp in (
        ("Darwin", "arm64", "oasdiff_1.28.0_darwin_all.tar.gz"),
        ("Darwin", "x86_64", "oasdiff_1.28.0_darwin_all.tar.gz"),
        ("Linux", "x86_64", "oasdiff_1.28.0_linux_amd64.tar.gz"),
        ("Linux", "aarch64", "oasdiff_1.28.0_linux_arm64.tar.gz"),
    ):
        assert oasdiff.release_asset_name(system=s, machine=m) == exp

    asset, arc = "oasdiff_1.28.0_linux_amd64.tar.gz", b"authenticated oasdiff archive"
    manifest = f"{hashlib.sha256(arc).hexdigest()}  {asset}\n".encode()
    msha = hashlib.sha256(manifest).hexdigest()
    bad = tmp_path / "bad"
    bad.mkdir()
    (bad / "checksums.txt").write_text("tampered\n", encoding="utf-8")
    with pytest.raises(oasdiff.SupplyChainError, match=r"checksums\.txt mismatch"):
        oasdiff.verify_release_archive(
            dist_dir=bad, asset_name=asset, expected_manifest_sha256=msha
        )

    monkeypatch.setattr(oasdiff, "OASDIFF_CHECKSUMS_SHA256", msha)
    reqs: list[str] = []
    monkeypatch.setattr(
        oasdiff,
        "_download",
        lambda u, *, limit=0: (
            reqs.append(u),
            manifest if u.endswith("/checksums.txt") else arc,
        )[1],
    )
    cache = tmp_path / "cache"
    kw = {"cache_root": cache, "system": "Linux", "machine": "x86_64"}
    first, second = oasdiff.ensure_distribution(**kw), oasdiff.ensure_distribution(**kw)
    assert (first, first.name, len(reqs)) == (second, msha, 2)
    v_ok = oasdiff.verify_release_archive(
        dist_dir=first, asset_name=asset, expected_manifest_sha256=msha
    )
    assert v_ok == first / asset
    (first / asset).write_bytes(b"corrupt")
    assert oasdiff.ensure_distribution(**kw) == first
    assert ((first / asset).read_bytes(), len(reqs)) == (arc, 3)

    monkeypatch.delenv("DITTO_TOOL_CACHE_ROOT", raising=False)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg"))
    monkeypatch.setattr(oasdiff.sys, "platform", "linux")
    assert oasdiff._default_cache_root() == tmp_path / "xdg/ditto/tools/oasdiff"

    res, cur, obs = _res(), tmp_path / "current.json", {}
    cur.write_bytes(_MIN_SCHEMA)

    @contextmanager
    def fake_bin(_d: Path) -> Generator[Path]:
        yield tmp_path / "oasdiff"

    def fake_run(cmd: list[str], **kw: object) -> subprocess.CompletedProcess[bytes]:
        obs.update(cmd=cmd, cwd=kw["cwd"], base=Path(cmd[2]).read_bytes())
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(oasdiff, "verified_oasdiff", fake_bin)
    monkeypatch.setattr(oasdiff.subprocess, "run", fake_run)
    rc = oasdiff.run_breaking_check(resolution=res, current_path=cur, dist_dir=tmp_path)
    assert rc == 0
    cmd = obs["cmd"]
    assert isinstance(cmd, list)
    assert cmd[cmd.index("--fail-on") + 1] == "WARN"
    assert obs["cwd"] != Path(__file__).resolve().parents[3]
    assert obs["base"] == _MIN_SCHEMA


def test_advisory_breaking_findings_collection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def _collect(rc: int, out: bytes) -> list[oasdiff.Finding]:
        monkeypatch.setattr(
            oasdiff,
            "_run_breaking",
            lambda *_a: subprocess.CompletedProcess([], rc, out),
        )
        return oasdiff.collect_breaking_findings(
            resolution=_res(), current_path=tmp_path, dist_dir=tmp_path
        )

    valid_json = f'[{{"id":"{_RULE}","fingerprint":"{_FP}","text":"w"}}]'.encode()
    assert _collect(1, valid_json) == [oasdiff.Finding(_RULE, _FP, "w")]
    with pytest.raises(oasdiff.OasdiffError, match="passed while"):
        _collect(0, b"[]")
    for bad_out in (b'{"breaking":[]}', b"[{}]", b"not json", b"\xff\xfe"):
        with pytest.raises(oasdiff.OasdiffError):
            _collect(1, bad_out)

    monkeypatch.setattr(oasdiff, "run_breaking_check", lambda **_kw: 1)
    f_one = [oasdiff.Finding(_RULE, _FP, "w")]
    monkeypatch.setattr(oasdiff, "collect_breaking_findings", lambda **_kw: f_one)
    out_findings = check_contract._check_resolution(_res(), dist_dir=tmp_path)
    assert out_findings == f_one
    assert "advisory oasdiff diff vs merge-base: 1 change(s) flagged" in (
        capsys.readouterr().out
    )
