# API Contract Agent Guide

## Ownership

`contracts/openapi/v1.json` is the only cross-language API contract. FastAPI in
`apps/backend` is its semantic provider; `apps/web/src/api` is the typed
consumer. The snapshot and generated TypeScript are checked-in derived files,
not hand-edited sources.

`contracts/cohorts/compatibility-policy.json` is the release compatibility
allowlist. Its SHA-256 sidecar is mandatory; `current` is materialized from the
exact Web build identity. The release-cohort registration chain was retired in
2026-09 (issue #152), so `previous` stays empty until a real attested release
identity is hand-registered under the documented re-add condition. Same-major
inference is forbidden.

## Required flow

1. For route, DTO, status, content-type or compatibility changes, read
   [OpenAPI compatibility](openapi/README.md) and verify affected consumers.
2. Keep `operationId` explicit, unique and stable.
3. Export from the side-effect-free app factory to a temporary file and compare
   canonical bytes.
4. Run Redocly strict lint and oasdiff against merge base/release baselines.
5. Generate TypeScript and runtime operation-response metadata from the local
   snapshot into temporary paths. Require zero diff with both
   `apps/web/src/api/generated/schema.d.ts` and
   `apps/web/src/api/generated/operation-contracts.ts`.
6. Verify that typed transport rejects any undeclared 2xx success status or
   response media type before feature adapters run; non-2xx errors normalize
   into RFC 9457 `ApiError`, and request parameter shapes are enforced
   statically from `schema.d.ts`.
7. Verify feature adapter tests and production-mode system E2E.

For prelaunch workstation changes, follow the maintainer's scoped
[in-place v1 approval](openapi/README.md#prelaunch-workstation-api-changes).
Other `/api/v1` changes must preserve compatibility. Follow the
[breaking change policy](openapi/README.md#breaking-changes) for approved
exceptions. Never generate from a running server or network URL, never create
broad lint ignores, and never use mock-only evidence for live behavior.

Run `task check-contract` before completion.
