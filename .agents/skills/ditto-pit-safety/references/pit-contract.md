# Ditto PIT Contract

## Visibility model (`QueryClock`) & single source of truth

Every PIT read requires an explicit `QueryClock(as_of_date: date, phase: Literal["PRE_OPEN", "POST_CLOSE"])` with strict total order:

`PRE_OPEN(D) < POST_CLOSE(D) < PRE_OPEN(D+1)`

Wall-clock `date.today()` is never substituted for business time; missing or malformed clocks fail closed. Local receipt timestamps (`available_at`, `observed_at`, `published_at`) never gate historical visibility ([ADR 0020](../../../../docs/adr/0020-point-in-time-by-business-time-only.md)).

Do **not** rely on memorized dataset names or lag tables in prose. Always derive visibility behavior from two authoritative sources:

1. **Dataset contract (`LAKE_DATASET_SPECS`)**: [layout.py](../../../../packages/data/src/ditto_data/lake/layout.py) defines every canonical `<domain>_<singular_entity>_<topology>` dataset's `visibility_mode` (`POST_CLOSE`, `NEXT_PRE_OPEN`, `VINTAGE_AVAILABLE_PRE_OPEN`, `EVENT_AVAILABLE_PRE_OPEN`, `INTERVAL_KNOWN_AXIS`) and `available_date_col` (plus secondary masks such as `etf_nav_daily.share_available_date`). Upstream disclosure SLAs live in [data-manual.md](../../../../packages/data/docs/data-manual.md).
2. **Fetcher `available_date` derivation**: For any table whose visibility depends on `available_date` (or `share_available_date`), inspect its owning fetcher under `packages/data/src/ditto_data/ingestion/fetchers/`. Two `NEXT_PRE_OPEN` datasets do **not** necessarily share the same trading-day offset:
   - T-1 overnight disclosures such as `eq_margin_daily` derive `available_date = first_trading_day_strictly_after(trade_date)` (`T+1` `PRE_OPEN`).
   - Weekly `corp_equity_pledge_weekly` (`pledge_stat`) derives `available_date = offset_trading_days(trade_date, 2)` (`T+2` `PRE_OPEN`, e.g. Friday record -> Tuesday `PRE_OPEN`, or Wednesday if Monday is a holiday).
   - Cross-border QDII `etf_nav_daily`, financial `_vintages` (`eff_ann = ann_date` when `update_flag == 1 and ann_date > first_ann_date` else `coalesce(first_ann_date, ann_date)`, with same-`eff_ann` field-level non-null `coalesce`), corporate `_events`, US ALFRED `realtime_start`, and CN macro schedules each apply their own domain lag in their fetcher.

## Trading calendar coverage & fail-closed admission

- `ReferenceStore.is_trading_day` fails closed with `LookupError` when a specific date is unrecorded, whereas `first_trading_day_strictly_after` and `offset_trading_days` search `open_days` via binary search and raise `LookupError` only when exhausting the right/left bound of `open_days` (without checking pre-horizon `day < min_open` or interior gaps).
- `DailyWaveScheduler` skips scheduled and catch-up waves when `trading_calendar` is unseeded, and `LakeQueryService` / `AlignedLakeReader` reject invalid or uncovered clock bounds (`ClockBoundError` / `LakeAlignmentContractError`).
- **Single-authority calendar fallback**: `next_trading_day_with_fallback` and `offset_trading_days_with_fallback` in `packages/data/src/ditto_data/lake/calendar_fallback.py` (shared across fetchers, SCD2 intervals, corporate events, and schema migrations) honor recorded open/closed rows and open-only holiday gaps (`<= 20d`) while falling back to Mon–Fri weekdays before `min_open`, after `max_open`, or across multi-week unseeded holes so historical warmup disclosures never snap forward to `min_open`. Therefore:
  - Production ingestion and backfill must ensure `trading_calendar` covers target dates plus forward lag horizon before writing lake partitions.
  - PIT tests verifying `available_date` derivation **must** seed `trading_calendar` (including a holiday case) rather than testing against an empty `ReferenceStore`.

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
2. **Fetcher-to-query lag test**: When adding or editing a fetcher, pass raw upstream rows through the real fetcher into a temporary lake with a seeded `trading_calendar` (covering both a standard week and a holiday), then query through `LakeQueryService` at the last forbidden phase and first allowed phase.
3. Mark PIT regression tests `@pytest.mark.pit` beside the owning package.
