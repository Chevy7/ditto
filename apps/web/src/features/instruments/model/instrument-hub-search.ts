import { parseDecisionContextSearch } from "@/entities/query-clock";
import type { InstrumentHubSearch, InstrumentHubTab } from "../components/instrument-hub-page";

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
	// C3.1: Validate DecisionContext fields (observeDate, account_id, plan_id, phase, returnTo)
	// and retain explicit anomalies instead of silently dropping invalid dates (e.g. 2026-13-70).
	const ctx = parseDecisionContextSearch(search);
	const observeDate = ctx.observeDate ?? ctx.asOfDate;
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
		account_id: ctx.accountId,
		plan_id: ctx.planId,
		plan_version: ctx.planVersion,
		source: parseSource(search["source"]),
		period: parsePeriod(search["period"]),
		compare: parseCompare(search["compare"]),
		layout: parseLayout(search["layout"]),
		returnTo: ctx.returnTo,
		contextAnomalies: ctx.anomalies.length > 0 ? ctx.anomalies : undefined,
	};
}

/**
 * Serialize `InstrumentHubSearch` back into flat URL search params when switching `?tab=`,
 * preserving backtest drill context (`focusDate`, `drillRunId`, `drillAsOf`, `drillDirection`),
 * `observeDate`, `account_id`, `plan_id`, and dual-context entry `source` cleanly across tab switches.
 */
export function serializeInstrumentSearch(
	prev: InstrumentHubSearch,
	nextTab: InstrumentHubTab,
): Record<string, string | undefined> {
	return {
		tab: nextTab,
		...(prev.observeDate ? { observeDate: prev.observeDate } : {}),
		...(prev.account_id ? { account_id: prev.account_id } : {}),
		...(prev.plan_id ? { plan_id: prev.plan_id } : {}),
		...(prev.plan_version !== undefined ? { plan_version: String(prev.plan_version) } : {}),
		...(prev.returnTo ? { returnTo: prev.returnTo } : {}),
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
