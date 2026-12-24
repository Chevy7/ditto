---
name: ditto-contract-pipeline
description: Use for Ditto FastAPI routes, Pydantic HTTP DTOs, OpenAPI snapshot exports, Redocly/oasdiff compatibility checks, Web generated schema/operation-contracts, typed transport, feature adapters, routeTree generation, or integrator single-writer lease updates. Enforces exact cross-stack pipeline ordering and zero hand-edited generated artifacts.
---

# Ditto Cross-Stack Contract Pipeline

`contracts/openapi/v1.json` is the single cross-language API contract between FastAPI (`apps/backend`) and the React/TypeScript SPA (`apps/web`). Every contract change flows strictly one way:

`FastAPI routes & models -> side-effect-free export_openapi -> contracts/openapi/v1.json -> Redocly + oasdiff -> openapi-typescript + operation-contracts -> typed transport -> feature adapter -> view model UI`

Read [references/pipeline-checklist.md](references/pipeline-checklist.md) when touching lease-protected surfaces, resolving `oasdiff` / `approved-breaks.yaml` compatibility gates, or debugging generator/runtime transport checks.

## Match workflow to change scope

- **Read-only audit or Web consumer update on existing wire fields**: Do not acquire the lease or regenerate OpenAPI. Verify `contracts/openapi/v1.json`, `apps/web/src/api/transport.ts`, feature adapters/ViewModels, and run affected Web checks (`task web-static-check` and related Vitest tests).
- **Web route files only (`apps/web/src/routes/**`)**: Acquire the integrator lease, run `pnpm --dir apps/web run routes:generate` from worktree root, run `task check-changed` while holding the lease, then release it.
- **FastAPI route or Pydantic HTTP DTO contract changes**: Run the full five-step pipeline below in one atomic delivery batch.

## Execute the full contract pipeline in order

1. **Acquire the integrator lease** before mutating `contracts/**`, `apps/web/src/api/generated/**`, `apps/web/src/routeTree.gen.ts`, or lockfiles:
   ```bash
   task integrator-lease -- acquire --owner <agent-id> --task <ticket-id> --ttl-seconds 1800
   ```
2. **Edit FastAPI routes/DTOs in `apps/backend/src/ditto_apps/`**:
   - Assign every public route an explicit, globally unique `<tag>_<verb>_<resource>` `operation_id` matching `^[a-z][a-z0-9_]*$` prefixed by its primary OpenAPI tag.
   - Keep `openapi_contract.py` side-effect-free (zero DB/network/env I/O during schema export).
   - Preserve `ErrorResponse` (RFC 9457 `422` field details) and `X-Ditto-API-Contract-Version`.
3. **Regenerate snapshot and Web bindings via authoritative generators** from worktree root (never hand-edit generated files):
   ```bash
   uv run --no-sync python -m tooling.contracts.export_openapi --write
   pnpm --dir apps/web run gen:api --write
   ```
   If Web routes under `apps/web/src/routes/` also changed, run `pnpm --dir apps/web run routes:generate`.
4. **Adapt typed transport, feature adapters, and UI view models** in the same batch:
   - Keep `apps/web/src/api/transport.ts` rejecting undeclared 2xx statuses or media types before adapters run.
   - Map wire `snake_case` DTOs into `camelCase` ViewModels in `features/<domain>/model/`; keep `.tsx` components free of raw wire fields.
5. **Verify while holding the lease, then release**:
   ```bash
   task check-contract
   task web-quality
   task check-changed
   task integrator-lease -- release
   ```
   Keep the lease active until `task check-changed` finishes (or protected changes are committed), because `check-changed` validates active lease ownership on uncommitted protected diffs. Before requesting review on committed contract changes, run `task verify-push -- --full`.

## Completion criteria

- `contracts/openapi/v1.json`, `apps/web/src/api/generated/schema.d.ts`, and `apps/web/src/api/generated/operation-contracts.ts` match generator output byte-for-byte.
- `task check-contract` and `task check-changed` pass; any approved break in `contracts/openapi/approved-breaks.yaml` has exact `(id, fingerprint)` parity with zero unconsumed leftovers (see [OpenAPI compatibility](../../../contracts/openapi/README.md)).
- Integrator lease is released after working-tree verification completes, with zero untracked temp artifacts.
