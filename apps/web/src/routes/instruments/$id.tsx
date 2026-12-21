import { createFileRoute } from "@tanstack/react-router";
// 路由参与首包：共享纯工具从 lib 叶模块导入，不借 feature barrel 拖入重依赖。
import { isValidIsoCalendarDate } from "@/lib/iso-calendar-date";
import { InstrumentHubPage, type InstrumentHubSearch, type InstrumentHubTab } from "@/workflows/instrument-analysis";

function optionalString(value: unknown): string | undefined {
	return typeof value === "string" && value.trim().length > 0 ? value.trim() : undefined;
}

function parseSource(raw: unknown): InstrumentHubSearch["source"] {
	if (raw === "screener" || raw === "signals" || raw === "watchlist" || raw === "calendar") return raw;
	return undefined;
}

function parsePeriod(raw: unknown): InstrumentHubSearch["period"] {
	if (raw === "weekly" || raw === "daily" || raw === "60m" || raw === "15m" || raw === "5m") return raw;
	return undefined;
}

function parseCompare(raw: unknown): InstrumentHubSearch["compare"] {
	if (raw === "none" || raw === "hs300" || raw === "zz500" || raw === "zz1000") return raw;
	if (typeof raw === "string" && /^watchlist:\d+$/.test(raw)) return raw as `watchlist:${number}`;
	return undefined;
}

function parseLayout(raw: unknown): InstrumentHubSearch["layout"] {
	if (raw === "single" || raw === "1+2") return raw;
	return undefined;
}

export function parseInstrumentSearch(search: Record<string, unknown>): InstrumentHubSearch {
	const tab = search["tab"];
	const direction = optionalString(search["drillDirection"]);
	// 观察日锚点（跨域跳转合同）：自选/筛选带入的最近完整交易日；经 Date
	// 往返校验拒绝形似合法的假日期（2026-13-45 等），view 层同规则兜底。
	const rawObserveDate = optionalString(search["observeDate"]);
	const observeDate =
		rawObserveDate !== undefined && isValidIsoCalendarDate(rawObserveDate) ? rawObserveDate : undefined;
	return {
		tab: tab === "capital" || tab === "fundamentals" || tab === "technical" ? tab : "chart",
		// 回测买卖点下钻上下文（跨域跳转合同）：对象=focusDate 标的、原因=runId、知识时间=drillAsOf。
		drill:
			optionalString(search["focusDate"]) !== undefined
				? {
						date: optionalString(search["focusDate"]) ?? "",
						runId: optionalString(search["drillRunId"]) ?? "",
						asOf: optionalString(search["drillAsOf"]) ?? "",
						direction: direction === "sell" ? "sell" : "buy",
					}
				: undefined,
		observeDate,
		source: parseSource(search["source"]),
		period: parsePeriod(search["period"]),
		compare: parseCompare(search["compare"]),
		layout: parseLayout(search["layout"]),
	};
}

/**
 * Serialize `InstrumentHubSearch` back into flat URL search params when switching `?tab=`,
 * preserving backtest drill context (`focusDate`, `drillRunId`, `drillAsOf`, `drillDirection`),
 * `observeDate`, and dual-context entry `source` cleanly across tab switches.
 */
export function serializeInstrumentSearch(
	prev: InstrumentHubSearch,
	nextTab: InstrumentHubTab,
): Record<string, string | undefined> {
	return {
		tab: nextTab,
		...(prev.observeDate ? { observeDate: prev.observeDate } : {}),
		...(prev.source ? { source: prev.source } : {}),
		...(prev.period ? { period: prev.period } : {}),
		...(prev.compare ? { compare: prev.compare } : {}),
		...(prev.layout ? { layout: prev.layout } : {}),
		...(prev.drill
			? {
					focusDate: prev.drill.date,
					drillRunId: prev.drill.runId,
					drillAsOf: prev.drill.asOf,
					drillDirection: prev.drill.direction,
				}
			: {}),
	};
}

function InstrumentRoute() {
	const search = Route.useSearch();
	const navigate = Route.useNavigate();
	return (
		<InstrumentHubPage
			search={search}
			onTabChange={(nextTab) => {
				void navigate({
					search: (prev: InstrumentHubSearch) => serializeInstrumentSearch(prev, nextTab) as InstrumentHubSearch,
				});
			}}
		/>
	);
}

export const Route = createFileRoute("/instruments/$id")({
	validateSearch: parseInstrumentSearch,
	component: InstrumentRoute,
});
