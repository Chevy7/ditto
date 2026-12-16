import { createFileRoute } from "@tanstack/react-router";
import { lazy, Suspense } from "react";

const LazyMarketsCalendarPage = lazy(() =>
	import("@/features/markets").then((module) => ({ default: module.MarketsCalendarPage })),
);

function parseCalendarSearch(search: Record<string, unknown>): {
	readonly month?: string | undefined;
	readonly account_id?: string | undefined;
} {
	const month = search["month"];
	const accountId = search["account_id"];
	return {
		...(typeof month === "string" && /^\d{4}-\d{2}$/.test(month) ? { month } : {}),
		...(typeof accountId === "string" && accountId.trim().length > 0 ? { account_id: accountId.trim() } : {}),
	};
}

function MarketsCalendarRoute() {
	const search = Route.useSearch();
	return (
		<Suspense
			fallback={<div className="p-(--density-panel-padding) text-xs text-(--text-secondary)">正在加载事件日历…</div>}
		>
			<LazyMarketsCalendarPage initialMonth={search.month} accountId={search.account_id} />
		</Suspense>
	);
}

export const Route = createFileRoute("/markets/calendar")({
	validateSearch: parseCalendarSearch,
	component: MarketsCalendarRoute,
	staticData: { title: "事件日历" },
});
