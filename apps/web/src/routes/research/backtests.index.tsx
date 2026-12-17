import { createFileRoute } from "@tanstack/react-router";
import { AccountReviewReturnStrip } from "@/features/portfolio";
import { parseBacktestRouteSearch } from "@/lib/recent-research";
import { BacktestCatalogPage } from "@/workflows/backtest-catalog";

export const Route = createFileRoute("/research/backtests/")({
	validateSearch: parseBacktestRouteSearch,
	component: BacktestsRouteComponent,
});

function BacktestsRouteComponent() {
	const { fromReview, status } = Route.useSearch();
	return (
		<>
			{fromReview !== undefined && <AccountReviewReturnStrip reviewId={fromReview} />}
			<BacktestCatalogPage key={status} initialStatus={status ?? "all"} />
		</>
	);
}
