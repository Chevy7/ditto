import { createFileRoute } from "@tanstack/react-router";
import type { UnifiedAccountTab } from "@/features/portfolio";
import { PortfolioAccountsWorkflow } from "@/workflows/portfolio-accounts";

function parseTab(raw: unknown): UnifiedAccountTab {
	if (raw === "model" || raw === "paper" || raw === "manual") return raw;
	return "manual";
}

export interface AccountsRouteSearch {
	readonly tab: UnifiedAccountTab;
	readonly account_id?: string | undefined;
	readonly session_id?: string | undefined;
	readonly return_to?: "review" | undefined;
	readonly review_start?: string | undefined;
	readonly review_end?: string | undefined;
	readonly review_account_id?: string | undefined;
	readonly review_account_kind?: "manual" | "paper" | undefined;
	readonly review_plan_id?: string | undefined;
}

export const Route = createFileRoute("/portfolio/accounts")({
	validateSearch: (search: Record<string, unknown>): AccountsRouteSearch => ({
		tab: parseTab(search["tab"]),
		account_id: typeof search["account_id"] === "string" ? search["account_id"] : undefined,
		session_id: typeof search["session_id"] === "string" ? search["session_id"] : undefined,
		return_to: search["return_to"] === "review" ? ("review" as const) : undefined,
		review_start: typeof search["review_start"] === "string" ? search["review_start"] : undefined,
		review_end: typeof search["review_end"] === "string" ? search["review_end"] : undefined,
		review_account_id: typeof search["review_account_id"] === "string" ? search["review_account_id"] : undefined,
		review_account_kind:
			search["review_account_kind"] === "manual" || search["review_account_kind"] === "paper"
				? search["review_account_kind"]
				: undefined,
		review_plan_id: typeof search["review_plan_id"] === "string" ? search["review_plan_id"] : undefined,
	}),
	component: PortfolioAccountsRoute,
	staticData: { title: "三账户账本" },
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
	return (
		<PortfolioAccountsWorkflow
			tab={search.tab}
			accountId={search.account_id}
			sessionId={search.session_id}
			returnToReview={returnToReview}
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
