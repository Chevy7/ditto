import { queryOptions } from "@tanstack/react-query";
import type { QueryClockPhase } from "@/entities/query-clock";
import { fetchAccountReview } from "../../api/account-reviews";
import {
	exportReviewMarkdownReport,
	fetchLiveBacktestDrift,
	fetchReplayMoneyflow,
	fetchReviewCalendar,
	fetchReviewCockpit,
	fetchReviewIntradayTca,
	fetchReviewTagStats,
	fetchReviewTrades,
	reviewCockpitKeys,
} from "../../api/review-cockpit";

export const reviewsQueries = {
	periodReview: (reviewId: string, enabled: boolean) =>
		queryOptions({
			queryKey: ["account-period-review", reviewId] as const,
			queryFn: () => fetchAccountReview(reviewId),
			enabled,
			retry: false,
		}),
	markdownReport: (params: {
		readonly accountId: string;
		readonly startDate: string;
		readonly endDate: string;
		readonly paperAccountId?: string | undefined;
		readonly strategyId?: string | undefined;
		readonly benchmarkIndexCode?: string | undefined;
	}) =>
		queryOptions({
			queryKey: reviewCockpitKeys.markdownReport(params),
			queryFn: ({ signal }) => exportReviewMarkdownReport(params, signal),
			retry: false,
		}),
	replayMoneyflow: (params: {
		readonly instrumentId: number;
		readonly startDate: string;
		readonly endDate: string;
		readonly enabled: boolean;
	}) =>
		queryOptions({
			queryKey: ["portfolio-review-replay-moneyflow", params.instrumentId, params.startDate, params.endDate] as const,
			queryFn: () =>
				fetchReplayMoneyflow({
					instrumentId: params.instrumentId,
					startDate: params.startDate,
					endDate: params.endDate,
				}),
			enabled: params.enabled,
		}),
	cockpit: (params: {
		readonly accountId: string;
		readonly startDate: string;
		readonly endDate: string;
		readonly paperAccountId?: string | undefined;
		readonly strategyId?: string | undefined;
		readonly benchmarkIndexCode?: string | undefined;
		readonly clockMode: string;
		readonly clockAsOfDate: string | null;
	}) =>
		queryOptions({
			queryKey: [
				...reviewCockpitKeys.cockpit({
					accountId: params.accountId,
					startDate: params.startDate,
					endDate: params.endDate,
					paperAccountId: params.paperAccountId,
					strategyId: params.strategyId,
					benchmarkIndexCode: params.benchmarkIndexCode,
				}),
				params.clockMode,
				params.clockAsOfDate ?? "",
			] as const,
			queryFn: () =>
				fetchReviewCockpit({
					accountId: params.accountId,
					startDate: params.startDate,
					endDate: params.endDate,
					paperAccountId: params.paperAccountId,
					strategyId: params.strategyId,
					benchmarkIndexCode: params.benchmarkIndexCode,
				}),
			enabled: Boolean(params.accountId && params.startDate && params.endDate),
		}),
	trades: (params: {
		readonly accountId: string;
		readonly startDate: string;
		readonly endDate: string;
		readonly clockMode: string;
		readonly clockAsOfDate: string | null;
	}) =>
		queryOptions({
			queryKey: [
				...reviewCockpitKeys.trades({
					accountId: params.accountId,
					startDate: params.startDate,
					endDate: params.endDate,
				}),
				params.clockMode,
				params.clockAsOfDate ?? "",
			] as const,
			queryFn: () =>
				fetchReviewTrades({
					accountId: params.accountId,
					startDate: params.startDate,
					endDate: params.endDate,
					includeOverlays: true,
				}),
			enabled: Boolean(params.accountId && params.startDate && params.endDate),
		}),
	tagStats: (params: {
		readonly accountId: string;
		readonly startDate: string;
		readonly endDate: string;
		readonly clockMode: string;
		readonly clockAsOfDate: string | null;
	}) =>
		queryOptions({
			queryKey: [
				...reviewCockpitKeys.tagStats({
					accountId: params.accountId,
					startDate: params.startDate,
					endDate: params.endDate,
				}),
				params.clockMode,
				params.clockAsOfDate ?? "",
			] as const,
			queryFn: () =>
				fetchReviewTagStats({
					accountId: params.accountId,
					startDate: params.startDate,
					endDate: params.endDate,
				}),
			enabled: Boolean(params.accountId && params.startDate && params.endDate),
		}),
	calendar: (params: {
		readonly accountId: string;
		readonly year: number;
		readonly month: number;
		readonly clockMode: string;
		readonly clockAsOfDate: string | null;
	}) =>
		queryOptions({
			queryKey: [
				...reviewCockpitKeys.calendar({
					accountId: params.accountId,
					year: params.year,
					month: params.month,
				}),
				params.clockMode,
				params.clockAsOfDate ?? "",
			] as const,
			queryFn: () =>
				fetchReviewCalendar({
					accountId: params.accountId,
					year: params.year,
					month: params.month,
				}),
			enabled: Boolean(params.accountId),
		}),
	intradayTca: (params: {
		readonly accountId: string;
		readonly startDate: string;
		readonly endDate: string;
		readonly asOfDate: string | null;
		readonly phase: QueryClockPhase;
		readonly clockMode: string;
	}) =>
		queryOptions({
			queryKey: [
				...reviewCockpitKeys.intradayTca({
					accountId: params.accountId,
					startDate: params.startDate,
					endDate: params.endDate,
					asOfDate: params.asOfDate,
					phase: params.phase,
				}),
				params.clockMode,
			] as const,
			queryFn: ({ signal }) =>
				fetchReviewIntradayTca(
					{
						accountId: params.accountId,
						startDate: params.startDate,
						endDate: params.endDate,
						asOfDate: params.asOfDate,
						phase: params.phase,
					},
					signal,
				),
			enabled: Boolean(params.accountId && params.startDate && params.endDate),
			retry: false,
		}),
	liveBacktestDrift: (params: {
		readonly paperAccountId: string | undefined;
		readonly strategyId: string | undefined;
		readonly startDate: string;
		readonly endDate: string;
		readonly clockMode: string;
		readonly clockAsOfDate: string | null;
	}) =>
		queryOptions({
			queryKey: [
				...reviewCockpitKeys.liveBacktestDrift({
					paperAccountId: params.paperAccountId ?? "",
					strategyId: params.strategyId,
					startDate: params.startDate,
					endDate: params.endDate,
				}),
				params.clockMode,
				params.clockAsOfDate ?? "",
			] as const,
			queryFn: ({ signal }) =>
				fetchLiveBacktestDrift(
					{
						paperAccountId: params.paperAccountId ?? "",
						strategyId: params.strategyId ?? "",
						startDate: params.startDate,
						endDate: params.endDate,
					},
					signal,
				),
			enabled: Boolean(params.paperAccountId && params.strategyId && params.startDate && params.endDate),
			retry: false,
		}),
};
