# API Contract Agent Guide

## Ownership

`contracts/openapi/v1.json` is the only cross-language API contract. FastAPI in
`apps/backend` is its semantic provider; `apps/web/src/api` is the typed
consumer. The snapshot and generated TypeScript are checked-in derived files,
not hand-edited sources.

Ditto ships as a single-origin local workstation (`ditto serve` or a single
container image). Web builds embed the exact four-field commit identity
`{ productVersion, gitSha, apiContractVersion: "v1", apiContractSha256 }` and
verify it against `/api/v1/system/status` at runtime: major contract version
mismatch fails closed (`API_CONTRACT_INCOMPATIBLE`), while single-commit
`apiContractSha256` / `gitSha` / `productVersion` drift across a local
upgrade surfaces the deterministic top-bar refresh prompt. Multi-cohort
`compatibility-policy.json` and `approved-breaks.yaml` are retired.

## Required flow

1. For route, DTO, status, content-type or compatibility changes, read
   [OpenAPI compatibility](openapi/README.md) and update all in-repo consumers
   atomically in the same PR.
2. Keep `operationId` explicit, unique and stable.
3. Export from the side-effect-free app factory to a temporary file and compare
   canonical bytes against `contracts/openapi/v1.json`.
4. Run Redocly strict lint and review advisory `oasdiff` output against merge
   base/release baselines.
5. Generate TypeScript and runtime operation-response metadata from the local
   snapshot into temporary paths. Require zero diff with both
   `apps/web/src/api/generated/schema.d.ts` and
   `apps/web/src/api/generated/operation-contracts.ts`.
6. Verify that typed transport rejects any undeclared 2xx success status or
   response media type before feature adapters run; non-2xx errors normalize
   into RFC 9457 `ApiError`, and request parameter shapes are enforced
   statically from `schema.d.ts`.
7. Verify feature adapter tests and production-mode system E2E.

Never generate from a running server or network URL, never create broad lint
ignores, and never use mock-only evidence for live behavior.

Run `task check-contract` before completion.
