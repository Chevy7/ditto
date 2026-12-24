# Contract Pipeline Checklist & Pitfalls

## Lease-protected single-writer surfaces

Use [protected_resources](../../../../tooling/agent_harness/lease.py) for the exact classes of protected paths. They include contracts, generated bindings, root lockfiles, migrations and generator inputs/outputs.

Check `task integrator-lease -- status` before protected work. Keep the lease active while editing and running `task check-changed` on pending protected changes. Follow the [lease lifecycle](../SKILL.md#http-contract-changes-only) for any protected write. Never commit to bypass ownership checks.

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

## Runtime validation

- Never generate OpenAPI from a live server or network URL; always export from `ditto_apps.openapi_contract:create_openapi_app`.
- Validate critical discriminators, hashes, statuses, ledger mutations, and approval/recovery payloads at runtime in Web adapters — compile-time TypeScript types alone are insufficient.
- Run `task verify-push -- --full` before requesting review on committed contract changes. The separator forwards `--full` to the harness for `task check`, `task test-system` and `task pit`.

## Route freshness

`pnpm --dir apps/web run routes:check` compares without writing. A fresh worktree can lack the [ignored route tree](../../../../apps/web/.gitignore). During review report missing or stale output. For authorized setup or repair, acquire the lease, run `pnpm --dir apps/web run routes:generate` and repeat the read-only check.

The `web` lane checks freshness. Contract and full runs of `task check-changed` or `task verify-push` invoke `task check`. Both `task check` and `task web-quality` invoke the route generator. Check freshness first and keep protected writes under the lease.
