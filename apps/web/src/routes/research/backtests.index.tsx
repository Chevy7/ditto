import { createFileRoute } from "@tanstack/react-router";
import { AccountReviewReturnStrip } from "@/features/portfolio";
import { BacktestCatalogPage } from "@/workflows/backtest-catalog";

/** 解析复盘来源（票 778）：复盘「进入研究验证」链接携带的回程身份；空值省略键，
 *  避免 router 把空 fromReview 序列化成 ?fromReview= 污染无来源导航（#748 旅程断言裸路径）。 */
function parseBacktestsSearch(search: Record<string, unknown>): { fromReview?: string; status?: "active" } {
	const value = search["fromReview"];
	return {
		...(typeof value === "string" && value.trim() !== "" ? { fromReview: value } : {}),
		...(search["status"] === "active" ? { status: "active" } : {}),
	};
}

export const Route = createFileRoute("/research/backtests/")({
	validateSearch: parseBacktestsSearch,
	component: BacktestsRouteComponent,
	staticData: { title: "回测列表" },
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
