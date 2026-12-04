import { apiClient } from "@/api/transport";

const NO_OBSERVED_EVENTS = "当前快照未观察到事件";

const ADJUSTMENT_STATES = {
	consistent: "已核对一致",
	no_events: NO_OBSERVED_EVENTS,
	partial: "部分覆盖",
	conflict: "存在冲突",
	pending: "待核验",
	secondary_unavailable: "辅源不可用",
};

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
	VERSION_TARGET_MISMATCH: "版本业务日与回执不符",
	SCOPE_RECEIPT_MISSING: "缺少范围发布回执",
	SCOPE_PUBLICATION_BLOCKED: "范围发布受阻",
	MARGIN_COVERAGE_PENDING: "部分交易所待补",
	SOURCE_TIMEOUT: "供应商请求超时",
	RATE_LIMIT: "供应商限流",
	PREFECT_UNREACHABLE: "Prefect 服务不可达",
	FORMAL_API_NOT_READY: "工作台 API 未就绪或版本不符",
	NIGHTLY_WORKER_POLL_MISSING: "未收到 worker 心跳",
	NIGHTLY_DEPLOYMENT_MISSING: "夜链部署缺失",
	NIGHTLY_DEPLOYMENT_PAUSED: "夜链部署已暂停",
	NIGHTLY_DEPLOYMENT_VERSION_MISMATCH: "夜链部署版本不匹配",
	NIGHTLY_RUN_VERSION_MISMATCH: "夜链领取版本不匹配",
	NIGHTLY_CALENDAR_MISSING: "缺少夜链业务日日历",
	NIGHTLY_SCHEDULE_MISSING: "原夜链漏排",
	NIGHTLY_RUN_UNCLAIMED: "原运行超过计划时间仍未领取",
	NIGHTLY_RUN_CLAIM_UNCONFIRMED: "已领取但缺少进程启动凭据",
	NIGHTLY_RUN_PROCESS_EXITED: "原夜链进程已退出",
	NIGHTLY_RUN_CRASHED: "原夜链崩溃",
	NIGHTLY_RUN_FAILED: "原夜链执行失败",
	NIGHTLY_RECOVERY_EXHAUSTED: "补排已失败，需核对近窗修补",
	NIGHTLY_AWAITING_NEAR_WINDOW_REPAIR: "等待近窗修补",
	ETF_PUBLICATION_REVIEW_REQUIRED: "ETF 规范发布待复核",
	FUYAO_UNCONFIGURED: "未配置 Fuyao",
	FUYAO_DOWNLOAD_FAILED: "当次 Fuyao 下载失败",
	FUYAO_BINDING_MISSING: "缺少当次文件的摘要或观察时间",
	FUYAO_OBSERVATION_INVALID: "Fuyao 观察时间无效",
	FUYAO_STALE: "Fuyao 原件早于目标日收盘",
	FUYAO_ARTIFACT_UNVERIFIED: "Fuyao 原件不可读或摘要失配",
	FUYAO_COVERAGE_UNVERIFIED: "缺少 Fuyao 目标日事件覆盖截止证据",
	PRIMARY_EVIDENCE_UNVERIFIED: "主源留存证据无法验证",
	COMPARISON_UNAVAILABLE: "本次对账未能完成",
	PRIMARY_TARGET_MISSING: "缺少目标日主源因子",
	primary_unmapped: "主源证券无法映射",
	secondary_unmapped: "辅源证券无法映射",
	primary_only: "仅主源因子变化",
	secondary_only: "仅辅源事件",
	primary_duplicate: "主源键重复",
	secondary_duplicate: "辅源键重复",
	primary_underivable: "缺少有效当日或前值因子",
	first_listing_no_prior_factor: "上市首日，前值不适用（当日辅源留存未见该证券事件）",
	secondary_underivable: "辅源比例不可推导",
	missing_prev_close: "缺少可用于推导的 Tushare 原始前收",
	missing_allotment_price: "缺少配股价",
	non_positive_reference_price: "除权参考价无效",
	empty_event: "事件缺少有效分量",
	ratio_conflict: "比例超出容差",
};

export function closeReadinessReason(reason: string) {
	return REASONS[reason] ?? reason;
}

type AdjustmentReceipt = NonNullable<Awaited<ReturnType<typeof getCloseReadiness>>["adjustment_reconciliation"]>;

function adjustmentView(receipt?: AdjustmentReceipt | null) {
	if (!receipt) return null;
	return {
		status:
			receipt.status === "pending" && receipt.reason === "FUYAO_COVERAGE_UNVERIFIED"
				? NO_OBSERVED_EVENTS
				: ADJUSTMENT_STATES[receipt.status],
		reason: receipt.reason && closeReadinessReason(receipt.reason),
		primaryChanges: receipt.primary_changes,
		secondaryEvents: receipt.secondary_events,
		paired: receipt.paired,
		comparable: receipt.comparable,
		withinTolerance: receipt.within_tolerance,
		conflicts: receipt.conflicts,
		windowStart: receipt.primary_window_start,
		cutoff: receipt.primary_cutoff,
		primaryIds: receipt.primary_snapshot_ids ?? [],
		targetFactorId: receipt.target_factor_snapshot_id,
		fuyaoHash: receipt.fuyao_sha256,
		fuyaoObservedAt: receipt.fuyao_observed_at,
		fuyaoPublishedAt: receipt.fuyao_published_at,
		completedAt: receipt.completed_at,
		previousCloses: receipt.previous_closes ?? [],
		findings: (receipt.findings ?? []).map((item) => ({
			ticker: item.ticker,
			reason: closeReadinessReason(item.reason),
			primaryRatio: item.primary_ratio,
			secondaryRatio: item.secondary_ratio,
		})),
	};
}

function getCloseReadiness(day: string) {
	return apiClient.get("/api/v1/ingestion/close-readiness", {
		params: { query: { view: "receipt", ...(day ? { trade_date: day } : {}) } },
	});
}

export const closeReadinessKey = (day: string) => ["home", "close-readiness", day] as const;

export async function fetchCloseReadiness(day: string) {
	const report = await getCloseReadiness(day);

	return {
		day: report.trade_date,
		checkedAt: report.checked_at,
		calendarStatus: report.calendar_status,
		datasets: report.datasets,
		readyCount: report.datasets.filter((dataset) => dataset.ready).length,
		publication: report.publication,
		publicationHistory: report.publication_history ?? [],
		lastRelease: report.last_available_release,
		lastETFRelease: report.last_available_etf_release,
		workstationBaseline: report.workstation_baseline,
		scopeVerifiedAt: report.scope_verified_at ?? {},
		margin: report.margin,
		schedule: report.schedule,
		mail: report.mail,
		adjustment: adjustmentView(report.adjustment_reconciliation),
		firstAdjustment: adjustmentView(report.first_adjustment_reconciliation),
		deadlines: report.deadlines.map((item) => ({
			...item,
			adjustment: adjustmentView(item.adjustment_reconciliation),
		})),
	};
}
