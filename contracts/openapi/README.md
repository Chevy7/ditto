# OpenAPI 契约与兼容性

## Supported line

The current and immediately previous release cohorts are the supported upgrade
and rollback combination. A cohort is identified by product version, Git SHA,
API contract version, API contract SHA-256, and backend/Web artifact digests.

## Compatible `/api/v1` changes

- Add an optional request field with a documented default.
- Add a response field when consumers tolerate unknown fields.
- Add an endpoint with a new stable `operationId`.
- Add an enum value only when clients already handle an unknown value; otherwise
  it is breaking.
- Widen accepted input without weakening risk, authorization, PIT, or validation
  semantics.

## Breaking changes

- Delete or rename a route, method, parameter, request field, response field,
  status, or content type.
- Change a path/query/body field from optional to required.
- Narrow an input type, response type, enum, numeric range, or nullability.
- Change envelope shape, pagination, error semantics, discriminator, units,
  currency, time zone, or timestamp meaning.
- Reuse an `operationId` for different semantics or change it because a Python
  function was renamed.
- Make previously available data fail closed/open differently without a new
  semantic version and consumer migration.

Breaking changes require `/api/v2` or an explicit deprecation window, migration
tests, and owner approval. `oasdiff` is a minimum detector, not authority to
declare a change compatible; domain semantic changes still require review.

### Prelaunch workstation API changes

Prior to the first tagged external product release (`v0.1.0`), the maintainer
approved in-place `/api/v1` contract evolution for Workstation v2 / V15
features (tracked in [`docs/tasks/`](../../docs/tasks/README.md)). A single
atomic batch may introduce, merge, refine, or remove operations and fields,
provided all in-repo consumers (`apps/backend`, `contracts/openapi/v1.json`,
generated `apps/web/src/api/generated/*`, typed transport, feature adapters,
and UI views) are updated together in the same PR. No legacy client adapter or
deprecation window is required before initial external release; the first
tagged release establishes the external cohort compatibility baseline.

Run the required checks below and record any intentional breaking diff against
`main` in `contracts/openapi/approved-breaks.yaml` within the same PR. Web/API
artifact identity, PIT visibility, ledger conservation, and saved-record
reopenability invariants always apply.

### Historical reset note (`#390` & ADR 0021)

The October–December 2026 data-layer and full-stack simplification windows
(`#390` and [ADR 0021](../../docs/adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md))
have been completed and merged into `main`; `oasdiff breaking` runs fail-closed
by default on every PR unless explicitly matched in the registry below.

### Approved versioned breaks registry

For individually approved breaking changes outside a blanket window, Required
check 3's "an approved versioned break is documented" path is implemented as
`contracts/openapi/approved-breaks.yaml`. The gate still fails on every oasdiff
finding first; only then does it enumerate the findings in JSON form and match
each one exactly (rule id plus the finding's stable fingerprint) against a
registry entry that carries an approval reference (`approved-by`) and date.
Any unmatched finding fails the gate — the registry cannot widen anything, and
no wildcard or rule-level suppression exists.

Rules of use:

- Cite explicit maintainer approval in the issue or PR that rules on the
  break. For the [prelaunch workstation scope](#prelaunch-workstation-api-changes),
  cite the maintainer decision in the local ticket and identify the affected
  batch. Quote the failure list in the PR description.
- Entries are consumed exactly once per gate run; oasdiff fingerprints are
  content-addressed, so a leftover entry would silently re-approve an
  identical future change. The gate therefore fails on any unconsumed entry:
  once the merge base carries the change and the finding disappears, the
  entries must be removed in the first PR that lands after the break.
- The registry is parsed on every gate run; a malformed or non-UTF-8 registry
  file fails the gate closed regardless of whether a break is being approved.

## Required runtime validation

Compile-time OpenAPI types are insufficient when a malformed response could
authorize or misrepresent an action. Validate discriminators and critical
identity/hash/status fields at runtime (including generated
`operation-contracts.ts` status/media-type checks) for order/session commands,
risk decisions, ledger mutations, backup/recovery receipts, and cohort version
negotiation.

## Required checks

1. Canonical FastAPI export is byte-identical to `contracts/openapi/v1.json`.
2. Redocly strict lint reports no errors.
3. `oasdiff breaking` passes against merge base and the latest release baseline,
   or every finding is exactly matched in the approved-breaks registry
   (`contracts/openapi/approved-breaks.yaml`) with an approval reference.
4. `openapi-typescript` output in a temporary directory is byte-identical to the
   committed generated file, including schema hash and generator version.
5. Web type tests reject a wrong path, method, parameter location, body, and
   response assumption.
6. Adapter and production-mode system tests cover both success and structured
   failure behavior.
