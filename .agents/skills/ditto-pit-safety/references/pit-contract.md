# Ditto PIT Contract

## Visibility model (`QueryClock`) & single source of truth

Every PIT read requires an explicit `QueryClock(as_of_date: date, phase: Literal["PRE_OPEN", "POST_CLOSE"])` with strict total order:

`PRE_OPEN(D) < POST_CLOSE(D) < PRE_OPEN(D+1)`

Wall-clock `date.today()` is never substituted for business time; missing or malformed clocks fail closed. Local receipt timestamps (`available_at`, `observed_at`, `published_at`) never gate historical visibility ([ADR 0020](../../../../docs/adr/0020-point-in-time-by-business-time-only.md)).

Trace one real input through three decisions. Use the [data manual](../../../../packages/data/docs/data-manual.md) for the intended disclosure policy and check the executable path before changing it.

1. Look up `LAKE_DATASET_SPECS[dataset_key]` in [layout.py](../../../../packages/data/src/ditto_data/lake/layout.py). Check `date_column`, `visibility_rule`, `availability_phase` and `topology`. The phase alone does not determine the lag.
2. Inspect the owning fetcher. With a complete calendar, [margin](../../../../packages/data/src/ditto_data/ingestion/fetchers/equities_smart.py) uses the next open session. [Weekly pledge](../../../../packages/data/src/ditto_data/ingestion/fetchers/corporate_events.py) uses the second. Both have phase `NEXT_PRE_OPEN`. Trace the specific announcement, revision and lag inputs for other families.
3. Follow `LakeQueryService._apply_visibility_rule` in [query_service.py](../../../../packages/data/src/ditto_data/lake/query_service.py) to the handler selected by `visibility_rule`. Check field-specific masks such as ETF `share_available_date` separately from row visibility.

## Trading calendar coverage

- Distinguish known closure, missing calendar coverage and an invalid clock. [ReferenceStore](../../../../packages/data/src/ditto_data/reference/store.py) can reject an unrecorded day even when an open-session search finds a later date.
- [EmbeddedWaveScheduler](../../../../apps/backend/src/ditto_apps/jobs/scheduler.py) guards scheduled trading-day work and catch-up against an unseeded calendar. [Spine validation](../../../../packages/data/src/ditto_data/lake/_align/spine_context.py) checks structure and the decision bound against the clock. Neither a valid clock nor a successful query proves the calendar covered the fetcher's lag horizon.
- [calendar_fallback.py](../../../../packages/data/src/ditto_data/lake/calendar_fallback.py) owns session stepping, including explicit closures, gaps in open-only calendars and weekday fallback outside coverage. For ingestion and backfill, verify coverage through the forward lag before treating a computed date as authoritative. Document any fallback separately. Test insufficient coverage independently of known holidays.

## Narrow reader protocol & quarantine

- Factor panels (`ditto_features.panel`) and `ditto_backtest` consume exclusively `AlignedLakeReader` (`query_aligned`, right-clamped `query_active_events`, `query_bar_spine`) with an explicit `EvaluationSpine(frame, decision_phase)` checked against `QueryClock`. `RawLakeReader.query` is restricted to `DataLakeDoctor`, ops audit, and single-instrument raw views.
- Rows flagged `adj_status == "SUSPECT_JUMP"` or quarantined in `dq_anomaly` are excluded by default (`include_quarantined=False`).

## Version intervals (`_intervals` vs in-memory)

- **Persisted lake `_intervals` tables** (`ref_industry_intervals`, `ref_security_status_intervals`, `ref_margin_eligibility_intervals`) project onto the known effective axis `effective_from = max(raw_effective_from, available_date)`, seal open-ended segments with the non-null sentinel `date(9999, 12, 31)`, and strip `effective_to` from aligned outputs:
  ```python
  visible = frame.filter(
      (pl.col("effective_from") <= as_of_date)
      & (pl.col("effective_to") > as_of_date)
  )
  ```
  If `effective_to == date(2026, 1, 15)`, the version is already inactive on `2026-01-15`.
- **In-memory or non-lake interval structures** where `effective_to` is nullable use `pl.col("effective_to").is_null() | (pl.col("effective_to") > as_of_date)`.

## Historical windows, as-of joins & generation identity

- Rolling (`ts_mean`, `ts_std`, ...) and lag (`ts_delay`, `ts_pct_change`) operators evaluate symmetrically over `[T - W + 1, T]` on frames already truncated by `QueryClock`, sorted by `(instrument_id, trade_date)`. For `PRE_OPEN(D)`, bar `D` is excluded upstream so `[T - W + 1, T]` naturally spans `[D - W, D - 1]`.
- Point-in-time joins use `join_asof(..., strategy="backward")` partitioned by the full entity key (`by="instrument_id"`) on explicitly sorted inputs; never use `forward` or `nearest`.
- Include `(QueryClock, lake_generation_id)` in cache keys, materialization manifests, backtest inputs, and replay artifacts. Separate signal generation (`PRE_OPEN(D)` or `POST_CLOSE(D-1)`) from session-`D` execution fills.

## Future-sentinel & end-to-end lag testing

1. **Query boundary test**: Insert a future row (or revised vintage) whose visibility slot is strictly after `clock` with an extreme sentinel value; assert output equality with and without that row, then step `clock` to the first allowed slot and assert consumption.
2. **Fetcher-to-query lag test**: For changes to date derivation, pass raw upstream rows through the real fetcher into a temporary lake with a seeded `trading_calendar` (covering both a standard week and a holiday), then query through `LakeQueryService` at the last forbidden phase and first allowed phase.
   See the [weekly pledge regression](../../../../packages/data/tests/integration/lake/test_lake_query_service_pit.py) for ordinary weeks, a closed Monday and partial coverage.
3. Mark PIT regression tests `@pytest.mark.pit` beside the owning package.
