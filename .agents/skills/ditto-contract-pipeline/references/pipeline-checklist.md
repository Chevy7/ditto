# Contract Pipeline Checklist & Pitfalls

## Lease-protected single-writer surfaces

The shared Git common-dir lease (`tooling/agent_harness/lease.py`) guards:

- `contracts/**` and `apps/web/src/api/generated/**`
- Root `pnpm-lock.yaml`, `uv.lock`
- Non-`docs/**` migration directories or `migration_*` files
- `.redocly.yaml`, `tooling/contracts/**`, Web OpenAPI/routeTree/token generator scripts, `apps/web/src/routeTree.gen.ts`, and `apps/web/dist/tokens/**`

Check lease status anytime with `task integrator-lease -- status`. PreToolUse hooks and `task check-changed` both enforce lease ownership fail-closed on dirty protected files—always run `task check-changed` (or commit the verified batch) **before** calling `task integrator-lease -- release`.

## Generated artifacts (never hand-edit)

| Artifact | Authoritative generator |
| --- | --- |
| `contracts/openapi/v1.json` | `uv run --no-sync python -m tooling.contracts.export_openapi --write` |
| `apps/web/src/api/generated/schema.d.ts` | `pnpm --dir apps/web run gen:api --write` |
| `apps/web/src/api/generated/operation-contracts.ts` | `pnpm --dir apps/web run gen:api --write` |
| `apps/web/src/routeTree.gen.ts` | `pnpm --dir apps/web run routes:generate` |

Note on `openapi-typescript`: Web uses TypeScript 7 (`tsgo`) for typechecking while `tooling/contracts/openapi-typescript-compat-loader.mjs` bridges `@typescript/typescript6` exclusively for `openapi-typescript` generation until upstream supports TS 7 natively. Always run `gen:api` rather than invoking `openapi-typescript` directly.

## `oasdiff` and `approved-breaks.yaml`

- `task contract-static` runs `export_openapi`, Redocly strict lint, `oasdiff breaking`, and zero-diff Web schema regeneration into temp files.
- Approved breaks in `contracts/openapi/approved-breaks.yaml` require exact `fingerprint`, `id`, `approved-by`, and `added` date.
- Entries are single-use: once the breaking change merges to `main`, remove consumed entries in the next PR or `oasdiff` fails closed on unconsumed entries.
- See [contracts/AGENTS.md](../../../../contracts/AGENTS.md) and [contracts/openapi/README.md](../../../../contracts/openapi/README.md) for breaking-change policy and cohort identity rules.

## Runtime validation & read-only check pitfalls

- Never generate OpenAPI from a live server or network URL; always export from `ditto_apps.openapi_contract:create_openapi_app`.
- Validate critical discriminators, hashes, statuses, ledger mutations, and approval/recovery payloads at runtime in Web adapters — compile-time TypeScript types alone are insufficient.
- Read-only `task check-changed` / `task verify-push` intentionally refuse to mutate `routeTree.gen.ts`; if route-tree freshness fails, acquire the lease and run `pnpm --dir apps/web run routes:generate` explicitly.
- Committed contract changes require `task verify-push -- --full` (Note the `--` separator required by Task to forward `--full` to the harness runner, covering `task check`, `task test-system`, and `task pit`) before requesting review.
