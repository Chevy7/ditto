import { useQuery } from "@tanstack/react-query";
import {
	backtestAuditQueryOptions,
	backtestBenchmarkQueryOptions,
	backtestKeys,
	backtestNavQueryOptions,
	backtestReportQueryOptions,
	backtestRunDetailQueryOptions,
	backtestTradesPageQueryOptions,
} from "../queries/backtest-queries";

export { backtestKeys };

export function useBacktestRun(runId: string) {
	return useQuery(backtestRunDetailQueryOptions(runId, { pollInProgress: true, retry: "inherit" }));
}

export function useBacktestReport(runId: string) {
	return useQuery(backtestReportQueryOptions(runId, { retry: "inherit" }));
}

export function useBacktestNav(runId: string) {
	return useQuery(backtestNavQueryOptions(runId, { retry: "inherit" }));
}

export function useBacktestBenchmark(runId: string, enabled = true) {
	return useQuery(backtestBenchmarkQueryOptions(runId, enabled, { retry: "inherit" }));
}

export function useBacktestTrades(runId: string, offset: number, enabled: boolean) {
	return useQuery(backtestTradesPageQueryOptions(runId, offset, enabled));
}

export function useBacktestAudit(runId: string) {
	return useQuery(backtestAuditQueryOptions(runId));
}
