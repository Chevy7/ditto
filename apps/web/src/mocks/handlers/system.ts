import { HttpResponse, http, type RequestHandler } from "msw";
import { closeReadinessHandler } from "./home";

export const systemHandlers: RequestHandler[] = [
	closeReadinessHandler,
	http.get("/api/v1/status", () =>
		HttpResponse.json({
			environment: "mock-local",
			features: { backtest: true, data_collection: true, data_validation: true, trading: true },
			observability: { level: "INFO", structured: true },
			scheduler: {
				running: true,
				alive: true,
				timezone: "Asia/Shanghai",
				heartbeat_at: "2026-10-16T12:59:30+08:00",
				active_wave: null,
			},
			backup: {
				status: "completed",
				profile: "core",
				last_backup_at: "2026-10-15T22:16:00+08:00",
				checked_at: "2026-10-15T22:16:00+08:00",
				compressed_bytes: 524_288,
				included_dbs: ["trading"],
				error: null,
			},
			status: "running",
			version: "0.1.0-mock",
		}),
	),
	http.get("/api/v1/ingestion/catalog/assets", () =>
		HttpResponse.json({
			data: [
				{
					asset: { dataset_id: "stock_daily", namespace: "market", partition_keys: ["trade_date"] },
					freshness_at: "2026-08-30T07:01:00Z",
					schema_fingerprint: { schema_hash: "sha256:stock-daily-v4", row_count: 5_280_000 },
					source: "tushare",
					storage_uri: "catalog://market/stock_daily",
				},
				{
					asset: { dataset_id: "etf_daily", namespace: "market", partition_keys: ["trade_date"] },
					freshness_at: "2026-08-30T07:04:00Z",
					schema_fingerprint: { schema_hash: "sha256:etf-daily-v3", row_count: 286_400 },
					source: "wind",
					storage_uri: "catalog://market/etf_daily",
				},
			],
		}),
	),

	http.get("/api/v1/ingestion/status", () =>
		HttpResponse.json({
			data: {
				datasets: [
					{
						catalog_freshness_at: "2026-10-01T08:00:00Z",
						catalog_freshness_status: "fresh",
						dataset: "calendar",
						dataset_maturity: "initial-focus",
						latest_date: "2026-09-30",
						latest_status: "success",
						record_count: 2499,
					},
					{
						catalog_freshness_at: "2026-10-01T07:55:00Z",
						catalog_freshness_status: "fresh",
						dataset: "stock_daily",
						dataset_maturity: "initial-focus",
						latest_date: "2026-09-30",
						latest_status: "success",
						record_count: 5_280_000,
					},
					{
						catalog_freshness_at: null,
						catalog_freshness_status: "missing",
						dataset: "index_daily",
						dataset_maturity: "initial-focus",
						latest_date: "2026-09-29",
						latest_status: "failed",
						record_count: 0,
					},
				],
				maturity_summary: [],
			},
		}),
	),

	http.get("/api/v1/ingestion/catalog/source-health/summary", ({ request }) => {
		const query = new URL(request.url).searchParams;
		const tradeDate = query.getAll("trade_dates")[0] ?? "2026-08-30";
		const datasetIds = query.getAll("dataset_ids");
		const attentionDatasetId = datasetIds[0] ?? "stock_daily";
		return HttpResponse.json({
			data: {
				attention_reason_counts: [{ reason: "PRIMARY_SOURCE_STALE", count: 1 }],
				attention_required: [
					{
						attention_reasons: ["PRIMARY_SOURCE_STALE"],
						attention_severity: "warning",
						dataset_id: attentionDatasetId,
						default_source: "tushare",
						failover_from_default: true,
						fallback_sources: ["wind"],
						selected_freshness_status: "fresh",
						selected_source: "wind",
						selected_source_health: {
							freshness_at: "2026-08-30T07:03:00Z",
							freshness_status: "fresh",
							source: "wind",
							supported: true,
						},
						source_selection_blockers: [],
						source_selection_status: "ready",
						trade_date: tradeDate,
					},
				],
				available_sources: ["tushare", "wind"],
				dataset_ids: datasetIds,
				failover_count: 1,
				no_fallback_source_count: 0,
				reports: [],
				selected_source_counts: [{ source: "wind", count: 1 }],
				status_counts: [
					{ status: "fresh", count: 1 },
					{ status: "stale", count: 1 },
				],
				total_reports: datasetIds.length,
				trade_dates: [tradeDate],
			},
		});
	}),

	http.get("/api/v1/system/data-health", () =>
		HttpResponse.json({
			data: {
				overall_status: "degraded",
				affected_uses: ["ETF 盘后净值与情绪待 Wave 2/3 同步", "1 条复权跳变已隔离"],
				current_clock: {
					as_of_date: "2026-10-16",
					phase: "POST_CLOSE",
				},
				waves: [
					{
						wave: "wave4",
						label: "Wave 4 · 盘前参考",
						schedule_time_shanghai: "08:45",
						cron: "45 8 * * 1-5",
						latest_status: "success",
						last_run_at: "2026-10-16T00:46:12Z",
						last_duration_ms: 4210,
						ready_datasets: 4,
						total_datasets: 4,
						failed_datasets: [],
						next_run_at: "2026-10-19T08:45:00+08:00",
					},
					{
						wave: "wave1",
						label: "Wave 1 · 盘后行情",
						schedule_time_shanghai: "17:30",
						cron: "30 17 * * 1-5",
						latest_status: "success",
						last_run_at: "2026-10-16T09:33:05Z",
						last_duration_ms: 18420,
						ready_datasets: 6,
						total_datasets: 6,
						failed_datasets: [],
						next_run_at: "2026-10-19T17:30:00+08:00",
					},
					{
						wave: "wave2",
						label: "Wave 2 · 资金与情绪",
						schedule_time_shanghai: "20:15",
						cron: "15 20 * * 1-5",
						latest_status: "degraded",
						last_run_at: "2026-10-16T12:18:40Z",
						last_duration_ms: 9320,
						ready_datasets: 4,
						total_datasets: 5,
						failed_datasets: ["etf_nav"],
						next_run_at: "2026-10-19T20:15:00+08:00",
					},
					{
						wave: "wave3",
						label: "Wave 3 · 财务与全球宏观",
						schedule_time_shanghai: "22:15",
						cron: "15 22 * * 1-5",
						latest_status: "success",
						last_run_at: "2026-10-15T14:21:00Z",
						last_duration_ms: 11200,
						ready_datasets: 3,
						total_datasets: 3,
						failed_datasets: [],
						next_run_at: "2026-10-16T22:15:00+08:00",
					},
				],
				datasets: [
					{
						dataset_key: "equity_daily",
						family: "equity_bars",
						wave: "wave1",
						latest_business_date: "2026-10-16",
						row_count: 5_280_000,
						lake_generation_id: 42,
						status: "ready",
						source: "tushare",
						degraded_reason: null,
						optional_skip: false,
						updated_at: "2026-10-16T09:32:00Z",
					},
					{
						dataset_key: "etf_daily",
						family: "etf_bars",
						wave: "wave1",
						latest_business_date: "2026-10-15",
						row_count: 286_400,
						lake_generation_id: 39,
						status: "ready",
						source: "tushare",
						degraded_reason: null,
						optional_skip: false,
						updated_at: "2026-10-15T09:35:00Z",
					},
					{
						dataset_key: "etf_nav",
						family: "etf_nav",
						wave: "wave2",
						latest_business_date: "2026-10-15",
						row_count: 98_200,
						lake_generation_id: 18,
						status: "degraded",
						source: "tushare",
						degraded_reason: "2026-10-16 净值待发布",
						optional_skip: false,
						updated_at: "2026-10-16T12:18:40Z",
					},
				],
				anomalies: [
					{
						anomaly_id: 101,
						dataset_key: "equity_adj_factor",
						trade_date: "2026-10-15",
						instrument_id: 1000001,
						ts_code: "600519.SH",
						severity: "L2_QUARANTINE_ROW",
						rule_code: "ADJ_SUSPECT_JUMP",
						reason: "非除权日复权因子跳变 1.4%",
						disposition: "quarantined",
						detected_at: "2026-10-16T09:33:01Z",
						resolved_at: null,
					},
				],
				drift_logs: [
					{
						drift_id: 201,
						dataset_key: "macro_fred_alfred",
						partition_key: "2026-09",
						business_date_min: "2026-09-01",
						business_date_max: "2026-09-30",
						rows_added: 0,
						rows_removed: 0,
						rows_modified: 3,
						sample_keys: ["CPIAUCSL:2026-09-15"],
						recorded_at: "2026-10-15T14:20:10Z",
					},
				],
				sqlite_size_bytes: 18_874_368,
				sqlite_budget_bytes: 52_428_800,
				sqlite_within_budget: true,
				upstream_sources: [
					{
						provider: "tushare",
						role: "primary",
						active: true,
						status: "ready",
						detail: "主数据源已配置（仅展示状态，不回传凭据）",
					},
					{
						provider: "fred",
						role: "secondary",
						active: true,
						status: "ready",
						detail: "FRED/ALFRED 全球宏观修订源在线",
					},
					{
						provider: "chinabond",
						role: "secondary",
						active: true,
						status: "ready",
						detail: "中债登国债收益率曲线在线",
					},
					{
						provider: "fuyao",
						role: "emergency_fallback",
						active: false,
						status: "standby",
						detail: "应急备源待命（未接管）",
					},
				],
				scheduler: {
					running: true,
					alive: true,
					timezone: "Asia/Shanghai",
					heartbeat_at: "2026-10-16T12:59:30+08:00",
					started_at: "2026-10-16T08:00:00+08:00",
					active_wave: null,
					last_catchup_at: "2026-10-16T08:50:00+08:00",
					last_catchup_waves: ["wave4"],
					last_wakeup_jump_seconds: null,
					last_alert_summary: null,
					last_alert_at: null,
				},
				latest_backup: {
					status: "completed",
					profile: "core",
					included_dbs: ["trading"],
					archive_path: "backups/workstation/ditto-core-20261015T141600Z.tar.gz",
					compressed_bytes: 524_288,
					combined_logical_sha256: "sha256:0123456789abcdef",
					skipped_unchanged: false,
					retained_archives: 5,
					dir_total_bytes: 2_621_440,
					created_at: "2026-10-15T22:16:00+08:00",
					checked_at: "2026-10-15T22:16:00+08:00",
					error: null,
				},
				databases: [
					{ name: "metadata", ok: true, user_version: 1, size_bytes: 6_291_456, detail: "ok (v1)" },
					{ name: "trading", ok: true, user_version: 1, size_bytes: 1_048_576, detail: "ok (v1)" },
					{ name: "ditto", ok: true, user_version: 1, size_bytes: 18_874_368, detail: "ok (v1)" },
				],
			},
		}),
	),

	http.post("/api/v1/system/actions/trigger-wave", async ({ request }) => {
		const body = (await request.json()) as { wave: string; target_date?: string };
		return HttpResponse.json({
			data: {
				action: "trigger_wave",
				ok: true,
				wave: body.wave,
				target_date: body.target_date ?? "2026-10-16",
				status: "success",
				failed_datasets: [],
				skipped_datasets: [],
				triggered_downstream_signal: body.wave === "wave2",
				backup_created: body.wave === "wave3",
				backup_status: body.wave === "wave3" ? "completed" : null,
				backup_path: body.wave === "wave3" ? "backups/workstation/ditto-core-20261016T141500Z.tar.gz" : null,
				duration_ms: 412.6,
				detail: null,
			},
		});
	}),

	http.post("/api/v1/system/actions/refetch", async ({ request }) => {
		const body = (await request.json()) as { dataset_key: string; target_date?: string };
		return HttpResponse.json({
			data: {
				action: "refetch",
				ok: true,
				dataset_key: body.dataset_key,
				status: "success",
				rows_fetched: 5120,
				rows_written: 5120,
				generation_id: 43,
				duration_ms: 842.5,
				detail: `已完成 ${body.dataset_key} ${body.target_date ?? "最新日"} 定点重拉`,
			},
		});
	}),

	http.post("/api/v1/system/actions/doctor", () =>
		HttpResponse.json({
			data: {
				action: "doctor",
				ok: true,
				checked_at: "2026-10-16T13:00:00Z",
				duration_ms: 312.4,
				sqlite_integrity: "ok",
				sqlite_size_bytes: 18_874_368,
				sqlite_budget_bytes: 52_428_800,
				sqlite_within_budget: true,
				latest_backup_valid: true,
				parquet_files_checked: 26,
				parquet_errors: [],
				dataset_watermarks_count: 18,
				open_anomaly_count: 1,
				recent_drift_count: 1,
				checks: [
					{ name: "sqlite_integrity", status: "pass", detail: "PRAGMA quick_check ok", duration_ms: 14.2 },
					{ name: "sqlite_budget", status: "pass", detail: "18.0 MiB / 50.0 MiB", duration_ms: 1.1 },
					{ name: "parquet_lake", status: "pass", detail: "26 Parquet partitions readable", duration_ms: 297.1 },
				],
			},
		}),
	),

	http.post("/api/v1/system/actions/backup-sqlite", () =>
		HttpResponse.json({
			data: {
				action: "backup_sqlite",
				ok: true,
				backup_path: "state/backups/ditto-20261016-130000.sqlite.gz",
				compression: "gzip",
				raw_bytes: 18_874_368,
				compressed_bytes: 4_194_304,
				sha256: "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
				integrity_ok: true,
				duration_ms: 195.8,
				created_at: "2026-10-16T13:00:00Z",
			},
		}),
	),

	http.post("/api/v1/system/actions/fallback-source", async ({ request }) => {
		const body = (await request.json()) as { enabled: boolean; reason?: string };
		return HttpResponse.json({
			data: {
				action: "fallback_source",
				ok: true,
				enabled: body.enabled,
				active_source: body.enabled ? "fuyao" : "tushare",
				reason: body.reason ?? null,
				updated_at: "2026-10-16T13:01:00Z",
				duration_ms: 12.3,
			},
		});
	}),
];
