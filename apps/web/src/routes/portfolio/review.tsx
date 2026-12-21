import { createFileRoute } from "@tanstack/react-router";
import type { ReviewTabId } from "@/features/portfolio";
import { PortfolioReviewWorkflow } from "@/workflows/portfolio-review";

function parseTab(raw: unknown): ReviewTabId | undefined {
	return raw === "attribution" || raw === "tca" || raw === "tags" || raw === "blind" ? raw : undefined;
}

export interface ReviewRouteSearch {
	readonly account_id?: string | undefined;
	readonly account_kind?: "manual" | "paper" | undefined;
	readonly start_date?: string | undefined;
	readonly end_date?: string | undefined;
	readonly plan_id?: string | undefined;
	readonly tab?: ReviewTabId | undefined;
}

export const Route = createFileRoute("/portfolio/review")({
	validateSearch: (search: Record<string, unknown>): ReviewRouteSearch => ({
		account_id: typeof search["account_id"] === "string" ? search["account_id"] : undefined,
		account_kind:
			search["account_kind"] === "manual" || search["account_kind"] === "paper" ? search["account_kind"] : undefined,
		start_date: typeof search["start_date"] === "string" ? search["start_date"] : undefined,
		end_date: typeof search["end_date"] === "string" ? search["end_date"] : undefined,
		plan_id: typeof search["plan_id"] === "string" ? search["plan_id"] : undefined,
		tab: parseTab(search["tab"]),
	}),
	component: PortfolioReviewRoute,
});

function PortfolioReviewRoute() {
	const search = Route.useSearch();
	const navigate = Route.useNavigate();
	return (
		<PortfolioReviewWorkflow
			initialAccountId={search.account_id}
			initialAccountKind={search.account_kind}
			initialStartDate={search.start_date}
			initialEndDate={search.end_date}
			initialExpandedPlanId={search.plan_id}
			initialTab={search.tab ?? "attribution"}
			onTabChange={(tab) => {
				void navigate({
					search: (prev: ReviewRouteSearch) => ({ ...prev, tab }),
					replace: true,
				});
			}}
		/>
	);
}
