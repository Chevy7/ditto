import { isValidIsoCalendarDate, sessionDateTime } from "@/lib/iso-calendar-date";
import type { SystemDataHealth, TriggerWaveActionRequest, WaveHealthSummary } from "../api/system";

export function schedulerEvidence(scheduler: SystemDataHealth["scheduler"]) {
	const heartbeat = sessionDateTime(scheduler?.heartbeat_at ?? "");
	const status = !scheduler
		? "调度状态待核"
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
	const next = verified ? sessionDateTime(wave.next_run_at ?? "") : null;
	const failed = wave.failed_datasets ?? [];
	const uses = health.use_readiness?.filter((use) =>
		[...(use.missing_datasets ?? []), ...(use.degraded_datasets ?? [])].some((key) => failed.includes(key)),
	);
	const names = failed
		.map((key) => DATASET_NAMES[key])
		.filter(Boolean)
		.join("、");
	const impact = uses?.length ? `影响${uses.map((use) => use.label).join("、")}` : "按用途核对可用截止日";
	return {
		summary: `${wave.label} · ${wave.ready_datasets}/${wave.total_datasets} 表就绪`,
		failures: failed.length ? `${names} 失败表 ${failed.join("、")} · ${impact}` : null,
		timing: `${status} · 末次心跳 ${heartbeat ?? "待核"} · ${next ? `下次目标 ${next}` : "未取得下次运行时间。请刷新核对调度与心跳。"}`,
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
