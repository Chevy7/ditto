import { HttpResponse, http, type RequestHandler } from "msw";
import type { components } from "@/api/generated/schema";
import { closeReadinessHandler } from "./home";

type AlertRulePreferenceResponse = components["schemas"]["AlertRulePreferenceResponse"];

const DEFAULT_ALERT_RULES: AlertRulePreferenceResponse[] = [
	{
		rule_key: "wave_failure",
		tier: "P0",
		dedup_mode: "cooldown",
		label: "每日波次执行失败",
		description: "任一每日调度波次失败时立即双通道告警",
		enabled: true,
		macos_enabled: true,
		email_enabled: true,
		cooldown_minutes: 30,
		updated_at: "2026-10-16T08:00:00+08:00",
	},
	{
		rule_key: "dq_l1_reject",
		tier: "P0",
		dedup_mode: "cooldown",
		label: "L1 数据拒写 / DQ 严重隔离",
		description: "行情或复权异常触发 L1 拒写与严重隔离时告警",
		enabled: true,
		macos_enabled: true,
		email_enabled: true,
		cooldown_minutes: 30,
		updated_at: "2026-10-16T08:00:00+08:00",
	},
	{
		rule_key: "backup_or_disk_low",
		tier: "P0",
		dedup_mode: "cooldown",
		label: "SQLite 热备失败 / 磁盘低于 2 GiB",
		description: "热备校验失败或可用磁盘空间触发熔断阈值时告警",
		enabled: true,
		macos_enabled: true,
		email_enabled: true,
		cooldown_minutes: 60,
		updated_at: "2026-10-16T08:00:00+08:00",
	},
	{
		rule_key: "wave2_signals_ready",
		tier: "P1",
		dedup_mode: "once_per_day",
		label: "20:20 Wave 2 次日信号就绪",
		description: "晚间次日信号与排雷摘要生成后发送简洁通知",
		enabled: true,
		macos_enabled: true,
		email_enabled: false,
		cooldown_minutes: 0,
		updated_at: "2026-10-16T08:00:00+08:00",
	},
	{
		rule_key: "pre_open_signal_anomaly",
		tier: "P1",
		dedup_mode: "once_per_day",
		label: "09:24 盘前信号异常（停牌/一字/Gap>1.5 ATR）",
		description: "集合竞价检测到待执行信号停牌、一字板或跳空透支时提醒",
		enabled: true,
		macos_enabled: true,
		email_enabled: false,
		cooldown_minutes: 0,
		updated_at: "2026-10-16T08:00:00+08:00",
	},
	{
		rule_key: "intraday_stop_or_breakout",
		tier: "P1",
		dedup_mode: "once_per_day",
		label: "盘中 1R 止损越线 / 自选突破计划价",
		description: "每标的每日最多触发一次，防止盘中刷屏",
		enabled: true,
		macos_enabled: true,
		email_enabled: false,
		cooldown_minutes: 0,
		updated_at: "2026-10-16T08:00:00+08:00",
	},
	{
		rule_key: "holding_event_window_3d",
		tier: "P1",
		dedup_mode: "once_per_day",
		label: "持仓未来 3 交易日解禁 / 除权 / 预告提醒",
		description: "前瞻提示持仓临近重要公司行动与事件窗口",
		enabled: true,
		macos_enabled: true,
		email_enabled: false,
		cooldown_minutes: 0,
		updated_at: "2026-10-16T08:00:00+08:00",
	},
];

let mockAlertRules: AlertRulePreferenceResponse[] = DEFAULT_ALERT_RULES.map((r) => ({ ...r }));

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
				included_dbs: ["workstation", "reference"],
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
				service_alive: true,
				lake_initialized: true,
				latest_available_date: "2026-10-16",
				recommended_action: "trigger_wave:wave2",
				use_readiness: [
					{
						use_key: "market_watch",
						label: "看盘",
						status: "ready",
						latest_available_date: "2026-10-16",
						required_datasets: ["eq_bars_daily", "etf_bars_nav_daily", "idx_bars_daily", "macro_cn_indicators_pit"],
						missing_datasets: [],
						degraded_datasets: [],
						recovery_action: null,
					},
					{
						use_key: "selection",
						label: "选股",
						status: "ready",
						latest_available_date: "2026-10-16",
						required_datasets: ["eq_bars_daily", "eq_valuation_daily", "fin_metrics_ttm", "etf_bars_nav_daily"],
						missing_datasets: [],
						degraded_datasets: [],
						recovery_action: null,
					},
					{
						use_key: "factor_research",
						label: "因子研究",
						status: "ready",
						latest_available_date: "2026-10-16",
						required_datasets: [
							"eq_bars_daily",
							"eq_valuation_daily",
							"fin_statements_pit",
							"fin_metrics_ttm",
							"idx_bars_daily",
						],
						missing_datasets: [],
						degraded_datasets: [],
						recovery_action: null,
					},
					{
						use_key: "next_day_signals",
						label: "次日信号",
						status: "degraded",
						latest_available_date: "2026-10-15",
						required_datasets: [
							"eq_bars_daily",
							"eq_valuation_daily",
							"etf_bars_nav_daily",
							"idx_bars_daily",
							"fin_metrics_ttm",
						],
						missing_datasets: [],
						degraded_datasets: ["etf_bars_nav_daily"],
						recovery_action: "trigger_wave:wave2",
					},
					{
						use_key: "review",
						label: "复盘",
						status: "ready",
						latest_available_date: "2026-10-16",
						required_datasets: [
							"eq_bars_daily",
							"etf_bars_nav_daily",
							"idx_bars_daily",
							"idx_valuation_daily",
							"macro_cn_indicators_pit",
						],
						missing_datasets: [],
						degraded_datasets: [],
						recovery_action: null,
					},
				],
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
						dataset_key: "eq_bars_daily",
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
						dataset_key: "etf_bars_nav_daily",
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
					included_dbs: ["workstation", "reference"],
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
					{ name: "workstation", ok: true, user_version: 5, size_bytes: 1_048_576, detail: "ok (v5)" },
					{ name: "reference", ok: true, user_version: 1, size_bytes: 1_572_864, detail: "ok (v1)" },
					{ name: "lake_catalog", ok: true, user_version: 1, size_bytes: 12_582_912, detail: "ok (v1)" },
				],
				intraday: {
					freshness_semantics: "intraday_cached_non_pit",
					primary_source: {
						provider: "eltdx",
						enabled: true,
						status: "ready",
						circuit_open: false,
						consecutive_failures: 0,
						cooldown_remaining_seconds: 0,
						connected_clients: 2,
						last_latency_ms: 42.5,
						last_error: null,
					},
					fallback_source: {
						provider: "tencent_ifzq",
						enabled: true,
						status: "standby",
						circuit_open: false,
						consecutive_failures: 0,
						cooldown_remaining_seconds: 0,
						connected_clients: 0,
						last_latency_ms: 118.0,
						last_error: null,
					},
					cache: {
						total_bytes: 67_108_864,
						max_total_bytes: 536_870_912,
						usage_ratio: 0.125,
						bars_file_count: 148,
						ticks_file_count: 22,
						cache_hits: 912,
						cache_misses: 88,
						hit_rate: 0.912,
					},
				},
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

	http.post("/api/v1/system/intraday-cache/prune", () =>
		HttpResponse.json({
			data: {
				freshness_semantics: "intraday_cached_non_pit",
				pruned_at: "2026-10-16T13:05:00+08:00",
				skipped_due_to_lock: false,
				scanned_files: 170,
				evicted_count: 18,
				evicted_files: ["bars_5m/000001.parquet"],
				total_bytes_before: 67_108_864,
				total_bytes_after: 41_943_040,
				bytes_reclaimed: 25_165_824,
				cache_after: {
					total_bytes: 41_943_040,
					max_total_bytes: 536_870_912,
					usage_ratio: 0.0781,
					bars_file_count: 132,
					ticks_file_count: 20,
					cache_hits: 912,
					cache_misses: 88,
					hit_rate: 0.912,
				},
			},
		}),
	),

	http.get("/api/v1/system/alerts/preferences", () =>
		HttpResponse.json({
			data: {
				channels: {
					macos_available: true,
					macos_enabled: true,
					email_configured: true,
				},
				rules: mockAlertRules,
			},
		}),
	),

	http.put("/api/v1/system/alerts/preferences", async ({ request }) => {
		const body = (await request.json()) as components["schemas"]["AlertPreferencesUpdateRequest"];
		const byKey = new Map(body.rules.map((r) => [r.rule_key, r]));
		mockAlertRules = mockAlertRules.map((rule) => {
			const patch = byKey.get(rule.rule_key);
			if (!patch) return rule;
			return {
				...rule,
				enabled: patch.enabled,
				macos_enabled: patch.macos_enabled,
				email_enabled: patch.email_enabled,
				cooldown_minutes: patch.cooldown_minutes,
				updated_at: "2026-10-16T13:10:00+08:00",
			};
		});
		return HttpResponse.json({
			data: {
				channels: {
					macos_available: true,
					macos_enabled: true,
					email_configured: true,
				},
				rules: mockAlertRules,
			},
		});
	}),

	http.post("/api/v1/system/alerts/test", async ({ request }) => {
		const body = (await request.json()) as components["schemas"]["TestAlertRequest"];
		const results: components["schemas"]["AlertChannelDeliveryResultResponse"][] = [];
		if (body.channel === "macos" || body.channel === "both") {
			results.push({ channel: "macos", ok: true, status: "sent", reason: "macOS 通知中心已投递" });
		}
		if (body.channel === "email" || body.channel === "both") {
			results.push({ channel: "email", ok: true, status: "smtp_accepted", reason: "SMTP 服务器已接收测试邮件" });
		}
		return HttpResponse.json({
			data: {
				ok: results.every((r) => r.ok),
				requested_channel: body.channel,
				sent_at: "2026-10-16T13:12:00+08:00",
				results,
			},
		});
	}),

	http.get("/api/v1/system/bootstrap-status", () =>
		HttpResponse.json({
			data: {
				job_id: null,
				status: "idle",
				start_date: null,
				end_date: null,
				total_datasets: 26,
				completed_datasets: 0,
				failed_datasets: 0,
				progress_pct: 0,
				current_dataset: null,
				started_at: null,
				finished_at: null,
				error: null,
				datasets: [],
			},
		}),
	),

	http.post("/api/v1/system/actions/bootstrap", async ({ request }) => {
		const body = (await request.json().catch(() => ({}))) as { start_date?: string; end_date?: string | null };
		return HttpResponse.json({
			data: {
				job_id: "bootstrap-mock",
				status: "completed",
				start_date: body.start_date ?? "2025-01-01",
				end_date: body.end_date ?? null,
				total_datasets: 26,
				completed_datasets: 26,
				failed_datasets: 0,
				progress_pct: 100,
				current_dataset: null,
				started_at: "2026-10-16T13:15:00+08:00",
				finished_at: "2026-10-16T13:16:00+08:00",
				error: null,
				datasets: [],
			},
		});
	}),
];
