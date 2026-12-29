import { createFileRoute } from "@tanstack/react-router";
import { useMemo } from "react";
import { AccountReviewReturnStrip } from "@/features/portfolio";
import { parseBacktestRouteSearch } from "@/lib/recent-research";
import { BacktestCatalogPage } from "@/workflows/backtest-catalog";

export const Route = createFileRoute("/research/backtests/")({
	validateSearch: parseBacktestRouteSearch,
	component: BacktestsRouteComponent,
});

function BacktestsRouteComponent() {
	const search = Route.useSearch();
	const navigate = Route.useNavigate();
	const initialCompareRuns = useMemo(
		() =>
			search.comparison !== "session" && search.runs
				? search.runs
						.split(",")
						.map((s: string) => s.trim())
						.filter(Boolean)
				: undefined,
		[search.runs, search.comparison],
	);

	return (
		<>
			{search.fromReview !== undefined && <AccountReviewReturnStrip reviewId={search.fromReview} />}
			<BacktestCatalogPage
				key={search.status}
				initialStatus={search.status ?? "all"}
				initialCompareRuns={initialCompareRuns}
				initialPinnedDate={search.pinnedDate ?? null}
				onCompareSearchChange={({ runs, pinnedDate }) => {
					const { runs: _prevRuns, pinnedDate: _prevPin, ...rest } = search;
					void navigate({
						replace: true,
						search: {
							...rest,
							comparison: "session",
							...(runs.length > 0 ? { runs: runs.join(",") } : {}),
							...(pinnedDate ? { pinnedDate } : {}),
						},
					});
				}}
			/>
		</>
	);
}
