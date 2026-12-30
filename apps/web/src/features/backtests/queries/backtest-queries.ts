import { keepPreviousData, queryOptions } from "@tanstack/react-query";
import { backtestDivergenceKeys, fetchBacktestCompareDivergence } from "../api/backtest-divergence";
import {
	fetchBacktestAudit,
	fetchBacktestBenchmark,
	fetchBacktestNav,
	fetchBacktestParticipation,
	fetchBacktestReport,
	fetchBacktestRequest,
	fetchBacktestRun,
	fetchBacktestRunStatusCounts,
	fetchBacktestRuns,
	fetchBacktestTrades,
	fetchBacktestTradesByDate,
} from "../api/backtests";
import { fetchClassicBacktestRecipes } from "../api/dual-speed";
import { listResearchJudgments } from "../api/research-judgments";
import { divergenceLabel } from "../lib/divergence-readings";
import { isMissingReport } from "../lib/report-evidence";
import { isBacktestInProgress } from "../types";

export const backtestKeys = {
	all: ["backtests"] as const,
	runs: () => [...backtestKeys.all, "runs"] as const,
	run: (runId: string) => [...backtestKeys.all, "run", runId] as const,
	report: (runId: string) => [...backtestKeys.run(runId), "report"] as const,
	nav: (runId: string) => [...backtestKeys.run(runId), "nav"] as const,
	benchmark: (runId: string) => [...backtestKeys.run(runId), "benchmark"] as const,
	trades: (runId: string) => [...backtestKeys.run(runId), "trades"] as const,
	tradesByDate: (runId: string, tradeDate: string) =>
		[...backtestKeys.run(runId), "trades-by-date", tradeDate] as const,
	audit: (runId: string) => [...backtestKeys.run(runId), "audit"] as const,
};

export function backtestRunsQueryOptions(options?: {
	readonly pollInProgress?: boolean | undefined;
	readonly search?: string | undefined;
	readonly status?: string | undefined;
	readonly limit?: number | undefined;
	readonly offset?: number | undefined;
}) {
	const pollInProgress = Boolean(options?.pollInProgress);
	const hasQuery = Boolean(
		options?.search || options?.status || options?.limit !== undefined || options?.offset !== undefined,
	);
	return queryOptions({
		queryKey: hasQuery
			? ([
					...backtestKeys.runs(),
					options?.search ?? "",
					options?.status ?? "",
					options?.limit ?? 100,
					options?.offset ?? 0,
				] as const)
			: backtestKeys.runs(),
		queryFn: () =>
			hasQuery
				? fetchBacktestRuns({
						search: options?.search,
						status: options?.status,
						limit: options?.limit,
						offset: options?.offset,
					})
				: fetchBacktestRuns(),
		refetchInterval: pollInProgress
			? (query) => ((query.state.data ?? []).some((run) => isBacktestInProgress(run.status)) ? 2000 : false)
			: false,
		...(pollInProgress ? {} : { staleTime: 15_000 }),
	});
}

export function backtestRunStatusCountsQueryOptions(params?: {
	readonly strategyId?: string | undefined;
	readonly search?: string | undefined;
}) {
	return queryOptions({
		queryKey: [...backtestKeys.runs(), "status-counts", params?.strategyId ?? "", params?.search ?? ""] as const,
		queryFn: () => fetchBacktestRunStatusCounts(params),
		staleTime: 15_000,
	});
}

export function backtestClassicRecipesQueryOptions() {
	return queryOptions({
		queryKey: ["backtest", "classic-recipes"] as const,
		queryFn: fetchClassicBacktestRecipes,
		staleTime: 10 * 60_000,
	});
}

export type ObservedRunMode = "follow" | "snapshot" | "studio";

export function backtestRunDetailQueryOptions(
	runId: string,
	options?: {
		readonly enabled?: boolean | undefined;
		readonly pollInProgress?: boolean | "studio" | undefined;
		readonly retry?: boolean | number | "inherit" | undefined;
	},
) {
	const pollInProgress = options?.pollInProgress;
	const retry = options?.retry;
	return queryOptions({
		queryKey: backtestKeys.run(runId),
		queryFn: ({ signal }) => fetchBacktestRun(runId, signal),
		enabled: Boolean(runId) && (options?.enabled ?? true),
		refetchInterval: pollInProgress
			? (query) => {
					if (!isBacktestInProgress(query.state.data?.status)) return false;
					// Split the first two-second interval only. Keep the normal cadence for long runs.
					if (pollInProgress === "studio" && query.state.status === "success") {
						if (query.state.dataUpdateCount === 1) return 500;
						if (query.state.dataUpdateCount === 2) {
							// Queued launches can still be awaiting a worker at 500 ms.
							// Move the existing read forward without adding another poll.
							return query.state.data?.status === "pending" ? 1250 : 1500;
						}
					}
					return 2000;
				}
			: false,
		...(retry === "inherit" ? {} : { retry: retry ?? false }),
	});
}

export function observedBacktestRunQueryOptions(runId: string, mode: ObservedRunMode) {
	const follow = mode !== "snapshot";
	return queryOptions({
		...backtestRunDetailQueryOptions(runId, {
			pollInProgress: mode === "studio" ? "studio" : follow,
			retry: "inherit",
		}),
		refetchOnMount: follow ? "always" : false,
		refetchOnWindowFocus: follow,
		refetchOnReconnect: follow,
	});
}

export function backtestNavQueryOptions(
	runId: string,
	options?: {
		readonly enabled?: boolean;
		readonly staleTime?: number | undefined;
		readonly retry?: boolean | number | "inherit" | undefined;
		readonly throwOnError?: boolean | undefined;
	},
) {
	const retry = options?.retry;
	return queryOptions({
		queryKey: backtestKeys.nav(runId),
		queryFn: () => fetchBacktestNav(runId),
		// A first-load 404 must survive remount, reconnect and changes to the other selections.
		// Explicit retries can still fetch this key after the user checks the report.
		enabled: ({ state }) => Boolean(runId) && (options?.enabled ?? true) && !isMissingReport(state.error),
		...(options?.staleTime !== undefined ? { staleTime: options.staleTime } : {}),
		...(options?.throwOnError !== undefined ? { throwOnError: options.throwOnError } : {}),
		...(retry === "inherit" ? {} : { retry: retry ?? false }),
	});
}

export function backtestReportQueryOptions(
	runId: string,
	options?: {
		readonly retry?: boolean | number | "inherit" | undefined;
		readonly throwOnError?: boolean | undefined;
	},
) {
	const retry = options?.retry;
	return queryOptions({
		queryKey: backtestKeys.report(runId),
		queryFn: ({ signal }) => fetchBacktestReport(runId, signal),
		enabled: Boolean(runId),
		...(options?.throwOnError !== undefined ? { throwOnError: options.throwOnError } : {}),
		...(retry === "inherit" ? {} : { retry: retry ?? false }),
	});
}

export function backtestBenchmarkQueryOptions(
	runId: string,
	enabled = true,
	options?: { readonly retry?: boolean | number | "inherit" | undefined },
) {
	const retry = options?.retry;
	return queryOptions({
		queryKey: backtestKeys.benchmark(runId),
		queryFn: () => fetchBacktestBenchmark(runId),
		enabled: Boolean(runId) && enabled,
		...(retry === "inherit" ? {} : { retry: retry ?? false }),
	});
}

export function backtestTradesPageQueryOptions(runId: string, offset: number, enabled: boolean) {
	return queryOptions({
		queryKey: [...backtestKeys.trades(runId), offset] as const,
		queryFn: ({ signal }) => fetchBacktestTrades(runId, offset, undefined, signal),
		placeholderData: keepPreviousData,
		enabled: enabled && runId.length > 0,
	});
}

export function backtestTradesByDateQueryOptions(runId: string, tradeDate: string, enabled: boolean) {
	return queryOptions({
		queryKey: backtestKeys.tradesByDate(runId, tradeDate),
		queryFn: ({ signal }) => fetchBacktestTradesByDate(runId, tradeDate, signal),
		enabled: Boolean(enabled && tradeDate && runId),
		retry: false,
	});
}

export function backtestAuditQueryOptions(runId: string) {
	return queryOptions({
		queryKey: backtestKeys.audit(runId),
		queryFn: () => fetchBacktestAudit(runId),
		enabled: runId.length > 0,
	});
}

export function backtestRequestQueryOptions(
	runId: string,
	options: { readonly open: boolean; readonly status: string },
) {
	return queryOptions({
		queryKey: [...backtestKeys.run(runId), "request", options.status] as const,
		// Qualification can change when the run finishes or data is republished.
		staleTime: 0,
		queryFn: () => fetchBacktestRequest(runId),
		enabled: options.open,
		refetchInterval: options.open && ["pending", "running"].includes(options.status) ? 2000 : false,
	});
}

export function backtestParticipationQueryOptions(params: {
	readonly runId: string;
	readonly identity: string | undefined;
	readonly selectedDate: string;
	readonly offset: number;
	readonly enabled: boolean;
}) {
	return queryOptions({
		queryKey: [
			...backtestKeys.run(params.runId),
			"participation",
			params.identity,
			params.selectedDate,
			params.offset,
		] as const,
		queryFn: () => fetchBacktestParticipation(params.runId, params.identity ?? "", params.selectedDate, params.offset),
		enabled: params.enabled,
	});
}

export function backtestCompareDivergenceQueryOptions(baselineRunId: string, variantRunId: string) {
	return queryOptions({
		queryKey: backtestDivergenceKeys.compare(baselineRunId, variantRunId),
		queryFn: ({ signal }) => fetchBacktestCompareDivergence({ baselineRunId, variantRunId }, signal),
		enabled: Boolean(baselineRunId && variantRunId),
		retry: false,
	});
}

export function backtestDivergenceHeadlineQueryOptions(baselineRunId: string, variantRunId: string, enabled: boolean) {
	return queryOptions({
		queryKey: backtestDivergenceKeys.compare(baselineRunId, variantRunId),
		queryFn: ({ signal }) => fetchBacktestCompareDivergence({ baselineRunId, variantRunId }, signal),
		enabled,
		retry: false,
		staleTime: 60_000,
		select: (dto) => ({
			reading: divergenceLabel(dto.analysis),
			firstDivergenceDate: dto.analysis.first_divergence_date,
			sameDayDiffPp: dto.analysis.same_day_return_diff_pp,
			post5dDiffPp: dto.analysis.post_5d_cumulative_diff_pp,
			summarySentence: dto.analysis.summary_sentence,
		}),
	});
}

export const RESEARCH_JUDGMENTS_KEY = ["research-judgments"] as const;

export function backtestResearchJudgmentsQueryOptions(limit = 20) {
	return queryOptions({
		queryKey: RESEARCH_JUDGMENTS_KEY,
		queryFn: () => listResearchJudgments(limit),
	});
}
