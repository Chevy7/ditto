"""Contract tests for offline, reproducible Web schema generation."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from collections.abc import Mapping
from pathlib import Path

import pytest
from tooling.contracts import generate_web_schema as gws
from tooling.dev.toolchain import node_executable


def _write_snap(tmp_path: Path, body: Mapping[str, object]) -> Path:
    snap = tmp_path / "v1.json"
    snap.write_text(json.dumps(body, sort_keys=True), encoding="utf-8")
    return snap


def _doc(
    paths: Mapping[str, object], comps: Mapping[str, object] | None = None
) -> dict[str, object]:
    out: dict[str, object] = {
        "openapi": "3.1.0",
        "info": {"title": "T", "version": "1"},
        "paths": paths,
    }
    if comps is not None:
        out["components"] = comps
    return out


def test_header_refs_and_immutable_candidate_generation(tmp_path: Path) -> None:
    hdr = gws.generated_header(schema_sha256="a" * 64, generator_version="7.13.0")
    assert hdr.startswith("/**\n * DO NOT EDIT")
    assert f"Schema SHA-256: {'a' * 64}" in hdr
    assert "Generator: openapi-typescript 7.13.0" in hdr
    gws.assert_local_only_references(
        {"components": {"schemas": {"X": {"$ref": "#/components/schemas/Ok"}}}}
    )
    for ref in (
        "https://example.invalid/s.json",
        "http://example.invalid/s.json",
        "file:///tmp/s.json",
        "//example.invalid/s.json",
        "./s.json#/components/schemas/X",
    ):
        with pytest.raises(gws.RemoteReferenceError, match="external"):
            gws.assert_local_only_references(
                {"components": {"schemas": {"X": {"$ref": ref}}}}
            )

    ok_200 = {"200": {"description": "ok", "content": {"application/json": {}}}}
    snap = _write_snap(tmp_path, _doc({"/api/v1/orig": {"get": {"responses": ok_200}}}))
    orig, seen = snap.read_bytes(), []

    def mutating_gen(src: Path, out: Path) -> None:
        seen.append((src, out))
        snap.write_text(json.dumps(_doc({})), encoding="utf-8")
        assert src.read_bytes() == orig
        out.write_text("export interface paths {}\n", encoding="utf-8")

    types, runtime = gws.generate_candidates_bytes(
        snapshot_path=snap, generator_version="7.13.0", run_generator=mutating_gen
    )
    digest = hashlib.sha256(orig).hexdigest().encode()
    assert seen[0][0] != snap.resolve()
    assert not seen[0][1].exists()
    assert digest in types
    assert digest in runtime
    assert b'"get /api/v1/orig"' in runtime
    assert types.endswith(b"export interface paths {}\n")

    out = tmp_path / "schema.d.ts"
    out.write_bytes(b"stale\n")
    with pytest.raises(gws.GeneratedSchemaMismatchError):
        gws.check_generated_schema(out, b"current\n")
    assert out.read_bytes() == b"stale\n"


def test_runtime_operation_contracts_refs_and_cycle_rejection(tmp_path: Path) -> None:
    doc = json.loads(
        '{"openapi":"3.1.0","info":{"title":"T","version":"1"},"components":{'
        '"responses":{"Txt":{"description":"t","content":'
        '{"text/plain; charset=UTF-8":{}}}},'
        '"pathItems":{"St":{"get":{"responses":{"200":{"description":"ok",'
        '"content":{"application/json":{}}}}}}},'
        '"parameters":{"Lim":{"name":"limit","in":"query","schema":{"type":"integer"}}}},'
        '"paths":{"x-owner":{"team":"contract"},'
        '"/api/v1/status":{"$ref":"#/components/pathItems/St"},'
        '"/api/v1/items/{item_id}":{"parameters":['
        '{"name":"X-Tenant","in":"header","schema":{"type":"string"}},'
        '{"name":"item_id","in":"path","schema":{"type":"string"}}],'
        '"get":{"parameters":[{"$ref":"#/components/parameters/Lim"}],'
        '"responses":{"2XX":{"$ref":"#/components/responses/Txt"},'
        '"default":{"description":"err","content":{"application/problem+json":{}}},'
        '"x-note":{"k":"v"}}}}}}'
    )
    text = gws.generate_operation_contracts_bytes(
        snapshot_path=_write_snap(tmp_path, doc)
    ).decode()
    for frag in (
        "DO NOT EDIT: generated from contracts/openapi/v1.json",
        '"get /api/v1/status"',
        '"2XX": ["text/plain;charset=utf-8"]',
        '"default": ["application/problem+json"]',
        "export const operationRequestContracts",
        '"header": ["X-Tenant"]',
        '"path": ["item_id"]',
        '"query": ["limit"]',
    ):
        assert frag in text
    assert "x-owner" not in text
    assert "x-note" not in text
    sse_doc = _doc(
        {
            "/api/v1/stream": {
                "get": {
                    "responses": {
                        "200": {
                            "description": "sse",
                            "content": {
                                "text/event-stream": {
                                    "x-ditto-sse-data-schema": {
                                        "$ref": "#/components/schemas/Evt"
                                    }
                                }
                            },
                        }
                    }
                }
            }
        },
        {"schemas": {"Evt": {"type": "object", "properties": {"id": {}, "ts": {}}}}},
    )
    sse_out = gws.generate_operation_contracts_bytes(
        snapshot_path=_write_snap(tmp_path, sse_doc)
    ).decode()
    assert '"get /api/v1/stream": {"dataSchema": "#/components/schemas/Evt"' in sse_out
    assert '"fields": ["id", "ts"]' in sse_out
    bad_sse = _doc(
        {
            "/s": {
                "get": {
                    "responses": {
                        "200": {
                            "description": "s",
                            "content": {"text/event-stream": {}},
                        }
                    }
                }
            }
        }
    )
    with pytest.raises(gws.CodegenError, match=r"missing \$ref"):
        gws.generate_operation_contracts_bytes(
            snapshot_path=_write_snap(tmp_path, bad_sse)
        )

    for raw, pat in (
        (
            '{"/x":{"get":{"responses":{"20x":{"description":"bad"}}}}}',
            "invalid status",
        ),
        (
            '{"/x":{"get":{"responses":{"200":{"$ref":"#/components/responses/A"}}}}}',
            "cyclic",
        ),
        ('{"/x":{"$ref":"#/components/pathItems/A"}}', "cyclic"),
    ):
        comps = json.loads(
            '{"responses":{"A":{"$ref":"#/components/responses/B"},'
            '"B":{"$ref":"#/components/responses/A"}},'
            '"pathItems":{"A":{"$ref":"#/components/pathItems/B"},'
            '"B":{"$ref":"#/components/pathItems/A"}}}'
        )
        body = _doc(json.loads(raw), comps if pat == "cyclic" else None)
        with pytest.raises(gws.CodegenError, match=pat):
            gws.generate_operation_contracts_bytes(
                snapshot_path=_write_snap(tmp_path, body)
            )


def test_local_generator_ts6_bridge_and_hash_path_loader(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    schema = json.loads(
        '{"200":{"description":"ok","content":{"application/json":{"schema":'
        '{"type":"object","required":["status"],"properties":{"status":{"type":"string"}}}}}}}'
    )
    snap = _write_snap(
        tmp_path, _doc({"/api/v1/health": {"get": {"responses": schema}}})
    )
    ver, gen = gws.local_generator()
    out = gws.generate_candidate_bytes(
        snapshot_path=snap, generator_version=ver, run_generator=gen
    ).decode()
    assert ver == gws.EXPECTED_GENERATOR_VERSION
    assert '"/api/v1/health"' in out
    assert "status: string;" in out

    co = tmp_path / "checkout#42"
    (co / "tooling").mkdir(parents=True)
    (co / "tooling/contracts").symlink_to(gws._TS6_LOADER.parent)
    (co / "node_modules").symlink_to(gws._ROOT / "node_modules")
    loader = (co / "tooling/contracts/openapi-typescript-compat-loader.mjs").as_uri()
    probe = (
        'import ts from "typescript";import {createRequire} from "node:module";'
        'const tsCjs=createRequire(import.meta.url)("typescript");'
        'if(typeof ts.factory?.createKeywordTypeNode!=="function"'
        '||typeof tsCjs.factory?.createKeywordTypeNode!=="function")'
        'throw new Error("no factory");'
        "console.log(JSON.stringify({esm:ts.version,cjs:tsCjs.version}));"
    )
    cmd = [
        node_executable(gws._ROOT),
        "--import",
        loader,
        "--input-type=module",
        "--eval",
        probe,
    ]
    env = {**os.environ, "NODE_PRESERVE_SYMLINKS": "1"}
    res = subprocess.run(  # noqa: S603 - pinned local node binary
        cmd, cwd=tmp_path, env=env, capture_output=True, text=True, check=False
    )
    assert res.returncode == 0, res.stderr
    vers = json.loads(res.stdout.strip())
    assert vers["esm"].startswith("6.")
    assert vers["cjs"] == vers["esm"]

    monkeypatch.setattr(gws, "_TS6_ENTRY", tmp_path / "missing-typescript6.js")
    with pytest.raises(gws.CodegenError, match="typescript6"):
        gws.local_generator()
