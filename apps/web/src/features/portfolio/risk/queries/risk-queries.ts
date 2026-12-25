import { queryOptions } from "@tanstack/react-query";
import { batchSimulateSignals, type SignalPlanDetailResponse, signalPlanKeys } from "@/entities/account";
import { manualAccountsQueryOptions } from "../../accounts/queries/accounts-queries";
import { fetchPortfolioRiskOverview, riskKeys } from "../../api/risk";

export const riskQueries = {
	manualAccounts: () => manualAccountsQueryOptions(),
	overview: (params: {
		readonly asOfDate: string;
		readonly accountId?: string | undefined;
		readonly consolidatedManual?: boolean | undefined;
		readonly clockMode: string;
		readonly clockAsOfDate?: string | null | undefined;
	}) =>
		queryOptions({
			queryKey: [
				...riskKeys.overview(params.asOfDate, params.accountId, params.consolidatedManual),
				params.clockMode,
				params.clockAsOfDate ?? "",
			] as const,
			queryFn: () =>
				fetchPortfolioRiskOverview({
					asOfDate: params.asOfDate,
					accountId: params.accountId,
					consolidatedManual: params.consolidatedManual,
				}),
			enabled: Boolean(params.asOfDate),
		}),
	sameOriginComparison: (params: {
		readonly effectiveAccountId: string | undefined;
		readonly asOfDate: string;
		readonly focusedPlan: SignalPlanDetailResponse | null | undefined;
		readonly initialPlanId: string | undefined;
		readonly initialDraftShares: number | undefined;
		readonly initialDraftPrice: number | undefined;
		readonly startingCashForCompare: number;
		readonly totalEquityForCompare: number;
		readonly hasBookedLegs: boolean;
		readonly enabled: boolean;
	}) =>
		queryOptions({
			queryKey: [
				...signalPlanKeys.all,
				"risk-same-origin",
				params.effectiveAccountId ?? "",
				params.asOfDate,
				params.focusedPlan?.plan_id ?? "",
				params.focusedPlan?.progress.booked_shares ?? 0,
				params.focusedPlan?.progress.confirmed_pending_shares ?? 0,
				params.initialDraftShares ?? 0,
				params.initialDraftPrice ?? 0,
				params.startingCashForCompare,
				params.totalEquityForCompare,
			] as const,
			queryFn: () => {
				const focusedPlan = params.focusedPlan;
				if (!focusedPlan) return null;
				const planPrice = Number(focusedPlan.plan_price) || 10;
				const remainingShares = focusedPlan.progress.remaining_shares;
				const draftShares =
					focusedPlan.progress.confirmed_pending_shares > 0 || remainingShares <= 0
						? null
						: focusedPlan.plan_id === params.initialPlanId &&
								params.initialDraftShares != null &&
								params.initialDraftShares > 0
							? Math.min(params.initialDraftShares, remainingShares)
							: remainingShares;
				const draftPrice =
					draftShares === null
						? null
						: focusedPlan.plan_id === params.initialPlanId &&
								params.initialDraftPrice != null &&
								params.initialDraftPrice > 0
							? params.initialDraftPrice
							: planPrice;
				return batchSimulateSignals({
					account_id: params.effectiveAccountId ?? null,
					as_of_date: params.asOfDate,
					...(params.effectiveAccountId
						? {}
						: {
								starting_cash: params.startingCashForCompare,
								total_equity: params.totalEquityForCompare,
								starting_cash_includes_booked: params.hasBookedLegs,
							}),
					focus_plan_id: focusedPlan.plan_id,
					focus_instrument_id: focusedPlan.instrument_id,
					items: [
						{
							plan_id: focusedPlan.plan_id,
							expected_plan_version: focusedPlan.plan_version,
							instrument_id: focusedPlan.instrument_id,
							ticker: `#${focusedPlan.instrument_id}`,
							name: `计划 ${focusedPlan.plan_id}`,
							side: focusedPlan.side,
							planned_shares: focusedPlan.progress.planned_shares,
							booked_shares: focusedPlan.progress.booked_shares,
							confirmed_pending_shares: focusedPlan.progress.confirmed_pending_shares,
							confirmed_pending_price: focusedPlan.confirmed_pending
								? Number(focusedPlan.confirmed_pending.price)
								: null,
							remaining_unconfirmed_shares: focusedPlan.progress.remaining_shares,
							exclude_unconfirmed_remaining: false,
							draft_leg_shares: draftShares,
							draft_leg_price: draftPrice,
							plan_price: planPrice,
							stop_price: focusedPlan.stop_price != null ? Number(focusedPlan.stop_price) : null,
						},
					],
				});
			},
			enabled: params.enabled,
			retry: false,
		}),
};
