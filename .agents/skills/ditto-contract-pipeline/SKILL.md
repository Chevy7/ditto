---
name: ditto-contract-pipeline
description: Use for Ditto HTTP or OpenAPI changes, generated Web API bindings, typed transport and feature adapters, route-tree generation or integrator leases. Select checks and writes by scope.
---

# Ditto Cross-Stack Contract Pipeline

`contracts/openapi/v1.json` is the single cross-language API contract between FastAPI (`apps/backend`) and the React/TypeScript SPA (`apps/web`). Every contract change flows strictly one way:

`FastAPI routes & models -> side-effect-free export_openapi -> contracts/openapi/v1.json -> Redocly + oasdiff -> openapi-typescript + operation-contracts -> typed transport -> feature adapter -> view model UI`

Read [references/pipeline-checklist.md](references/pipeline-checklist.md) when touching lease-protected surfaces, resolving `oasdiff` / `approved-breaks.yaml` compatibility gates, or debugging generator/runtime transport checks.

## Match workflow to change scope

- **Review only**. Inspect the requested diff, snapshot, affected adapters and existing evidence. Report gaps without taking a lease, regenerating files or running write-producing tasks.
- **Web consumer edits on existing fields**. Check the wire contract and affected adapters, ViewModels and tests. Use `task check-changed`. Edits under `apps/web/src/api/` select contract checks that can regenerate routes. Check [route freshness](references/pipeline-checklist.md#route-freshness) first. Unprotected edits alone need no lease or OpenAPI regeneration.
- **Web route files only**. If the route tree needs updating, hold the lease for `pnpm --dir apps/web run routes:generate` and `task check-changed`. Follow the same ownership check below before release. Do not regenerate API bindings for a route-tree change alone.
- **HTTP contract changes**. Follow the pipeline below for changes to routes, DTOs, statuses or media types. Read the [compatibility policy](../../../contracts/openapi/README.md) first. Deliver all affected consumers together.

## HTTP contract changes only

1. **Acquire the integrator lease** before any [protected write](../../../tooling/agent_harness/lease.py). Save the returned `lease_id`, `owner` and `task` for this worktree.
   ```bash
   task integrator-lease -- acquire --owner <agent-id> --task <ticket-id> --ttl-seconds 1800
   ```
2. **Edit FastAPI routes/DTOs in `apps/backend/src/ditto_apps/`**:
   - Assign every public route an explicit, globally unique `<tag>_<verb>_<resource>` `operation_id` matching `^[a-z][a-z0-9_]*$` with the [tested prefix](../../../apps/backend/tests/contract/test_openapi_naming_and_aip140_standards.py) `tag.replace("-", "_") + "_"`.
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
5. **Verify under the lease**. Check [route freshness](references/pipeline-checklist.md#route-freshness) before full verification. Reuse equivalent checks already passed on the same inputs. For a new HTTP change, run the following commands.
   ```bash
   task check-changed && task web-quality && task integrator-lease -- status
   ```
   Inspect the final diff. Before `task integrator-lease -- release`, confirm `active` and `owned_by_this_worktree` and match `lease_id`, `owner` and `task` against the acquisition receipt. Recheck status after any delay. Stop on mismatch. Do not share a worktree with a concurrent writer. If the lease expires, acquire again and reverify pending protected edits. Before requesting review on committed contract changes, run `task verify-push -- --full`.

## HTTP contract completion criteria

- `contracts/openapi/v1.json`, `apps/web/src/api/generated/schema.d.ts`, and `apps/web/src/api/generated/operation-contracts.ts` match generator output byte-for-byte.
- `task check-contract`, `task web-quality` and `task check-changed` pass. Verify production-mode system E2E for the committed range, as required by [the contract guide](../../../contracts/AGENTS.md). Confirm any approved break in `contracts/openapi/approved-breaks.yaml` has exact `(id, fingerprint)` parity with zero unconsumed leftovers (see [OpenAPI compatibility](../../../contracts/openapi/README.md)).
- Integrator lease is released after working-tree verification completes, with zero untracked temp artifacts.
