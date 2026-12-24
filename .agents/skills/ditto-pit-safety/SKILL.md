---
name: ditto-pit-safety
description: Use for Ditto data queries, rolling or shift operations, joins, factors, feature materialization, backtests, signals, knowledge dates, publication cutoffs, revisions, and source snapshots. Prevents look-ahead by requiring fail-closed visibility, explicit time semantics, snapshot propagation, and future-sentinel tests.
---

# Ditto PIT Safety

Assume data is unavailable until the code proves it was knowable at the decision time.

The visibility rule is [ADR 0020](../../../docs/adr/0020-point-in-time-by-business-time-only.md): a record is knowable from its own business time, the latest visible value wins, and the workstation's local receipt time never gates historical visibility. Every PIT read passes an explicit `QueryClock(as_of_date, phase)` — read [references/pit-contract.md](references/pit-contract.md) when modifying dataset `available_date` derivation, `LakeQueryService` / `AlignedLakeReader` filtering, interval/vintage projection, or future-sentinel tests.

## Define time before code

Ask three questions first: **who derives `available_date`, who filters by `QueryClock(as_of_date, phase)`, and which future row exposes a leak?** Distinguish:

- **business time**: the record's own trade date, announcement date, or effective date; paired with dataset-specific publication lag, it alone decides whether a fact is knowable at `QueryClock(as_of_date, phase)`;
- **receipt time**: when this workstation fetched or wrote the row (`available_at`, `observed_at`, `published_at`); operational metadata only, never a historical visibility gate;
- **lake generation** (`lake_generation_id`): snapshot identity paired with `QueryClock` for reproducible reads, caches, materialization, and replay;
- **execution time**: when a signal can become an order or fill.

If any required dimension is absent or ambiguous, fail closed. Never substitute wall-clock `date.today()` / "now".

## Preserve causality

- Propagate `(QueryClock, lake_generation_id)` across services, DTOs, caches, materialization, and replay.
- Use half-open version validity `effective_from <= as_of_date < effective_to`: persisted `_intervals` lake tables project `effective_from = max(raw_effective_from, available_date)` and seal open-ended segments with `date(9999, 12, 31)` so Parquet Zone Maps filter without `COALESCE`; in-memory/non-lake interval records treat `effective_to is None` as open-ended.
- Use backward as-of joins on the knowledge field, partitioned by entity and sorted explicitly.
- Evaluate rolling/lag expressions symmetrically over `[T - W + 1, T]` on frames already truncated by `QueryClock` (for `PRE_OPEN(D)`, `LakeQueryService` excludes bar `D`, so rolling consumes `[D - W, D - 1]` — never double-shift).
- Keep session-`D` close signals from filling at session-`D` close; model the next eligible execution time explicitly.

## Prove absence of leakage

Construct a future sentinel strictly after `QueryClock` that would alter the output if leaked:

- Verify exclusion at the last forbidden clock, inclusion at the first allowed clock, and cumulative fact-set monotonicity `visible(PRE_OPEN(D)) <= visible(POST_CLOSE(D)) <= visible(PRE_OPEN(D+1))` within the same `lake_generation_id` (derived rolling metrics or active interval counts need not be monotonic).
- When touching ingestion or `available_date` derivation, test **fetcher -> writer -> `LakeQueryService`** end-to-end across both a normal week and a holiday-shifted week rather than hand-seeding `available_date`.

Run affected tests plus `task pit` (and `task arch-check` when crossing package boundaries); see [the testing guide](../../../docs/engineering/testing.md). Report decision clock, `available_date` rule, generation identity, window/join semantics, and verification output.
