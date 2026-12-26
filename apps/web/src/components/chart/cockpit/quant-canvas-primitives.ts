import { QuantDecimal } from "@/lib/quant-decimal";
import type { CockpitBar } from "./chart-data";
import type { ChartDrawingItem } from "./drawing-tools-overlay";
import type { ReferenceLineSpec } from "./reference-lines-overlay";

export interface AnchorDeltaSeriesLike {
	readonly id: string;
	readonly label?: string;
	readonly bars: readonly CockpitBar[];
}

function roundDecimal(value: number, decimals: number): number {
	return QuantDecimal.from(value).round(decimals).toNumber();
}

const SHANGHAI_OFFSET_SECONDS = 8 * 3600;
const LIMIT_PROXIMITY_THRESHOLD = 0.025;

/** Persist per-instrument drawings safely in browser localStorage. */
export function readPersistedDrawings(storageKey: string | null | undefined): readonly ChartDrawingItem[] {
	if (!storageKey || typeof window === "undefined") return [];
	try {
		const raw = window.localStorage.getItem(storageKey);
		if (!raw) return [];
		const parsed = JSON.parse(raw) as unknown;
		if (!Array.isArray(parsed)) return [];
		return parsed.filter((item): item is ChartDrawingItem => {
			if (!item || typeof item !== "object") return false;
			const obj = item as Record<string, unknown>;
			if (typeof obj["id"] !== "string" || typeof obj["kind"] !== "string") return false;
			if (obj["kind"] === "horizontal") return typeof obj["price"] === "number" && Number.isFinite(obj["price"]);
			if (obj["kind"] === "trendline" || obj["kind"] === "ruler") {
				return (
					typeof obj["startTime"] === "number" &&
					typeof obj["startPrice"] === "number" &&
					typeof obj["endTime"] === "number" &&
					typeof obj["endPrice"] === "number"
				);
			}
			return false;
		});
	} catch {
		return [];
	}
}

export function writePersistedDrawings(
	storageKey: string | null | undefined,
	drawings: readonly ChartDrawingItem[],
): void {
	if (!storageKey || typeof window === "undefined") return;
	try {
		if (drawings.length === 0) {
			window.localStorage.removeItem(storageKey);
		} else {
			window.localStorage.setItem(storageKey, JSON.stringify(drawings));
		}
	} catch {
		// Ignore quota or restricted storage
	}
}

export function trialDigits(precision?: number, tick = 0.01) {
	return precision ?? (tick < 0.01 ? 3 : 2);
}

/**
 * Snap a raw chart coordinate price to an exact A-share tick size (`0.01` stock or `0.001` ETF)
 * using fixed-point decimal rounding (`quant-decimal.ts`).
 */
export function snapTrialPrice(rawPrice: number, tickSize = 0.01): number {
	if (!Number.isFinite(rawPrice) || rawPrice <= 0) return 0;
	const safeTick = tickSize > 0 && Number.isFinite(tickSize) ? tickSize : 0.01;
	const decimals = safeTick < 0.01 ? 3 : 2;
	const ticks = Math.round(rawPrice / safeTick);
	return roundDecimal(ticks * safeTick, decimals);
}

/**
 * Detect A-share intraday session boundary seams (`09:30` morning open & `13:00` afternoon reopen, Asia/Shanghai).
 * Returns timestamps of bars where a subtle vertical session seam divider should be drawn.
 */
export function computeIntradaySessionSeamTimes(bars: readonly CockpitBar[]): readonly number[] {
	const seams: number[] = [];
	let prevLocalDay: number | null = null;
	let prevLocalMinute: number | null = null;

	for (const bar of bars) {
		const localSeconds = bar.time + SHANGHAI_OFFSET_SECONDS;
		const localDay = Math.floor(localSeconds / 86_400);
		const minuteOfDay = Math.floor((localSeconds % 86_400) / 60);
		if (prevLocalDay !== null) {
			// New trading day (09:30 open) or midday lunch break seam (<= 11:30 -> >= 13:00)
			if (localDay !== prevLocalDay) {
				seams.push(bar.time);
			} else if (prevLocalMinute !== null && prevLocalMinute <= 11 * 60 + 35 && minuteOfDay >= 13 * 60) {
				seams.push(bar.time);
			}
		}
		prevLocalDay = localDay;
		prevLocalMinute = minuteOfDay;
	}
	return seams;
}

/**
 * Auto-surface subtle A-share limit-up / limit-down ceiling/floor lines when last price is within 2.5% of limit.
 */
export function computeLimitProximityLines(params: {
	readonly lastClose: number | null;
	readonly prevClose: number | null;
	readonly limitRatio?: number | undefined;
}): readonly ReferenceLineSpec[] {
	const { lastClose, prevClose, limitRatio = 0.1 } = params;
	if (
		lastClose === null ||
		prevClose === null ||
		!Number.isFinite(lastClose) ||
		!Number.isFinite(prevClose) ||
		prevClose <= 0
	) {
		return [];
	}
	const limitUp = roundDecimal(prevClose * (1 + limitRatio), 2);
	const limitDown = roundDecimal(prevClose * (1 - limitRatio), 2);
	const lines: ReferenceLineSpec[] = [];

	if (limitUp > 0 && Math.abs(limitUp - lastClose) / limitUp <= LIMIT_PROXIMITY_THRESHOLD) {
		lines.push({
			id: "limit-up-ceiling",
			price: limitUp,
			label: `涨停板 ${limitUp.toFixed(2)}`,
			color: "var(--market-up-fg)",
			lineStyle: "dashed",
		});
	}
	if (limitDown > 0 && Math.abs(lastClose - limitDown) / limitDown <= LIMIT_PROXIMITY_THRESHOLD) {
		lines.push({
			id: "limit-down-floor",
			price: limitDown,
			label: `跌停板 ${limitDown.toFixed(2)}`,
			color: "var(--market-down-fg)",
			lineStyle: "dashed",
		});
	}
	return lines;
}

export interface AnchorDeltaReadout {
	readonly fromLabel: string;
	readonly toLabel: string;
	readonly primaryReturnPct: number;
	readonly excessReturnPct: number | null;
	readonly comparisonLabel: string | null;
}

function formatShortDate(unixSeconds: number, timeVisible: boolean): string {
	const d = new Date((unixSeconds + SHANGHAI_OFFSET_SECONDS) * 1000);
	const mm = String(d.getUTCMonth() + 1).padStart(2, "0");
	const dd = String(d.getUTCDate()).padStart(2, "0");
	if (!timeVisible) return `${mm}-${dd}`;
	const hh = String(d.getUTCHours()).padStart(2, "0");
	const mi = String(d.getUTCMinutes()).padStart(2, "0");
	return `${mm}-${dd} ${hh}:${mi}`;
}

function findCloseAtOrBefore(bars: readonly CockpitBar[], time: number): number | null {
	let candidate: number | null = null;
	for (const bar of bars) {
		if (bar.time > time) break;
		if (bar.close !== null && Number.isFinite(bar.close)) {
			candidate = bar.close;
		}
	}
	return candidate;
}

/**
 * Compute live interval Δ return (and excess Δ vs active benchmark) between a clicked pinned anchor
 * and the current hover cursor (or latest bar when not hovering).
 */
export function computePinnedAnchorDelta(params: {
	readonly pinnedTime: number | null;
	readonly targetTime: number | null;
	readonly primarySeries: AnchorDeltaSeriesLike | undefined;
	readonly comparisonSeries: AnchorDeltaSeriesLike | undefined;
	readonly timeVisible: boolean;
}): AnchorDeltaReadout | null {
	const { pinnedTime, targetTime, primarySeries, comparisonSeries, timeVisible } = params;
	if (pinnedTime === null || targetTime === null || pinnedTime === targetTime || !primarySeries) return null;
	const startT = Math.min(pinnedTime, targetTime);
	const endT = Math.max(pinnedTime, targetTime);
	const pStart = findCloseAtOrBefore(primarySeries.bars, startT);
	const pEnd = findCloseAtOrBefore(primarySeries.bars, endT);
	if (pStart === null || pEnd === null || pStart <= 0) return null;
	const primaryReturnPct = ((pEnd - pStart) / pStart) * 100;

	let excessReturnPct: number | null = null;
	let comparisonLabel: string | null = null;
	if (comparisonSeries) {
		const cStart = findCloseAtOrBefore(comparisonSeries.bars, startT);
		const cEnd = findCloseAtOrBefore(comparisonSeries.bars, endT);
		if (cStart !== null && cEnd !== null && cStart > 0) {
			const compReturnPct = ((cEnd - cStart) / cStart) * 100;
			excessReturnPct = primaryReturnPct - compReturnPct;
			comparisonLabel = comparisonSeries.label ?? comparisonSeries.id;
		}
	}

	return {
		fromLabel: formatShortDate(startT, timeVisible),
		toLabel: formatShortDate(endT, timeVisible),
		primaryReturnPct,
		excessReturnPct,
		comparisonLabel,
	};
}
