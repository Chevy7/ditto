# OpenAPI 契约与单提交精确匹配策略

## Single-commit contract identity

Ditto delivers Python (`apps/backend`) and React/TypeScript (`apps/web`) from
the same commit as a single local workstation release (`ditto serve` or one
container image). Runtime contract identity is governed by four exact fields:

- `productVersion` / `product_version`
- `gitSha` / `git_sha`
- `apiContractVersion` / `api_contract_version` (`"v1"`)
- `apiContractSha256` / `api_contract_sha256` (SHA-256 of `contracts/openapi/v1.json`)

Multi-instance rolling-upgrade cohort queues (`contracts/cohorts/*`) and the
breaking-change exemption ledger (`contracts/openapi/approved-breaks.yaml`)
were retired in `local-228` (`Z4`).

- If `/api/v1/system/status` reports an incompatible major contract version
  (anything other than `"v1"`), Web bootstrap fails closed with
  `API_CONTRACT_INCOMPATIBLE`.
- If a long-open browser tab observes a different `api_contract_sha256`,
  `git_sha`, or `product_version` after a local workstation cutover, the top bar
  displays `"工作台版本已更新，请刷新页面以同步最新接口契约"`.

## Atomic cross-stack contract evolution

Any PR modifying FastAPI routes, DTOs, status codes, or media types must update
all in-repo layers atomically in the same commit/PR:

1. `apps/backend/src/ditto_apps/api/` & `apps/backend/src/ditto_apps/models/`
2. `contracts/openapi/v1.json` (via `export_openapi --write`)
3. `apps/web/src/api/generated/schema.d.ts` &
   `apps/web/src/api/generated/operation-contracts.ts` (via `gen:api --write`)
4. Typed transport, feature adapters, view models, and tests.

`oasdiff breaking` runs during `task contract-static` as **advisory diff review
output** against `merge-base` and the latest reachable `v*` tag so reviewers can
inspect every wire-level change; authoritative contract enforcement comes from
zero-diff canonical snapshot + Redocly strict lint + zero-diff generated Web
bindings + OpenAPI runtime conformance tests.

## Required runtime validation

Compile-time OpenAPI types are insufficient when a malformed response could
authorize or misrepresent an action. Validate discriminators and critical
identity/hash/status fields at runtime (including generated
`operation-contracts.ts` status/media-type checks) for order/session commands,
risk decisions, ledger mutations, backup/recovery receipts, and single-commit
identity verification.

## Required checks

1. Canonical side-effect-free FastAPI export is byte-identical to
   `contracts/openapi/v1.json`.
2. Redocly `recommended-strict` lint reports zero errors.
3. Advisory `oasdiff breaking` output is reviewed against `merge-base` / release
   baselines.
4. `openapi-typescript` and `operation-contracts` outputs in a temporary
   directory are byte-identical to committed `apps/web/src/api/generated/*`.
5. Web type tests reject wrong paths, methods, parameter locations, bodies, and
   response assumptions.
6. Adapter, contract conformance, and production-mode system E2E tests cover
   both success and structured RFC 9457 failure behavior.
