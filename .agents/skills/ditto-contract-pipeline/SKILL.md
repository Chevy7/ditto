---
name: ditto-contract-pipeline
description: Use for Ditto FastAPI routes, Pydantic HTTP DTOs, OpenAPI snapshot exports, Redocly/oasdiff compatibility checks, Web generated schema/operation-contracts, typed transport, feature adapters, routeTree generation, or integrator single-writer lease updates. Enforces exact cross-stack pipeline ordering and zero hand-edited generated artifacts.
---

# Ditto Cross-Stack Contract Pipeline

`contracts/openapi/v1.json` is the single cross-language API contract between FastAPI (`apps/backend`) and the React/TypeScript SPA (`apps/web`). Every change flows strictly one way:

`FastAPI routes & models -> side-effect-free export_openapi -> contracts/openapi/v1.json -> Redocly + oasdiff -> openapi-typescript + operation-contracts -> typed transport -> feature adapter -> view model UI`

Read [references/pipeline-checklist.md](references/pipeline-checklist.md) for lease-protected paths, `approved-breaks.yaml` single-use rules, and compatibility pitfalls before editing contract surfaces.

## Execute the pipeline in order

1. **Acquire the integrator lease** before mutating `contracts/**`, `apps/web/src/api/generated/**`, `apps/web/src/routeTree.gen.ts`, or lockfiles:
   ```bash
   task integrator-lease -- acquire --owner <agent-id> --task <ticket-id> --ttl-seconds 1800
   ```
2. **Edit FastAPI routes/DTOs in `apps/backend/src/ditto_apps/`**:
   - Assign every public route an explicit, globally unique `operation_id` matching `^[a-z][a-z0-9_]*$`.
   - Keep `openapi_contract.py` side-effect-free (zero DB/network/env I/O during schema export).
   - Preserve the standard error envelope (`ErrorResponse`) and `X-Ditto-API-Contract-Version` contract header.
3. **Regenerate snapshot and Web bindings via authoritative generators** (never hand-edit generated files):
   ```bash
   uv run --no-sync python -m tooling.contracts.export_openapi --write
   pnpm --dir apps/web run gen:api --write
   ```
   Run both from the worktree root: the lease hook authorizes protected writes by the shell's working directory.
   If Web routes under `apps/web/src/routes/` changed, also run `pnpm --dir apps/web run routes:generate`.
4. **Adapt typed transport, feature adapters, and UI view models** in the same batch:
   - Keep `apps/web/src/api/transport.ts` rejecting undeclared 2xx statuses or media types before adapters run.
   - Update affected feature adapters and unit/type tests; keep UI components consuming view models rather than raw wire payloads.
5. **Verify every contract and cross-stack gate**, then release the lease:
   ```bash
   task check-contract
   task web-quality
   task integrator-lease -- release
   ```

## Completion criteria

- `contracts/openapi/v1.json`, `apps/web/src/api/generated/schema.d.ts`, and `apps/web/src/api/generated/operation-contracts.ts` match generator output byte-for-byte.
- `task check-contract` passes (Redocly strict lint, `oasdiff` against merge base/release baseline, `test_openapi_conformance.py`, `test_validation_error_compatibility.py`, and `cohort-compatibility-check`).
- Any maintainer-approved break registered in `contracts/openapi/approved-breaks.yaml` has exact `(id, fingerprint)` parity with zero unconsumed leftovers; see [OpenAPI compatibility](../../../contracts/openapi/README.md).
- Integrator lease is released and working tree has zero untracked temp artifacts.
