import { isValidIsoCalendarDate, sessionDateTime } from "@/lib/iso-calendar-date";
import type { SystemDataHealth, TriggerWaveActionRequest, WaveHealthSummary } from "../api/system";

import { formatReadinessCutoff } from "../lib/system-format";

// Scheduler snapshots carry offset-aware instants. A date or local wall clock is not a heartbeat.
function schedulerTime(value: string | null | undefined) {
	if (
		!value ||
		!isValidIsoCalendarDate(value.slice(0, 10)) ||
		!/^.{10}T(?:[01]\d|2[0-3]):\d{2}(:\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:\d{2})$/.test(value)
	)
		return null;
	return sessionDateTime(value);
}

export function schedulerEvidence(scheduler: SystemDataHealth["scheduler"]) {
	const heartbeat = schedulerTime(scheduler?.heartbeat_at);
	const status = !scheduler
		? "未返回调度状态"
		: !scheduler.running
			? "调度已停止"
			: !scheduler.alive
				? "调度心跳异常"
				: !heartbeat
					? "调度心跳待核"
					: "调度运行中";
	return { status, heartbeat, verified: Boolean(scheduler?.running && scheduler.alive && heartbeat) };
}

const DATASET_NAMES: Readonly<Record<string, string>> = {
	etf_nav_daily: "ETF 净值",
	eq_bar_daily: "股票日线",
	etf_bar_daily: "ETF 日线",
	corp_share_unlock_events: "限售解禁",
};

export function waveEvidence(health: SystemDataHealth, wave: WaveHealthSummary) {
	const { status, heartbeat, verified } = schedulerEvidence(health.scheduler);
	const next = verified ? schedulerTime(wave.next_run_at) : null;
	const failed = wave.failed_datasets ?? [];
	const lagging = wave.lagging_datasets ?? [];
	const uses = health.use_readiness ?? [];
	const related = uses.filter((use) =>
		[...(use.missing_datasets ?? []), ...(use.degraded_datasets ?? []), ...(use.lagging_datasets ?? [])].some(
			(key) => failed.includes(key) || lagging.includes(key),
		),
	);
	const names = failed
		.map((key) => DATASET_NAMES[key])
		.filter(Boolean)
		.join("、");
	const overdue = wave.cutoff_status === "overdue";
	const notExecuted = wave.target_date_executed === false;
	const check = related.length ? related : uses.filter((use) => use.status !== "ready");
	const impact = check.map((use) => `${use.label} ${formatReadinessCutoff(health.current_clock, use)}`).join("、");
	const nextRun =
		next && heartbeat && next > heartbeat
			? `下次目标 ${next}`
			: verified
				? "未取得下次运行时间。本波次未返回有效安排，请只读刷新。"
				: "未取得下次运行时间。待调度运行且心跳正常后只读刷新。";
	const executionStatus = notExecuted
		? "目标日尚未执行"
		: failed.length
			? "存在失败表"
			: overdue
				? "到期未齐"
				: "目标日已执行";
	return {
		wave,
		executionStatus,
		summary: `${wave.label} · ${executionStatus} · ${wave.ready_datasets}/${wave.total_datasets} 表就绪`,
		overdue: overdue
			? `${wave.expected_business_date ? `${wave.expected_business_date} 的数据` : "本批数据"}已到期，尚未就绪。`
			: null,
		failures: failed.length
			? `${names ? `${names} ` : ""}失败表 ${failed.join("、")}`
			: lagging.length
				? `滞后表 ${lagging.join("、")}`
				: overdue
					? notExecuted
						? "目标日尚未执行，原因待核。"
						: "未列出失败表，原因待核。"
					: null,
		impact:
			impact && (failed.length || lagging.length || overdue || notExecuted)
				? `${related.length ? "影响" : "用途另核"} · ${impact}`
				: null,
		timing: `${status} · 末次心跳 ${heartbeat ?? "待核"}`,
		nextRun,
		lastRun: sessionDateTime(wave.last_run_at ?? "") ?? "待核",
		lastSuccess: sessionDateTime(wave.last_dataset_success_at ?? "") ?? "暂无记录",
	};
}
export type WaveEvidenceModel = ReturnType<typeof waveEvidence>;

export interface WaveAttempt {
	readonly wave: TriggerWaveActionRequest["wave"];
	readonly expectedBusinessDate: string | null;
}

export function pendingWaveEvidence(health: SystemDataHealth | undefined, attempt: WaveAttempt) {
	const current = health?.waves?.find((entry) => entry.wave === attempt.wave);
	const day = attempt.expectedBusinessDate;
	const sameDay = day && isValidIsoCalendarDate(day) && current?.expected_business_date === day;
	return {
		label: current?.label ?? attempt.wave,
		targetDate: day ?? "待核",
		guidance: sameDay
			? "请核对运行记录和表水位，待调度空闲后确认。"
			: "目标已变或日期缺失，请查原任务记录和表水位。当前进度不能替代原回执。",
		canConfirm: Boolean(
			sameDay &&
				current.latest_status !== "running" &&
				schedulerEvidence(health?.scheduler).verified &&
				health?.scheduler?.active_wave === null,
		),
	};
}
