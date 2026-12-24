"""Verify fail-closed Linux Playwright Chromium & system-deps caching behavior."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from tooling.ci import playwright_linux_deps as pld
from tooling.ci.playwright_linux_deps import (
    BrowserPrepError,
    default_font_cache_dir,
    harvest_cjk_fonts,
    parse_ldd_missing,
    prepare_linux_chromium,
    purge_font_cache,
    resolve_browser_binaries,
    verify_font_cache_manifest,
)


def _ok(stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(["stub"], 0, stdout=stdout, stderr=stderr)


def _fail(rc: int = 1, stderr: str = "boom") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(["stub"], rc, stdout="", stderr=stderr)


def _make_executable(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    path.chmod(0o755)
    return path


def _setup_fake_browsers(cache_root: Path, rev: str = "1234") -> tuple[Path, Path]:
    chrome = _make_executable(cache_root / f"chromium-{rev}/chrome-linux64/chrome")
    hs = _make_executable(
        cache_root
        / f"chromium_headless_shell-{rev}"
        / "chrome-headless-shell-linux64/chrome-headless-shell"
    )
    return chrome, hs


def _resolve_json(chrome: Path, hs_revs: list[str] | str = "1234") -> str:
    return json.dumps(
        {
            "chromium": str(chrome),
            "revisions": {
                "chromium": ["1234"],
                "chromium-headless-shell": hs_revs,
            },
        }
    )


def test_parse_ldd_missing_font_cache_manifest_symlinks_dedup_and_purge(
    tmp_path: Path,
) -> None:
    ldd_out = (
        "\tlinux-vdso.so.1 (0x00007fff)\n"
        "\tlibnss3.so => /usr/lib/x86_64-linux-gnu/libnss3.so (0x00007f00)\n"
        "\tlibgbm.so.1 => not found\n"
        "\tlibasound.so.2 => not found\n"
        "\tlibgbm.so.1 => not found\n"
    )
    assert parse_ldd_missing(ldd_out) == ["libasound.so.2", "libgbm.so.1"]
    assert parse_ldd_missing("\tlibc.so.6 => /lib/libc.so.6 (0x1)\n") == []

    assert default_font_cache_dir({"XDG_DATA_HOME": "/tmp/xdg"}) == Path(
        "/tmp/xdg/fonts/ditto-playwright"
    )

    sys_a, sys_b = tmp_path / "sys-a", tmp_path / "sys-b"
    sys_a.mkdir()
    sys_b.mkdir()
    f1 = sys_a / "wqy-zenhei.ttc"
    f1_dup = sys_b / "wqy-zenhei.ttc"
    f1.write_bytes(b"FONT_DATA_ABC")
    f1_dup.write_bytes(b"FONT_DATA_ABC")
    cache_dir = tmp_path / "font-cache"

    # Identical font digests are deduplicated during harvest.
    assert harvest_cjk_fonts([f1, f1_dup], cache_dir) == 1
    assert verify_font_cache_manifest(cache_dir) is True

    # Symlinked font cache directory must fail closed.
    link_dir = tmp_path / "font-link"
    link_dir.symlink_to(cache_dir)
    assert verify_font_cache_manifest(link_dir) is False

    # Same-size 1-byte tamper must fail manifest verification.
    cached_font = cache_dir / "wqy-zenhei.ttc"
    cached_font.write_bytes(b"FONT_DATA_ABD")
    assert verify_font_cache_manifest(cache_dir) is False

    # Restoring exact bytes passes; extra files or invalid UTF-8 manifest fail.
    cached_font.write_bytes(b"FONT_DATA_ABC")
    assert verify_font_cache_manifest(cache_dir) is True
    (cache_dir / "rogue.ttf").write_bytes(b"extra")
    assert verify_font_cache_manifest(cache_dir) is False
    (cache_dir / "rogue.ttf").unlink()
    (cache_dir / "manifest.sha256.json").write_bytes(b"\xff\xfe\x00invalid")
    assert verify_font_cache_manifest(cache_dir) is False

    # Regular file at cache_dir path is purged cleanly without NotADirectoryError.
    reg_file = tmp_path / "regular-file-cache"
    reg_file.write_text("not a dir", encoding="utf-8")
    purge_font_cache(reg_file)
    assert not reg_file.exists()
    assert harvest_cjk_fonts([f1], reg_file) == 1
    assert verify_font_cache_manifest(reg_file) is True


def test_resolve_browser_binaries_rejects_non_dict_json_and_exec_errors(
    tmp_path: Path,
) -> None:
    for payload in ("null", "[]", '"str"'):
        with pytest.raises(BrowserPrepError, match="JSON object"):
            resolve_browser_binaries(tmp_path, run=lambda *_a, p=payload, **_k: _ok(p))

    def raise_missing(*_a: Any, **_k: Any) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError("node not found")

    with pytest.raises(BrowserPrepError, match="failed to execute"):
        resolve_browser_binaries(tmp_path, run=raise_missing)


def test_prepare_linux_chromium_fast_path_skips_apt_when_verified(
    tmp_path: Path,
) -> None:
    pw_cache = tmp_path / "ms-playwright"
    chrome, _hs = _setup_fake_browsers(pw_cache)
    sys_font = tmp_path / "sys/wqy-zenhei.ttc"
    sys_font.parent.mkdir()
    sys_font.write_bytes(b"CJK_FONT_BYTES")
    font_cache = tmp_path / "fonts/ditto-playwright"
    assert harvest_cjk_fonts([sys_font], font_cache) == 1
    cached_font = font_cache / "wqy-zenhei.ttc"

    calls: list[tuple[list[str], dict[str, Any]]] = []

    def fake_run(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        calls.append((list(cmd), kw))
        if cmd[0] == "node" and cmd[1] == "-e" and "browsers.json" in cmd[2]:
            return _ok(_resolve_json(chrome))
        if cmd[0] == "node" and cmd[1] == "-e" and "chromium.launch" in cmd[2]:
            return _ok()
        if cmd[0] == "/usr/bin/ldd":
            assert kw.get("env") == {"LC_ALL": "C"}
            return _ok("\tlibnss3.so => /lib/libnss3.so (0x1)\n")
        if cmd[0] == "/usr/bin/fc-cache":
            # Must refresh parent dir + cache dir so fontconfig sees new subdirs.
            assert str(font_cache.parent) in cmd
            assert str(font_cache) in cmd
            return _ok()
        if cmd[0] == "/usr/bin/fc-list":
            return _ok(f"{cached_font}\n")
        raise AssertionError(f"unexpected command on fast path: {cmd}")

    summary = prepare_linux_chromium(
        tmp_path,
        font_cache,
        run=fake_run,
        which=lambda name: f"/usr/bin/{name}",
    )
    assert summary["mode"] == "cached-verified"
    assert summary["installed_browser"] is False
    assert summary["installed_deps"] is False
    assert summary["font_cache_verified"] is True
    assert summary["cjk_fonts"] == 1
    assert not any("install" in " ".join(c) for c, _ in calls)


def test_prepare_linux_chromium_isolates_cjk_launch_and_headless_shell_gates(
    tmp_path: Path,
) -> None:
    """Kill single-gate mutants: CJK=0 alone, launch fail alone, headless-shell."""
    # 1) CJK font gate alone: binaries + ldd + launch OK, cjk=0 -> install-deps ONLY.
    pw1 = tmp_path / "pw1"
    chrome1, _ = _setup_fake_browsers(pw1)
    sys_font = tmp_path / "usr/wqy-zenhei.ttc"
    sys_font.parent.mkdir()
    sys_font.write_bytes(b"CJK_FONT_DATA")
    fc1 = tmp_path / "fc1/ditto-playwright"
    state1 = {"deps": False}
    cmds1: list[list[str]] = []

    def run_cjk(cmd: list[str], **_kw: Any) -> subprocess.CompletedProcess[str]:
        cmds1.append(list(cmd))
        out: subprocess.CompletedProcess[str] = _ok()
        if cmd[0] == "node" and "browsers.json" in cmd[-1]:
            out = _ok(_resolve_json(chrome1))
        elif len(cmd) >= 4 and cmd[2:4] == ["install-deps", "chromium"]:
            state1["deps"] = True
        elif cmd[0] == "/usr/bin/fc-list":
            out = _ok(f"{sys_font}\n" if state1["deps"] else "")
        return out

    res1 = prepare_linux_chromium(
        tmp_path, fc1, run=run_cjk, which=lambda n: f"/usr/bin/{n}"
    )
    assert (res1["installed_browser"], res1["installed_deps"]) == (False, True)
    assert verify_font_cache_manifest(fc1) is True
    assert not any(len(c) >= 4 and c[2:4] == ["install", "chromium"] for c in cmds1)

    # 1b) If CJK remains 0 after install-deps, fail closed.
    with pytest.raises(BrowserPrepError, match="cjk_fonts=0"):
        prepare_linux_chromium(
            tmp_path,
            tmp_path / "fc1b/ditto-playwright",
            run=lambda cmd, **_kw: (
                _ok(_resolve_json(chrome1))
                if cmd[0] == "node" and "browsers.json" in cmd[-1]
                else (_ok("") if cmd[0] == "/usr/bin/fc-list" else _ok())
            ),
            which=lambda n: f"/usr/bin/{n}",
        )

    # 2) Launch probe alone: binaries + ldd + CJK OK, launch fails -> install-deps.
    state2 = {"deps": False}

    def run_launch(cmd: list[str], **_kw: Any) -> subprocess.CompletedProcess[str]:
        out: subprocess.CompletedProcess[str] = _ok()
        if cmd[0] == "node" and "browsers.json" in cmd[-1]:
            out = _ok(_resolve_json(chrome1))
        elif len(cmd) >= 4 and cmd[2:4] == ["install-deps", "chromium"]:
            state2["deps"] = True
        elif cmd[0] == "/usr/bin/fc-list":
            out = _ok(f"{sys_font}\n")
        elif cmd[0] == "node" and "chromium.launch" in cmd[-1] and not state2["deps"]:
            raise subprocess.TimeoutExpired(cmd, 45)
        return out

    res2 = prepare_linux_chromium(
        tmp_path,
        tmp_path / "fc2/ditto-playwright",
        run=run_launch,
        which=lambda n: f"/usr/bin/{n}",
    )
    assert (res2["installed_browser"], res2["installed_deps"]) == (False, True)

    # 2b) Persistent launch failure post-install raises BrowserPrepError.
    with pytest.raises(BrowserPrepError, match="launch_error="):
        prepare_linux_chromium(
            tmp_path,
            tmp_path / "fc2b/ditto-playwright",
            run=lambda cmd, **_kw: (
                _ok(_resolve_json(chrome1))
                if cmd[0] == "node" and "browsers.json" in cmd[-1]
                else (
                    _ok(f"{sys_font}\n")
                    if cmd[0] == "/usr/bin/fc-list"
                    else (
                        _fail(1, "sandbox crash")
                        if cmd[0] == "node" and "chromium.launch" in cmd[-1]
                        else _ok()
                    )
                )
            ),
            which=lambda n: f"/usr/bin/{n}",
        )

    # 3) Headless-shell missing alone (chromium exists) -> must run install chromium.
    pw3 = tmp_path / "pw3"
    chrome3 = _make_executable(pw3 / "chromium-1234/chrome-linux64/chrome")
    hs3 = (
        pw3
        / "chromium_headless_shell-1234"
        / "chrome-headless-shell-linux64/chrome-headless-shell"
    )
    cmds3: list[list[str]] = []

    def run_hs(cmd: list[str], **_kw: Any) -> subprocess.CompletedProcess[str]:
        cmds3.append(list(cmd))
        if cmd[0] == "node" and "browsers.json" in cmd[-1]:
            return _ok(_resolve_json(chrome3))
        if len(cmd) >= 4 and cmd[2:4] == ["install", "chromium"]:
            _make_executable(hs3)
            return _ok()
        if cmd[0] == "/usr/bin/fc-list":
            return _ok(f"{sys_font}\n")
        return _ok()

    res3 = prepare_linux_chromium(
        tmp_path,
        tmp_path / "fc3/ditto-playwright",
        run=run_hs,
        which=lambda n: f"/usr/bin/{n}",
    )
    assert (res3["installed_browser"], res3["installed_deps"]) == (True, False)
    assert any(len(c) >= 4 and c[2:4] == ["install", "chromium"] for c in cmds3)


def test_prepare_linux_chromium_cold_miss_timeout_and_cli_exit_codes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pw_cache = tmp_path / "ms-playwright"
    chrome = pw_cache / "chromium-1234/chrome-linux64/chrome"
    sys_font = tmp_path / "usr-fonts/wqy-zenhei.ttc"
    sys_font.parent.mkdir()
    sys_font.write_bytes(b"SYSTEM_CJK_FONT")
    font_cache = tmp_path / "fonts-cache/ditto-playwright"
    font_cache.parent.mkdir()
    font_cache.write_text("corrupt regular file", encoding="utf-8")

    state = {"deps_installed": False}

    def fake_run(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        res: subprocess.CompletedProcess[str] | None = None
        if cmd[0] == "node" and cmd[1] == "-e" and "browsers.json" in cmd[2]:
            res = _ok(_resolve_json(chrome))
        elif len(cmd) >= 4 and cmd[2:4] == ["install", "chromium"]:
            _setup_fake_browsers(pw_cache)
            res = _ok()
        elif len(cmd) >= 4 and cmd[2:4] == ["install-deps", "chromium"]:
            assert kw.get("env") == {"DEBIAN_FRONTEND": "noninteractive"}
            state["deps_installed"] = True
            res = _ok()
        elif cmd[0] == "/usr/bin/ldd":
            res = (
                _ok("\tlibnss3.so => /lib/libnss3.so (0x1)\n")
                if state["deps_installed"]
                else _ok("\tlibgbm.so.1 => not found\n")
            )
        elif cmd[0] == "/usr/bin/fc-cache":
            res = _ok()
        elif cmd[0] == "/usr/bin/fc-list":
            res = _ok(f"{sys_font}\n" if state["deps_installed"] else "")
        elif cmd[0] == "node" and cmd[1] == "-e" and "chromium.launch" in cmd[2]:
            res = _ok() if state["deps_installed"] else _fail(1, "missing libgbm")
        if res is None:
            raise AssertionError(f"unexpected command: {cmd}")
        return res

    summary = prepare_linux_chromium(
        tmp_path,
        font_cache,
        run=fake_run,
        which=lambda name: f"/usr/bin/{name}",
    )
    assert summary["mode"] == "installed-verified"
    assert verify_font_cache_manifest(font_cache) is True

    # Timeout inside hard install-deps step raises BrowserPrepError (not raw Timeout).
    def timeout_deps(cmd: list[str], **_kw: Any) -> subprocess.CompletedProcess[str]:
        if cmd[0] == "node" and "browsers.json" in cmd[-1]:
            return _ok(_resolve_json(chrome))
        if len(cmd) >= 4 and cmd[2:4] == ["install-deps", "chromium"]:
            raise subprocess.TimeoutExpired(cmd, 600)
        if cmd[0] == "/usr/bin/fc-list":
            return _ok("")
        return _ok()

    with pytest.raises(BrowserPrepError, match="failed to execute"):
        prepare_linux_chromium(
            tmp_path,
            tmp_path / "fc-timeout",
            run=timeout_deps,
            which=lambda name: f"/usr/bin/{name}",
        )

    # CLI main() prints JSON + exits 0 on success, exits 1 on BrowserPrepError.
    monkeypatch.setattr(
        pld, "prepare_linux_chromium", lambda _r, _f: {"mode": "cached-verified"}
    )
    assert pld.main(["prepare", "--root", str(tmp_path)]) == 0
    assert json.loads(capsys.readouterr().out) == {"mode": "cached-verified"}

    def _boom(_r: Path, _f: Path) -> dict[str, Any]:
        raise BrowserPrepError("no ldd")

    monkeypatch.setattr(pld, "prepare_linux_chromium", _boom)
    assert pld.main(["prepare", "--root", str(tmp_path)]) == 1
    assert "no ldd" in capsys.readouterr().err
