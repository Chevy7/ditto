import { createFileRoute } from "@tanstack/react-router";
import { PortfolioReviewWorkflow } from "@/workflows/portfolio-review";

export interface ReviewRouteSearch {
	readonly account_id?: string | undefined;
	readonly account_kind?: "manual" | "paper" | undefined;
	readonly start_date?: string | undefined;
	readonly end_date?: string | undefined;
	readonly plan_id?: string | undefined;
}

export const Route = createFileRoute("/portfolio/review")({
	validateSearch: (search: Record<string, unknown>): ReviewRouteSearch => ({
		account_id: typeof search["account_id"] === "string" ? search["account_id"] : undefined,
		account_kind:
			search["account_kind"] === "manual" || search["account_kind"] === "paper" ? search["account_kind"] : undefined,
		start_date: typeof search["start_date"] === "string" ? search["start_date"] : undefined,
		end_date: typeof search["end_date"] === "string" ? search["end_date"] : undefined,
		plan_id: typeof search["plan_id"] === "string" ? search["plan_id"] : undefined,
	}),
	component: PortfolioReviewRoute,
	staticData: { title: "深度复盘驾驶舱" },
});

function PortfolioReviewRoute() {
	const search = Route.useSearch();
	return (
		<PortfolioReviewWorkflow
			initialAccountId={search.account_id}
			initialAccountKind={search.account_kind}
			initialStartDate={search.start_date}
			initialEndDate={search.end_date}
			initialExpandedPlanId={search.plan_id}
		/>
	);
}
