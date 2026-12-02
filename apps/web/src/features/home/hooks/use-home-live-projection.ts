import { useQuery, useQueryClient } from "@tanstack/react-query";
import { fetchDailyDecisionV3, resolveTradingExecutionScope } from "@/features/portfolio";
import { closeReadinessKey, fetchCloseReadiness } from "../api/close-readiness";
import { type HomeLiveProjection, mapDailyDecisionV3ToHomeProjection } from "../api/home-projection";

export const currentDecisionKey = ["home", "current-decision"] as const;

export function useHomeLiveProjection<T>(
	select: (projection: HomeLiveProjection) => T,
	options: { readonly enabled: boolean },
) {
	const { strategyId, accountId, tradeDate } = resolveTradingExecutionScope();
	const queries = useQueryClient();

	const projection = useQuery({
		queryKey: [...currentDecisionKey, strategyId, tradeDate ?? null, accountId ?? null],
		queryFn: async () => {
			let day = tradeDate;
			if (!day) {
				const close = await queries.fetchQuery({
					queryKey: closeReadinessKey(""),
					queryFn: () => fetchCloseReadiness(""),
					staleTime: 0,
				});
				if (close.calendarStatus !== "open") {
					throw new Error(close.calendarStatus === "closed" ? `${close.day} 休市` : "当前交易日历缺证");
				}
				day = close.day;
			}
			if (!day) throw new Error("当前业务日缺证");
			const report = await fetchDailyDecisionV3({ strategyId, accountId, tradeDate: day });
			if (report.v2.identity.signal_date !== day) throw new Error("决策信号日与查询不一致");
			if (report.v2.identity.strategy_id !== strategyId) throw new Error("决策策略与查询不一致");
			if (accountId && report.v2.identity.account_id !== accountId) throw new Error("决策账户与查询不一致");
			return report;
		},
		refetchOnWindowFocus: true,
		select: (report) => select(mapDailyDecisionV3ToHomeProjection(report)),
		enabled: options.enabled,
	});
	// TanStack keeps the previous report after a failed refetch.
	return projection.data !== undefined && projection.isRefetchError ? { ...projection, data: undefined } : projection;
}
