import { queryOptions } from "@tanstack/react-query";
import { type QueryClockPhase, researchWorkspaceQueries } from "@/entities/query-clock";
import {
	adaptStrategyPromotionPrecheck,
	diffStrategy,
	fetchStrategyPromotionPrecheck,
	getStrategy,
	listSignalStrategies,
	listStrategies,
	type StrategyLifecycleState,
	strategyKeys,
} from "../api/strategy";
import {
	getStrategyPortfolioAnalytics,
	listStrategyPortfolios,
	strategyPortfolioKeys,
} from "../api/strategy-portfolios";

import { portfolioMemberOptions } from "../model/strategy-identity";

export function strategiesListQueryOptions(
	state?: StrategyLifecycleState,
	options?: { readonly staleTime?: number | undefined },
) {
	return queryOptions({
		queryKey: strategyKeys.list(state),
		queryFn: () => listStrategies(state),
		...(options?.staleTime !== undefined ? { staleTime: options.staleTime } : {}),
	});
}

export function signalStrategiesQueryOptions(enabled: boolean) {
	return queryOptions({
		queryKey: strategyKeys.signalProducers,
		queryFn: listSignalStrategies,
		enabled,
		staleTime: 60_000,
	});
}

export function portfolioMembersQueryOptions() {
	return queryOptions({ ...signalStrategiesQueryOptions(true), select: portfolioMemberOptions });
}

export function strategyDetailQueryOptions(strategyId: string) {
	return queryOptions({
		queryKey: strategyKeys.detail(strategyId),
		queryFn: () => getStrategy(strategyId),
		enabled: Boolean(strategyId),
	});
}

export function strategyDiffQueryOptions(strategyId: string, enabled = true) {
	return queryOptions({
		queryKey: strategyKeys.diff(strategyId),
		queryFn: () => diffStrategy(strategyId),
		enabled: Boolean(strategyId) && enabled,
	});
}

export function studyDraftsQueryOptions() {
	return researchWorkspaceQueries.studyDrafts();
}

export function strategyPortfoliosListQueryOptions() {
	return queryOptions({
		queryKey: strategyPortfolioKeys.list(),
		queryFn: ({ signal }) => listStrategyPortfolios(undefined, signal),
	});
}

export function strategyPortfolioAnalyticsQueryOptions(
	portfolioId: string,
	asOfDate: string | null,
	lookbackDays: number,
	rollingWindow: number,
) {
	return queryOptions({
		queryKey: strategyPortfolioKeys.analytics(portfolioId, asOfDate, lookbackDays, rollingWindow),
		queryFn: ({ signal }) =>
			getStrategyPortfolioAnalytics(portfolioId, { asOfDate, lookbackDays, rollingWindow }, signal),
		enabled: Boolean(portfolioId),
	});
}

export function strategyPromotionPrecheckQueryOptions(params: {
	readonly strategyId: string;
	readonly specHash: string;
	readonly anchorDate: string;
	readonly clockPhase: QueryClockPhase;
	readonly accountId?: string | undefined;
	readonly accountNavCny?: number | undefined;
	readonly enabled: boolean;
}) {
	return queryOptions({
		queryKey: [
			...strategyKeys.detail(params.strategyId),
			"promotion-precheck",
			params.specHash,
			params.anchorDate,
			params.clockPhase,
			params.accountId ?? "",
			params.accountNavCny ?? "",
		] as const,
		queryFn: ({ signal }) =>
			fetchStrategyPromotionPrecheck(
				params.strategyId,
				{
					asOfDate: params.anchorDate,
					phase: params.clockPhase,
					...(params.accountId ? { accountId: params.accountId } : {}),
					...(params.accountNavCny !== undefined ? { accountNavCny: params.accountNavCny } : {}),
				},
				signal,
			),
		select: adaptStrategyPromotionPrecheck,
		enabled: params.enabled,
		staleTime: 60_000,
		retry: false,
	});
}
