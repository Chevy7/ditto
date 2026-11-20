import { apiClient } from "@/api/transport";

const REASONS: Record<string, string> = {
	AFTER_CUTOFF: "证据晚于核验时刻",
	CALENDAR_MISSING: "缺少交易日历",
	COMPLETE_MISSING: "缺少完整摄取回执",
	CONFLICTING_OBSERVATIONS: "来源观察冲突",
	DQ_EVIDENCE_MISSING: "缺少数据质量回执",
	OUTSIDE_REQUEST_RANGE: "请求范围未覆盖目标日",
	PAYLOAD_UNAVAILABLE: "留存载荷不可读",
	REQUEST_SCOPE_MISMATCH: "来源范围不匹配",
	SNAPSHOT_MISSING: "缺少来源快照",
	SOURCE_MISMATCH: "数据来源不符",
	TARGET_ROWS_MISSING: "缺少目标日有效记录",
	REQUIRED_INPUTS_PENDING: "等待必需输入",
	FACTOR_OUTPUT_MISSING: "缺少预期因子产物",
	VERSION_UNAVAILABLE: "已登记的规范版本不可用",
};

export function closeReadinessReason(reason: string) {
	return REASONS[reason] ?? reason;
}

export async function fetchCloseReadiness(day: string) {
	const report = await apiClient.get("/api/v1/ingestion/close-readiness", {
		params: { query: day ? { trade_date: day } : {} },
	});

	return {
		day: report.trade_date,
		checkedAt: report.checked_at,
		calendarStatus: report.calendar_status,
		datasets: report.datasets,
		readyCount: report.datasets.filter((dataset) => dataset.ready).length,
		publication: report.publication,
		lastRelease: report.last_available_release,
		margin: report.margin,
		mail: report.mail,
		deadlines: report.deadlines,
	};
}
