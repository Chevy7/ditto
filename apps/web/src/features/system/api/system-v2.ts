import type { components } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";

export type SystemDataHealth = components["schemas"]["SystemDataHealthResponse"];
export type UseReadinessEntry = components["schemas"]["UseReadinessEntryResponse"];
export type QueryClockBoundary = components["schemas"]["QueryClockBoundaryResponse"];
export type WaveHealthSummary = components["schemas"]["WaveHealthSummaryResponse"];
export type DatasetHealthEntry = components["schemas"]["DatasetHealthEntryResponse"];
export type DQAnomaly = components["schemas"]["DQAnomalyResponse"];
export type HistoricalDrift = components["schemas"]["HistoricalDriftResponse"];
export type UpstreamSourceStatus = components["schemas"]["UpstreamSourceStatusResponse"];
export type SchedulerHealth = components["schemas"]["SchedulerHealthResponse"];
export type DatabaseHealthSummary = components["schemas"]["DatabaseHealthSummaryResponse"];
export type WorkstationBackupSummary = components["schemas"]["WorkstationBackupSummaryResponse"];

export type RefetchActionRequest = components["schemas"]["RefetchActionRequest"];
export type RefetchActionReceipt = components["schemas"]["RefetchActionReceiptResponse"];
export type TriggerWaveActionRequest = components["schemas"]["TriggerWaveActionRequest"];
export type TriggerWaveActionReceipt = components["schemas"]["TriggerWaveActionReceiptResponse"];
export type DoctorActionReceipt = components["schemas"]["DoctorActionReceiptResponse"];
export type DoctorCheckItem = components["schemas"]["DoctorCheckItemResponse"];
export type BackupSqliteReceipt = components["schemas"]["BackupSqliteReceiptResponse"];
export type FallbackSourceActionRequest = components["schemas"]["FallbackSourceActionRequest"];
export type FallbackSourceReceipt = components["schemas"]["FallbackSourceReceiptResponse"];

export function fetchSystemDataHealth(): Promise<SystemDataHealth> {
	return apiClient.get("/api/v1/system/data-health");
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
	const datasetKey = request.dataset_key.trim();
	if (!datasetKey) {
		throw new Error("dataset_key 不能为空");
	}
	if (request.start_date && request.end_date && request.end_date < request.start_date) {
		throw new Error("重拉结束日期不能早于开始日期");
	}
	return apiClient.post("/api/v1/system/actions/refetch", {
		body: {
			dataset_key: datasetKey,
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
