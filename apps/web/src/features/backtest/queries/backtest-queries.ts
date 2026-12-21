import { queryOptions } from "@tanstack/react-query";
import {
	fetchBacktestBenchmark,
	fetchBacktestNav,
	fetchBacktestReport,
	fetchBacktestRun,
	fetchBacktestRuns,
} from "../api/backtests";
import { fetchClassicBacktestRecipes } from "../api/dual-speed";
import { backtestKeys } from "../hooks";

export function backtestRunsQueryOptions() {
	return queryOptions({
		queryKey: backtestKeys.all,
		queryFn: fetchBacktestRuns,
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

export function backtestRunDetailQueryOptions(runId: string) {
	return queryOptions({
		queryKey: backtestKeys.run(runId),
		queryFn: ({ signal }) => fetchBacktestRun(runId, signal),
		enabled: Boolean(runId),
		retry: false,
	});
}

export function backtestNavQueryOptions(runId: string) {
	return queryOptions({
		queryKey: backtestKeys.nav(runId),
		queryFn: () => fetchBacktestNav(runId),
		enabled: Boolean(runId),
		retry: false,
	});
}

export function backtestReportQueryOptions(runId: string) {
	return queryOptions({
		queryKey: backtestKeys.report(runId),
		queryFn: () => fetchBacktestReport(runId),
		enabled: Boolean(runId),
		retry: false,
	});
}

export function backtestBenchmarkQueryOptions(runId: string, enabled = true) {
	return queryOptions({
		queryKey: backtestKeys.benchmark(runId),
		queryFn: () => fetchBacktestBenchmark(runId),
		enabled: Boolean(runId) && enabled,
		retry: false,
	});
}
