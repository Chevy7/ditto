import {
	encodeSignalIds,
	missingSignalPackage,
	type SignalPlanDetailResponse,
	type SignalQueueHealth,
} from "@/entities/account";
import type { QueryClockPhase } from "@/entities/query-clock";

interface QueueInput {
	readonly accountId: string;
	readonly accountNotice?: string | undefined;
	readonly paper?: boolean;
	readonly date: string;
	readonly phase: QueryClockPhase;
	readonly historical: boolean;
	readonly generation: number | null | undefined;
	readonly active: number | undefined;
	readonly health?: SignalQueueHealth | undefined;
	readonly packageDate: string | null;
	readonly busy: boolean;
	readonly failed: boolean;
	readonly total: number;
	readonly pending: readonly {
		readonly signalId: string;
		readonly name: string;
		readonly plan?:
			| (Pick<SignalPlanDetailResponse, "plan_id" | "plan_version"> & { readonly earliest_executable_date?: string })
			| null;
		readonly intendedDate?: string;
		readonly confirmedPending?: number;
		readonly suspended?: boolean;
	}[];
}
function nextReview(row: QueueInput["pending"][number], historical: boolean) {
	if (historical) return "历史只读";
	if (row.confirmedPending) return `${row.confirmedPending} 股待登记`;
	if (row.suspended) return "信号日停牌，须核实复牌";
	if (row.plan?.earliest_executable_date) return `最早 ${row.plan.earliest_executable_date}，须复核执行条件`;
	return row.intendedDate ? `拟交易日 ${row.intendedDate}，须核对计划` : "执行日待核";
}

export function buildSignalQueue(input: QueueInput) {
	const { accountId, date, packageDate, busy, failed, total, pending } = input;
	const unavailable = (label: string, retryable = false) => ({
		label,
		description: label,
		search: null,
		retryable,
		strategyAction: null,
	});
	if (input.paper) return unavailable("模拟账户 · 切换到手工账户核对信号");
	if (!accountId) return unavailable(input.accountNotice ?? "待建账 · 请先选择手工账户");
	if (failed) return unavailable(input.historical ? "待办读取失败，历史计划与账本未核对" : "待办读取失败", true);
	if (busy || !date) return unavailable("待办核对中");
	if (!packageDate) {
		const reason = missingSignalPackage(input);
		return { ...unavailable(reason.label), strategyAction: reason.strategyAction };
	}
	const when = packageDate === date ? date : `历史 ${packageDate}`;
	const preview = pending.slice(0, 3);
	const first = preview[0];
	if (!first) return unavailable(total ? `${when} · ${total} 笔已处理` : `${when} · 0 笔信号`);
	return {
		label: `${when} · ${pending.length} 笔待核对${input.historical ? " · 历史独立否决未核" : ""}`,
		retryable: false,
		strategyAction: null,
		description:
			`先核对${first.name} · ${nextReview(first, input.historical)}` +
			(preview.length > 1
				? ` · 另有${preview
						.slice(1)
						.map((row) => row.name)
						.join("、")}${pending.length > 3 ? " 等" : ""}`
				: ""),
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
