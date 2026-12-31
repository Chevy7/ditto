import { encodeSignalIds, type SignalPlanDetailResponse } from "@/entities/account";
import { parseDecisionContextSearch, type QueryClockPhase } from "@/entities/query-clock";
import { isValidIsoCalendarDate } from "@/lib/iso-calendar-date";
import type { PortfolioRiskOverviewResponse } from "../../api/risk";
import type { SignalsViewMode } from "./signals-view-model";

type PlanKey = Pick<SignalPlanDetailResponse, "plan_id" | "account_id" | "signal_date" | "plan_version" | "signal_id">;

export interface SignalReceipt {
	readonly signalId: string;
	readonly signalDate: string;
	readonly accountId: string;
	readonly queueCount?: number | undefined;
	readonly queuePreview?: readonly string[] | undefined;
	readonly mode?: SignalsViewMode | undefined;
	readonly strategy?: string | undefined;
	readonly netted?: boolean | undefined;
	readonly auction?: boolean | undefined;
	readonly reviewKey?: string | undefined;
	readonly selectedIds?: readonly string[] | undefined;
	readonly planId?: string | undefined;
	readonly version?: number | undefined;
	readonly date?: string | undefined;
	readonly phase?: QueryClockPhase | undefined;
	readonly generation?: number | undefined;
	readonly historical?: boolean | undefined;
	readonly returnTo?: string | undefined;
	readonly invalid?: boolean | undefined;
}

export function signalSearch(r: SignalReceipt) {
	return {
		signal_id: r.signalId,
		signal_date: r.signalDate,
		account_id: r.accountId,
		...(r.mode ? { mode: r.mode } : {}),
		...(r.queueCount ? { queue_count: r.queueCount } : {}),
		...(r.queuePreview?.length ? { queue_preview: encodeSignalIds(r.queuePreview) } : {}),
		...(r.strategy ? { strategy: r.strategy } : {}),
		...(r.netted ? { netted: 1 } : {}),
		...(r.auction ? { auction: 1 } : {}),
		...(r.reviewKey ? { review_key: r.reviewKey } : {}),
		...(r.selectedIds?.length ? { basket: encodeSignalIds(r.selectedIds) } : {}),
		...(r.planId ? { plan_id: r.planId } : {}),
		...(r.version ? { plan_version: r.version } : {}),
		...(r.date ? { as_of_date: r.date } : {}),
		...(r.phase ? { phase: r.phase } : {}),
		...(r.generation != null ? { lake_generation_id: r.generation } : {}),
		...(r.historical ? { historical: 1 } : {}),
		...(r.returnTo ? { returnTo: r.returnTo } : {}),
		...(r.invalid ? { invalid: 1 } : {}),
	};
}
export type SignalsRouteSearch = Partial<ReturnType<typeof signalSearch>>;

function selection(raw: unknown) {
	if (raw === undefined) return [];
	if (typeof raw !== "string" || !raw) return null;
	try {
		const ids = raw.split(",").map((id) => decodeURIComponent(id));
		return ids.every((id) => id.trim()) && new Set(ids).size === ids.length ? ids : null;
	} catch {
		return null;
	}
}

function positiveCount(value: unknown) {
	if (typeof value !== "number" && (typeof value !== "string" || !/^[1-9]\d*$/.test(value))) return undefined;
	const count = Number(value);
	return Number.isSafeInteger(count) && count > 0 ? count : undefined;
}
function enabled(value: unknown) {
	return value === 1 || value === "1";
}

export function parseSignalSearch(raw: Readonly<Record<string, unknown>>): SignalsRouteSearch {
	const mode =
		raw["mode"] === "verify" || raw["mode"] === "browse" || raw["mode"] === "batch" ? raw["mode"] : undefined;
	const ctx = parseDecisionContextSearch(raw);
	const id = raw["signal_id"];
	const date = raw["signal_date"];
	if (
		!ctx.accountId ||
		typeof id !== "string" ||
		!id.trim() ||
		typeof date !== "string" ||
		!isValidIsoCalendarDate(date)
	) {
		const targeted = [
			"signal_id",
			"signal_date",
			"account_id",
			"plan_id",
			"plan_version",
			"basket",
			"queue_count",
			"review_key",
			"as_of_date",
			"phase",
			"lake_generation_id",
			"queue_preview",
			"strategy",
			"auction",
			"netted",
			"historical",
			"invalid",
			"returnTo",
		].some((key) => raw[key] !== undefined);
		return { ...(mode ? { mode } : {}), ...(targeted ? { invalid: 1 } : {}) };
	}
	const count = positiveCount(raw["queue_count"]);
	const preview = selection(raw["queue_preview"]);
	const invalidFlag = ["netted", "auction", "historical"].some((key) => raw[key] !== undefined && !enabled(raw[key]));
	const reviewKey = raw["review_key"];
	const selectedIds = selection(raw["basket"]);
	return signalSearch({
		signalId: id,
		signalDate: date,
		accountId: ctx.accountId,
		mode,
		selectedIds: selectedIds ?? [],
		reviewKey: typeof reviewKey === "string" ? reviewKey : undefined,
		queueCount: count,
		queuePreview: preview ?? [],
		strategy: typeof raw["strategy"] === "string" ? raw["strategy"] : undefined,
		netted: enabled(raw["netted"]),
		auction: enabled(raw["auction"]),
		planId: ctx.planId,
		version: ctx.planVersion,
		date: ctx.asOfDate,
		phase: ctx.phase,
		generation: ctx.lakeGenerationId,
		historical: enabled(raw["historical"]),
		returnTo: ctx.returnTo?.startsWith("/portfolio/risk?") ? ctx.returnTo : undefined,
		invalid:
			!!ctx.anomalies.length ||
			(reviewKey !== undefined && (typeof reviewKey !== "string" || !/^[a-f\d-]{36}$/.test(reviewKey))) ||
			(raw["strategy"] !== undefined && (typeof raw["strategy"] !== "string" || !raw["strategy"].trim())) ||
			(raw["lake_generation_id"] !== undefined && ctx.lakeGenerationId === undefined) ||
			(raw["plan_version"] !== undefined && !ctx.planVersion) ||
			(raw["plan_id"] !== undefined && !ctx.planId) ||
			(raw["as_of_date"] !== undefined && !ctx.asOfDate) ||
			(raw["phase"] !== undefined && !ctx.phase) ||
			(raw["returnTo"] !== undefined && !ctx.returnTo?.startsWith("/portfolio/risk?")) ||
			enabled(raw["invalid"]) ||
			invalidFlag ||
			!!ctx.asOfDate !== !!ctx.phase ||
			(enabled(raw["historical"]) && !ctx.asOfDate) ||
			(raw["queue_count"] !== undefined && !count) ||
			preview === null ||
			(preview.length > 0 && (!count || preview.length > Math.min(count, 3))) ||
			selectedIds === null ||
			!!ctx.planId !== !!ctx.planVersion,
	});
}

export function signalReceipt(s: SignalsRouteSearch): SignalReceipt | undefined {
	if (!s.signal_id || !s.signal_date || !s.account_id) return undefined;
	return {
		signalId: s.signal_id,
		signalDate: s.signal_date,
		accountId: s.account_id,
		mode: s.mode,
		queueCount: s.queue_count,
		queuePreview: selection(s.queue_preview) ?? [],
		strategy: s.strategy,
		netted: !!s.netted,
		auction: !!s.auction,
		reviewKey: s.review_key,
		selectedIds: selection(s.basket) ?? [],
		planId: s.plan_id,
		version: s.plan_version,
		date: s.as_of_date,
		phase: s.phase,
		generation: s.lake_generation_id,
		historical: !!s.historical,
		returnTo: s.returnTo,
		invalid: !!s.invalid,
	};
}
export function signalHref(search: SignalsRouteSearch) {
	return `/portfolio/signals?${new URLSearchParams(Object.entries(search).map(([k, v]) => [k, String(v)]))}`;
}
export function receiptConflict(r: SignalReceipt, plan: PlanKey | null, generation: number | null | undefined) {
	if (r.invalid) return "来源参数无效";
	if (
		r.planId &&
		(!plan || plan.plan_id !== r.planId || plan.account_id !== r.accountId || plan.signal_date !== r.signalDate)
	)
		return "原计划已不存在或归属已变";
	if (plan?.signal_id && plan.signal_id !== r.signalId) return "来源信号与计划不匹配";
	if (r.version && r.version !== plan?.plan_version)
		return plan ? `计划版本已变化（进入时 v${r.version}，当前 v${plan.plan_version}）` : "无法核对当前计划版本";
	if (r.generation !== undefined && generation !== r.generation) return "行情代际已变化";
	return null;
}
/** Undefined for ordinary navigation, null for a malformed signal return link. */
export function signalReceiptFromHref(returnTo: string | undefined): SignalReceipt | null | undefined {
	if (!returnTo?.startsWith("/portfolio/signals?")) return undefined;
	const params = new URLSearchParams(returnTo.slice(returnTo.indexOf("?") + 1));
	if (new Set(params.keys()).size !== params.size) return null;
	const search = parseSignalSearch(Object.fromEntries(params));
	return search.invalid ? null : signalReceipt(search);
}

export function signalComparison(
	returnTo: string | undefined,
	plan: PlanKey | null,
	clock: Pick<PortfolioRiskOverviewResponse, "as_of_date" | "phase" | "lake_generation_id"> | undefined,
) {
	if (!plan) return null;
	const receipt = signalReceiptFromHref(returnTo);
	if (
		!receipt?.planId ||
		!plan.signal_id ||
		!clock ||
		receipt.date !== clock.as_of_date ||
		receipt.phase !== clock.phase ||
		receipt.generation == null ||
		receiptConflict(receipt, plan, clock.lake_generation_id)
	)
		return null;
	return signalSearch({ ...receipt, mode: "batch" });
}
