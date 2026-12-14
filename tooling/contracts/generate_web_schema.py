"""Generate and verify Web OpenAPI types from the local canonical snapshot."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import cast
from urllib.parse import unquote

from ditto_platform.foundation.util.io import atomic_bytes_write

from tooling.dev.toolchain import node_executable

_ROOT = Path(__file__).resolve().parents[2]
_DEF_SNAP = _ROOT / "contracts/openapi/v1.json"
_DEF_OUT = _ROOT / "apps/web/src/api/generated/schema.d.ts"
_DEF_RESP = _ROOT / "apps/web/src/api/generated/operation-contracts.ts"
_GEN_PKG = _ROOT / "node_modules/openapi-typescript/package.json"
_GEN_CLI = _ROOT / "node_modules/openapi-typescript/bin/cli.js"
_TS6_LOADER = _ROOT / "tooling/contracts/openapi-typescript-compat-loader.mjs"
_TS6_ENTRY = _ROOT / "node_modules/@typescript/typescript6/lib/typescript.js"
EXPECTED_GENERATOR_VERSION = "7.13.0"
OPERATION_CONTRACT_GENERATOR_VERSION = "4"
_METHODS_S = "delete,get,head,options,patch,post,put,trace"
_METHODS = frozenset(_METHODS_S.split(","))
_STATUS_RE = re.compile(r"^(?:[1-5][0-9]{2}|[1-5]XX|default)$")
_TOK_RE = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")
_LOCS = ("cookie", "header", "path", "query")


class CodegenError(RuntimeError):
    """The local deterministic TypeScript generation contract was violated."""


class RemoteReferenceError(CodegenError):
    """A reference escaped the canonical single-file contract boundary."""


class GeneratedSchemaMismatchError(CodegenError):
    """The committed Web types differ from a fresh local generation."""


Generator = Callable[[Path, Path], None]


def _hdr(sha: str, gen: str) -> str:
    return (
        "/**\n * DO NOT EDIT: generated from contracts/openapi/v1.json.\n"
        f" * Schema SHA-256: {sha}\n * Generator: {gen}\n */\n\n"
    )


def generated_header(*, schema_sha256: str, generator_version: str) -> str:
    """Return provenance header for generated schema.d.ts."""
    return _hdr(schema_sha256, f"openapi-typescript {generator_version}")


def generated_operation_contracts_header(*, schema_sha256: str) -> str:
    """Return provenance header for operation-contracts.ts."""
    return _hdr(
        schema_sha256,
        f"ditto-operation-response-contracts {OPERATION_CONTRACT_GENERATOR_VERSION}",
    )


def _walk_refs(val: object) -> list[str]:
    if isinstance(val, Mapping):
        m = cast("Mapping[object, object]", val)
        h = [r] if isinstance(r := m.get("$ref"), str) else []
        return h + [x for c in m.values() for x in _walk_refs(c)]
    return [x for c in val for x in _walk_refs(c)] if isinstance(val, list) else []


def assert_local_only_references(schema: object) -> None:
    """Require every reference to stay inside the one canonical JSON file."""
    if ext := sorted(r for r in _walk_refs(schema) if not r.startswith("#")):
        raise RemoteReferenceError(f"external $ref is forbidden: {', '.join(ext)}")


def load_local_schema(snapshot_path: Path) -> tuple[dict[str, object], bytes]:
    """Read one local JSON snapshot and validate its offline input boundary."""
    resolved = snapshot_path.resolve(strict=True)
    payload = resolved.read_bytes()
    try:
        loaded: object = json.loads(payload)
    except json.JSONDecodeError as err:
        raise CodegenError(f"invalid OpenAPI JSON: {resolved}: {err}") from err
    if not isinstance(loaded, dict):
        raise CodegenError(f"OpenAPI root must be an object: {resolved}")
    schema = cast("dict[str, object]", loaded)
    assert_local_only_references(schema)
    return schema, payload


def _resolve(
    schema: Mapping[str, object], val: object, ctx: str, seen: tuple[str, ...] = ()
) -> Mapping[object, object]:
    if not isinstance(val, Mapping):
        raise CodegenError(f"{ctx} must be an object")
    obj = cast("Mapping[object, object]", val)
    if (ref := obj.get("$ref")) is None:
        return obj
    if not isinstance(ref, str) or ref in seen or not ref.startswith("#/"):
        raise CodegenError(f"{ctx} invalid/cyclic $ref: {ref!r}")
    cur: object = schema
    for raw in unquote(ref[2:]).split("/"):
        tok = raw.replace("~1", "/").replace("~0", "~")
        if isinstance(cur, Mapping) and tok in (
            m := cast("Mapping[object, object]", cur)
        ):
            cur = m[tok]
        else:
            raise CodegenError(f"{ctx} missing pointer target: {ref!r}")
    return _resolve(schema, cur, ctx, (*seen, ref))


def _norm_media(value: str, ctx: str) -> str:
    head, *rest = (p.strip() for p in value.strip().split(";"))
    if head.count("/") != 1:
        raise CodegenError(f"{ctx} invalid media type: {value!r}")
    rt, rs = (p.strip() for p in head.split("/", 1))
    ok = (rt == "*" or bool(_TOK_RE.fullmatch(rt))) and (
        rs == "*" or bool(_TOK_RE.fullmatch(rs))
    )
    if not ok or (rt == "*" and rs != "*"):
        raise CodegenError(f"{ctx} invalid media type: {value!r}")
    params: dict[str, str] = {}
    for seg in rest:
        k, sep, v = seg.partition("=")
        k, v = k.strip().lower(), v.strip()
        if not sep or not _TOK_RE.fullmatch(k) or not v or k in params:
            raise CodegenError(f"{ctx} invalid/dup param: {value!r}")
        params[k] = v.lower() if k == "charset" else v
    sfx = "".join(f";{k}={params[k]}" for k in sorted(params))
    return f"{rt.lower()}/{rs.lower()}{sfx}"


def _proj_resps(
    schema: Mapping[str, object], raw: object, op: str
) -> dict[str, tuple[str, ...]]:
    if not isinstance(raw, Mapping) or not raw:
        raise CodegenError(f"OpenAPI op has no responses: {op}")
    out: dict[str, tuple[str, ...]] = {}
    for st, rv in cast("Mapping[object, object]", raw).items():
        if isinstance(st, str) and st.startswith("x-"):
            continue
        if not isinstance(st, str) or not _STATUS_RE.fullmatch(st):
            raise CodegenError(f"invalid status for {op}: {st!r}")
        cnt = _resolve(schema, rv, f"{op} {st}").get("content")
        if cnt is None:
            out[st] = ()
            continue
        if not isinstance(cnt, Mapping):
            raise CodegenError(f"content must be object for {op} {st}")
        seen: set[str] = set()
        for mt in cast("Mapping[object, object]", cnt):
            if not isinstance(mt, str) or (nm := _norm_media(mt, f"{op} {st}")) in seen:
                raise CodegenError(f"invalid/dup media type for {op} {st}")
            seen.add(nm)
        out[st] = tuple(sorted(seen))
    if not out:
        raise CodegenError(f"no concrete responses for {op}")
    return out


def _proj_params(
    schema: Mapping[str, object], groups: tuple[object, ...], op: str
) -> dict[str, tuple[str, ...]]:
    decl: dict[tuple[str, str], str] = {}
    for grp in groups:
        if grp is None:
            continue
        if not isinstance(grp, list):
            raise CodegenError(f"parameters must be list for {op}")
        for rp in grp:
            p = _resolve(schema, rp, f"{op} param")
            nm, loc = p.get("name"), p.get("in")
            if not (
                isinstance(nm, str) and nm and isinstance(loc, str) and loc in _LOCS
            ):
                raise CodegenError(f"invalid parameter in {op}")
            decl[(loc, nm.lower() if loc == "header" else nm)] = nm
    return {
        loc: tuple(ns)
        for loc in _LOCS
        if (ns := sorted(n for (kl, _), n in decl.items() if kl == loc))
    }


def _js(val: object) -> str:
    return json.dumps(val, ensure_ascii=False, separators=(", ", ": "))


def _proj_event(
    schema: Mapping[str, object], raw: object, op: str
) -> dict[str, object] | None:
    if not isinstance(raw, Mapping):
        return None
    proj: dict[str, object] | None = None
    for st, rv in cast("Mapping[object, object]", raw).items():
        if isinstance(st, str) and st.startswith("x-"):
            continue
        cnt = _resolve(schema, rv, f"{op} {st}").get("content")
        if not isinstance(cnt, Mapping):
            continue
        for mt, med in cast("Mapping[object, object]", cnt).items():
            if (
                not isinstance(mt, str)
                or _norm_media(mt, f"{op} {st}") != "text/event-stream"
            ):
                continue
            if proj is not None:
                raise CodegenError(f"multiple SSE contracts: {op}")
            dref = (
                med.get("x-ditto-sse-data-schema") if isinstance(med, Mapping) else None
            )
            ref = dref.get("$ref") if isinstance(dref, Mapping) else None
            if not isinstance(ref, str):
                raise CodegenError(f"SSE contract missing $ref: {op} {st}")
            props = _resolve(schema, dref, f"{op} {st}").get("properties")
            flds = tuple(sorted(map(str, props))) if isinstance(props, Mapping) else ()
            proj = {
                "dataSchema": ref,
                "fields": flds,
                "mediaType": "text/event-stream",
                "responseStatus": str(st),
            }
    return proj


def _collect_ops(
    schema: Mapping[str, object],
) -> tuple[
    dict[str, dict[str, tuple[str, ...]]],
    dict[str, dict[str, tuple[str, ...]]],
    dict[str, dict[str, object]],
]:
    raw_paths = schema.get("paths")
    if not isinstance(raw_paths, Mapping):
        raise CodegenError("OpenAPI paths must be an object")
    resps, reqs, evts = {}, {}, {}
    for pv, iv in cast("Mapping[object, object]", raw_paths).items():
        if isinstance(pv, str) and pv.startswith("x-"):
            continue
        if not isinstance(pv, str) or not pv.startswith("/"):
            raise CodegenError(f"invalid OpenAPI path: {pv!r}")
        item = _resolve(schema, iv, f"path {pv}")
        for mv, ov in item.items():
            if not isinstance(mv, str) or mv.lower() not in _METHODS:
                continue
            if mv != mv.lower() or not isinstance(ov, Mapping):
                raise CodegenError(f"invalid operation {mv} {pv}")
            op, name = cast("Mapping[object, object]", ov), f"{mv} {pv}"
            r_raw = op.get("responses")
            resps[name] = _proj_resps(schema, r_raw, name)
            reqs[name] = _proj_params(
                schema, (item.get("parameters"), op.get("parameters")), name
            )
            if (ev := _proj_event(schema, r_raw, name)) is not None:
                evts[name] = ev
    return resps, reqs, evts


def _op_contracts_bytes(schema: Mapping[str, object], payload: bytes) -> bytes:
    resps, reqs, evts = _collect_ops(schema)
    sha = hashlib.sha256(payload).hexdigest()
    hdr = generated_operation_contracts_header(schema_sha256=sha).rstrip()
    j = json.dumps
    lines = [hdr, "", "export const operationResponseContracts = {"]
    for op in sorted(resps):
        lines.append(f"  {j(op)}: {{")
        lines.extend(
            f"    {j(st)}: {_js(list(resps[op][st]))}," for st in sorted(resps[op])
        )
        lines.append("  },")
    lines.extend(("} as const;", "", "export const operationRequestContracts = {"))
    for op in sorted(reqs):
        lines.append(f"  {j(op)}: {{")
        if ps := reqs[op]:
            lines.append("    parameters: {")
            lines.extend(f"      {j(loc)}: {_js(list(ps[loc]))}," for loc in sorted(ps))
            lines.append("    },")
        lines.append("  },")
    lines.extend(("} as const;", "", "export const operationEventContracts = {"))
    lines.extend(f"  {j(op)}: {_js(evts[op])}," for op in sorted(evts))
    lines.extend(("} as const;", ""))
    return "\n".join(lines).encode()


def generate_operation_contracts_bytes(*, snapshot_path: Path) -> bytes:
    """Project the canonical schema into deterministic runtime operation metadata."""
    schema, payload = load_local_schema(snapshot_path)
    return _op_contracts_bytes(schema, payload)


def local_generator() -> tuple[str, Generator]:
    """Resolve the exact installed generator without package-manager fallback."""
    if not _GEN_PKG.is_file() or not _GEN_CLI.is_file():
        raise CodegenError("openapi-typescript not installed; run frozen pnpm install.")
    ver = json.loads(_GEN_PKG.read_text("utf-8")).get("version")
    if ver != EXPECTED_GENERATOR_VERSION:
        raise CodegenError(
            f"openapi-typescript mismatch: {EXPECTED_GENERATOR_VERSION} != {ver!r}"
        )
    if not _TS6_LOADER.is_file() or not _TS6_ENTRY.is_file():
        raise CodegenError("@typescript/typescript6 bridge missing locally.")
    node = node_executable(_ROOT)

    def run(source: Path, output: Path) -> None:
        env = {**os.environ, "CI": "1", "NO_COLOR": "1"}
        cmd = [node, "--import", _TS6_LOADER.as_uri(), str(_GEN_CLI)]
        cmd += [str(source), "--output", str(output)]
        subprocess.run(cmd, cwd=output.parent, env=env, check=True)  # noqa: S603

    return EXPECTED_GENERATOR_VERSION, run


def _type_bytes(payload: bytes, version: str, run_gen: Generator) -> bytes:
    sha = hashlib.sha256(payload).hexdigest()
    with tempfile.TemporaryDirectory(prefix="ditto-openapi-types-") as td:
        snap, raw = Path(td) / "openapi.snapshot.json", Path(td) / "schema.raw.d.ts"
        snap.write_bytes(payload)
        snap.chmod(0o444)
        run_gen(snap, raw)
        if not raw.is_file():
            raise CodegenError("openapi-typescript did not create output")
        generated = raw.read_bytes()
    return (
        generated_header(schema_sha256=sha, generator_version=version).encode()
        + generated
    )


def generate_candidate_bytes(
    *, snapshot_path: Path, generator_version: str, run_generator: Generator
) -> bytes:
    """Generate one type candidate from an isolated immutable snapshot."""
    _, payload = load_local_schema(snapshot_path)
    return _type_bytes(payload, generator_version, run_generator)


def generate_candidates_bytes(
    *, snapshot_path: Path, generator_version: str, run_generator: Generator
) -> tuple[bytes, bytes]:
    """Generate types and runtime metadata from one in-memory snapshot."""
    schema, payload = load_local_schema(snapshot_path)
    return (
        _type_bytes(payload, generator_version, run_generator),
        _op_contracts_bytes(schema, payload),
    )


def check_generated_schema(path: Path, candidate: bytes) -> None:
    """Require byte-for-byte reproducibility without changing the worktree."""
    try:
        committed = path.read_bytes()
    except FileNotFoundError as err:
        raise GeneratedSchemaMismatchError(
            f"missing schema: {path}; run --write"
        ) from err
    if committed != candidate:
        exp = hashlib.sha256(candidate).hexdigest()
        act = hashlib.sha256(committed).hexdigest()
        msg = f"schema mismatch: {path} (expected {exp}, found {act}); run --write"
        raise GeneratedSchemaMismatchError(msg)


def main(argv: list[str] | None = None) -> int:
    """Generate through a temporary file and check by default."""
    p = argparse.ArgumentParser(description=__doc__)
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--write", action="store_true")
    for f, d in (
        ("--schema", _DEF_SNAP),
        ("--output", _DEF_OUT),
        ("--response-output", _DEF_RESP),
    ):
        p.add_argument(f, type=Path, default=d)
    a = p.parse_args(argv)
    try:
        ver, gen = local_generator()
        cand, rcand = generate_candidates_bytes(
            snapshot_path=a.schema, generator_version=ver, run_generator=gen
        )
        out, rout = a.output.resolve(), a.response_output.resolve()
        if out == rout:
            raise CodegenError("generated type and response outputs must be distinct")
        if a.write:
            atomic_bytes_write(cand, out)
            atomic_bytes_write(rcand, rout)
            sys.stdout.write(f"Updated: {out}\nUpdated: {rout}\n")
        else:
            check_generated_schema(out, cand)
            check_generated_schema(rout, rcand)
            sys.stdout.write(f"Reproducible: {out}\nReproducible: {rout}\n")
    except (CodegenError, OSError, subprocess.CalledProcessError) as err:
        sys.stderr.write(f"{err}\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
