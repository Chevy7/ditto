import { readDataHealthOutlook, type SystemDataHealth } from "../api/system";

function shortMonthDay(iso: string, refYear?: string): string {
	const match = /^(\d{4})-(\d{2}-\d{2})/.exec(iso.trim());
	if (!match) return iso;
	return refYear && match[1] === refYear ? (match[2] ?? iso) : iso.slice(0, 10);
}

export function formatReadinessCutoff(
	clock: SystemDataHealth["current_clock"],
	item: NonNullable<SystemDataHealth["use_readiness"]>[number],
) {
	const through = item.latest_available_date;
	if (!through) return "截止待核";
	if (item.status === "lagging") {
		const year = clock.as_of_date.slice(0, 4);
		const target = item.target_date ? shortMonthDay(item.target_date, year) : shortMonthDay(clock.as_of_date, year);
		return `可用至 ${shortMonthDay(through, year)} · ${target} 样本未齐`;
	}
	return through < clock.as_of_date || (through === clock.as_of_date && clock.phase === "POST_CLOSE")
		? `可用至 ${through}`
		: "截止待核";
}

const DATASET_KEY_ZH_MAP: Readonly<Record<string, string>> = {
	eq_bar_daily: "A股日线",
	eq_valuation_daily: "A股估值",
	eq_fin_indicator: "A股财务指标",
	etf_bar_daily: "ETF日线",
	etf_nav_daily: "ETF净值",
	etf_share_daily: "ETF份额",
	fin_metric_vintages: "财务指标快照",
	fin_statement_vintages: "财务报表快照",
	macro_cn_indicator_vintages: "国内宏观指标",
	macro_us_indicator_vintages: "海外宏观与美债",
	idx_bar_daily: "指数日线",
	idx_valuation_daily: "指数估值",
	corp_share_unlock_events: "限售解禁",
	corp_dividend_events: "分红派息",
	corp_repurchase_events: "股份回购",
};

export function formatDatasetKeyZh(key: string): string {
	const zh = DATASET_KEY_ZH_MAP[key];
	return zh ? `${zh} (${key})` : key;
}

export function formatReadinessDetail(
	clock: SystemDataHealth["current_clock"],
	item: NonNullable<SystemDataHealth["use_readiness"]>[number],
) {
	return [
		formatReadinessCutoff(clock, item),
		item.lagging_datasets?.length ? `滞后 ${item.lagging_datasets.map(formatDatasetKeyZh).join("、")}` : null,
		item.missing_datasets?.length ? `缺少 ${item.missing_datasets.map(formatDatasetKeyZh).join("、")}` : null,
		item.degraded_datasets?.length ? `待复核 ${item.degraded_datasets.map(formatDatasetKeyZh).join("、")}` : null,
	]
		.filter(Boolean)
		.join(" · ");
}
export type SystemTab = "overview" | "watermarks" | "dq" | "drift";

export function formatMiB(bytes: number): string {
	return `${(bytes / (1024 * 1024)).toFixed(1)} MiB`;
}

export function formatDurationMs(ms: number | null | undefined): string {
	if (ms == null) return "—";
	return ms >= 1000 ? `${(ms / 1000).toFixed(2)}s` : `${Math.round(ms)}ms`;
}

export function formatIsoShort(value: string | null | undefined): string {
	if (!value) return "—";
	const date = new Date(value);
	if (Number.isNaN(date.getTime())) return value;
	return new Intl.DateTimeFormat("zh-CN", {
		month: "2-digit",
		day: "2-digit",
		hour: "2-digit",
		minute: "2-digit",
		hour12: false,
		timeZone: "Asia/Shanghai",
	}).format(date);
}

export function statusBadgeVariant(status: string): "healthy" | "warning" | "critical" | "idle" {
	if (
		status === "healthy" ||
		status === "ready" ||
		status === "success" ||
		status === "pass" ||
		status === "completed" ||
		status === "skipped_unchanged"
	) {
		return "healthy";
	}
	if (
		status === "critical" ||
		status === "failed" ||
		status === "fail" ||
		status === "blocked" ||
		status === "L1_REJECT_WRITE"
	) {
		return "critical";
	}
	if (
		status === "degraded" ||
		status === "lagging" ||
		status === "not_initialized" ||
		status === "warn" ||
		status === "L2_QUARANTINE_ROW" ||
		status === "L3_DEGRADE_WITH_BADGE"
	) {
		return "warning";
	}
	return "idle";
}

const STATUS_ZH_MAP: Readonly<Record<string, string>> = {
	healthy: "就绪",
	ready: "就绪",
	success: "成功",
	completed: "已完成",
	skipped_unchanged: "无变更",
	degraded: "降级",
	lagging: "滞后",
	not_initialized: "未初始化",
	blocked: "阻断",
	critical: "异常",
	failed: "失败",
	pending: "待执行",
	running: "运行中",
	idle: "空闲",
	standby: "待命",
	never_run: "尚未备份",
	warn: "警告",
	pass: "通过",
	fail: "失败",
};

export function statusLabelZh(status: string): string {
	return STATUS_ZH_MAP[status] ?? status;
}

export const CLOCK_AXIS_START_MIN = 8 * 60;
export const CLOCK_AXIS_END_MIN = 23 * 60;
export const CLOCK_AXIS_SPAN_MIN = CLOCK_AXIS_END_MIN - CLOCK_AXIS_START_MIN;

const WAVE_DEFAULT_MINUTES: Readonly<Record<string, number>> = {
	wave4: 8 * 60 + 45,
	wave1: 17 * 60 + 30,
	wave2: 20 * 60 + 15,
	wave3: 22 * 60 + 15,
};

export function parseScheduleMinutes(schedule: string, waveKey: string): number {
	const match = /(\d{1,2}):(\d{2})/.exec(schedule);
	if (match) {
		const mins = Number(match[1]) * 60 + Number(match[2]);
		if (mins >= CLOCK_AXIS_START_MIN && mins <= CLOCK_AXIS_END_MIN) return mins;
	}
	return WAVE_DEFAULT_MINUTES[waveKey] ?? 12 * 60;
}

export interface BusinessStatusHero {
	readonly headline: string;
	readonly detail: string;
	readonly tone: "healthy" | "warning" | "critical";
}

export function buildBusinessStatusHero(health: SystemDataHealth): BusinessStatusHero {
	if (health.service_alive === false) {
		return {
			headline: "后端服务离线，当前仅可浏览本地缓存界面",
			detail: "请检查本地服务进程与存储锁状态后刷新。",
			tone: "critical",
		};
	}
	if (health.lake_initialized === false) {
		return {
			headline: "数据湖尚未初始化，先核对各用途缺口",
			detail: "可管理偏好和手工账户。回补后逐项检查截止日、缺表和策略放行结果。",
			tone: "warning",
		};
	}
	const readyLabels = (health.use_readiness ?? []).filter((u) => u.status === "ready").map((u) => u.label);
	const blockedLabels = (health.use_readiness ?? []).filter((u) => u.status !== "ready").map((u) => u.label);
	const intradayOpen = health.intraday?.primary_source.circuit_open === true;
	const businessDate = health.current_clock.as_of_date;

	if (readDataHealthOutlook(health).tone === "healthy" && blockedLabels.length === 0) {
		return {
			headline: "可看盘，也可核对信号与深度复盘",
			detail: `业务钟 ${businessDate} · 盘中源 ${health.intraday?.primary_source.provider ?? "待命"} 正常 · 每日 4 波次计划`,
			tone: "healthy",
		};
	}
	const readyPart = readyLabels.length > 0 ? `当前可用：${readyLabels.join("、")}` : "基础历史查询可用";
	const blockedPart = blockedLabels.length > 0 ? `；待补齐：${blockedLabels.join("、")}` : "";
	const intradayPart = intradayOpen ? " · 日内主源熔断，自动降级至备源或日线" : "";
	return {
		headline: `${readyPart}${blockedPart}`,
		detail: `业务钟 ${businessDate}${intradayPart}`,
		tone: health.overall_status === "critical" ? "critical" : "warning",
	};
}
