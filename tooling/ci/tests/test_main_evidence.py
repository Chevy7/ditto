"""Main-push evidence chain must fail closed toward full verification (#351)."""

from __future__ import annotations

import io
import shutil
import subprocess as sp
import zipfile
from pathlib import Path
from typing import Any

import pytest

from tooling.ci import main_evidence as me

_COMMIT, _HEAD, _MERGE, _BASE = "c" * 40, "a" * 40, "m" * 40, "b" * 40


def _pull(merged: bool = True, base_sha: str | None = _BASE) -> dict[str, Any]:
    p: dict[str, Any] = {
        "number": 42,
        "merged": merged,
        "merge_commit_sha": _COMMIT,
        "head": {"sha": _HEAD},
    }
    if base_sha is not None:
        p["base"] = {"sha": base_sha}
    return p


def _run(rid: int, conclusion: str | None = "success") -> dict[str, Any]:
    return {
        "id": rid,
        "event": "pull_request",
        "conclusion": conclusion,
        "head_sha": _HEAD,
    }


def _zip(commit: str | None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("tested-commit", commit or "")
    return buf.getvalue()


def _install(mp: pytest.MonkeyPatch, **ov: Any) -> None:
    detail = ov.get("detail", _pull())
    ht, mt, tested = (
        ov.get("ht", "t" * 40),
        ov.get("mt", "t" * 40),
        ov.get("tested", _MERGE),
    )
    suffixes = (
        (f"/commits/{_COMMIT}/pulls", ov.get("pulls", [detail])),
        ("/pulls/42", detail),
        (f"/git/commits/{_MERGE}", {"tree": {"sha": ht}}),
        (f"/git/commits/{_COMMIT}", {"tree": {"sha": mt}}),
    )
    dj = [{"name": "Deep CI gate", "conclusion": "success"}]
    fj = [{"name": "CI gate", "conclusion": "success"}]
    da = [{"id": 199, "name": "tested-commit-deep-17"}]
    fa = [{"id": 99, "name": "tested-commit-7"}]
    markers = (
        (
            "/workflows/deep-ci.yml/runs",
            {"workflow_runs": ov.get("d_runs", [_run(17)])},
        ),
        ("/workflows/ci.yml/runs", {"workflow_runs": ov.get("runs", [_run(7)])}),
        ("/runs/17/jobs", {"jobs": ov.get("d_jobs", dj)}),
        ("/runs/7/jobs", {"jobs": ov.get("jobs", fj)}),
        ("/runs/17/artifacts", {"artifacts": ov.get("d_arts", da)}),
        ("/runs/7/artifacts", {"artifacts": ov.get("arts", fa)}),
    )

    def fake_gh(ep: str) -> Any:
        for s, val in suffixes:
            if ep.endswith(s):
                return val
        for m, val in markers:
            if m in ep:
                return val
        raise AssertionError(f"unexpected endpoint: {ep}")

    def fake_raw(ep: str, **_kw: object) -> bytes:
        assert ep.endswith(("/artifacts/199/zip", "/artifacts/99/zip")), ep
        return _zip(tested)

    mp.setattr(me, "_gh", fake_gh)
    mp.setattr(me, "_gh_raw", fake_raw)


def test_happy_paths_fail_closed_matrix_and_repo_helper(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install(monkeypatch)
    out, rs = me.verify(_COMMIT)
    assert out == me.VERIFIED
    assert any("tested tree == main tree" in r for r in rs)
    dout, drs = me.verify_deep(_COMMIT)
    assert dout == me.VERIFIED
    assert any("Deep CI gate ok" in r for r in drs)

    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    assert me._repo() == "o/r"
    monkeypatch.delenv("GITHUB_REPOSITORY")
    assert me._repo() == "Chevy7/ditto"

    for fn, ov in (
        (me.verify, {"pulls": []}),
        (me.verify, {"pulls": [_pull(merged=False)], "detail": _pull(merged=False)}),
        (me.verify, {"jobs": [{"name": "CI gate", "conclusion": "failure"}]}),
        (me.verify, {"ht": "a" * 40, "mt": "b" * 40}),
        (me.verify, {"runs": [_run(7), _run(8, "failure")]}),
        (me.verify, {"arts": []}),
        (me.verify_deep, {"d_runs": []}),
        (
            me.verify_deep,
            {"d_jobs": [{"name": "Deep CI gate", "conclusion": "failure"}]},
        ),
        (me.verify_deep, {"d_runs": [_run(17, None)]}),
        (me.verify_deep, {"d_arts": [{"id": 99, "name": "tested-commit-17"}]}),
        (me.verify_deep, {"d_arts": []}),
        (me.verify_deep, {"ht": "x" * 40, "mt": "y" * 40}),
    ):
        _install(monkeypatch, **ov)
        assert fn(_COMMIT)[0] == me.FULL_REQUIRED, ov


def test_api_error_timeout_base_sha_and_cli_output(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def boom(*_a: object, **_kw: object) -> Any:
        raise me.EvidenceApiError("down")

    monkeypatch.setattr(me, "_gh", boom)
    assert (me.verify(_COMMIT)[0], me.verify_deep(_COMMIT)[0]) == (
        me.FULL_REQUIRED,
        me.FULL_REQUIRED,
    )

    with monkeypatch.context() as mp:
        mp.setattr(
            me.subprocess,
            "run",
            lambda *_a, **_kw: (_ for _ in ()).throw(sp.TimeoutExpired("gh", 60)),
        )
        assert me.verify(_COMMIT)[0] == me.FULL_REQUIRED
    assert me.resolve_base_sha(_COMMIT, pull=_pull(base_sha=_BASE)) == _BASE

    git_bin = shutil.which("git")
    assert git_bin is not None

    def git(*args: str) -> str:
        return sp.check_output([git_bin, *args], cwd=tmp_path, text=True).strip()  # noqa: S603

    for a in (
        ("init", "-q"),
        ("config", "user.name", "T"),
        ("config", "user.email", "t@e"),
    ):
        git(*a)
    (tmp_path / "f.txt").write_text("1\n", "utf-8")
    git("add", ".")
    git("commit", "-qm", "c1")
    c1 = git("rev-parse", "HEAD")
    (tmp_path / "f.txt").write_text("2\n", "utf-8")
    git("add", ".")
    git("commit", "-qm", "c2")
    c2 = git("rev-parse", "HEAD")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(me.subprocess, "run", sp.run)
    assert (me.resolve_base_sha(c2, pull={}), me.resolve_base_sha(c1, pull={})) == (
        c1,
        "",
    )

    _install(monkeypatch, d_runs=[])
    out = tmp_path / "gh_out.txt"
    assert me.main(["verify", "--commit", _COMMIT, "--output", str(out)]) == 0
    assert dict(ln.split("=", 1) for ln in out.read_text("utf-8").splitlines()) == {
        "outcome": me.VERIFIED,
        "deep_outcome": me.FULL_REQUIRED,
        "base_sha": _BASE,
    }
