import { encodeSignalIds, type SignalPlanDetailResponse } from "@/entities/account";
import type { QueryClockPhase } from "@/entities/query-clock";

interface QueueInput {
	readonly accountId: string;
	readonly accountNotice?: string | undefined;
	readonly paper?: boolean;
	readonly date: string;
	readonly phase: QueryClockPhase;
	readonly historical: boolean;
	readonly generation: number | null | undefined;
	readonly active: number;
	readonly packageDate: string | null;
	readonly busy: boolean;
	readonly failed: boolean;
	readonly total: number;
	readonly pending: readonly {
		readonly signalId: string;
		readonly name: string;
		readonly plan?: Pick<SignalPlanDetailResponse, "plan_id" | "plan_version"> | null;
	}[];
}
export function buildSignalQueue(input: QueueInput) {
	const { accountId, date, active, packageDate, busy, failed, total, pending } = input;
	const unavailable = (label: string, retryable = false) => ({ label, description: label, search: null, retryable });
	if (input.paper) return unavailable("模拟账户 · 切换到手工账户核对信号");
	if (!accountId) return unavailable(input.accountNotice ?? "待建账 · 请先选择手工账户");
	if (failed) return unavailable("待办读取失败", true);
	if (busy || !date) return unavailable("待办核对中");
	if (!packageDate) return unavailable(active === 0 ? "未启用策略" : "信号待生成");
	const when = packageDate === date ? date : `历史 ${packageDate}`;
	const preview = pending.slice(0, 3);
	const first = preview[0];
	if (!first) return unavailable(total ? `${when} · ${total} 笔已处理` : `${when} · 0 笔信号`);
	return {
		label: `${when} · ${pending.length} 笔待核对`,
		retryable: false,
		description: preview.map((row) => row.name).join("、") + (pending.length > 3 ? " 等" : ""),
		search: {
			signal_date: packageDate,
			as_of_date: date,
			phase: input.phase,
			...(input.historical ? { historical: 1 as const } : {}),
			...(input.generation != null ? { lake_generation_id: input.generation } : {}),
			...(first.plan ? { plan_id: first.plan.plan_id, plan_version: first.plan.plan_version } : {}),
			account_id: accountId,
			signal_id: first.signalId,
			mode: "verify" as const,
			queue_count: pending.length,
			queue_preview: encodeSignalIds(preview.map((row) => row.signalId)),
		},
	};
}
export type TodaySignalQueue = ReturnType<typeof buildSignalQueue>;
