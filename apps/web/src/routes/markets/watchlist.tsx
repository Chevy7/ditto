import { createFileRoute } from "@tanstack/react-router";
import { WatchlistPage } from "@/workflows/market-pages";

/** 解析 票 748 研究判断来源（判断「转入次日计划」链接携带）与票 778 复盘回程。
 * 空值省略键：避免 router 把空参数序列化进 URL 污染无来源导航。 */
function parseWatchlistSearch(search: Record<string, unknown>): {
	judgment?: string;
	fromReview?: string;
} {
	const judgment = search["judgment"];
	const fromReview = search["fromReview"];
	return {
		...(typeof judgment === "string" && judgment.trim() !== "" ? { judgment } : {}),
		...(typeof fromReview === "string" && fromReview.trim() !== "" ? { fromReview } : {}),
	};
}

export const Route = createFileRoute("/markets/watchlist")({
	validateSearch: parseWatchlistSearch,
	component: WatchlistRouteComponent,
	staticData: { title: "自选监控" },
});

function WatchlistRouteComponent() {
	const { judgment, fromReview } = Route.useSearch();
	return <WatchlistPage sourceJudgmentId={judgment ?? ""} returnReviewId={fromReview ?? ""} />;
}
