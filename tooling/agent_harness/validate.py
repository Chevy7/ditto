#!/usr/bin/env python3
"""Validate canonical multi-host agent harness, skills, hooks, and pnpm policy."""

from __future__ import annotations

import json
import re
import sys
import tomllib
from pathlib import Path
from urllib.parse import unquote

import yaml

ROOT = Path(__file__).resolve().parents[2]
if __package__ in {None, ""} and str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tooling.agent_harness.policy import (  # noqa: E402
    forbidden_package_manager_paths,
    policy_liveness_targets,
    repository_paths,
)

SKILL_REGISTRY = ROOT / ".agents/skills/registry.toml"
BANNED_WORKFLOW = re.compile(
    "|".join(("super" + "powers:", "python-" + "development:", "unit-" + "testing:"))
)
MAX_TEXT_BYTES, _MAX_NAME, _MAX_DESC, _MAX_LINES = 2_000_000, 64, 1024, 500
_CAPS_S = (
    "analysis,application,backtest,data,execution,features,"
    "kernel,platform,portfolio,risk,strategy"
)
EXPECTED_CAPABILITIES = frozenset(_CAPS_S.split(","))
HOOK_EVENTS = {"PreToolUse", "PostToolUse", "Stop"}
_EVENT_ARG = {"PreToolUse": "pre-tool", "PostToolUse": "post-tool", "Stop": "stop"}
_EVENT_MATCHERS = {
    "PreToolUse": {"Bash", "Edit", "Write", "apply_patch"},
    "PostToolUse": {"Edit", "Write", "apply_patch"},
    "Stop": set(),
}
_LOCAL_GUIDE_DIRS = ("apps/backend", "apps/web", "contracts")
_IH = "tooling/agent_harness/interactive.py"
_HOST_CMD_BASE = {
    "codex": f'/usr/bin/env python3 "$(git rev-parse --show-toplevel)/{_IH}"',
    "zcode": f'/usr/bin/env python3 "${{ZCODE_PROJECT_DIR}}/{_IH}"',
}
_SKILL_RE = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
_FENCE_RE = re.compile(r"```.*?```", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
_MD_LINK_RE = re.compile(r"(?<!!)\[[^\]]+\]\(([^)\s]+)(?:\s+[\"'][^\"']*[\"'])?\)")
_HEADING_RE = re.compile(r"^#{1,6}\s+(.+?)\s*#*\s*$")


def parse_frontmatter(path: Path) -> dict[str, object]:
    lines = path.read_text("utf-8").splitlines()
    if not lines or lines[0] != "---":
        raise ValueError("missing opening frontmatter delimiter")
    try:
        val = yaml.safe_load("\n".join(lines[1 : lines.index("---", 1)]))
    except (ValueError, yaml.YAMLError) as exc:
        raise ValueError(f"invalid frontmatter: {exc}") from exc
    if not isinstance(val, dict):
        raise ValueError("frontmatter must be a mapping")
    return val


def load_skill_registry(path: Path = SKILL_REGISTRY) -> dict[str, str]:
    loaded = tomllib.loads(path.read_text("utf-8"))
    entries = loaded.get("skills")
    if loaded.get("schema_version") != 1 or not isinstance(entries, list):
        raise ValueError(
            "skill registry must have schema_version=1 and [[skills]] list"
        )
    reg: dict[str, str] = {}
    for idx, e in enumerate(entries):
        if not isinstance(e, dict) or set(e) != {"name", "owner"}:
            raise ValueError(f"skill registry entry {idx} must contain name and owner")
        name, owner = e.get("name"), e.get("owner")
        bad = (
            not isinstance(name, str)
            or not name
            or owner not in {"backend", "web", "cross-stack"}
            or name in reg
        )
        if bad:
            raise ValueError(f"invalid or duplicate skill registry entry: {e!r}")
        reg[name] = owner
    return reg


def _load_json(path: Path, errors: list[str]) -> dict[str, object] | None:
    try:
        loaded = json.loads(path.read_text("utf-8"))
    except (FileNotFoundError, json.JSONDecodeError) as exc:
        errors.append(f"invalid JSON {path.relative_to(ROOT)}: {exc}")
        return None
    if not isinstance(loaded, dict):
        errors.append(f"JSON root must be an object: {path.relative_to(ROOT)}")
        return None
    return loaded


def _check_skill(src: Path, name: str, errors: list[str]) -> None:
    sf = src / name / "SKILL.md"
    if not sf.is_file():
        errors.append(f"{name}: missing SKILL.md")
        return
    try:
        fm = parse_frontmatter(sf)
    except ValueError as exc:
        errors.append(f"{name}: {exc}")
        return
    if fm.get("name") != name or len(name) > _MAX_NAME or not _SKILL_RE.fullmatch(name):
        errors.append(f"{name}: invalid agentskills.io name")
    desc = fm.get("description")
    if not isinstance(desc, str) or not desc.strip() or len(desc) > _MAX_DESC:
        errors.append(f"{name}: description must be 1..{_MAX_DESC} chars")
    if len(sf.read_text("utf-8").splitlines()) >= _MAX_LINES:
        errors.append(f"{name}: SKILL.md reaches {_MAX_LINES} lines")
    if (meta := src / name / "agents/openai.yaml").is_file():
        try:
            if not isinstance(yaml.safe_load(meta.read_text("utf-8")), dict):
                errors.append(f"{name}: openai.yaml must be a mapping")
        except yaml.YAMLError as exc:
            errors.append(f"{name}: invalid openai.yaml: {exc}")


def _validate_host_event(
    hooks: dict[object, object], host: str, event: str, errors: list[str]
) -> None:
    box = hooks.get("events") if host == "zcode" else hooks
    entries = box.get(event) if isinstance(box, dict) else None
    if not isinstance(entries, list) or not entries:
        errors.append(f"{host} {event} requires an active shared hook")
        return
    exp_cmd = f"{_HOST_CMD_BASE[host]} --host {host} --event {_EVENT_ARG[event]}"
    covered, active = set(), False
    for entry in entries:
        ok_e = (
            isinstance(entry, dict)
            and isinstance(m := entry.get("matcher", ""), str)
            and isinstance(cmds := entry.get("hooks"), list)
        )
        if not ok_e:
            errors.append(f"{host} {event} has invalid entry/matcher/hooks")
            continue
        for h in cmds:
            if (
                not isinstance(h, dict)
                or h.get("type") != "command"
                or h.get("command") != exp_cmd
            ):
                continue
            t = h.get("timeout")
            if not isinstance(t, (int, float)) or isinstance(t, bool) or t <= 0:
                errors.append(f"{host} {event} shared hook needs positive timeout")
                continue
            dis = h.get("async") is True or (
                host == "zcode"
                and (h.get("enabled") is False or entry.get("enabled") is False)
            )
            if dis:
                errors.append(
                    f"{host} {event} shared hook must be synchronous and enabled"
                )
                continue
            try:
                rx = re.compile(m)
            except re.error:
                errors.append(f"{host} {event} has invalid matcher regex")
                continue
            active = True
            covered.update(
                tl for tl in _EVENT_MATCHERS[event] if not m or rx.search(tl)
            )
    if not active or not _EVENT_MATCHERS[event] <= covered:
        errors.append(f"{host} {event} must invoke shared hook for required tools")


def _validate_hosts(errors: list[str]) -> None:
    for host, rel in (("codex", ".codex/hooks.json"), ("zcode", ".zcode/config.json")):
        if (cfg := _load_json(ROOT / rel, errors)) is None:
            continue
        if not isinstance(hooks := cfg.get("hooks"), dict):
            errors.append(f"{host} hooks must be an object")
            continue
        if host == "zcode" and hooks.get("enabled") is not True:
            errors.append("zcode hooks must set enabled to true; file hooks are inert")
        for ev in sorted(HOOK_EVENTS):
            _validate_host_event(hooks, host, ev, errors)
    if not (ROOT / _IH).is_file():
        errors.append("shared hook target is missing")


def _validate_configs(errors: list[str]) -> None:
    _validate_hosts(errors)
    py_ver: object = None
    for p in (ROOT / "pyproject.toml", SKILL_REGISTRY):
        try:
            parsed = tomllib.loads(p.read_text("utf-8"))
            if p.name == "pyproject.toml":
                py_ver = parsed.get("project", {}).get("version")
        except (FileNotFoundError, tomllib.TOMLDecodeError) as exc:
            errors.append(f"invalid TOML {p.relative_to(ROOT)}: {exc}")
    try:
        ws = yaml.safe_load((ROOT / "pnpm-workspace.yaml").read_text("utf-8"))
        if not isinstance(ws, dict) or ws.get("onlyBuiltDependencies") != []:
            errors.append("pnpm-workspace.yaml must declare onlyBuiltDependencies: []")
    except (FileNotFoundError, yaml.YAMLError) as exc:
        errors.append(f"invalid pnpm-workspace.yaml: {exc}")
    rp, wp = (
        _load_json(ROOT / "package.json", errors),
        _load_json(ROOT / "apps/web/package.json", errors),
    )
    if rp and wp and len({py_ver, rp.get("version"), wp.get("version")}) > 1:
        errors.append("pyproject.toml/package.json versions must match")
    if (
        any(ROOT.glob("packages/*/pyproject.toml"))
        or (ROOT / "apps/backend/pyproject.toml").exists()
    ):
        errors.append("single-package policy forbids nested pyproject.toml files")


def _validate_inputs(errors: list[str]) -> None:
    try:
        inputs = tomllib.loads(
            (ROOT / ".knowledge-policy.toml").read_text("utf-8")
        ).get("machine_inputs")
    except (FileNotFoundError, tomllib.TOMLDecodeError) as exc:
        errors.append(f"invalid knowledge policy: {exc}")
        return
    if not isinstance(inputs, list) or not inputs:
        errors.append("knowledge policy machine_inputs must be a nonempty list")
        return
    for pat in inputs:
        matches = list(ROOT.glob(pat)) if isinstance(pat, str) and pat else []
        if not matches:
            errors.append(f"machine input missing: {pat!r}")
        for m in matches:
            if (
                m.is_symlink()
                or not m.is_file()
                or not m.resolve().is_relative_to(ROOT)
            ):
                errors.append(f"invalid machine input file: {m}")


def _validate_legacy(errors: list[str]) -> None:
    errors.extend(
        f"legacy harness path: {r}"
        for r in (".claude", ".factory")
        if (ROOT / r).exists()
    )
    for rel in sorted(repository_paths(ROOT)):
        p, parts = ROOT / rel, Path(rel).parts
        if p.name == "CLAUDE.md":
            errors.append(f"legacy harness path: {rel}")
        if (
            p.is_symlink()
            or not p.is_file()
            or p.stat().st_size > MAX_TEXT_BYTES
            or ({"archive", "archieve"} & set(parts))
        ):
            continue
        is_prose = (
            p.suffix in {".md", ".rst"}
            and p.name not in {"AGENTS.md", "SKILL.md"}
            and parts[0] not in {".agents", ".codex", ".zcode"}
            and not (p.stat().st_mode & 0o111)
        )
        if not is_prose:
            try:
                if BANNED_WORKFLOW.search(p.read_text("utf-8")):
                    errors.append(f"legacy workflow dependency in {rel}")
            except UnicodeDecodeError:
                pass


def _md_heading_slugs(path: Path, cache: dict[Path, set[str]]) -> set[str]:
    if (hit := cache.get(path)) is not None:
        return hit
    slugs, counts, in_fence = set(), {}, False
    for raw in path.read_text("utf-8").splitlines():
        if raw.strip().startswith("```"):
            in_fence = not in_fence
        elif not in_fence and (m := _HEADING_RE.match(raw)):
            h = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", m.group(1))
            base = re.sub(r"[^\w\s-]", "", h.replace("`", "").strip().lower()).replace(
                " ", "-"
            )
            n = counts.get(base, 0)
            counts[base] = n + 1
            slugs.add(base if n == 0 else f"{base}-{n}")
    return cache.setdefault(path, slugs)


def _validate_doc_and_policy_refs(errors: list[str]) -> None:
    root, slug_cache = ROOT.resolve(), {}
    docs = (
        root / "AGENTS.md",
        root / "CONTEXT.md",
        root / "docs/engineering/agent-harness.md",
        root / "docs/engineering/toolchain.md",
        root / "docs/engineering/testing.md",
        *(root / d / "AGENTS.md" for d in _LOCAL_GUIDE_DIRS),
        *sorted((root / "packages").glob("*/AGENTS.md")),
        *sorted((root / ".agents/skills").rglob("*.md")),
    )
    for md_file in (p for p in docs if p.is_file()):
        body = _INLINE_CODE_RE.sub("_", _FENCE_RE.sub("", md_file.read_text("utf-8")))
        src = md_file.relative_to(root).as_posix()
        for raw_target in (m.group(1) for m in _MD_LINK_RE.finditer(body)):
            if raw_target.startswith(("http://", "https://", "mailto:", "tel:")):
                continue
            rel, _, anchor = raw_target.partition("#")
            target = md_file if not rel else (md_file.parent / unquote(rel)).resolve()
            if not target.is_relative_to(root) or not target.exists():
                errors.append(f"broken doc link in {src}: {raw_target}")
                continue
            if not anchor or not target.is_file() or target.suffix != ".md":
                continue
            if unquote(anchor).lower() not in _md_heading_slugs(target, slug_cache):
                errors.append(f"broken doc anchor in {src}: {raw_target}")
    exact, prefixes = policy_liveness_targets()
    errors.extend(
        f"dead policy exact path: {p}" for p in exact if not (root / p).is_file()
    )
    dead_pref = (
        p for p in prefixes if not (root / p).exists() and not any(root.glob(f"{p}*"))
    )
    errors.extend(f"dead policy prefix: {p}" for p in dead_pref)


def validate() -> list[str]:
    errors: list[str] = []
    pkgs = ROOT / "packages"
    inst = {p.parent.name for p in pkgs.glob("*/AGENTS.md")}
    dirs = {p.name for p in pkgs.iterdir() if p.is_dir() and (p / "src").is_dir()}
    for lbl, diff in (
        ("missing capability instructions", EXPECTED_CAPABILITIES - inst),
        ("unexpected capability instructions", inst - EXPECTED_CAPABILITIES),
        ("unexpected capability packages", dirs - EXPECTED_CAPABILITIES),
    ):
        if diff:
            errors.append(f"{lbl}: {sorted(diff)}")
    for d in _LOCAL_GUIDE_DIRS:
        if not (ROOT / d / "AGENTS.md").is_file():
            errors.append(f"missing local instructions: {d}/AGENTS.md")
    src = ROOT / ".agents/skills"
    found = {p.name for p in src.iterdir() if p.is_dir()} if src.is_dir() else set()
    try:
        expected = set(load_skill_registry())
    except (FileNotFoundError, tomllib.TOMLDecodeError, ValueError) as exc:
        errors.append(f"invalid skill registry: {exc}")
        expected = set()
    if found != expected:
        errors.append(f"expected skills {sorted(expected)}, found {sorted(found)}")
    for name in sorted(found):
        _check_skill(src, name, errors)
    for fn in (_validate_legacy, _validate_inputs, _validate_configs):
        fn(errors)
    _validate_doc_and_policy_refs(errors)
    pm_bad = forbidden_package_manager_paths(ROOT)
    errors.extend(f"forbidden package-manager file: {p}" for p in pm_bad)
    return errors


def main() -> int:
    errors = validate()
    head = "Harness validation failed:\n" + "\n".join(f"- {e}" for e in errors)
    print(head if errors else "Harness validation passed.")
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
