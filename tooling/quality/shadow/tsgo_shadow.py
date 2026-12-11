"""Track 2: TypeScript 7.0 (`tsgo`) shadow benchmark and JS Compiler API audit."""

from __future__ import annotations

import json
import re
import tempfile
from dataclasses import asdict
from pathlib import Path
from typing import Any

from tooling.quality.shadow.common import (
    REPO_ROOT,
    SCHEMA_VERSION,
    CommandSummary,
    Diagnostic,
    FaultProbeResult,
    ToolPin,
    TrackReport,
    compute_speedup,
    diff_diagnostics,
    excerpt_stderr,
    git_dirty_paths,
    git_head_sha,
    host_platform_label,
    load_pins,
    normalize_rel_path,
    run_timed,
    utc_now_iso,
)

_TSC_DIAG_RE = re.compile(
    r"^(?P<path>.+?)\((?P<line>\d+),(?P<col>\d+)\):\s+"
    + r"(?P<sev>error|warning)\s+(?P<code>TS\d+):\s+(?P<msg>.+)$"
)
_WEB_TSCONFIG_PROJECTS = (
    "tsconfig.browser.json",
    "tsconfig.unit.json",
    "tsconfig.playwright.json",
    "tsconfig.tooling.json",
)
_JS_API_CONSUMERS = (
    "apps/web/scripts/dependency-cruiser-typescript-loader.mjs",
    "apps/web/scripts/dependency-cruiser-typescript-loader.test.mjs",
    "apps/web/scripts/tsconfig-project-coverage.test.ts",
)


def parse_tsc_output(raw_output: str, web_dir: Path, root: Path) -> list[Diagnostic]:
    """Parse standard `tsc` / `tsgo` diagnostic lines into normalized records."""
    diagnostics: list[Diagnostic] = []
    for line in raw_output.splitlines():
        match = _TSC_DIAG_RE.match(line.strip())
        if not match:
            continue
        raw_path = match.group("path")
        resolved = Path(raw_path)
        if not resolved.is_absolute():
            resolved = web_dir / raw_path
        diagnostics.append(
            Diagnostic(
                path=normalize_rel_path(str(resolved), root),
                line=int(match.group("line")),
                column=int(match.group("col")),
                code=match.group("code"),
                severity=match.group("sev").lower(),
                message=match.group("msg").strip(),
            )
        )
    return diagnostics


def _ensure_isolated_ts7(pin: ToolPin, cache_root: Path) -> tuple[Path | None, str]:
    """Install exact pinned TypeScript 7.0 binary in an isolated cache directory."""
    install_dir = (cache_root / f"tsgo-bin-{pin.version}").resolve()
    bin_path = install_dir / "node_modules" / ".bin" / pin.binary
    pkg_json = install_dir / "node_modules" / pin.package / "package.json"

    if bin_path.exists() and pkg_json.is_file():
        try:
            installed_ver = str(
                json.loads(pkg_json.read_text(encoding="utf-8")).get("version", "")
            )
        except json.JSONDecodeError:
            installed_ver = ""
        if installed_ver == pin.version:
            return bin_path, ""

    install_dir.mkdir(parents=True, exist_ok=True)
    manifest = install_dir / "package.json"
    if not manifest.exists():
        manifest.write_text(
            json.dumps({"name": "ditto-tsgo-shadow-bin", "private": True}, indent=2)
            + "\n",
            encoding="utf-8",
        )

    cmd = [
        "bun",
        "add",
        "--exact",
        f"{pin.package}@{pin.version}",
    ]
    if pin.registry:
        cmd.append(f"--registry={pin.registry}")
    rc, _, stdout, stderr = run_timed(cmd, cwd=install_dir, timeout=180)
    if rc != 0 or not bin_path.exists():
        return None, excerpt_stderr(f"{stderr}\n{stdout}")
    return bin_path, ""


_TS_SYNTHETIC_PROBES: tuple[tuple[str, str, str], ...] = (
    (
        "exact_optional_property_types",
        "exactOptionalPropertyTypes rejects explicit undefined assignment",
        "\n".join(
            [
                "interface Opt { label?: string }",
                "export const badOpt: Opt = { label: undefined };",
                "",
            ]
        ),
    ),
    (
        "no_unchecked_indexed_access",
        "noUncheckedIndexedAccess guards Record lookup before arithmetic",
        "\n".join(
            [
                "const prices: Record<string, number> = { a: 1 };",
                "export const doubled: number = prices['a'] * 2;",
                "",
            ]
        ),
    ),
    (
        "no_property_access_from_index_signature",
        "noPropertyAccessFromIndexSignature requires bracket access on index signature",
        "\n".join(
            [
                "interface Bag { [key: string]: string }",
                "export function pick(bag: Bag): string | undefined {",
                "  return bag.foo;",
                "}",
                "",
            ]
        ),
    ),
    (
        "erasable_syntax_only",
        "erasableSyntaxOnly rejects runtime TypeScript enum emission",
        "export enum Direction { Up = 'UP', Down = 'DOWN' }\n",
    ),
    (
        "generic_contract_mismatch",
        "Strict generic callback/return contract mismatch",
        "\n".join(
            [
                "function mapFirst<T, U>(items: readonly T[], fn: (item: T) => U): U {",
                "  return fn(items[0] as T);",
                "}",
                "const out = mapFirst(['000001.SZ'], (s) => s.toUpperCase());",
                "export const wrong: number = out;",
                "",
            ]
        ),
    ),
)


def _run_ts_fault_probes(
    *,
    root: Path,
    web_dir: Path,
    ts7_bin: Path,
) -> list[FaultProbeResult]:
    results: list[FaultProbeResult] = []
    base_tsconfig_abs = (web_dir / "tsconfig.base.json").resolve()
    baseline_tsc = (web_dir / "node_modules" / "typescript" / "bin" / "tsc").resolve()
    node_runtime = (root / "tooling" / "dev" / "node-runtime.mjs").resolve()

    with tempfile.TemporaryDirectory(prefix="ditto-tsgo-probes-") as tmp_str:
        tmp_dir = Path(tmp_str)
        for probe_id, desc, code in _TS_SYNTHETIC_PROBES:
            probe_dir = tmp_dir / probe_id
            probe_dir.mkdir(parents=True, exist_ok=True)
            (probe_dir / "probe.ts").write_text(code, encoding="utf-8")
            probe_tsconfig = probe_dir / "tsconfig.json"
            probe_tsconfig.write_text(
                json.dumps(
                    {
                        "extends": str(base_tsconfig_abs),
                        "compilerOptions": {
                            "noEmit": True,
                            "types": [],
                        },
                        "include": ["probe.ts"],
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )

            base_rc, _, base_out, base_err = run_timed(
                [
                    "node",
                    "--import",
                    str(node_runtime),
                    str(baseline_tsc),
                    "-p",
                    str(probe_tsconfig),
                ],
                cwd=probe_dir,
                timeout=60,
            )
            base_diags = parse_tsc_output(
                f"{base_out}\n{base_err}", probe_dir, probe_dir
            )
            base_caught = base_rc != 0 or bool(base_diags)

            cand_rc, _, cand_out, cand_err = run_timed(
                [str(ts7_bin), "-p", str(probe_tsconfig)],
                cwd=probe_dir,
                timeout=60,
            )
            cand_diags = parse_tsc_output(
                f"{cand_out}\n{cand_err}", probe_dir, probe_dir
            )
            cand_caught = cand_rc != 0 or bool(cand_diags)
            cand_code = cand_diags[0].code if cand_diags else ""
            passed = base_caught and cand_caught
            results.append(
                FaultProbeResult(
                    id=probe_id,
                    description=desc,
                    baseline_caught=base_caught,
                    candidate_caught=cand_caught,
                    candidate_code=cand_code,
                    expected_candidate_catch=True,
                    passed=passed,
                    notes=""
                    if passed
                    else f"baseline={base_caught}, tsgo={cand_caught}",
                )
            )
    return results


def _audit_js_compiler_api(
    *,
    root: Path,
    web_dir: Path,
    ts7_bin: Path,
    pin: ToolPin,
) -> dict[str, Any]:
    pkg_dir = ts7_bin.parents[1] / pin.package
    has_legacy_js_api = (pkg_dir / "lib" / "typescript.js").is_file()
    exports_keys: list[str] = []
    pkg_json_path = pkg_dir / "package.json"
    if pkg_json_path.is_file():
        try:
            exports_obj = json.loads(pkg_json_path.read_text(encoding="utf-8")).get(
                "exports", {}
            )
            if isinstance(exports_obj, dict):
                exports_keys = sorted(str(k) for k in exports_obj)
        except json.JSONDecodeError:
            exports_keys = []

    project_list_files: dict[str, dict[str, Any]] = {}
    all_list_files_ok = True
    for project in _WEB_TSCONFIG_PROJECTS:
        rc, ms, stdout, stderr = run_timed(
            [str(ts7_bin), "-p", project, "--listFilesOnly"],
            cwd=web_dir,
            timeout=60,
        )
        file_lines = [line.strip() for line in stdout.splitlines() if line.strip()]
        ok = rc == 0 and len(file_lines) > 0
        if not ok:
            all_list_files_ok = False
        project_list_files[project] = {
            "exit_code": rc,
            "duration_ms": ms,
            "file_count": len(file_lines),
            "stderr_excerpt": excerpt_stderr(stderr),
        }

    present_consumers = [rel for rel in _JS_API_CONSUMERS if (root / rel).is_file()]
    return {
        "has_legacy_typescript_js": has_legacy_js_api,
        "package_exports": exports_keys,
        "repo_js_api_consumers": present_consumers,
        "list_files_only_supported": all_list_files_ok,
        "list_files_only_projects": project_list_files,
        "phase5b_migration_required": (not has_legacy_js_api)
        and bool(present_consumers),
    }


def run_tsgo_shadow(
    *,
    root: Path = REPO_ROOT,
    cache_dir: Path | None = None,
    include_fault_probes: bool = True,
) -> TrackReport:
    """Execute TypeScript 7.0 (`tsgo`) shadow benchmark against TS 6.x `tsc`."""
    pin = load_pins()["tsgo"]
    web_dir = root / "apps" / "web"
    isolated_cache = cache_dir or (root / ".cache" / "toolchain-shadow")
    notes: list[str] = []
    dirty_before = git_dirty_paths(root)

    # Ensure generated route tree matches current source before benchmarking.
    run_timed(["bun", "scripts/generate-route-tree.mjs"], cwd=web_dir, timeout=60)

    baseline_cmd = [
        "node",
        "--import",
        "../../tooling/dev/node-runtime.mjs",
        "node_modules/typescript/bin/tsc",
        "-b",
        "--force",
    ]
    base_rc, base_ms, base_out, base_err = run_timed(
        baseline_cmd, cwd=web_dir, timeout=300
    )
    base_diags = parse_tsc_output(f"{base_out}\n{base_err}", web_dir, root)

    ts7_bin, install_err = _ensure_isolated_ts7(pin, isolated_cache)
    if ts7_bin is None:
        parity = diff_diagnostics(base_diags, [], candidate_tool_error=True)
        notes.append(
            f"Isolated install of {pin.package}@{pin.version} failed: {install_err}"
        )
        return TrackReport(
            schema_version=SCHEMA_VERSION,
            track="tsgo",
            commit_sha=git_head_sha(root),
            timestamp_utc=utc_now_iso(),
            platform=host_platform_label(),
            tool_pin=asdict(pin),
            baseline=asdict(
                CommandSummary(
                    command=" ".join(baseline_cmd),
                    exit_code=base_rc,
                    duration_ms=base_ms,
                    diagnostic_count=len(base_diags),
                    error_count=sum(1 for d in base_diags if d.severity == "error"),
                    stderr_excerpt=excerpt_stderr(base_err),
                )
            ),
            candidate=asdict(
                CommandSummary(
                    command=f"{pin.package}@{pin.version} -b --force",
                    exit_code=127,
                    duration_ms=0,
                    diagnostic_count=0,
                    stderr_excerpt=install_err,
                )
            ),
            speedup_ratio=None,
            parity=asdict(parity),
            fault_probes=[],
            notes=notes,
        )

    cand_cmd = [str(ts7_bin), "-b", "--force"]
    cand_rc, cand_ms, cand_out, cand_err = run_timed(cand_cmd, cwd=web_dir, timeout=300)
    cand_diags = parse_tsc_output(f"{cand_out}\n{cand_err}", web_dir, root)
    # tsc returns 0 (clean) or 1/2 (type errors); other codes mean binary crash.
    cand_tool_error = cand_rc not in {0, 1, 2}

    parity = diff_diagnostics(
        base_diags, cand_diags, candidate_tool_error=cand_tool_error
    )
    probe_results = (
        _run_ts_fault_probes(root=root, web_dir=web_dir, ts7_bin=ts7_bin)
        if include_fault_probes
        else []
    )
    js_api_audit = _audit_js_compiler_api(
        root=root, web_dir=web_dir, ts7_bin=ts7_bin, pin=pin
    )

    if js_api_audit["phase5b_migration_required"]:
        consumer_cnt = len(js_api_audit["repo_js_api_consumers"])
        list_ok = js_api_audit["list_files_only_supported"]
        notes.append(
            f"{pin.package}@{pin.version} omits lib/typescript.js; Phase 5B must "
            + f"migrate {consumer_cnt} JS API scripts (--listFilesOnly={list_ok})."
        )

    newly_dirty = sorted(git_dirty_paths(root) - dirty_before)
    if newly_dirty:
        notes.append(f"Working-tree drift detected after tsgo benchmark: {newly_dirty}")

    return TrackReport(
        schema_version=SCHEMA_VERSION,
        track="tsgo",
        commit_sha=git_head_sha(root),
        timestamp_utc=utc_now_iso(),
        platform=host_platform_label(),
        tool_pin=asdict(pin),
        baseline=asdict(
            CommandSummary(
                command="tsc (TS 6.x) -b --force",
                exit_code=base_rc,
                duration_ms=base_ms,
                diagnostic_count=len(base_diags),
                error_count=sum(1 for d in base_diags if d.severity == "error"),
                warning_count=sum(1 for d in base_diags if d.severity == "warning"),
                stderr_excerpt=excerpt_stderr(base_err),
            )
        ),
        candidate=asdict(
            CommandSummary(
                command=f"{pin.package}@{pin.version} -b --force",
                exit_code=cand_rc,
                duration_ms=cand_ms,
                diagnostic_count=len(cand_diags),
                error_count=sum(1 for d in cand_diags if d.severity == "error"),
                warning_count=sum(1 for d in cand_diags if d.severity == "warning"),
                stderr_excerpt=excerpt_stderr(cand_err),
            )
        ),
        speedup_ratio=compute_speedup(base_ms, cand_ms),
        parity=asdict(parity),
        fault_probes=[asdict(p) for p in probe_results],
        extra={"js_api_audit": js_api_audit, "newly_dirty_paths": newly_dirty},
        notes=notes,
    )
