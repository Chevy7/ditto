import { defaultStringifySearch } from "@tanstack/react-router";
import { isValidIsoCalendarDate } from "./iso-calendar-date";

export const RECENT_RESEARCH_STORAGE_KEY = "ditto.recent-research.v1";
export const COMPARE_TAB_SESSION_KEY = "ditto.independent-compare-tab.v1";

export interface FactorResumeSummary {
	readonly meanRankIc: number | null;
	readonly icIr: number | null;
	readonly longOnlyNetExcessAnnual: number | null;
	readonly avgTopTurnover: number | null;
	readonly latestDate: string | null;
}

export interface FactorResumeContext {
	readonly expression: string;
	readonly assetClass: "stock" | "etf";
	readonly startDate: string;
	readonly endDate: string;
	readonly holdingPeriod: number;
	readonly universeId: string | null;
	readonly universeName: string | null;
	readonly bottomTab: FactorLabSubTab;
	readonly summary: FactorResumeSummary | null;
}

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
	readonly factorResumeContext?: FactorResumeContext | null;
}

const BACKTEST_TABS = ["overview", "report", "trades", "audit", "compare", "sweep", "robustness"] as const;
export type BacktestDetailTab = (typeof BACKTEST_TABS)[number];
export const MAX_COMPARE_RUNS = 8;
const RUN_ID_LIMIT = 128;

export function isBacktestDetailTab(value: string): value is BacktestDetailTab {
	return BACKTEST_TABS.some((tab) => tab === value);
}

function isRunId(id: unknown): id is string {
	return typeof id === "string" && !id.includes(",") && cleanSafeString(id, RUN_ID_LIMIT) === id;
}

export function validCompareRunIds(value: unknown): value is string[] {
	return (
		Array.isArray(value) &&
		value.length <= MAX_COMPARE_RUNS &&
		value.every(isRunId) &&
		new Set(value).size === value.length
	);
}

function parseCompareRuns(value: unknown): Pick<BacktestRouteSearch, "runs" | "invalidRuns"> {
	if (value === undefined) return {};
	if (
		typeof value === "string" &&
		value.length <= MAX_COMPARE_RUNS * (RUN_ID_LIMIT + 1) - 1 &&
		validCompareRunIds(value.split(","))
	)
		return { runs: value };
	return { invalidRuns: true };
}

export interface BacktestRouteSearch {
	readonly fromReview?: string;
	readonly status?: "active";
	readonly tab?: BacktestDetailTab;
	readonly runs?: string;
	readonly invalidRuns?: true;
	readonly baseline?: string;
	readonly variant?: string;
	readonly from?: string;
	readonly to?: string;
	readonly pinnedDate?: string;
	readonly judgmentId?: string;
	readonly evidenceId?: string;
	readonly compareTab?: "1";
	readonly comparison?: "session" | "automatic";
}

export type FactorLabSubTab = "scratchpad" | "cross-section" | "combiner";

export interface FactorLabRouteSearch {
	readonly factor?: string;
	readonly preset?: string;
	readonly tab?: FactorLabSubTab;
	readonly resume?: "1";
	readonly month?: string;
	readonly studyId?: string;
}

const SAFE_ID_PATTERN = /^[A-Za-z0-9._:,/-]+$/u;
const YEAR_MONTH_PATTERN = /^\d{4}-(0[1-9]|1[0-2])$/u;

const VALID_FACTOR_TABS = new Set<string>(["scratchpad", "cross-section", "combiner"]);

function cleanSafeString(value: unknown, maxLength = 256): string | undefined {
	if (typeof value !== "string") return undefined;
	const trimmed = value.trim();
	if (!trimmed || trimmed.length > maxLength || !SAFE_ID_PATTERN.test(trimmed)) return undefined;
	return trimmed;
}

function cleanYearMonth(value: unknown): string | undefined {
	if (typeof value !== "string") return undefined;
	const trimmed = value.trim();
	return YEAR_MONTH_PATTERN.test(trimmed) ? trimmed : undefined;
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
	const tab = isBacktestDetailTab(rawTab) ? rawTab : undefined;
	const comparison = search["comparison"];
	const baseline = search["baseline"];
	const variant = search["variant"];
	const invalidDirection =
		(baseline !== undefined && !isRunId(baseline)) || (variant !== undefined && !isRunId(variant));
	const runs =
		search["invalidRuns"] === true || invalidDirection
			? { invalidRuns: true as const }
			: parseCompareRuns(search["runs"]);
	const from = cleanIsoDate(search["from"]);
	const to = cleanIsoDate(search["to"]);
	const pinnedDate = cleanIsoDate(search["pinnedDate"]);
	const judgmentId = cleanSafeString(search["judgmentId"], 160);
	const evidenceId = cleanSafeString(search["evidenceId"], 160);
	const compareTab = search["compareTab"] === "1" || search["compareTab"] === 1 ? "1" : undefined;

	return {
		...(fromReview ? { fromReview } : {}),
		...(status ? { status } : {}),
		...(tab ? { tab } : {}),
		...runs,
		...(!invalidDirection && baseline ? { baseline } : {}),
		...(!invalidDirection && variant ? { variant } : {}),
		...(from ? { from } : {}),
		...(to ? { to } : {}),
		...(pinnedDate ? { pinnedDate } : {}),
		...(judgmentId ? { judgmentId } : {}),
		...(evidenceId ? { evidenceId } : {}),
		...(compareTab ? { compareTab } : {}),
		...(comparison === "session" || comparison === "automatic" ? { comparison } : {}),
	};
}

export function parseFactorLabRouteSearch(search: Record<string, unknown>): FactorLabRouteSearch {
	const factor = cleanSafeString(search["factor"], 128);
	const preset = cleanSafeString(search["preset"], 128);
	const rawTab = typeof search["tab"] === "string" ? search["tab"].trim() : "";
	const tab = VALID_FACTOR_TABS.has(rawTab) ? (rawTab as FactorLabSubTab) : undefined;
	const resume = search["resume"] === "1" || search["resume"] === 1 ? "1" : undefined;
	const month = cleanYearMonth(search["month"]);
	const studyId = cleanSafeString(search["studyId"], 128);
	return {
		...(factor ? { factor } : {}),
		...(preset ? { preset } : {}),
		...(tab ? { tab } : {}),
		...(resume ? { resume } : {}),
		...(month ? { month } : {}),
		...(studyId ? { studyId } : {}),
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
	readonly evidenceId?: string | null;
	readonly tab?: BacktestDetailTab;
	readonly compareTab?: boolean;
	readonly comparison?: "session" | "automatic";
}): string {
	const base = params.primaryRunId
		? `/research/backtests/${encodeURIComponent(params.primaryRunId)}`
		: "/research/backtests";
	// Keep JSON-like identifiers as strings when the router parses a standalone link.
	return (
		base +
		defaultStringifySearch({
			tab: params.tab,
			runs: params.runs?.length ? params.runs.join(",") : undefined,
			baseline: params.baseline || undefined,
			variant: params.variant || undefined,
			from: cleanIsoDate(params.from),
			to: cleanIsoDate(params.to),
			pinnedDate: cleanIsoDate(params.pinnedDate),
			judgmentId: params.judgmentId || undefined,
			evidenceId: params.evidenceId || undefined,
			comparison: params.comparison,
			compareTab: params.compareTab ? 1 : undefined,
		})
	);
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

function parseFactorResumeContext(raw: unknown): FactorResumeContext | null {
	if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
	const rec = raw as Record<string, unknown>;
	if (typeof rec["expression"] !== "string" || rec["expression"].trim().length === 0) return null;
	const startDate = cleanIsoDate(rec["startDate"]);
	const endDate = cleanIsoDate(rec["endDate"]);
	if (!startDate || !endDate) return null;
	const rawAsset = rec["assetClass"];
	const assetClass: "stock" | "etf" = rawAsset === "etf" ? "etf" : "stock";
	const rawHorizon = rec["holdingPeriod"];
	const holdingPeriod =
		typeof rawHorizon === "number" && Number.isFinite(rawHorizon) && rawHorizon > 0 ? Math.round(rawHorizon) : 5;
	const rawTab = typeof rec["bottomTab"] === "string" ? rec["bottomTab"].trim() : "";
	const bottomTab: FactorLabSubTab = VALID_FACTOR_TABS.has(rawTab) ? (rawTab as FactorLabSubTab) : "cross-section";
	const rawSummary = rec["summary"];
	let summary: FactorResumeSummary | null = null;
	if (rawSummary && typeof rawSummary === "object" && !Array.isArray(rawSummary)) {
		const s = rawSummary as Record<string, unknown>;
		const toNum = (v: unknown) => (typeof v === "number" && Number.isFinite(v) ? v : null);
		summary = {
			meanRankIc: toNum(s["meanRankIc"]),
			icIr: toNum(s["icIr"]),
			longOnlyNetExcessAnnual: toNum(s["longOnlyNetExcessAnnual"]),
			avgTopTurnover: toNum(s["avgTopTurnover"]),
			latestDate: typeof s["latestDate"] === "string" ? s["latestDate"] : null,
		};
	}
	return {
		expression: rec["expression"],
		assetClass,
		startDate,
		endDate,
		holdingPeriod,
		universeId: typeof rec["universeId"] === "string" && rec["universeId"].trim() ? rec["universeId"].trim() : null,
		universeName:
			typeof rec["universeName"] === "string" && rec["universeName"].trim() ? rec["universeName"].trim() : null,
		bottomTab,
		summary,
	};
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
		const factorResumeContext = parseFactorResumeContext(rec["factorResumeContext"]);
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
			...(factorResumeContext ? { factorResumeContext } : {}),
		};
	} catch {
		return null;
	}
}
