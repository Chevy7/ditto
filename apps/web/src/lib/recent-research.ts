import { isValidIsoCalendarDate } from "./iso-calendar-date";

export const RECENT_RESEARCH_STORAGE_KEY = "ditto.recent-research.v1";
export const COMPARE_TAB_SESSION_KEY = "ditto.independent-compare-tab.v1";

export interface RecentResearchSnapshot {
	readonly title: string;
	readonly kind: "factor" | "backtest";
	readonly href: string;
	readonly dateRange: string;
	readonly pinnedDate?: string | null;
	readonly baselineLabel: string;
	readonly variantLabel: string;
	readonly dates: readonly string[];
	readonly baselineValues: readonly (number | null)[];
	readonly variantValues: readonly (number | null)[];
}

export type BacktestDetailTab = "overview" | "report" | "trades" | "audit" | "compare" | "sweep";

export interface BacktestRouteSearch {
	readonly fromReview?: string;
	readonly status?: "active";
	readonly tab?: BacktestDetailTab;
	readonly runs?: string;
	readonly baseline?: string;
	readonly variant?: string;
	readonly from?: string;
	readonly to?: string;
	readonly pinnedDate?: string;
	readonly judgmentId?: string;
	readonly compareTab?: "1";
}

export type FactorLabSubTab = "scratchpad" | "cross-section" | "combiner";

export interface FactorLabRouteSearch {
	readonly factor?: string;
	readonly preset?: string;
	readonly tab?: FactorLabSubTab;
}

const SAFE_ID_PATTERN = /^[A-Za-z0-9._:,/-]+$/u;
const VALID_BACKTEST_TABS = new Set<string>(["overview", "report", "trades", "audit", "compare", "sweep"]);
const VALID_FACTOR_TABS = new Set<string>(["scratchpad", "cross-section", "combiner"]);

function cleanSafeString(value: unknown, maxLength = 256): string | undefined {
	if (typeof value !== "string") return undefined;
	const trimmed = value.trim();
	if (!trimmed || trimmed.length > maxLength || !SAFE_ID_PATTERN.test(trimmed)) return undefined;
	return trimmed;
}

function cleanIsoDate(value: unknown): string | undefined {
	if (typeof value !== "string") return undefined;
	const trimmed = value.trim();
	return isValidIsoCalendarDate(trimmed) ? trimmed : undefined;
}

export function parseBacktestRouteSearch(search: Record<string, unknown>): BacktestRouteSearch {
	const fromReview = cleanSafeString(search["fromReview"], 128);
	const status = search["status"] === "active" ? "active" : undefined;
	const rawTab = typeof search["tab"] === "string" ? search["tab"].trim() : "";
	const tab = VALID_BACKTEST_TABS.has(rawTab) ? (rawTab as BacktestDetailTab) : undefined;
	const runs = cleanSafeString(search["runs"], 512);
	const baseline = cleanSafeString(search["baseline"], 128);
	const variant = cleanSafeString(search["variant"], 128);
	const from = cleanIsoDate(search["from"]);
	const to = cleanIsoDate(search["to"]);
	const pinnedDate = cleanIsoDate(search["pinnedDate"]);
	const judgmentId = cleanSafeString(search["judgmentId"], 160);
	const compareTab = search["compareTab"] === "1" || search["compareTab"] === 1 ? "1" : undefined;

	return {
		...(fromReview ? { fromReview } : {}),
		...(status ? { status } : {}),
		...(tab ? { tab } : {}),
		...(runs ? { runs } : {}),
		...(baseline ? { baseline } : {}),
		...(variant ? { variant } : {}),
		...(from ? { from } : {}),
		...(to ? { to } : {}),
		...(pinnedDate ? { pinnedDate } : {}),
		...(judgmentId ? { judgmentId } : {}),
		...(compareTab ? { compareTab } : {}),
	};
}

export function parseFactorLabRouteSearch(search: Record<string, unknown>): FactorLabRouteSearch {
	const factor = cleanSafeString(search["factor"], 128);
	const preset = cleanSafeString(search["preset"], 128);
	const rawTab = typeof search["tab"] === "string" ? search["tab"].trim() : "";
	const tab = VALID_FACTOR_TABS.has(rawTab) ? (rawTab as FactorLabSubTab) : undefined;
	return {
		...(factor ? { factor } : {}),
		...(preset ? { preset } : {}),
		...(tab ? { tab } : {}),
	};
}

export function buildBacktestCompareHref(params: {
	readonly primaryRunId?: string | null;
	readonly runs?: readonly string[];
	readonly baseline?: string | null;
	readonly variant?: string | null;
	readonly from?: string | null;
	readonly to?: string | null;
	readonly pinnedDate?: string | null;
	readonly judgmentId?: string | null;
	readonly tab?: BacktestDetailTab;
	readonly compareTab?: boolean;
}): string {
	const base = params.primaryRunId
		? `/research/backtests/${encodeURIComponent(params.primaryRunId)}`
		: "/research/backtests";
	const search = new URLSearchParams();
	if (params.tab) search.set("tab", params.tab);
	if (params.runs && params.runs.length > 0) search.set("runs", params.runs.join(","));
	if (params.baseline) search.set("baseline", params.baseline);
	if (params.variant) search.set("variant", params.variant);
	if (params.from && isValidIsoCalendarDate(params.from)) search.set("from", params.from);
	if (params.to && isValidIsoCalendarDate(params.to)) search.set("to", params.to);
	if (params.pinnedDate && isValidIsoCalendarDate(params.pinnedDate)) search.set("pinnedDate", params.pinnedDate);
	if (params.judgmentId) search.set("judgmentId", params.judgmentId);
	if (params.compareTab) search.set("compareTab", "1");
	const query = search.toString();
	return query ? `${base}?${query}` : base;
}

export function isIndependentCompareTab(): boolean {
	if (typeof window === "undefined") return false;
	try {
		return window.sessionStorage.getItem(COMPARE_TAB_SESSION_KEY) === "1";
	} catch {
		return false;
	}
}

export function markIndependentCompareTab(enabled: boolean): void {
	if (typeof window === "undefined") return;
	try {
		if (enabled) {
			window.sessionStorage.setItem(COMPARE_TAB_SESSION_KEY, "1");
		} else {
			window.sessionStorage.removeItem(COMPARE_TAB_SESSION_KEY);
		}
	} catch {
		// Ignore sessionStorage errors in privacy modes.
	}
}

export function saveRecentResearchSnapshot(
	snapshot: RecentResearchSnapshot,
	options?: { readonly force?: boolean },
): boolean {
	if (typeof window === "undefined") return false;
	if (!options?.force && isIndependentCompareTab()) return false;
	try {
		window.localStorage.setItem(RECENT_RESEARCH_STORAGE_KEY, JSON.stringify(snapshot));
		return true;
	} catch {
		return false;
	}
}

export function readRecentResearchSnapshot(): RecentResearchSnapshot | null {
	if (typeof window === "undefined") return null;
	try {
		const raw = window.localStorage.getItem(RECENT_RESEARCH_STORAGE_KEY);
		if (!raw) return null;
		const parsed = JSON.parse(raw) as unknown;
		if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return null;
		const rec = parsed as Record<string, unknown>;
		if (
			typeof rec["title"] !== "string" ||
			typeof rec["href"] !== "string" ||
			typeof rec["dateRange"] !== "string" ||
			!Array.isArray(rec["dates"])
		) {
			return null;
		}
		return {
			title: rec["title"],
			kind: rec["kind"] === "factor" ? "factor" : "backtest",
			href: rec["href"],
			dateRange: rec["dateRange"],
			pinnedDate: typeof rec["pinnedDate"] === "string" ? rec["pinnedDate"] : null,
			baselineLabel: typeof rec["baselineLabel"] === "string" ? rec["baselineLabel"] : "基准",
			variantLabel: typeof rec["variantLabel"] === "string" ? rec["variantLabel"] : "变体",
			dates: rec["dates"].filter((item): item is string => typeof item === "string"),
			baselineValues: Array.isArray(rec["baselineValues"])
				? rec["baselineValues"].map((v) => (typeof v === "number" && Number.isFinite(v) ? v : null))
				: [],
			variantValues: Array.isArray(rec["variantValues"])
				? rec["variantValues"].map((v) => (typeof v === "number" && Number.isFinite(v) ? v : null))
				: [],
		};
	} catch {
		return null;
	}
}
