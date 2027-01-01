import { createFileRoute } from "@tanstack/react-router";
import type { ETFBucketKey, MarketsViewMode } from "@/features/markets";
import { MarketsPage } from "@/workflows/market-pages";

const VALID_ETF_BUCKETS = new Set<string>([
	"all",
	"broad_index",
	"sector_theme",
	"dividend",
	"bond",
	"gold_commodity",
	"cross_border_qdii",
]);

interface MarketsSearch {
	readonly view?: MarketsViewMode | undefined;
	readonly bucket?: ETFBucketKey | "all" | undefined;
}

function parseMarketsSearch(search: Record<string, unknown>): MarketsSearch {
	const rawView = search["view"];
	const rawBucket = search["bucket"];
	const view: MarketsViewMode | undefined =
		rawView === "overview" || rawView === "macro" || rawView === "industry" || rawView === "etf" ? rawView : undefined;
	const bucket: ETFBucketKey | "all" | undefined =
		typeof rawBucket === "string" && VALID_ETF_BUCKETS.has(rawBucket) ? (rawBucket as ETFBucketKey | "all") : undefined;
	return {
		...(view ? { view } : {}),
		...(bucket ? { bucket } : {}),
	};
}

function MarketsIndexRoute() {
	const { view, bucket } = Route.useSearch();
	const navigate = Route.useNavigate();
	return (
		<MarketsPage
			view={view ?? "overview"}
			onViewChange={(next) => {
				void navigate({
					search: {
						view: next,
						...(next === "etf" && bucket ? { bucket } : {}),
					},
				});
			}}
		/>
	);
}

export const Route = createFileRoute("/markets/")({
	validateSearch: parseMarketsSearch,
	component: MarketsIndexRoute,
});
