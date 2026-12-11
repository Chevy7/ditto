"""Track 3: `tach` architecture shadow check, closure audit & violation probes."""

from __future__ import annotations

import configparser
import json
import os
import shutil
import tempfile
import tomllib
from collections import deque
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from tooling.quality.shadow.common import (
    REPO_ROOT,
    SCHEMA_VERSION,
    SHADOW_DIR,
    CommandSummary,
    Diagnostic,
    FaultProbeResult,
    ToolPin,
    TrackReport,
    compute_speedup,
    diff_diagnostics,
    excerpt_stderr,
    git_head_sha,
    host_platform_label,
    load_pins,
    normalize_rel_path,
    run_timed,
    utc_now_iso,
)

TACH_SHADOW_CONFIG = SHADOW_DIR / "tach.shadow.toml"


def _tach_check_command(pin: ToolPin) -> list[str]:
    return [
        "uvx",
        "--from",
        f"{pin.package}=={pin.version}",
        "--no-build",
        pin.binary,
        "check",
        "--output",
        "json",
    ]


def _extract_tach_code(details: object) -> str:
    if isinstance(details, dict):
        for group_val in details.values():
            if isinstance(group_val, dict) and group_val:
                return str(next(iter(group_val.keys())))
    return "tach-boundary"


def _parse_tach_item(item: dict[str, Any], root: Path) -> tuple[Diagnostic, bool]:
    if "Located" in item and isinstance(item["Located"], dict):
        loc = item["Located"]
        details = loc.get("details", {})
        return (
            Diagnostic(
                path=normalize_rel_path(str(loc.get("file_path", "")), root),
                line=int(loc.get("line_number") or 1),
                column=1,
                code=_extract_tach_code(details),
                severity=str(loc.get("severity", "error")).lower(),
                message=json.dumps(details, ensure_ascii=False),
            ),
            False,
        )
    if "Global" in item and isinstance(item["Global"], dict):
        glob = item["Global"]
        details = glob.get("details", {})
        code = _extract_tach_code(details)
        return (
            Diagnostic(
                path="",
                line=1,
                column=1,
                code=code,
                severity=str(glob.get("severity", "warning")).lower(),
                message=json.dumps(details, ensure_ascii=False),
            ),
            code == "NoFirstPartyImportsFound",
        )
    raw_path = str(
        item.get("file_path") or item.get("path") or item.get("source_path") or ""
    )
    line_num = int(item.get("line_number") or item.get("line") or 1)
    code = str(item.get("error_type") or item.get("type") or "tach-boundary")
    message = str(item.get("message") or item.get("error_info") or item)
    return (
        Diagnostic(
            path=normalize_rel_path(raw_path, root),
            line=line_num,
            column=1,
            code=code,
            severity="error",
            message=message.strip(),
        ),
        False,
    )


def parse_tach_json(raw_stdout: str, root: Path) -> tuple[list[Diagnostic], bool, bool]:
    """Parse `tach check --output json`; return `(diags, empty_scan, valid_json)`."""
    text = raw_stdout.strip()
    if not text:
        return [], False, False
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return [], False, False

    if isinstance(payload, dict) and "error" in payload:
        err_diag = Diagnostic(
            path="",
            line=1,
            column=1,
            code=str(payload["error"]),
            severity="error",
            message=json.dumps(payload, ensure_ascii=False),
        )
        return [err_diag], False, True

    items: list[dict[str, Any]] = []
    if isinstance(payload, list):
        items = [x for x in payload if isinstance(x, dict)]
    elif isinstance(payload, dict):
        for key in ("errors", "violations", "boundary_errors", "diagnostics"):
            val = payload.get(key)
            if isinstance(val, list):
                items.extend(x for x in val if isinstance(x, dict))
    else:
        return [], False, False

    diagnostics: list[Diagnostic] = []
    empty_scan_detected = False
    for item in items:
        diag, is_empty = _parse_tach_item(item, root)
        diagnostics.append(diag)
        empty_scan_detected = empty_scan_detected or is_empty
    return diagnostics, empty_scan_detected, True


def _normalize_module_token(raw: str) -> str:
    return raw.strip().removesuffix(".**").removesuffix(".*").strip()


def _parse_multiline_list(raw: str) -> list[str]:
    return [line.strip() for line in raw.splitlines() if line.strip()]


def _compute_transitive_reachability(
    graph: dict[str, set[str]],
) -> dict[str, set[str]]:
    reach: dict[str, set[str]] = {}
    for start in graph:
        visited: set[str] = set()
        queue: deque[str] = deque(graph.get(start, set()))
        while queue:
            node = queue.popleft()
            if node in visited:
                continue
            visited.add(node)
            for nxt in graph.get(node, set()):
                if nxt not in visited:
                    queue.append(nxt)
        reach[start] = visited
    return reach


def _matches_module_prefix(node: str, pattern: str) -> bool:
    return node == pattern or node.startswith(f"{pattern}.")


def _has_shadowing_submodule(
    forb: str, target: str, direct_graph: dict[str, set[str]]
) -> bool:
    """Return True if a more-specific module in `direct_graph` shadows `forb`."""
    return any(
        mod != target
        and _matches_module_prefix(mod, target)
        and _matches_module_prefix(forb, mod)
        for mod in direct_graph
    )


def _evaluate_forbidden_contract(
    sources: list[str],
    forbiddens: list[str],
    *,
    allow_indirect: bool,
    direct_graph: dict[str, set[str]],
    reachable: dict[str, set[str]],
) -> tuple[bool, bool, list[str]]:
    matched_any_src = False
    has_unsplit_forbidden = False
    gaps: set[str] = set()
    for src in sources:
        src_nodes = [m for m in direct_graph if _matches_module_prefix(m, src)]
        if not src_nodes:
            continue
        matched_any_src = True
        for node in src_nodes:
            targets = direct_graph[node] if allow_indirect else reachable[node]
            for forb in forbiddens:
                for target in targets:
                    if _matches_module_prefix(target, forb):
                        gaps.add(f"{node} -> {target} (forbids {forb})")
                    elif forb.startswith(f"{target}.") and not _has_shadowing_submodule(
                        forb, target, direct_graph
                    ):
                        has_unsplit_forbidden = True
                        gaps.add(f"{node} -> {target} (unsplit parent of {forb})")
    return matched_any_src, has_unsplit_forbidden, sorted(gaps)


def _check_layers_contract(
    layers: list[str],
    reachable: dict[str, set[str]],
) -> list[str]:
    violations: list[str] = []
    for idx_lower in range(1, len(layers)):
        lower = layers[idx_lower]
        lower_reach = reachable.get(lower, set())
        for higher in layers[:idx_lower]:
            if any(_matches_module_prefix(t, higher) for t in lower_reach):
                violations.append(f"{lower} -> {higher} (violates layer order)")
    return violations


def _has_cycle(reachable: dict[str, set[str]]) -> bool:
    return any(node in reach for node, reach in reachable.items())


def _classify_contract(
    section_cfg: configparser.SectionProxy,
    cid: str,
    *,
    direct_graph: dict[str, set[str]],
    reachable: dict[str, set[str]],
    forbid_cycles: bool,
) -> tuple[str, dict[str, Any] | None]:
    ctype = section_cfg.get("type", "").strip()
    if ctype == "layers":
        layers = _parse_multiline_list(section_cfg.get("layers", ""))
        gaps = _check_layers_contract(layers, reachable)
        return ("gap", {"contract": cid, "bridges": gaps}) if gaps else ("ok", None)
    if ctype == "acyclic_siblings":
        ok = forbid_cycles and not _has_cycle(reachable)
        if ok:
            return ("ok", None)
        return ("gap", {"contract": cid, "bridges": ["cycle or forbid_circular=false"]})

    allow_indirect = (
        section_cfg.get("allow_indirect_imports", "false").lower() == "true"
    )
    sources = [
        _normalize_module_token(x)
        for x in _parse_multiline_list(section_cfg.get("source_modules", ""))
    ]
    forbiddens = [
        _normalize_module_token(x)
        for x in _parse_multiline_list(section_cfg.get("forbidden_modules", ""))
    ]
    has_ignores = bool(_parse_multiline_list(section_cfg.get("ignore_imports", "")))
    matched_any_src, has_unsplit, contract_gap = _evaluate_forbidden_contract(
        sources,
        forbiddens,
        allow_indirect=allow_indirect,
        direct_graph=direct_graph,
        reachable=reachable,
    )
    if not matched_any_src or (
        has_unsplit and all("unsplit parent of" in g for g in contract_gap)
    ):
        return ("deferred", None)
    if contract_gap:
        return (
            "gap",
            {
                "contract": cid,
                "has_importlinter_ignores": has_ignores,
                "bridges": contract_gap,
            },
        )
    return ("ok", None)


def audit_transitive_contracts(
    importlinter_path: Path,
    tach_toml_path: Path,
) -> dict[str, Any]:
    """Compare `.importlinter` contracts against `tach` transitive closure."""
    cp = configparser.ConfigParser()
    cp.read(importlinter_path, encoding="utf-8")
    tach_cfg = tomllib.loads(tach_toml_path.read_text(encoding="utf-8"))

    direct_graph: dict[str, set[str]] = {}
    for mod in tach_cfg.get("modules", []):
        mod_path = str(mod["path"])
        deps: set[str] = set()
        for dep in mod.get("depends_on", []) or []:
            deps.add(str(dep["path"]) if isinstance(dep, dict) else str(dep))
        direct_graph[mod_path] = deps

    reachable = _compute_transitive_reachability(direct_graph)
    contract_sections = [
        s for s in cp.sections() if s.startswith("importlinter:contract:")
    ]
    forbid_cycles = bool(tach_cfg.get("forbid_circular_dependencies", False))

    transitive_gaps: list[dict[str, Any]] = []
    subpackage_pending: list[str] = []
    verified_count = 0

    for section in contract_sections:
        cid = section.removeprefix("importlinter:contract:")
        kind, payload = _classify_contract(
            cp[section],
            cid,
            direct_graph=direct_graph,
            reachable=reachable,
            forbid_cycles=forbid_cycles,
        )
        if kind == "ok":
            verified_count += 1
        elif kind == "deferred":
            subpackage_pending.append(cid)
        elif payload is not None:
            transitive_gaps.append(payload)

    return {
        "total_importlinter_contracts": len(contract_sections),
        "verified_in_shadow_graph": verified_count,
        "subpackage_deferred_to_phase5b": subpackage_pending,
        "transitive_bridge_gaps": transitive_gaps,
        "ignore_type_checking_imports": bool(
            tach_cfg.get("ignore_type_checking_imports", True)
        ),
        "forbid_circular_dependencies": forbid_cycles,
    }


def _hardlink_or_copy(src: str, dst: str) -> str:
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)
    return dst


def _create_repo_stage(
    root: Path,
    stage_dir: Path,
    tach_toml_content: str,
) -> Path:
    """Stage source roots via hardlinks so tach scans real paths without root dirt."""
    cfg = tomllib.loads(tach_toml_content)
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc", "*.egg-info")
    for rel_root in cfg.get("source_roots", []):
        src = root / str(rel_root)
        dst = stage_dir / str(rel_root)
        if not src.is_dir():
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(src, dst, copy_function=_hardlink_or_copy, ignore=ignore)
    (stage_dir / "tach.toml").write_text(tach_toml_content, encoding="utf-8")
    return stage_dir


def _located_errors(diags: list[Diagnostic]) -> list[Diagnostic]:
    return [d for d in diags if d.severity == "error" and bool(d.path)]


@dataclass(frozen=True)
class _TachProbeSpec:
    probe_id: str
    description: str
    files: dict[str, str]
    tach_toml: str
    expected_code: str
    negative_control_toml: str | None = None


def _run_tach_probe(
    spec: _TachProbeSpec,
    *,
    pin: ToolPin,
    tmp_dir: Path,
) -> FaultProbeResult:
    probe_dir = tmp_dir / f"probe-{spec.probe_id}"
    probe_dir.mkdir(parents=True, exist_ok=True)
    for rel_path, content in spec.files.items():
        target = probe_dir / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    (probe_dir / "tach.toml").write_text(spec.tach_toml, encoding="utf-8")
    rc, _, stdout, stderr = run_timed(
        _tach_check_command(pin), cwd=probe_dir, timeout=60
    )
    diags, empty_scan, valid_json = parse_tach_json(stdout, probe_dir)
    loc_errors = _located_errors(diags)
    matched = [d for d in loc_errors if d.code == spec.expected_code]
    caught = valid_json and (not empty_scan) and rc == 1 and bool(matched)
    code = matched[0].code if matched else (loc_errors[0].code if loc_errors else "")

    control_ok = True
    control_note = ""
    if spec.negative_control_toml is not None and caught:
        (probe_dir / "tach.toml").write_text(
            spec.negative_control_toml, encoding="utf-8"
        )
        c_rc, _, c_out, _ = run_timed(
            _tach_check_command(pin), cwd=probe_dir, timeout=60
        )
        c_diags, c_empty, c_valid = parse_tach_json(c_out, probe_dir)
        control_ok = (
            c_valid and (not c_empty) and c_rc == 0 and not _located_errors(c_diags)
        )
        if not control_ok:
            control_note = f"negative control failed (rc={c_rc})"

    passed = caught and control_ok
    notes = (
        control_note
        if control_note
        else ("" if passed else excerpt_stderr(f"rc={rc} {stdout}\n{stderr}"))
    )
    return FaultProbeResult(
        id=spec.probe_id,
        description=spec.description,
        baseline_caught=True,
        candidate_caught=caught,
        candidate_code=code,
        expected_candidate_catch=True,
        passed=passed,
        notes=notes,
    )


def _run_all_tach_probes(pin: ToolPin, tmp_dir: Path) -> list[FaultProbeResult]:
    kernel_platform_toml = "\n".join(
        [
            "exact = false",
            "ignore_type_checking_imports = false",
            "forbid_circular_dependencies = true",
            'source_roots = ["src"]',
            "",
            "[[modules]]",
            'path = "ditto_kernel"',
            "depends_on = []",
            "",
            "[[modules]]",
            'path = "ditto_platform"',
            'depends_on = ["ditto_kernel"]',
            "",
            "[[interfaces]]",
            'from = ["ditto_kernel"]',
            'expose = ["^[A-Za-z][A-Za-z0-9_]*$", '
            + '"^[A-Za-z][A-Za-z0-9_]*\\\\.[A-Za-z][A-Za-z0-9_]*$"]',
            "",
        ]
    )
    capability_toml = "\n".join(
        [
            kernel_platform_toml,
            "[[modules]]",
            'path = "ditto_data"',
            'depends_on = ["ditto_kernel", "ditto_platform"]',
            "",
            "[[modules]]",
            'path = "ditto_strategy"',
            'depends_on = ["ditto_kernel", "ditto_platform"]',
            "",
        ]
    )
    # Acyclic config: mod_a -> mod_b is legal, mod_b -> mod_a via TYPE_CHECKING is NOT.
    tc_strict_toml = "\n".join(
        [
            "exact = false",
            "ignore_type_checking_imports = false",
            "forbid_circular_dependencies = true",
            'source_roots = ["src"]',
            "",
            "[[modules]]",
            'path = "mod_a"',
            'depends_on = ["mod_b"]',
            "",
            "[[modules]]",
            'path = "mod_b"',
            "depends_on = []",
            "",
        ]
    )
    tc_ignore_control_toml = tc_strict_toml.replace(
        "ignore_type_checking_imports = false",
        "ignore_type_checking_imports = true",
    )

    specs = [
        _TachProbeSpec(
            probe_id="kernel_reverse_import",
            description="ditto_kernel importing ditto_platform is rejected",
            files={
                "src/ditto_kernel/__init__.py": "import ditto_platform\n",
                "src/ditto_platform/__init__.py": "VALUE = 1\n",
            },
            tach_toml=kernel_platform_toml,
            expected_code="UndeclaredDependency",
        ),
        _TachProbeSpec(
            probe_id="cross_capability_import",
            description="ditto_strategy directly importing ditto_data is rejected",
            files={
                "src/ditto_kernel/__init__.py": "K = 1\n",
                "src/ditto_platform/__init__.py": "import ditto_kernel\n",
                "src/ditto_data/__init__.py": "import ditto_kernel\nX = 1\n",
                "src/ditto_strategy/__init__.py": "import ditto_data\n",
            },
            tach_toml=capability_toml,
            expected_code="UndeclaredDependency",
        ),
        _TachProbeSpec(
            probe_id="type_checking_hidden_cycle",
            description=(
                "if TYPE_CHECKING: hidden reverse import is caught (negative control)"
            ),
            files={
                "src/mod_a/__init__.py": "import mod_b\nA = 1\n",
                "src/mod_b/__init__.py": "\n".join(
                    [
                        "from typing import TYPE_CHECKING",
                        "if TYPE_CHECKING:",
                        "    import mod_a",
                        "B = 2",
                        "",
                    ]
                ),
            },
            tach_toml=tc_strict_toml,
            expected_code="UndeclaredDependency",
            negative_control_toml=tc_ignore_control_toml,
        ),
        _TachProbeSpec(
            probe_id="interface_private_bypass",
            description="Bypassing [[interfaces]] private kernel symbol is rejected",
            files={
                "src/ditto_kernel/__init__.py": "PUBLIC = 1\n",
                "src/ditto_kernel/_internal.py": "SECRET = 1\n",
                "src/ditto_platform/__init__.py": (
                    "from ditto_kernel._internal import SECRET\n"
                ),
            },
            tach_toml=kernel_platform_toml,
            expected_code="PrivateDependency",
        ),
    ]
    return [_run_tach_probe(spec, pin=pin, tmp_dir=tmp_dir) for spec in specs]


def run_tach_shadow(
    *,
    root: Path = REPO_ROOT,
    include_fault_probes: bool = True,
) -> TrackReport:
    """Execute `tach` shadow check vs `lint-imports` + architecture smells."""
    pin = load_pins()["tach"]
    notes: list[str] = []

    li_rc, li_ms, li_out, li_err = run_timed(
        ["uv", "run", "--no-sync", "lint-imports"],
        cwd=root,
        timeout=300,
    )
    sm_rc, sm_ms, sm_out, sm_err = run_timed(
        [
            "uv",
            "run",
            "--no-sync",
            "python",
            "scripts/architecture/check_architecture_smells.py",
        ],
        cwd=root,
        timeout=300,
    )
    base_rc = li_rc or sm_rc
    base_ms = li_ms + sm_ms
    base_diags: list[Diagnostic] = []
    if base_rc != 0:
        base_diags.append(
            Diagnostic(
                path=".importlinter",
                line=1,
                column=1,
                code="arch-baseline-error",
                severity="error",
                message=excerpt_stderr(f"{li_out}\n{li_err}\n{sm_out}\n{sm_err}"),
            )
        )

    tach_content = TACH_SHADOW_CONFIG.read_text(encoding="utf-8")
    stage_parent = root / ".cache" / "toolchain-shadow"
    stage_parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix="ditto-tach-stage-",
        dir=stage_parent,
    ) as tmp_str:
        tmp_dir = Path(tmp_str)
        stage = _create_repo_stage(root, tmp_dir / "stage", tach_content)
        cand_rc, cand_ms, cand_out, cand_err = run_timed(
            _tach_check_command(pin),
            cwd=stage,
            timeout=180,
        )
        raw_diags, empty_scan, cand_valid = parse_tach_json(cand_out, stage)
        cand_diags = [
            Diagnostic(
                path=d.path.removeprefix(f"{stage.as_posix()}/"),
                line=d.line,
                column=d.column,
                code=d.code,
                severity=d.severity,
                message=d.message,
            )
            for d in raw_diags
        ]
        cand_tool_error = (
            empty_scan
            or (not cand_valid)
            or (cand_rc not in {0, 1})
            or (cand_rc != 0 and not cand_diags)
        )
        if empty_scan:
            notes.append(
                "tach reported NoFirstPartyImportsFound; failing closed as tool_error."
            )

        probe_results = (
            _run_all_tach_probes(pin, tmp_dir) if include_fault_probes else []
        )

    parity = diff_diagnostics(
        base_diags, cand_diags, candidate_tool_error=cand_tool_error
    )
    closure_audit = audit_transitive_contracts(
        root / ".importlinter",
        TACH_SHADOW_CONFIG,
    )
    gaps = closure_audit["transitive_bridge_gaps"]
    if gaps:
        notes.append(
            f"Transitive-closure audit found {len(gaps)} contracts with "
            + "intermediate-module bridges; address in Phase 5B tach.toml."
        )
    else:
        verified = closure_audit["verified_in_shadow_graph"]
        total = closure_audit["total_importlinter_contracts"]
        deferred = len(closure_audit["subpackage_deferred_to_phase5b"])
        notes.append(
            f"Transitive-closure audit: {verified}/{total} contracts verified "
            + f"with 0 bridge gaps ({deferred} subpackage contracts deferred)."
        )

    return TrackReport(
        schema_version=SCHEMA_VERSION,
        track="tach",
        commit_sha=git_head_sha(root),
        timestamp_utc=utc_now_iso(),
        platform=host_platform_label(),
        tool_pin=asdict(pin),
        baseline=asdict(
            CommandSummary(
                command="lint-imports + check_architecture_smells.py",
                exit_code=base_rc,
                duration_ms=base_ms,
                diagnostic_count=len(base_diags),
                error_count=len(base_diags),
                stderr_excerpt=excerpt_stderr(f"{li_err}\n{sm_err}"),
            )
        ),
        candidate=asdict(
            CommandSummary(
                command=f"tach {pin.version} check --output json",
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
        extra={
            "baseline_breakdown_ms": {
                "lint_imports": li_ms,
                "architecture_smells": sm_ms,
            },
            "contract_closure_audit": closure_audit,
        },
        notes=notes,
    )
