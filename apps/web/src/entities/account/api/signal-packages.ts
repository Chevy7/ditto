import type { components } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";

export type SignalQueueHealth = Pick<
	components["schemas"]["SystemDataHealthResponse"],
	"current_clock" | "scheduler" | "strategy_gate_decisions"
>;
export type TodaySignalRowResponse = components["schemas"]["TodaySignalRowResponse"];

export const signalsKeys = {
	all: ["portfolio-signals-v2"] as const,
	today: (params: {
		readonly signalDate: string;
		readonly manualAccountId?: string | undefined;
		readonly paperAccountId?: string | undefined;
		readonly strategyId?: string | undefined;
	}) => [...signalsKeys.all, "today", params] as const,
	vetoes: (params?: { readonly startDate?: string | undefined; readonly endDate?: string | undefined }) =>
		[...signalsKeys.all, "vetoes", params ?? {}] as const,
	generationDiff: (params: { readonly strategyId: string; readonly signalDate?: string | undefined }) =>
		[...signalsKeys.all, "generation-diff", params] as const,
};

export async function fetchTodaySignals(
	params: {
		readonly isLatestVisible?: boolean;
		readonly asOfDate?: string | undefined;
		readonly phase?: "PRE_OPEN" | "POST_CLOSE" | undefined;
		readonly signalDate: string;
		readonly manualAccountId?: string | undefined;
		readonly paperAccountId?: string | undefined;
		readonly strategyId?: string | undefined;
	},
	signal?: AbortSignal,
): Promise<components["schemas"]["TodaySignalsResponse"]> {
	return apiClient.get("/api/v1/portfolio/signals/today", {
		...(signal ? { signal } : {}),
		params: {
			query: {
				signal_date: params.signalDate,
				...(params.isLatestVisible ? { is_latest_visible: true } : {}),
				...(params.asOfDate ? { as_of_date: params.asOfDate, phase: params.phase ?? "POST_CLOSE" } : {}),
				...(params.manualAccountId ? { manual_account_id: params.manualAccountId } : {}),
				...(params.paperAccountId ? { paper_account_id: params.paperAccountId } : {}),
				...(params.strategyId ? { strategy_id: params.strategyId } : {}),
			},
		},
	});
}
