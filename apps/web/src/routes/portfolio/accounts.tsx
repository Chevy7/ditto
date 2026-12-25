import { createFileRoute } from "@tanstack/react-router";
import { useMemo } from "react";
import type { IncomingManualPlanDraft, UnifiedAccountTab } from "@/features/portfolio";
import { PortfolioAccountsWorkflow } from "@/workflows/portfolio-accounts";

function parseTab(raw: unknown): UnifiedAccountTab | undefined {
	if (raw === "model" || raw === "paper" || raw === "manual") return raw;
	return undefined;
}

function parseOptionalNumber(raw: unknown): number | undefined {
	if (typeof raw === "number" && Number.isFinite(raw)) return raw;
	if (typeof raw === "string" && raw.trim() !== "") {
		const n = Number(raw);
		if (Number.isFinite(n)) return n;
	}
	return undefined;
}

export interface AccountsRouteSearch {
	readonly tab?: UnifiedAccountTab | undefined;
	readonly account_id?: string | undefined;
	readonly session_id?: string | undefined;
	readonly onboarding?: "1" | undefined;
	readonly return_to?: "review" | undefined;
	readonly review_start?: string | undefined;
	readonly review_end?: string | undefined;
	readonly review_account_id?: string | undefined;
	readonly review_account_kind?: "manual" | "paper" | undefined;
	readonly review_plan_id?: string | undefined;
	readonly draft_instrument_id?: number | undefined;
	readonly draft_ticker?: string | undefined;
	readonly draft_name?: string | undefined;
	readonly draft_side?: "buy" | "sell" | undefined;
	readonly draft_price?: number | undefined;
	readonly draft_stop?: number | undefined;
	readonly draft_target?: number | undefined;
	readonly draft_quantity?: number | undefined;
}

export const Route = createFileRoute("/portfolio/accounts")({
	validateSearch: (search: Record<string, unknown>): AccountsRouteSearch => ({
		tab: parseTab(search["tab"]),
		account_id: typeof search["account_id"] === "string" ? search["account_id"] : undefined,
		session_id: typeof search["session_id"] === "string" ? search["session_id"] : undefined,
		onboarding:
			search["onboarding"] === "1" || search["onboarding"] === "true" || search["onboarding"] === true
				? ("1" as const)
				: undefined,
		return_to: search["return_to"] === "review" ? ("review" as const) : undefined,
		review_start: typeof search["review_start"] === "string" ? search["review_start"] : undefined,
		review_end: typeof search["review_end"] === "string" ? search["review_end"] : undefined,
		review_account_id: typeof search["review_account_id"] === "string" ? search["review_account_id"] : undefined,
		review_account_kind:
			search["review_account_kind"] === "manual" || search["review_account_kind"] === "paper"
				? search["review_account_kind"]
				: undefined,
		review_plan_id: typeof search["review_plan_id"] === "string" ? search["review_plan_id"] : undefined,
		draft_instrument_id: parseOptionalNumber(search["draft_instrument_id"]),
		draft_ticker: typeof search["draft_ticker"] === "string" ? search["draft_ticker"] : undefined,
		draft_name: typeof search["draft_name"] === "string" ? search["draft_name"] : undefined,
		draft_side: search["draft_side"] === "buy" || search["draft_side"] === "sell" ? search["draft_side"] : undefined,
		draft_price: parseOptionalNumber(search["draft_price"]),
		draft_stop: parseOptionalNumber(search["draft_stop"]),
		draft_target: parseOptionalNumber(search["draft_target"]),
		draft_quantity: parseOptionalNumber(search["draft_quantity"]),
	}),
	component: PortfolioAccountsRoute,
});

function PortfolioAccountsRoute() {
	const search = Route.useSearch();
	const navigate = Route.useNavigate();
	const returnToReview =
		search.return_to === "review"
			? {
					accountId: search.review_account_id,
					accountKind: search.review_account_kind,
					startDate: search.review_start,
					endDate: search.review_end,
					planId: search.review_plan_id,
				}
			: undefined;
	const incomingPlanDraft = useMemo<IncomingManualPlanDraft | undefined>(() => {
		if (search.draft_instrument_id == null || !search.draft_ticker) return undefined;
		return {
			side: search.draft_side ?? "buy",
			instrumentId: search.draft_instrument_id,
			tsCode: search.draft_ticker,
			name: search.draft_name ?? search.draft_ticker,
			price: search.draft_price,
			stop: search.draft_stop,
			target: search.draft_target,
			quantity: search.draft_quantity,
		};
	}, [
		search.draft_instrument_id,
		search.draft_name,
		search.draft_price,
		search.draft_quantity,
		search.draft_side,
		search.draft_stop,
		search.draft_target,
		search.draft_ticker,
	]);
	return (
		<PortfolioAccountsWorkflow
			tab={search.tab}
			accountId={search.account_id}
			sessionId={search.session_id}
			initialOnboarding={search.onboarding === "1"}
			returnToReview={returnToReview}
			incomingPlanDraft={incomingPlanDraft}
			onConsumeIncomingDraft={() => {
				void navigate({
					replace: true,
					search: {
						tab: search.tab,
						account_id: search.account_id,
						session_id: search.session_id,
						return_to: search.return_to,
						review_start: search.review_start,
						review_end: search.review_end,
						review_account_id: search.review_account_id,
						review_account_kind: search.review_account_kind,
						review_plan_id: search.review_plan_id,
					},
				});
			}}
			onTabChange={(nextTab) => {
				void navigate({
					replace: true,
					search: {
						tab: nextTab,
						// Clear account/session IDs on tab switch so IDs never bleed across incompatible account kinds.
						account_id: undefined,
						session_id: undefined,
						return_to: search.return_to,
						review_start: search.review_start,
						review_end: search.review_end,
						review_account_id: search.review_account_id,
						review_account_kind: search.review_account_kind,
						review_plan_id: search.review_plan_id,
					},
				});
			}}
		/>
	);
}
