import type { components } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";
import type { QueryClockPhase } from "@/entities/query-clock";

export type ReviewCockpitResponse = components["schemas"]["ReviewCockpitResponse"];
export type ReviewTradesResponse = components["schemas"]["ReviewTradesResponse"];
export type TradeReplayMetricsResponse = components["schemas"]["TradeReplayMetricsResponse"];
export type TradeOverlayBundleResponse = components["schemas"]["TradeOverlayBundleResponse"];
export type ReviewTagStatsResponse = components["schemas"]["ReviewTagStatsResponse"];
export type TagExpectancyRowResponse = components["schemas"]["TagExpectancyRowResponse"];
export type ReviewCalendarResponse = components["schemas"]["ReviewCalendarResponse"];
export type CalendarDayCellResponse = components["schemas"]["CalendarDayCellResponse"];
export type PlanDeviationItemResponse = components["schemas"]["PlanDeviationItemResponse"];
export type IntradayTcaResponse = components["schemas"]["IntradayTcaResponse"];
export type SessionTimeBucketStatResponse = components["schemas"]["SessionTimeBucketStatResponse"];
export type TradeIntradayTcaResponse = components["schemas"]["TradeIntradayTcaResponse"];
export type BootstrapCi95Response = components["schemas"]["BootstrapCi95Response"];
export type StyleAttributionResponse = components["schemas"]["StyleAttributionResponse"];
export type StyleContributionItemResponse = components["schemas"]["StyleContributionItemResponse"];
export type LiveBacktestDriftResponse = components["schemas"]["LiveBacktestDriftResponse"];
export type LiveBacktestDriftReportResponse = components["schemas"]["LiveBacktestDriftReportResponse"];
export type DriftDailyPointResponse = components["schemas"]["DriftDailyPointResponse"];
export type DriftTradeMismatchResponse = components["schemas"]["DriftTradeMismatchResponse"];
export type DataRevisionLogResponse = components["schemas"]["DataRevisionLogResponse"];
export type ReviewMarkdownExportResponse = components["schemas"]["ReviewMarkdownExportResponse"];

export const reviewCockpitKeys = {
	all: ["portfolio-review-cockpit"] as const,
	cockpit: (params: {
		readonly accountId: string;
		readonly startDate: string;
		readonly endDate: string;
		readonly paperAccountId?: string | undefined;
		readonly strategyId?: string | undefined;
		readonly benchmarkIndexCode?: string | undefined;
	}) => [...reviewCockpitKeys.all, "cockpit", params] as const,
	trades: (params: {
		readonly accountId: string;
		readonly startDate: string;
		readonly endDate: string;
		readonly tag?: string | undefined;
	}) => [...reviewCockpitKeys.all, "trades", params] as const,
	tagStats: (params: { readonly accountId: string; readonly startDate: string; readonly endDate: string }) =>
		[...reviewCockpitKeys.all, "tag-stats", params] as const,
	calendar: (params: { readonly accountId: string; readonly year: number; readonly month: number }) =>
		[...reviewCockpitKeys.all, "calendar", params] as const,
	intradayTca: (params: {
		readonly accountId: string;
		readonly startDate: string;
		readonly endDate: string;
		readonly asOfDate?: string | null | undefined;
		readonly phase?: QueryClockPhase;
	}) => [...reviewCockpitKeys.all, "intraday-tca", params] as const,
	liveBacktestDrift: (params: {
		readonly paperAccountId: string;
		readonly strategyId?: string | undefined;
		readonly startDate?: string | undefined;
		readonly endDate?: string | undefined;
		readonly backtestRunId?: string | undefined;
	}) => [...reviewCockpitKeys.all, "live-backtest-drift", params] as const,
	markdownReport: (params: {
		readonly accountId: string;
		readonly startDate: string;
		readonly endDate: string;
		readonly paperAccountId?: string | undefined;
		readonly strategyId?: string | undefined;
		readonly benchmarkIndexCode?: string | undefined;
	}) => [...reviewCockpitKeys.all, "report-markdown", params] as const,
};

export async function fetchReviewCockpit(params: {
	readonly accountId: string;
	readonly startDate: string;
	readonly endDate: string;
	readonly paperAccountId?: string | undefined;
	readonly strategyId?: string | undefined;
	readonly benchmarkIndexCode?: string | undefined;
}): Promise<ReviewCockpitResponse> {
	return apiClient.get("/api/v1/portfolio/reviews/cockpit", {
		params: {
			query: {
				account_id: params.accountId,
				start_date: params.startDate,
				end_date: params.endDate,
				...(params.paperAccountId ? { paper_account_id: params.paperAccountId } : {}),
				...(params.strategyId ? { strategy_id: params.strategyId } : {}),
				...(params.benchmarkIndexCode ? { benchmark_code: params.benchmarkIndexCode } : {}),
			},
		},
	});
}

export async function fetchReviewTrades(params: {
	readonly accountId: string;
	readonly startDate: string;
	readonly endDate: string;
	readonly instrumentId?: number | undefined;
	readonly tag?: string | undefined;
	readonly includeOverlays?: boolean | undefined;
}): Promise<ReviewTradesResponse> {
	return apiClient.get("/api/v1/portfolio/reviews/trades", {
		params: {
			query: {
				account_id: params.accountId,
				start_date: params.startDate,
				end_date: params.endDate,
				...(params.instrumentId !== undefined ? { instrument_id: params.instrumentId } : {}),
				...(params.tag ? { tag: params.tag } : {}),
				...(params.includeOverlays !== undefined ? { include_overlays: params.includeOverlays } : {}),
			},
		},
	});
}

export async function fetchReviewTagStats(params: {
	readonly accountId: string;
	readonly startDate: string;
	readonly endDate: string;
}): Promise<ReviewTagStatsResponse> {
	return apiClient.get("/api/v1/portfolio/reviews/tag-stats", {
		params: {
			query: {
				account_id: params.accountId,
				start_date: params.startDate,
				end_date: params.endDate,
			},
		},
	});
}

export async function fetchReviewCalendar(params: {
	readonly accountId: string;
	readonly year: number;
	readonly month: number;
}): Promise<ReviewCalendarResponse> {
	return apiClient.get("/api/v1/portfolio/reviews/calendar", {
		params: {
			query: {
				account_id: params.accountId,
				year: params.year,
				month: params.month,
			},
		},
	});
}

export async function fetchReplayMoneyflow(params: {
	readonly instrumentId: number;
	readonly startDate: string;
	readonly endDate: string;
}): Promise<components["schemas"]["CapitalProfileResponse"]> {
	return apiClient.get("/api/v1/instruments/{instrument_id}/capital-profile", {
		params: {
			path: { instrument_id: params.instrumentId },
			query: {
				start_date: params.startDate,
				end_date: params.endDate,
			},
		},
	});
}

export async function fetchReviewIntradayTca(
	params: {
		readonly accountId: string;
		readonly startDate: string;
		readonly endDate: string;
		readonly asOfDate?: string | null | undefined;
		readonly phase?: QueryClockPhase;
		readonly bootstrapIters?: number | undefined;
		readonly seed?: number | undefined;
	},
	signal?: AbortSignal,
): Promise<IntradayTcaResponse> {
	return apiClient.get("/api/v1/portfolio/reviews/intraday-tca", {
		params: {
			query: {
				account_id: params.accountId,
				start_date: params.startDate,
				end_date: params.endDate,
				...(params.asOfDate ? { as_of_date: params.asOfDate, phase: params.phase ?? "POST_CLOSE" } : {}),
				...(params.bootstrapIters !== undefined ? { bootstrap_iters: params.bootstrapIters } : {}),
				...(params.seed !== undefined ? { seed: params.seed } : {}),
			},
		},
		...(signal ? { signal } : {}),
	});
}

export async function fetchLiveBacktestDrift(
	params: {
		readonly paperAccountId: string;
		readonly strategyId?: string | undefined;
		readonly startDate?: string | undefined;
		readonly endDate?: string | undefined;
		readonly backtestRunId?: string | undefined;
	},
	signal?: AbortSignal,
): Promise<LiveBacktestDriftResponse> {
	return apiClient.get("/api/v1/portfolio/reviews/live-backtest-drift", {
		params: {
			query: {
				paper_account_id: params.paperAccountId,
				...(params.strategyId ? { strategy_id: params.strategyId } : {}),
				...(params.startDate ? { start_date: params.startDate } : {}),
				...(params.endDate ? { end_date: params.endDate } : {}),
				...(params.backtestRunId ? { backtest_run_id: params.backtestRunId } : {}),
			},
		},
		...(signal ? { signal } : {}),
	});
}

export async function exportReviewMarkdownReport(
	params: {
		readonly accountId: string;
		readonly startDate: string;
		readonly endDate: string;
		readonly paperAccountId?: string | undefined;
		readonly strategyId?: string | undefined;
		readonly benchmarkIndexCode?: string | undefined;
	},
	signal?: AbortSignal,
): Promise<ReviewMarkdownExportResponse> {
	return apiClient.get("/api/v1/portfolio/reviews/report-markdown", {
		params: {
			query: {
				account_id: params.accountId,
				start_date: params.startDate,
				end_date: params.endDate,
				...(params.paperAccountId ? { paper_account_id: params.paperAccountId } : {}),
				...(params.strategyId ? { strategy_id: params.strategyId } : {}),
				...(params.benchmarkIndexCode ? { benchmark_code: params.benchmarkIndexCode } : {}),
			},
		},
		...(signal ? { signal } : {}),
	});
}
