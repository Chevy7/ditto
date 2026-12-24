"""
Verify and prepare Linux Playwright Chromium binaries and system dependencies.

Pure Python 3.9+ stdlib so this module runs identically in host CI Python and .venv.
On cache hits where Chromium + headless-shell exist, ``ldd`` reports zero missing
shared libraries, CJK fonts are indexed by fontconfig, and a real headless Chromium
launch succeeds, ``apt-get`` / ``install-deps`` is skipped completely. Any missing
binary, missing shared library, corrupt font cache manifest, absent CJK font, or
launch/probe timeout falls back to Playwright's official installer and re-verifies
fail-closed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_MANIFEST_NAME = "manifest.sha256.json"
_FONT_SUFFIXES = frozenset({".ttf", ".ttc", ".otf", ".woff2"})
_MAX_HARVEST_BYTES = 80 * 1024 * 1024  # 80 MiB upper bound on cached CJK fonts
_RESOLVE_NODE_SCRIPT = r"""
const fs = require("fs");
const path = require("path");
const pw = require("playwright");
const chromiumExe = pw.chromium.executablePath();
const corePkg = require.resolve("playwright-core/package.json", {
  paths: [require.resolve("playwright")],
});
const browsersJson = JSON.parse(
  fs.readFileSync(path.join(path.dirname(corePkg), "browsers.json"), "utf8"),
);
const revisions = {};
for (const entry of browsersJson.browsers || []) {
  if (entry.name === "chromium" || entry.name === "chromium-headless-shell") {
    const revSet = new Set([String(entry.revision)]);
    for (const ov of Object.values(entry.revisionOverrides || {})) {
      revSet.add(String(ov));
    }
    revisions[entry.name] = Array.from(revSet);
  }
}
console.log(JSON.stringify({ chromium: chromiumExe, revisions }));
"""
_PROBE_NODE_SCRIPT = r"""
const { chromium } = require("playwright");
(async () => {
  const browser = await chromium.launch({ headless: true });
  try {
    const page = await browser.newPage();
    await page.setContent("<meta charset='utf-8'><p>沪深300</p>");
    const text = await page.locator("p").textContent();
    if (text !== "沪深300") {
      console.error("unexpected probe text:", text);
      process.exit(2);
    }
  } finally {
    await browser.close();
  }
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""


class BrowserPrepError(RuntimeError):
    """Fail-closed error when Chromium binaries or system deps cannot be verified."""


@dataclass(frozen=True)
class BinarySpec:
    """Resolved Playwright Chromium binary paths expected for this host."""

    chromium: Path
    headless_shell: Path | None
    headless_shell_expected: bool


@dataclass(frozen=True)
class HealthReport:
    """Verification snapshot of binaries, shared libraries, fonts, and launch."""

    missing_binaries: tuple[str, ...]
    missing_libs: tuple[str, ...]
    ldd_error: str | None
    cjk_font_count: int
    cjk_error: str | None
    launch_ok: bool
    launch_error: str | None

    @property
    def ok(self) -> bool:
        """Return True iff every binary, library, CJK font, and launch check passed."""
        return (
            not self.missing_binaries
            and not self.missing_libs
            and self.ldd_error is None
            and self.cjk_error is None
            and self.cjk_font_count > 0
            and self.launch_ok
        )

    def reasons(self) -> list[str]:
        """Return human-readable failure reasons when ``ok`` is False."""
        out: list[str] = []
        if self.missing_binaries:
            out.append(f"missing_binaries={list(self.missing_binaries)}")
        if self.ldd_error:
            out.append(f"ldd_error={self.ldd_error}")
        if self.missing_libs:
            out.append(f"missing_libs={list(self.missing_libs)}")
        if self.cjk_error:
            out.append(f"cjk_error={self.cjk_error}")
        elif self.cjk_font_count == 0:
            out.append("cjk_fonts=0")
        if not self.launch_ok:
            out.append(f"launch_error={self.launch_error or 'failed'}")
        return out


RunFn = Callable[..., subprocess.CompletedProcess[str]]


def _default_run(
    cmd: Sequence[str],
    *,
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
    timeout: int = 300,
) -> subprocess.CompletedProcess[str]:
    merged_env = {**os.environ, **env} if env else None
    return subprocess.run(  # noqa: S603 - fixed binary invocations
        list(cmd),
        cwd=cwd,
        env=merged_env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _run_hard(
    run: RunFn,
    cmd: Sequence[str],
    *,
    label: str,
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
    timeout: int = 300,
) -> subprocess.CompletedProcess[str]:
    kwargs: dict[str, Any] = {"timeout": timeout}
    if cwd is not None:
        kwargs["cwd"] = cwd
    if env is not None:
        kwargs["env"] = env
    try:
        return run(list(cmd), **kwargs)
    except (subprocess.TimeoutExpired, OSError) as err:
        raise BrowserPrepError(f"{label} failed to execute: {err}") from err


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(65536):
            h.update(chunk)
    return h.hexdigest()


def default_font_cache_dir(env: Mapping[str, str] | None = None) -> Path:
    """Resolve user font cache dir aligned with XDG fontconfig search path."""
    source = os.environ if env is None else env
    xdg = source.get("XDG_DATA_HOME", "").strip()
    base = Path(xdg) if xdg else Path.home() / ".local/share"
    return base / "fonts/ditto-playwright"


def _valid_manifest_entry(font_cache_dir: Path, name: object, digest: object) -> bool:
    if (
        not isinstance(name, str)
        or not isinstance(digest, str)
        or "/" in name
        or "\\" in name
        or name in {"", ".", "..", _MANIFEST_NAME}
    ):
        return False
    fp = font_cache_dir / name
    if fp.is_symlink() or not fp.is_file():
        return False
    try:
        return _sha256_file(fp) == digest
    except OSError:
        return False


def verify_font_cache_manifest(font_cache_dir: Path) -> bool:
    """Return True iff ``font_cache_dir`` matches its integrity manifest exactly."""
    manifest_path = font_cache_dir / _MANIFEST_NAME
    if (
        font_cache_dir.is_symlink()
        or not font_cache_dir.is_dir()
        or not manifest_path.is_file()
        or manifest_path.is_symlink()
    ):
        return False
    try:
        raw = json.loads(manifest_path.read_text("utf-8"))
        actual = {p.name for p in font_cache_dir.iterdir() if p.name != _MANIFEST_NAME}
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return False
    files = raw.get("files") if isinstance(raw, dict) else None
    if not isinstance(files, dict) or not files:
        return False
    return actual == set(files) and all(
        _valid_manifest_entry(font_cache_dir, name, digest)
        for name, digest in files.items()
    )


def purge_font_cache(font_cache_dir: Path) -> None:
    """Remove a corrupt, symlinked, file, or incomplete font cache cleanly."""
    if font_cache_dir.is_symlink() or (
        font_cache_dir.exists() and not font_cache_dir.is_dir()
    ):
        font_cache_dir.unlink(missing_ok=True)
    elif font_cache_dir.is_dir():
        shutil.rmtree(font_cache_dir, ignore_errors=True)


def _select_harvest_sources(
    font_files: Sequence[Path], resolved_cache: Path
) -> list[Path]:
    candidates: list[Path] = []
    seen_real: set[Path] = set()
    for path in font_files:
        try:
            real = path.resolve(strict=True)
        except OSError:
            continue
        if (
            real in seen_real
            or not real.is_file()
            or real.suffix.lower() not in _FONT_SUFFIXES
            or resolved_cache in real.parents
            or real == resolved_cache
        ):
            continue
        seen_real.add(real)
        candidates.append(real)
    candidates.sort(key=lambda p: (p.name, str(p)))
    return candidates


def harvest_cjk_fonts(font_files: Sequence[Path], font_cache_dir: Path) -> int:
    """Copy unique system CJK fonts into ``font_cache_dir`` with integrity manifest."""
    candidates = _select_harvest_sources(font_files, font_cache_dir.resolve())
    if not candidates:
        return 0
    font_cache_dir.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(
        tempfile.mkdtemp(prefix=".ditto-pw-fonts-", dir=font_cache_dir.parent)
    )
    manifest_files: dict[str, str] = {}
    seen_digests: set[str] = set()
    total_bytes = 0
    try:
        for src in candidates:
            size = src.stat().st_size
            if total_bytes + size > _MAX_HARVEST_BYTES:
                continue
            digest = _sha256_file(src)
            if digest in seen_digests:
                continue
            dest_name = (
                f"{digest[:8]}-{src.name}" if src.name in manifest_files else src.name
            )
            shutil.copyfile(src, staging / dest_name)
            manifest_files[dest_name] = digest
            seen_digests.add(digest)
            total_bytes += size
        if not manifest_files:
            shutil.rmtree(staging, ignore_errors=True)
            return 0
        payload = {"schema": "ditto.playwright-font-cache.v1", "files": manifest_files}
        (staging / _MANIFEST_NAME).write_text(
            json.dumps(payload, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        purge_font_cache(font_cache_dir)
        staging.rename(font_cache_dir)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return len(manifest_files)


def _find_headless_shell(chromium_exe: Path, revisions: Sequence[str]) -> Path | None:
    """Locate ``chrome-headless-shell`` / ``headless_shell`` under Playwright cache."""
    # chromium_exe lives in <cache>/chromium-<rev>/chrome-linux64/chrome.
    for parent in chromium_exe.parents:
        for revision in revisions:
            hs_dir = parent / f"chromium_headless_shell-{revision}"
            if not hs_dir.is_dir():
                continue
            for rel in (
                "chrome-headless-shell-linux64/chrome-headless-shell",
                "chrome-linux/headless_shell",
            ):
                cand = hs_dir / rel
                if cand.is_file():
                    return cand
            for name in ("chrome-headless-shell", "headless_shell"):
                for cand in sorted(hs_dir.rglob(name)):
                    if cand.is_file():
                        return cand
    return None


def _normalize_revisions(raw: object) -> list[str]:
    if isinstance(raw, str) and raw:
        return [raw]
    if isinstance(raw, list):
        return [r for r in raw if isinstance(r, str) and r]
    return []


def resolve_browser_binaries(
    root: Path,
    *,
    node: str = "node",
    run: RunFn = _default_run,
) -> BinarySpec:
    """Ask Playwright for the exact Chromium executable path and headless-shell rev."""
    proc = _run_hard(
        run,
        [node, "-e", _RESOLVE_NODE_SCRIPT],
        label="Playwright path resolution",
        cwd=root,
        timeout=30,
    )
    if proc.returncode != 0:
        raise BrowserPrepError(
            f"failed to resolve Playwright browser paths: {proc.stderr.strip()}"
        )
    try:
        data = json.loads(proc.stdout.strip().splitlines()[-1])
    except (IndexError, json.JSONDecodeError) as err:
        raise BrowserPrepError(f"malformed Playwright path output: {err}") from err
    if not isinstance(data, dict):
        raise BrowserPrepError("Playwright path output must be a JSON object")
    chromium_raw = data.get("chromium")
    revisions = data.get("revisions")
    if not isinstance(chromium_raw, str) or not chromium_raw:
        raise BrowserPrepError("Playwright returned empty chromium executable path")
    chromium_exe = Path(chromium_raw)
    hs_revs = (
        _normalize_revisions(revisions.get("chromium-headless-shell"))
        if isinstance(revisions, dict)
        else []
    )
    hs_expected = bool(hs_revs)
    hs_path = _find_headless_shell(chromium_exe, hs_revs) if hs_expected else None
    return BinarySpec(
        chromium=chromium_exe,
        headless_shell=hs_path,
        headless_shell_expected=hs_expected,
    )


def parse_ldd_missing(output: str) -> list[str]:
    """Return sorted unique library names reported as ``not found`` by ``ldd``."""
    missing: set[str] = set()
    for raw in output.splitlines():
        line = raw.strip()
        if "not found" not in line:
            continue
        if "=>" in line:
            lib = line.split("=>", 1)[0].strip()
            rhs = line.split("=>", 1)[1].strip()
            if rhs.startswith("not found") and lib:
                missing.add(lib)
        elif line.endswith("not found"):
            missing.add(line)
    return sorted(missing)


def check_shared_libs(
    binaries: Sequence[Path],
    *,
    run: RunFn = _default_run,
    which: Callable[[str], str | None] = shutil.which,
) -> tuple[list[str], str | None]:
    """Run ``ldd`` on every binary; fail closed if ``ldd`` is unavailable or errors."""
    ldd = which("ldd")
    if ldd is None:
        return [], "ldd not found on PATH"
    missing: set[str] = set()
    for binary in binaries:
        try:
            proc = run([ldd, str(binary)], env={"LC_ALL": "C"}, timeout=30)
        except (subprocess.TimeoutExpired, OSError) as err:
            return sorted(missing), f"ldd error for {binary.name}: {err}"
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout).strip()[:200]
            return sorted(missing), f"ldd failed for {binary.name}: {err}"
        missing.update(parse_ldd_missing(proc.stdout))
    return sorted(missing), None


def list_cjk_fonts(
    *,
    run: RunFn = _default_run,
    which: Callable[[str], str | None] = shutil.which,
) -> tuple[list[Path], str | None]:
    """Return unique existing CJK font files indexed by fontconfig plus error info."""
    fc_list = which("fc-list")
    if fc_list is None:
        return [], "fc-list not found on PATH"
    try:
        proc = run([fc_list, ":lang=zh", "-f", "%{file}\n"], timeout=30)
    except (subprocess.TimeoutExpired, OSError) as err:
        return [], f"fc-list error: {err}"
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout).strip()[:200]
        return [], f"fc-list failed ({proc.returncode}): {err}"
    seen: set[Path] = set()
    out: list[Path] = []
    for raw in proc.stdout.splitlines():
        s = raw.strip()
        if not s:
            continue
        p = Path(s)
        if p not in seen and p.is_file():
            seen.add(p)
            out.append(p)
    return out, None


def probe_headless_launch(
    root: Path,
    *,
    node: str = "node",
    run: RunFn = _default_run,
) -> tuple[bool, str | None]:
    """Verify Playwright can launch headless Chromium and render CJK text."""
    try:
        proc = run([node, "-e", _PROBE_NODE_SCRIPT], cwd=root, timeout=45)
    except (subprocess.TimeoutExpired, OSError) as err:
        return False, f"probe error: {err}"
    if proc.returncode == 0:
        return True, None
    err = (proc.stderr or proc.stdout).strip()[:300]
    return False, err or f"exit={proc.returncode}"


def inspect_health(
    root: Path,
    spec: BinarySpec,
    *,
    node: str = "node",
    run: RunFn = _default_run,
    which: Callable[[str], str | None] = shutil.which,
) -> HealthReport:
    """Run all fail-closed probes (binaries, ldd, CJK fonts, headless launch)."""
    missing_bins: list[str] = []
    existing_bins: list[Path] = []
    if spec.chromium.is_file() and os.access(spec.chromium, os.X_OK):
        existing_bins.append(spec.chromium)
    else:
        missing_bins.append(f"chromium:{spec.chromium}")
    if spec.headless_shell_expected:
        if (
            spec.headless_shell is not None
            and spec.headless_shell.is_file()
            and os.access(spec.headless_shell, os.X_OK)
        ):
            existing_bins.append(spec.headless_shell)
        else:
            missing_bins.append("chromium-headless-shell")

    if missing_bins:
        return HealthReport(
            missing_binaries=tuple(missing_bins),
            missing_libs=(),
            ldd_error=None,
            cjk_font_count=0,
            cjk_error=None,
            launch_ok=False,
            launch_error="skipped due to missing browser binaries",
        )

    missing_libs, ldd_error = check_shared_libs(existing_bins, run=run, which=which)
    cjk_fonts, cjk_error = list_cjk_fonts(run=run, which=which)
    launch_ok, launch_error = (
        probe_headless_launch(root, node=node, run=run)
        if not missing_libs and ldd_error is None
        else (False, "skipped due to missing shared libraries")
    )
    return HealthReport(
        missing_binaries=(),
        missing_libs=tuple(missing_libs),
        ldd_error=ldd_error,
        cjk_font_count=len(cjk_fonts),
        cjk_error=cjk_error,
        launch_ok=launch_ok,
        launch_error=launch_error,
    )


def _refresh_font_cache(
    font_cache_dir: Path,
    *,
    run: RunFn = _default_run,
    which: Callable[[str], str | None] = shutil.which,
) -> bool:
    if not verify_font_cache_manifest(font_cache_dir):
        if font_cache_dir.exists() or font_cache_dir.is_symlink():
            purge_font_cache(font_cache_dir)
        return False
    fc_cache = which("fc-cache")
    if fc_cache is None:
        return False
    # Refresh both parent user fonts dir and cache dir so fontconfig sees new subdirs.
    targets = [str(font_cache_dir.parent), str(font_cache_dir)]
    try:
        proc = run([fc_cache, "-f", *targets], timeout=60)
    except (subprocess.TimeoutExpired, OSError):
        return False
    return proc.returncode == 0


def prepare_linux_chromium(
    root: Path,
    font_cache_dir: Path,
    *,
    node: str = "node",
    run: RunFn = _default_run,
    which: Callable[[str], str | None] = shutil.which,
) -> dict[str, Any]:
    """Prepare Linux Chromium for Playwright E2E, skipping apt when verified healthy."""
    cli = str(root / "node_modules/@playwright/test/cli.js")
    font_cache_verified = _refresh_font_cache(font_cache_dir, run=run, which=which)
    spec = resolve_browser_binaries(root, node=node, run=run)
    installed_browser = False
    installed_deps = False

    health = inspect_health(root, spec, node=node, run=run, which=which)
    if health.ok:
        return {
            "mode": "cached-verified",
            "installed_browser": False,
            "installed_deps": False,
            "font_cache_verified": font_cache_verified,
            "cjk_fonts": health.cjk_font_count,
            "binaries": [
                str(p) for p in (spec.chromium, spec.headless_shell) if p is not None
            ],
        }

    if health.missing_binaries:
        proc = _run_hard(
            run,
            [node, cli, "install", "chromium"],
            label="playwright install chromium",
            cwd=root,
            timeout=600,
        )
        if proc.returncode != 0:
            raise BrowserPrepError(
                f"playwright install chromium failed ({proc.returncode}): "
                f"{(proc.stderr or proc.stdout)[-1000:]}"
            )
        installed_browser = True
        spec = resolve_browser_binaries(root, node=node, run=run)
        health = inspect_health(root, spec, node=node, run=run, which=which)

    if not health.ok:
        reasons = ", ".join(health.reasons())
        sys.stderr.write(
            f"playwright_linux_deps: running install-deps chromium ({reasons})\n"
        )
        proc = _run_hard(
            run,
            [node, cli, "install-deps", "chromium"],
            label="playwright install-deps chromium",
            cwd=root,
            env={"DEBIAN_FRONTEND": "noninteractive"},
            timeout=600,
        )
        if proc.returncode != 0:
            raise BrowserPrepError(
                f"playwright install-deps chromium failed ({proc.returncode}): "
                f"{(proc.stderr or proc.stdout)[-1000:]}"
            )
        installed_deps = True
        system_cjk, _ = list_cjk_fonts(run=run, which=which)
        harvested = harvest_cjk_fonts(system_cjk, font_cache_dir)
        if harvested > 0:
            _refresh_font_cache(font_cache_dir, run=run, which=which)
        spec = resolve_browser_binaries(root, node=node, run=run)
        health = inspect_health(root, spec, node=node, run=run, which=which)

    if not health.ok:
        raise BrowserPrepError(
            "Playwright Chromium failed post-install verification: "
            + ", ".join(health.reasons())
        )

    return {
        "mode": "installed-verified",
        "installed_browser": installed_browser,
        "installed_deps": installed_deps,
        "font_cache_verified": font_cache_verified,
        "cjk_fonts": health.cjk_font_count,
        "binaries": [
            str(p) for p in (spec.chromium, spec.headless_shell) if p is not None
        ],
    }


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for CI ``Prepare system browser`` step."""
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    prep = sub.add_parser("prepare")
    prep.add_argument(
        "--root",
        type=Path,
        default=Path(__file__).resolve().parents[2],
    )
    prep.add_argument(
        "--font-cache-dir",
        type=Path,
        default=default_font_cache_dir(),
    )
    args = p.parse_args(argv)
    try:
        summary = prepare_linux_chromium(args.root, args.font_cache_dir)
    except BrowserPrepError as err:
        sys.stderr.write(f"playwright_linux_deps failed: {err}\n")
        return 1
    sys.stdout.write(json.dumps(summary, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
