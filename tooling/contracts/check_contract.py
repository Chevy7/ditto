"""Run the complete local, deterministic OpenAPI contract gate."""

from __future__ import annotations

import argparse
import json
import os
import platform
import subprocess
import sys
from pathlib import Path

from tooling.contracts import (
    export_openapi,
    generate_web_schema,
    oasdiff,
)
from tooling.dev.toolchain import node_executable

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SNAPSHOT = _REPO_ROOT / "contracts/openapi/v1.json"
_APPROVED_BREAKS = _REPO_ROOT / "contracts/openapi/approved-breaks.yaml"
_GENERATED = _REPO_ROOT / "apps/web/src/api/generated/schema.d.ts"
_GENERATED_RESP = _REPO_ROOT / "apps/web/src/api/generated/operation-contracts.ts"
_REDOCLY_PKG = _REPO_ROOT / "node_modules/@redocly/cli/package.json"
_REDOCLY_CLI = _REPO_ROOT / "node_modules/@redocly/cli/bin/cli.js"
EXPECTED_REDOCLY_VERSION = "2.51.1"


class RedoclyError(RuntimeError):
    """The fixed local Redocly lint contract could not run."""


def run_redocly_lint(*, snapshot_path: Path, config_path: Path) -> None:
    """Run recommended-strict without dlx/npx, URLs, telemetry, or update checks."""
    generate_web_schema.load_local_schema(snapshot_path)
    if not config_path.is_file():
        raise RedoclyError(f"Redocly config is missing: {config_path}")
    if not _REDOCLY_PKG.is_file() or not _REDOCLY_CLI.is_file():
        raise RedoclyError("@redocly/cli not installed; run frozen pnpm install.")
    ver = json.loads(_REDOCLY_PKG.read_text("utf-8")).get("version")
    if ver != EXPECTED_REDOCLY_VERSION:
        raise RedoclyError(f"Redocly mismatch: {EXPECTED_REDOCLY_VERSION} != {ver!r}")
    env = {
        **os.environ,
        "CI": "1",
        "NO_COLOR": "1",
        "NO_UPDATE_NOTIFIER": "1",
        "REDOCLY_TELEMETRY": "off",
    }
    snap, cfg = (
        str(snapshot_path.resolve(strict=True)),
        str(config_path.resolve(strict=True)),
    )
    cmd = [
        node_executable(_REPO_ROOT),
        str(_REDOCLY_CLI),
        "lint",
        snap,
        "--config",
        cfg,
    ]
    subprocess.run(cmd, cwd=_REPO_ROOT, env=env, check=True)  # noqa: S603


def _dist_dir(argument: Path | None) -> Path:
    if argument is not None:
        return argument.resolve()
    if cfg := os.environ.get("DITTO_OASDIFF_DIST_DIR"):
        return Path(cfg).resolve()
    return oasdiff.prepared_distribution(
        system=platform.system(), machine=platform.machine()
    )


def _check_resolution(
    res: oasdiff.BaselineResolution,
    *,
    dist_dir: Path | None,
    entries: list[oasdiff.ApprovedBreak],
    consumed: set[tuple[str, str]],
) -> None:
    sys.stdout.write(json.dumps(res.public_result(), sort_keys=True) + "\n")
    if res.status != "found":
        return
    resolved = _dist_dir(dist_dir)
    if (
        oasdiff.run_breaking_check(
            resolution=res, current_path=_SNAPSHOT, dist_dir=resolved
        )
        == 0
    ):
        return
    findings = oasdiff.collect_breaking_findings(
        resolution=res, current_path=_SNAPSHOT, dist_dir=resolved
    )
    rejected = oasdiff.unapproved(findings, entries)
    if rejected or not findings:
        parts = [f"{f.rule_id} fingerprint={f.fingerprint}: {f.text}" for f in rejected]
        raise oasdiff.OasdiffError(
            f"unapproved breaks vs {res.kind}: {'; '.join(parts) or 'no findings'}"
        )
    matched = {(e.rule_id, e.fingerprint): e for e in entries}
    for f in findings:
        key = (f.rule_id, f.fingerprint)
        consumed.add(key)
        sys.stdout.write(oasdiff.approval_line(matched[key]) + "\n")


def main(argv: list[str] | None = None) -> int:
    """Run export, strict lint, two compatibility baselines, and Web zero-diff."""
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--base-ref", default="origin/main")
    p.add_argument("--release-ref")
    p.add_argument("--oasdiff-dist-dir", type=Path)
    a = p.parse_args(argv)
    errs = (
        oasdiff.ApprovedBreaksError,
        export_openapi.SnapshotMismatchError,
        generate_web_schema.CodegenError,
        RedoclyError,
        oasdiff.OasdiffError,
        OSError,
        subprocess.SubprocessError,
    )
    try:
        export_openapi.check_runtime_snapshot(_SNAPSHOT)
        sys.stdout.write(f"OpenAPI snapshot is canonical: {_SNAPSHOT}\n")
        run_redocly_lint(
            snapshot_path=_SNAPSHOT, config_path=_REPO_ROOT / ".redocly.yaml"
        )
        sys.stdout.write("Redocly recommended-strict passed\n")
        entries = oasdiff.load_registry(_APPROVED_BREAKS)
        consumed: set[tuple[str, str]] = set()
        for res in (
            oasdiff.resolve_merge_base(repo_root=_REPO_ROOT, base_ref=a.base_ref),
            oasdiff.resolve_release(repo_root=_REPO_ROOT, release_ref=a.release_ref),
        ):
            _check_resolution(
                res, dist_dir=a.oasdiff_dist_dir, entries=entries, consumed=consumed
            )
        if stale := [e for e in entries if (e.rule_id, e.fingerprint) not in consumed]:
            det = "; ".join(f"{e.rule_id} fingerprint={e.fingerprint}" for e in stale)
            raise oasdiff.OasdiffError(f"stale approved-breaks entries: {det}")
        ver, gen = generate_web_schema.local_generator()
        cand, rcand = generate_web_schema.generate_candidates_bytes(
            snapshot_path=_SNAPSHOT, generator_version=ver, run_generator=gen
        )
        generate_web_schema.check_generated_schema(_GENERATED, cand)
        generate_web_schema.check_generated_schema(_GENERATED_RESP, rcand)
        sys.stdout.write(
            f"Web OpenAPI types reproducible: {_GENERATED}\n"
            f"Web operation contracts reproducible: {_GENERATED_RESP}\n"
        )
    except errs as err:
        sys.stderr.write(f"{err}\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
