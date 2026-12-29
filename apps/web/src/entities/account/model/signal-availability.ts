import { sessionDateTime } from "@/lib/iso-calendar-date";
import type { SignalQueueHealth } from "../api/signal-packages";

interface QueueScope {
	readonly date: string;
	readonly historical: boolean;
	readonly filtered?: boolean;
	readonly active: number | undefined;
	readonly health?: SignalQueueHealth | undefined;
}

function dispatchStatus(date: string, active: number, health: SignalQueueHealth) {
	const gates = health.strategy_gate_decisions ?? [];
	const unknown = `${date} 未见信号包，原因待核`;
	const scheduled = sessionDateTime(gates[0]?.dispatch?.scheduled_at ?? "");
	// Dispatch receipts are dated per strategy. A generic wave failure does not identify a blocked strategy.
	if (
		!scheduled?.startsWith(date) ||
		gates.length !== active ||
		!gates.every(({ dispatch }) => dispatch && sessionDateTime(dispatch.scheduled_at) === scheduled)
	)
		return unknown;
	if (gates.every(({ dispatch }) => dispatch?.state === "pending")) return `尚未到发包时刻 ${scheduled}（上海）`;
	const blocked = gates.find(
		({ dispatch, status, blocked_by_datasets }) =>
			dispatch?.state === "missing" && status !== "emitted" && blocked_by_datasets?.length,
	);
	if (blocked) return `${date} · ${blocked.strategy_name} 缺 ${blocked.blocked_by_datasets?.join("、")}`;
	if (gates.every(({ dispatch }) => dispatch?.state === "recovered_not_sent")) return `${date} 依赖已补齐，仍未发包`;
	if (gates.every(({ dispatch }) => dispatch?.state === "missing")) return `已过 ${scheduled}，未见发包回执`;
	return unknown;
}

/** An empty list without a package is not evidence of zero targets or of a failed job. */
export function missingSignalPackage({ date, historical, filtered, active, health }: QueueScope) {
	const unknown = { label: `${date} 未见信号包，原因待核`, strategyAction: "核对策略" };
	if (!health || historical || filtered || health.current_clock.as_of_date !== date || active == null) return unknown;
	if (active === 0 && !health.strategy_gate_decisions?.length)
		return { label: "当前未启用策略", strategyAction: "前往策略库激活策略" };
	const scheduler = health.scheduler;
	const stopped =
		scheduler?.alive === false
			? ` · 当前调度已停止，末次心跳 ${sessionDateTime(scheduler.heartbeat_at ?? "") ?? "待核"}`
			: "";
	return { ...unknown, label: dispatchStatus(date, active, health) + stopped };
}
