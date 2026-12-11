"""Track 2: TypeScript 7.0 (`tsgo`) shadow benchmark and JS Compiler API audit."""

from __future__ import annotations

import json
import os
import re
import shutil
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

_TSC_LOCATED_DIAG_RE = re.compile(
    r"^(?P<path>.+?)\((?P<line>\d+),(?P<col>\d+)\):\s+"
    + r"(?P<sev>error|warning)\s+(?P<code>TS\d+):\s+(?P<msg>.+)$"
)
_TSC_GLOBAL_DIAG_RE = re.compile(
    r"^(?P<sev>error|warning)\s+(?P<code>TS\d+):\s+(?P<msg>.+)$"
)
_DC_TS_LINE_RE = re.compile(
    r"typescript\s+(?P<supported>\S+(?:\s+\S+)?)\s+(?P<found>\S+)"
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
    """Parse located and global `tsc` / `tsgo` diagnostic lines."""
    diagnostics: list[Diagnostic] = []
    for line in raw_output.splitlines():
        stripped = line.strip()
        match = _TSC_LOCATED_DIAG_RE.match(stripped)
        if match:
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
            continue
        global_match = _TSC_GLOBAL_DIAG_RE.match(stripped)
        if global_match:
            diagnostics.append(
                Diagnostic(
                    path="",
                    line=1,
                    column=1,
                    code=global_match.group("code"),
                    severity=global_match.group("sev").lower(),
                    message=global_match.group("msg").strip(),
                )
            )
    return diagnostics


def _sanitized_cache_key(pin: ToolPin) -> str:
    pkg_slug = re.sub(r"[^A-Za-z0-9._-]+", "-", pin.package.strip("@"))
    return f"tsgo-bin-{pkg_slug}-{pin.version}"


def _ensure_isolated_ts7(pin: ToolPin, cache_root: Path) -> tuple[Path | None, str]:
    """Install pinned TypeScript 7.0 binary atomically in an isolated cache dir."""
    cache_root_abs = cache_root.resolve()
    install_dir = cache_root_abs / _sanitized_cache_key(pin)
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

    cache_root_abs.mkdir(parents=True, exist_ok=True)
    stage_dir = cache_root_abs / f".staging-{_sanitized_cache_key(pin)}-{os.getpid()}"
    if stage_dir.exists():
        shutil.rmtree(stage_dir, ignore_errors=True)
    stage_dir.mkdir(parents=True, exist_ok=True)
    try:
        (stage_dir / "package.json").write_text(
            json.dumps({"name": "ditto-tsgo-shadow-bin", "private": True}, indent=2)
            + "\n",
            encoding="utf-8",
        )
        cmd = ["bun", "add", "--exact", f"{pin.package}@{pin.version}"]
        if pin.registry:
            cmd.append(f"--registry={pin.registry}")
        rc, _, stdout, stderr = run_timed(cmd, cwd=stage_dir, timeout=180)
        stage_bin = stage_dir / "node_modules" / ".bin" / pin.binary
        if rc != 0 or not stage_bin.exists():
            shutil.rmtree(stage_dir, ignore_errors=True)
            return None, excerpt_stderr(f"{stderr}\n{stdout}")
        if install_dir.exists():
            shutil.rmtree(install_dir, ignore_errors=True)
        stage_dir.replace(install_dir)
    except OSError as exc:
        shutil.rmtree(stage_dir, ignore_errors=True)
        return None, str(exc)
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


def _probe_ts_errors(diags: list[Diagnostic]) -> list[Diagnostic]:
    return [d for d in diags if d.severity == "error" and d.path.endswith("probe.ts")]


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
                        "compilerOptions": {"noEmit": True, "types": []},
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
            base_caught = base_rc in {0, 1, 2} and bool(_probe_ts_errors(base_diags))

            cand_rc, _, cand_out, cand_err = run_timed(
                [str(ts7_bin), "-p", str(probe_tsconfig)],
                cwd=probe_dir,
                timeout=60,
            )
            cand_diags = parse_tsc_output(
                f"{cand_out}\n{cand_err}", probe_dir, probe_dir
            )
            cand_errors = _probe_ts_errors(cand_diags)
            cand_caught = cand_rc in {0, 1, 2} and bool(cand_errors)
            cand_code = cand_errors[0].code if cand_errors else ""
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


def _ts6_parsed_files(root: Path, web_dir: Path, project: str) -> set[str] | None:
    """Resolve `ts.parseJsonConfigFileContent().fileNames` using TS 6 JS API."""
    node_runtime = (root / "tooling" / "dev" / "node-runtime.mjs").resolve()
    script = "".join(
        [
            "import ts from 'typescript';",
            "import path from 'node:path';",
            "const cfgPath = path.resolve(process.argv[1]);",
            "const r = ts.readConfigFile(cfgPath, ts.sys.readFile);",
            "const dir = path.dirname(cfgPath);",
            "const p = ts.parseJsonConfigFileContent(r.config, ts.sys, dir);",
            "console.log(JSON.stringify(p.fileNames.map((f) => path.resolve(f))));",
        ]
    )
    rc, _, stdout, _ = run_timed(
        [
            "node",
            "--import",
            str(node_runtime),
            "--input-type=module",
            "-e",
            script,
            project,
        ],
        cwd=web_dir,
        timeout=60,
    )
    if rc != 0:
        return None
    try:
        items = json.loads(stdout.strip())
    except json.JSONDecodeError:
        return None
    if not isinstance(items, list):
        return None
    return {normalize_rel_path(str(f), root) for f in items}


def _audit_dependency_cruiser(root: Path, web_dir: Path) -> dict[str, Any]:
    node_runtime = (root / "tooling" / "dev" / "node-runtime.mjs").resolve()
    dc_bin = (
        web_dir
        / "node_modules"
        / "dependency-cruiser"
        / "bin"
        / "dependency-cruise.mjs"
    )
    rc, _, stdout, stderr = run_timed(
        ["node", "--import", str(node_runtime), str(dc_bin), "--info"],
        cwd=web_dir,
        timeout=30,
    )
    combined = f"{stdout}\n{stderr}"
    ts_match = _DC_TS_LINE_RE.search(combined)
    version_match = re.search(r"dependency-cruiser@([^\s]+)", combined)
    supported_range = ts_match.group("supported") if ts_match else "unknown"
    return {
        "exit_code": rc,
        "dependency_cruiser_version": version_match.group(1)
        if version_match
        else "unknown",
        "typescript_supported_range": supported_range,
        "supports_ts7": "<7.0.0" not in supported_range
        and supported_range != "unknown",
    }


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

    show_config_projects: dict[str, dict[str, Any]] = {}
    all_show_config_parity = True
    for project in _WEB_TSCONFIG_PROJECTS:
        rc, ms, stdout, stderr = run_timed(
            [str(ts7_bin), "-p", project, "--showConfig"],
            cwd=web_dir,
            timeout=60,
        )
        ts7_files: set[str] | None = None
        if rc == 0:
            try:
                cfg_obj = json.loads(stdout)
                raw_files = cfg_obj.get("files", [])
                if isinstance(raw_files, list):
                    ts7_files = {
                        normalize_rel_path(str((web_dir / str(f)).resolve()), root)
                        for f in raw_files
                    }
            except json.JSONDecodeError:
                ts7_files = None

        ts6_files = _ts6_parsed_files(root, web_dir, project)
        exact_match = (
            ts6_files is not None and ts7_files is not None and ts6_files == ts7_files
        )
        if not exact_match:
            all_show_config_parity = False
        only_ts6 = sorted(ts6_files - ts7_files) if (ts6_files and ts7_files) else []
        only_ts7 = sorted(ts7_files - ts6_files) if (ts6_files and ts7_files) else []
        show_config_projects[project] = {
            "exit_code": rc,
            "duration_ms": ms,
            "ts6_file_count": len(ts6_files) if ts6_files is not None else -1,
            "ts7_file_count": len(ts7_files) if ts7_files is not None else -1,
            "exact_match": exact_match,
            "only_in_ts6": only_ts6[:10],
            "only_in_ts7": only_ts7[:10],
            "stderr_excerpt": excerpt_stderr(stderr),
        }

    present_consumers = [rel for rel in _JS_API_CONSUMERS if (root / rel).is_file()]
    dc_audit = _audit_dependency_cruiser(root, web_dir)
    return {
        "has_legacy_typescript_js": has_legacy_js_api,
        "package_exports": exports_keys,
        "repo_js_api_consumers": present_consumers,
        "show_config_exact_parity": all_show_config_parity,
        "show_config_projects": show_config_projects,
        "dependency_cruiser_audit": dc_audit,
        "phase5b_migration_required": (not has_legacy_js_api)
        and bool(present_consumers),
    }


def _tool_error_report(
    *,
    root: Path,
    pin: ToolPin,
    baseline_summary: CommandSummary,
    candidate_summary: CommandSummary,
    base_diags: list[Diagnostic],
    notes: list[str],
) -> TrackReport:
    parity = diff_diagnostics(base_diags, [], candidate_tool_error=True)
    return TrackReport(
        schema_version=SCHEMA_VERSION,
        track="tsgo",
        commit_sha=git_head_sha(root),
        timestamp_utc=utc_now_iso(),
        platform=host_platform_label(),
        tool_pin=asdict(pin),
        baseline=asdict(baseline_summary),
        candidate=asdict(candidate_summary),
        speedup_ratio=None,
        parity=asdict(parity),
        fault_probes=[],
        notes=notes,
    )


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

    gen_rc, _, gen_out, gen_err = run_timed(
        ["bun", "scripts/generate-route-tree.mjs"], cwd=web_dir, timeout=60
    )
    if gen_rc != 0:
        msg = excerpt_stderr(f"{gen_err}\n{gen_out}")
        notes.append(f"generate-route-tree.mjs failed (rc={gen_rc}): {msg}")
        return _tool_error_report(
            root=root,
            pin=pin,
            baseline_summary=CommandSummary(
                command="bun scripts/generate-route-tree.mjs",
                exit_code=gen_rc,
                duration_ms=0,
                diagnostic_count=0,
                stderr_excerpt=msg,
            ),
            candidate_summary=CommandSummary(
                command=f"{pin.package}@{pin.version} -b --force",
                exit_code=gen_rc,
                duration_ms=0,
                diagnostic_count=0,
            ),
            base_diags=[],
            notes=notes,
        )

    dirty_before = git_dirty_paths(root)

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
    base_summary = CommandSummary(
        command="tsc (TS 6.x) -b --force",
        exit_code=base_rc,
        duration_ms=base_ms,
        diagnostic_count=len(base_diags),
        error_count=sum(1 for d in base_diags if d.severity == "error"),
        warning_count=sum(1 for d in base_diags if d.severity == "warning"),
        stderr_excerpt=excerpt_stderr(base_err),
    )

    ts7_bin, install_err = _ensure_isolated_ts7(pin, isolated_cache)
    if ts7_bin is None:
        notes.append(
            f"Isolated install of {pin.package}@{pin.version} failed: {install_err}"
        )
        return _tool_error_report(
            root=root,
            pin=pin,
            baseline_summary=base_summary,
            candidate_summary=CommandSummary(
                command=f"{pin.package}@{pin.version} -b --force",
                exit_code=127,
                duration_ms=0,
                diagnostic_count=0,
                stderr_excerpt=install_err,
            ),
            base_diags=base_diags,
            notes=notes,
        )

    cand_cmd = [str(ts7_bin), "-b", "--force"]
    cand_rc, cand_ms, cand_out, cand_err = run_timed(cand_cmd, cwd=web_dir, timeout=300)
    cand_diags = parse_tsc_output(f"{cand_out}\n{cand_err}", web_dir, root)
    base_broken = (base_rc not in {0, 1, 2}) or (base_rc != 0 and not base_diags)
    cand_broken = (cand_rc not in {0, 1, 2}) or (cand_rc != 0 and not cand_diags)
    cand_tool_error = base_broken or cand_broken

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
        show_ok = js_api_audit["show_config_exact_parity"]
        dc_range = js_api_audit["dependency_cruiser_audit"][
            "typescript_supported_range"
        ]
        notes.append(
            f"{pin.package}@{pin.version} omits lib/typescript.js; Phase 5B must "
            + f"migrate {consumer_cnt} JS API scripts "
            + f"(--showConfig parity={show_ok}, dep-cruiser ts={dc_range})."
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
        baseline=asdict(base_summary),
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
