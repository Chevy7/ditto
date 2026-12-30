import { queryOptions } from "@tanstack/react-query";
import {
	fetchAlertPreferences,
	fetchSystemBootstrapStatus,
	fetchSystemDataHealth,
	fetchSystemTradingCalendar,
} from "../api/system";
import { fetchSystemRuntimeStatus } from "../api/system-settings";

export const systemDataHealthKeys = {
	all: ["system", "data-health"] as const,
	tradingCalendar: ["system", "trading-calendar"] as const,
	alertPreferences: ["system", "alerts", "preferences"] as const,
	bootstrapStatus: ["system", "bootstrap-status"] as const,
	runtimeStatus: ["system", "settings", "runtime-status"] as const,
};

export const systemQueries = {
	dataHealth: (options?: { readonly refetchOnMount: "always" }) =>
		queryOptions({
			...options,
			queryKey: systemDataHealthKeys.all,
			queryFn: fetchSystemDataHealth,
			staleTime: 30_000,
			// The shell's alert capsule and live clock boundary sit on this query with no
			// navigation to refresh them: poll so a wave failing or a day rolling over is seen.
			refetchInterval: 60_000,
		}),
	tradingCalendar: (exchange = "SSE") =>
		queryOptions({
			queryKey: [...systemDataHealthKeys.tradingCalendar, exchange] as const,
			queryFn: () => fetchSystemTradingCalendar(exchange),
			staleTime: 6 * 60 * 60 * 1000,
		}),
	alertPreferences: () =>
		queryOptions({
			queryKey: systemDataHealthKeys.alertPreferences,
			queryFn: fetchAlertPreferences,
			staleTime: 30_000,
		}),
	bootstrapStatus: (refetchOnMount: () => false | "always") =>
		queryOptions({
			refetchOnMount,
			queryKey: systemDataHealthKeys.bootstrapStatus,
			queryFn: fetchSystemBootstrapStatus,
			refetchInterval: (query) => (query.state.data?.status === "running" ? 2_000 : false),
			staleTime: 10_000,
		}),
	runtimeStatus: () =>
		queryOptions({
			queryKey: systemDataHealthKeys.runtimeStatus,
			queryFn: fetchSystemRuntimeStatus,
			staleTime: 60_000,
		}),
};
