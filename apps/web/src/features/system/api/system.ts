import type { components } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";
import { isValidIsoCalendarDate } from "@/lib/iso-calendar-date";

export type SystemDataHealth = components["schemas"]["SystemDataHealthResponse"];
export type UseReadinessEntry = components["schemas"]["UseReadinessEntryResponse"];
export type QueryClockBoundary = components["schemas"]["QueryClockBoundaryResponse"];
export type TradingCalendar = components["schemas"]["TradingCalendarResponse"];
export type WaveHealthSummary = components["schemas"]["WaveHealthSummaryResponse"];
export type DatasetHealthEntry = components["schemas"]["DatasetHealthEntryResponse"];
export type DQAnomaly = components["schemas"]["DQAnomalyResponse"];
export type HistoricalDrift = components["schemas"]["HistoricalDriftResponse"];
export type UpstreamSourceStatus = components["schemas"]["UpstreamSourceStatusResponse"];
export type SchedulerHealth = components["schemas"]["SchedulerHealthResponse"];
export type DatabaseHealthSummary = components["schemas"]["DatabaseHealthSummaryResponse"];
export type WorkstationBackupSummary = components["schemas"]["WorkstationBackupSummaryResponse"];
export type IngestionTelemetry = components["schemas"]["IngestionTelemetryResponse"];
export type StrategyGateDecision = components["schemas"]["StrategyGateDecisionResponse"];

export type RefetchActionRequest = components["schemas"]["RefetchActionRequest"];
export type RefetchActionReceipt = components["schemas"]["RefetchActionReceiptResponse"];
export type TriggerWaveActionRequest = components["schemas"]["TriggerWaveActionRequest"];
export type TriggerWaveActionReceipt = components["schemas"]["TriggerWaveActionReceiptResponse"];
export type DoctorActionReceipt = components["schemas"]["DoctorActionReceiptResponse"];
export type DoctorCheckItem = components["schemas"]["DoctorCheckItemResponse"];
export type BackupSqliteReceipt = components["schemas"]["BackupSqliteReceiptResponse"];
export type FallbackSourceActionRequest = components["schemas"]["FallbackSourceActionRequest"];
export type FallbackSourceReceipt = components["schemas"]["FallbackSourceReceiptResponse"];

export interface DataHealthOutlook {
	readonly tone: "healthy" | "warning" | "critical";
	/** Data uses the system reports as anything but ready. */
	readonly issueCount: number;
	/** The intraday primary source has its circuit open; quotes fall back or degrade. */
	readonly intradaySourceOpen: boolean;
}

/** One reading of data health, shared by the system page headline and the top-bar capsule. */
export function readDataHealthOutlook(health: SystemDataHealth): DataHealthOutlook {
	const issueCount = (health.use_readiness ?? []).filter((use) => use.status !== "ready").length;
	const intradaySourceOpen = health.intraday?.primary_source.circuit_open === true;
	if (health.overall_status === "healthy" && !intradaySourceOpen) {
		return { tone: "healthy", issueCount, intradaySourceOpen };
	}
	return {
		tone: health.overall_status === "critical" ? "critical" : "warning",
		issueCount,
		intradaySourceOpen,
	};
}
export type BootstrapActionRequest = components["schemas"]["BootstrapActionRequest"];
export type BootstrapDatasetProgress = components["schemas"]["BootstrapDatasetProgressResponse"];
export type BootstrapStatus = components["schemas"]["BootstrapStatusResponse"];
export type IntradaySystemHealth = components["schemas"]["IntradaySystemHealthResponse"];
export type IntradayCachePruneRequest = components["schemas"]["IntradayCachePruneRequest"];
export type IntradayCachePruneReceipt = components["schemas"]["IntradayCachePruneResponse"];
export type AlertPreferences = components["schemas"]["AlertPreferencesResponse"];
export type AlertRulePreference = components["schemas"]["AlertRulePreferenceResponse"];
export type AlertPreferencesUpdateRequest = components["schemas"]["AlertPreferencesUpdateRequest"];
export type TestAlertRequest = components["schemas"]["TestAlertRequest"];
export type TestAlertReceipt = components["schemas"]["TestAlertResponse"];

export async function fetchSystemDataHealth(): Promise<SystemDataHealth> {
	const health = await apiClient.get("/api/v1/system/data-health");
	const boundary = health?.current_clock;
	if (
		!boundary ||
		!isValidIsoCalendarDate(boundary.as_of_date) ||
		(boundary.phase !== "PRE_OPEN" && boundary.phase !== "POST_CLOSE")
	) {
		throw new Error("数据健康回执缺少有效的业务日期或时相。请重新读取。");
	}
	return health;
}

export function fetchSystemTradingCalendar(exchange = "SSE"): Promise<TradingCalendar> {
	return apiClient.get("/api/v1/system/trading-calendar", {
		params: { query: { exchange } },
	});
}

export function triggerSystemWave(request: TriggerWaveActionRequest): Promise<TriggerWaveActionReceipt> {
	return apiClient.post("/api/v1/system/actions/trigger-wave", {
		body: {
			wave: request.wave,
			...(request.target_date ? { target_date: request.target_date } : {}),
		},
	});
}

export function triggerSystemRefetch(request: RefetchActionRequest): Promise<RefetchActionReceipt> {
	return apiClient.post("/api/v1/system/actions/refetch", {
		body: {
			dataset_key: request.dataset_key.trim(),
			...(request.target_date ? { target_date: request.target_date } : {}),
			...(request.start_date ? { start_date: request.start_date } : {}),
			...(request.end_date ? { end_date: request.end_date } : {}),
			...(request.wave ? { wave: request.wave } : {}),
		},
	});
}

export function runSystemDoctor(): Promise<DoctorActionReceipt> {
	return apiClient.post("/api/v1/system/actions/doctor");
}

export function backupSystemSqlite(): Promise<BackupSqliteReceipt> {
	return apiClient.post("/api/v1/system/actions/backup-sqlite");
}

export function toggleFallbackSource(request: FallbackSourceActionRequest): Promise<FallbackSourceReceipt> {
	return apiClient.post("/api/v1/system/actions/fallback-source", {
		body: {
			enabled: request.enabled,
			...(request.reason ? { reason: request.reason } : {}),
		},
	});
}

export function pruneIntradayCache(request?: IntradayCachePruneRequest): Promise<IntradayCachePruneReceipt> {
	return apiClient.post("/api/v1/system/actions/prune-intraday-cache", {
		body: { blocking: request?.blocking ?? true },
	});
}

export function fetchAlertPreferences(): Promise<AlertPreferences> {
	return apiClient.get("/api/v1/system/alerts/preferences");
}

export function updateAlertPreferences(request: AlertPreferencesUpdateRequest): Promise<AlertPreferences> {
	return apiClient.put("/api/v1/system/alerts/preferences", { body: request });
}

export function sendTestAlert(request: TestAlertRequest): Promise<TestAlertReceipt> {
	return apiClient.post("/api/v1/system/alerts/test", { body: request });
}

export function fetchSystemBootstrapStatus(): Promise<BootstrapStatus> {
	return apiClient.get("/api/v1/system/bootstrap-status");
}

export function startSystemBootstrap(request: BootstrapActionRequest): Promise<BootstrapStatus> {
	return apiClient.post("/api/v1/system/actions/bootstrap", {
		body: {
			start_date: request.start_date,
			...(request.end_date ? { end_date: request.end_date } : {}),
			...(request.datasets ? { datasets: request.datasets } : {}),
			run_async: request.run_async ?? true,
		},
	});
}
