import { keepPreviousData, useQuery } from "@tanstack/react-query";
import {
	fetchBacktestAudit,
	fetchBacktestBenchmark,
	fetchBacktestNav,
	fetchBacktestReport,
	fetchBacktestRun,
	fetchBacktestTrades,
} from "../api/backtests";
import { isBacktestInProgress } from "../types";

export const backtestKeys = {
	all: ["backtests"] as const,
	run: (runId: string) => [...backtestKeys.all, "run", runId] as const,
	report: (runId: string) => [...backtestKeys.run(runId), "report"] as const,
	nav: (runId: string) => [...backtestKeys.run(runId), "nav"] as const,
	benchmark: (runId: string) => [...backtestKeys.run(runId), "benchmark"] as const,
	trades: (runId: string) => [...backtestKeys.run(runId), "trades"] as const,
	tradesByDate: (runId: string, tradeDate: string) =>
		[...backtestKeys.run(runId), "trades-by-date", tradeDate] as const,
	audit: (runId: string) => [...backtestKeys.run(runId), "audit"] as const,
};

export function useBacktestRun(runId: string) {
	return useQuery({
		queryKey: backtestKeys.run(runId),
		refetchInterval: (query) => (isBacktestInProgress(query.state.data?.status) ? 2000 : false),
		queryFn: () => fetchBacktestRun(runId),
		enabled: runId.length > 0,
	});
}

export function useBacktestReport(runId: string) {
	return useQuery({
		queryKey: backtestKeys.report(runId),
		queryFn: () => fetchBacktestReport(runId),
		enabled: runId.length > 0,
	});
}

export function useBacktestNav(runId: string) {
	return useQuery({
		queryKey: backtestKeys.nav(runId),
		queryFn: () => fetchBacktestNav(runId),
		enabled: runId.length > 0,
	});
}

export function useBacktestBenchmark(runId: string, enabled = true) {
	return useQuery({
		queryKey: backtestKeys.benchmark(runId),
		queryFn: () => fetchBacktestBenchmark(runId),
		enabled: enabled && runId.length > 0,
	});
}

export function useBacktestTrades(runId: string, offset: number, enabled: boolean) {
	return useQuery({
		queryKey: [...backtestKeys.trades(runId), offset],
		queryFn: ({ signal }) => fetchBacktestTrades(runId, offset, undefined, signal),
		placeholderData: keepPreviousData,
		enabled: enabled && runId.length > 0,
	});
}

export function useBacktestAudit(runId: string) {
	return useQuery({
		queryKey: backtestKeys.audit(runId),
		queryFn: () => fetchBacktestAudit(runId),
		enabled: runId.length > 0,
	});
}
