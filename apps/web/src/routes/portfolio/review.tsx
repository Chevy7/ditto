import { createFileRoute } from "@tanstack/react-router";
import { ReviewCockpitPage } from "@/features/portfolio";

export const Route = createFileRoute("/portfolio/review")({
	validateSearch: (search: Record<string, unknown>) => ({
		account_id: typeof search["account_id"] === "string" ? search["account_id"] : undefined,
		start_date: typeof search["start_date"] === "string" ? search["start_date"] : undefined,
		end_date: typeof search["end_date"] === "string" ? search["end_date"] : undefined,
	}),
	component: PortfolioReviewRoute,
	staticData: { title: "深度复盘驾驶舱" },
});

function PortfolioReviewRoute() {
	const search = Route.useSearch();
	return (
		<ReviewCockpitPage
			initialAccountId={search.account_id}
			initialStartDate={search.start_date}
			initialEndDate={search.end_date}
		/>
	);
}
