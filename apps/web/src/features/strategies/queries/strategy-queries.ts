import { queryOptions } from "@tanstack/react-query";
import { listStudyDrafts, researchWorkspaceKeys } from "@/entities/query-clock";
import { diffStrategy, getStrategy, listStrategies, type StrategyLifecycleState, strategyKeys } from "../api/strategy";
import {
	getStrategyPortfolioAnalytics,
	listStrategyPortfolios,
	strategyPortfolioKeys,
} from "../api/strategy-portfolios";

export function strategiesListQueryOptions(state?: StrategyLifecycleState) {
	return queryOptions({
		queryKey: strategyKeys.list(state),
		queryFn: () => listStrategies(state),
	});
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
	return queryOptions({
		queryKey: researchWorkspaceKeys.studyDrafts(),
		queryFn: ({ signal }) => listStudyDrafts(undefined, signal),
	});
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
