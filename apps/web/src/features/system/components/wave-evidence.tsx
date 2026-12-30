import { Button } from "@/components/ui/button";
import { sessionDateTime } from "@/lib/iso-calendar-date";
import type { SystemDataHealth, WaveHealthSummary } from "../api/system";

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

interface WaveProps {
	readonly health: SystemDataHealth;
	readonly wave: WaveHealthSummary;
}

export function WaveEvidence({ health, wave }: WaveProps) {
	const { status, heartbeat, verified } = schedulerEvidence(health.scheduler);
	const next = verified ? sessionDateTime(wave.next_run_at ?? "") : null;
	const failed = wave.failed_datasets ?? [];
	const uses = health.use_readiness?.filter((use) =>
		[...(use.missing_datasets ?? []), ...(use.degraded_datasets ?? [])].some((key) => failed.includes(key)),
	);
	return (
		<div className="space-y-1 wrap-anywhere text-(--text-secondary)">
			{failed.length > 0 && (
				<p className="font-medium text-(--status-warn-fg)">
					{failed
						.map((key) => DATASET_NAMES[key])
						.filter(Boolean)
						.join("、")}{" "}
					失败表 {failed.join("、")}
					{uses?.length ? ` · 影响${uses.map((use) => use.label).join("、")}` : " · 按用途核对可用截止日"}
				</p>
			)}
			<p className="tabular-nums">
				{status} · 末次心跳 {heartbeat ?? "待核"} ·{" "}
				{next ? `下次目标 ${next}` : "未取得下次运行时间。请刷新核对调度与心跳。"}
			</p>
		</div>
	);
}

export function WaveInspectionSummary({
	health,
	wave,
	refreshing,
	onRefresh,
}: WaveProps & {
	readonly refreshing: boolean;
	readonly onRefresh: () => void;
}) {
	return (
		<section aria-label="波次核对" className="space-y-1 py-2 text-sm">
			<div className="flex flex-wrap items-center justify-between gap-1">
				<h2 className="font-semibold text-(--text-primary)">
					{wave.label} · {wave.ready_datasets}/{wave.total_datasets} 表就绪
				</h2>
				<Button type="button" size="xs" variant="outline" disabled={refreshing} onClick={onRefresh}>
					只读刷新波次
				</Button>
			</div>
			<WaveEvidence health={health} wave={wave} />
		</section>
	);
}
