import { queryOptions } from "@tanstack/react-query";
import { batchSimulateSignals, ledgerDay, type SignalPlanDetailResponse, signalPlanKeys } from "@/entities/account";
import type { QueryClockMode, QueryClockPhase } from "@/entities/query-clock";
import { manualAccountsQueryOptions } from "../../accounts/queries/accounts-queries";
import { fetchManualAccountLedger } from "../../api/manual-accounts";
import { fetchPortfolioRiskOverview, riskKeys } from "../../api/risk";

export class HistoricalRiskMismatch extends Error {}

export const riskQueries = {
	manualAccounts: () => manualAccountsQueryOptions(),
	overview: (params: {
		readonly asOfDate: string;
		readonly phase: QueryClockPhase;
		readonly generation: number | undefined;
		readonly accountId?: string | undefined;
		readonly consolidatedManual?: boolean | undefined;
		readonly enabled: boolean;
		readonly clockMode: QueryClockMode;
		readonly clockAsOfDate?: string | null | undefined;
	}) =>
		queryOptions({
			queryKey: [
				...riskKeys.overview(params.asOfDate, params.accountId, params.consolidatedManual),
				params.phase,
				params.generation,
				params.clockMode,
				params.clockAsOfDate ?? "",
			] as const,
			queryFn: async () => {
				// Both the overview and plan projection can include the same late booking.
				// Verify the journal visible at the requested cutoff before using either.
				const { accountId, asOfDate, phase, clockMode, consolidatedManual } = params;
				const [overview, ledger] = await Promise.all([
					fetchPortfolioRiskOverview(params),
					clockMode === "historical" && accountId
						? fetchManualAccountLedger(accountId, asOfDate, undefined, {
								consolidatedManual,
								phase,
								ledgerView: "historical",
							})
						: undefined,
				]);
				if (clockMode === "historical" && overview.account_state !== "missing_account") {
					const snapshot = ledger?.snapshot;
					if (
						!snapshot ||
						snapshot.account_id !== overview.account_id ||
						snapshot.account_kind !== "manual" ||
						snapshot.as_of !== ledgerDay(asOfDate, phase === "PRE_OPEN") ||
						!snapshot.ledger_hash?.trim() ||
						snapshot.ledger_hash !== overview.ledger_hash
					)
						throw new HistoricalRiskMismatch("与该时点的历史账本不符，已暂停试算。请切换时点或返回实时核对。");
				}
				return overview;
			},
			...(params.clockMode === "historical" ? { staleTime: 0 } : {}),
			enabled: Boolean(params.asOfDate) && params.enabled,
		}),
	sameOriginComparison: (params: {
		readonly clockMode: QueryClockMode;
		readonly effectiveAccountId: string | undefined;
		readonly asOfDate: string;
		readonly phase: QueryClockPhase;
		readonly generation: number | undefined;
		readonly ledgerHash: string | undefined;
		readonly focusedPlan: SignalPlanDetailResponse | null | undefined;
		readonly trade: { shares: number; price: number; confirmed: boolean } | null;
		readonly startingCashForCompare: number;
		readonly totalEquityForCompare: number;
		readonly hasBookedLegs: boolean;
		readonly enabled: boolean;
	}) =>
		queryOptions({
			queryKey: [
				...signalPlanKeys.all,
				"risk-same-origin",
				params.clockMode,
				params.effectiveAccountId ?? "",
				params.asOfDate,
				params.phase,
				params.generation,
				params.ledgerHash,
				params.focusedPlan?.plan_version,
				params.enabled,
				params.focusedPlan?.plan_id ?? "",
				params.focusedPlan?.progress.booked_shares ?? 0,
				params.focusedPlan?.progress.confirmed_pending_shares ?? 0,
				params.trade,
				params.startingCashForCompare,
				params.totalEquityForCompare,
			] as const,
			queryFn: () => {
				const focusedPlan = params.focusedPlan;
				if (!focusedPlan) return null;
				const planPrice = Number(focusedPlan.plan_price);
				const draft = params.trade && !params.trade.confirmed ? params.trade : null;
				return batchSimulateSignals({
					account_id: params.effectiveAccountId ?? null,
					as_of_date: params.asOfDate,
					phase: params.phase,
					lake_generation_id: params.generation ?? null,
					expected_ledger_hash: params.ledgerHash || null,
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
							draft_leg_shares: draft?.shares ?? null,
							draft_leg_price: draft?.price ?? null,
							plan_price: planPrice,
							stop_price: focusedPlan.stop_price != null ? Number(focusedPlan.stop_price) : null,
						},
					],
				});
			},
			enabled: params.enabled,
			...(params.clockMode === "historical" ? { staleTime: 0 } : {}),
			retry: false,
		}),
};
