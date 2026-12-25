# Ingestion Waves, Upstream Classification & DQ Quarantine

## Single source of truth for datasets & schedules

Start from the affected dataset. Check [LAKE_DATASET_SPECS](../../../../packages/data/src/ditto_data/lake/layout.py) for visibility, topology and criticality, the [ingestion descriptors](../../../../packages/data/src/ditto_data/ingestion/descriptors/) and [SourceRegistry](../../../../packages/data/src/ditto_data/sources/registry.py) for source selection, and the [data manual](../../../../packages/data/docs/data-manual.md) for upstream limits and quality expectations.

## Scheduled work and recovery

- Follow [WAVE_DEFINITIONS](../../../../packages/data/src/ditto_data/ingestion/waves.py) for current Asia/Shanghai schedules and dataset membership. Check [EmbeddedWaveScheduler](../../../../apps/backend/src/ditto_apps/jobs/scheduler.py) for actual triggers and [WaveCatchupProbe](../../../../packages/data/src/ditto_data/ingestion/wave_catchup.py) for missed work. Test closed days, missing calendars, active bootstrap and repeated wake-ups without double execution.
- Within a wave, [DataLakeWaveScheduler](../../../../packages/data/src/ditto_data/ingestion/wave_scheduler.py) distinguishes hard dependencies from soft ordering. Verify failed prerequisites block affected consumers without stopping independent work.
- Check [per-strategy gates](../../../../packages/data/src/ditto_data/ingestion/signal_gate.py) against the strategy's actual datasets. Verify held signals can recover once and a netted portfolio waits for every required member.

## Upstream transport, error classification & degradation

- Preserve the existing client’s rate limits, circuit breaker and retry budget. Avoid adding a second retry loop around the client.
- **Error classification depends on both code and response message**: inspect [response classification](../../../../packages/data/src/ditto_data/sources/tushare/transport/gateway_response.py) and [endpoint denial](../../../../packages/data/src/ditto_data/sources/tushare/proxy_probe.py) rather than collapsing numeric codes blindly (for example, `50101` maps to `SOURCE_PERMISSION_DENIED`, `SOURCE_UNSUPPORTED`, or `SOURCE_PARAMETER_ERROR` depending on the upstream message; `2002` vs `40101` differ on endpoint-denial probing).
- **Degrade only eligible endpoint denials**. Require `auxiliary_permission_degradable=True`. The `C2`/`C3` restriction applies to degradable `grid` datasets. Do not infer the tier of events or intervals from that rule.
- **Test conflicting signals**. Global auth failures, rate limits and parameter errors must fail closed. Compare business codes `50101` and `403` with the same message `参数错误` in HTTP 200 responses. Both parse as `SOURCE_PARAMETER_ERROR`, yet the endpoint probe can still flag `403` as a denial. Check the [bootstrap outcome](../../../../packages/data/src/ditto_data/ingestion/bootstrap.py) before claiming these errors cannot be skipped.

## Tiered DQ quarantine & tamper protection

- `LakePartitionWriter` enforces dataset-specific companion join coverage, cross-year `adj_factor` continuity, and `L1_HISTORICAL_TAMPER_SUSPECT` mass-rewrite protection (`--allow-historical-rewrite` required for intentional full rewrites).
- Anomalous rows (including `SUSPECT_JUMP` non-dividend adjustment jumps) are isolated in `dq_anomaly` and excluded from normal reads by default (`include_quarantined=False`); never silently drop rows without recording DQ evidence or leak quarantined rows into PIT queries.
