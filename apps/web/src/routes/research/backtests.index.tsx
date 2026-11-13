import { createFileRoute } from "@tanstack/react-router";
import { AccountReviewReturnStrip } from "@/features/portfolio";
import { BacktestCatalogPage } from "@/workflows/backtest-catalog";

/** 解析复盘来源（票 778）：复盘「进入研究验证」链接携带的回程身份。 */
function parseBacktestsSearch(search: Record<string, unknown>): { fromReview: string } {
	return {
		fromReview: typeof search["fromReview"] === "string" ? search["fromReview"] : "",
	};
}

export const Route = createFileRoute("/research/backtests/")({
	validateSearch: parseBacktestsSearch,
	component: BacktestsRouteComponent,
	staticData: { title: "回测列表" },
});

function BacktestsRouteComponent() {
	const { fromReview } = Route.useSearch();
	return (
		<>
			{fromReview.trim() !== "" && <AccountReviewReturnStrip reviewId={fromReview} />}
			<BacktestCatalogPage />
		</>
	);
}
