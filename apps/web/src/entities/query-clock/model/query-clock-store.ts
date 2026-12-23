import { create } from "zustand";
import { isValidIsoCalendarDate } from "@/lib/iso-calendar-date";

export type QueryClockPhase = "PRE_OPEN" | "POST_CLOSE";
export type QueryClockMode = "live" | "historical";

export interface QueryClockParams {
	readonly as_of_date: string;
	readonly phase: QueryClockPhase;
}

export interface QueryClockKey {
	readonly mode: QueryClockMode;
	readonly asOfDate: string | null;
	readonly phase: QueryClockPhase;
}

export interface LiveRefreshError {
	readonly targetDate: string;
	readonly targetPhase: QueryClockPhase;
	readonly failedCount: number;
	readonly message: string;
}

export interface ClockStepAvailability {
	readonly canStepPrev: boolean;
	readonly prevDisabledReason: string | null;
	readonly canStepNext: boolean;
	readonly nextDisabledReason: string | null;
}

export interface QueryClockState {
	readonly mode: QueryClockMode;
	readonly asOfDate: string | null;
	readonly phase: QueryClockPhase;
	readonly liveDate: string | null;
	readonly livePhase: QueryClockPhase;
	readonly tradingCalendarDates: readonly string[];
	readonly isTradingCalendarReady: boolean;
	readonly liveRefreshError: LiveRefreshError | null;
	readonly setTradingCalendar: (dates: readonly string[]) => void;
	readonly setLiveBoundary: (date: string, phase: QueryClockPhase) => void;
	readonly setLiveRefreshError: (error: LiveRefreshError | null) => void;
	readonly enterHistorical: (date: string, phase?: QueryClockPhase) => void;
	readonly setPhase: (phase: QueryClockPhase) => void;
	readonly stepTradingDay: (delta: -1 | 1) => void;
	readonly returnToLive: () => void;
	readonly reset: () => void;
}

const PHASE_ORDER: Record<QueryClockPhase, number> = {
	PRE_OPEN: 0,
	POST_CLOSE: 1,
};

function compareClock(dateA: string, phaseA: QueryClockPhase, dateB: string, phaseB: QueryClockPhase): number {
	if (dateA !== dateB) return dateA < dateB ? -1 : 1;
	return PHASE_ORDER[phaseA] - PHASE_ORDER[phaseB];
}

/** Lower-bound binary search: first index `i` where `sorted[i] >= target`. */
function lowerBound(sorted: readonly string[], target: string): number {
	let lo = 0;
	let hi = sorted.length;
	while (lo < hi) {
		const mid = (lo + hi) >>> 1;
		const midVal = sorted[mid];
		if (midVal !== undefined && midVal < target) {
			lo = mid + 1;
		} else {
			hi = mid;
		}
	}
	return lo;
}

/** Upper-bound binary search: first index `i` where `sorted[i] > target`. */
function upperBound(sorted: readonly string[], target: string): number {
	let lo = 0;
	let hi = sorted.length;
	while (lo < hi) {
		const mid = (lo + hi) >>> 1;
		const midVal = sorted[mid];
		if (midVal !== undefined && midVal <= target) {
			lo = mid + 1;
		} else {
			hi = mid;
		}
	}
	return lo;
}

/**
 * Step `anchor` to the strictly adjacent real open trading date using binary search.
 * Returns `null` when the calendar is empty or `anchor` is already at/beyond the edge.
 */
export function stepOpenTradingDate(openDates: readonly string[], anchor: string, delta: -1 | 1): string | null {
	if (openDates.length === 0 || !isValidIsoCalendarDate(anchor)) return null;
	if (delta === -1) {
		const idx = lowerBound(openDates, anchor) - 1;
		return idx >= 0 ? (openDates[idx] ?? null) : null;
	}
	const idx = upperBound(openDates, anchor);
	return idx < openDates.length ? (openDates[idx] ?? null) : null;
}

/**
 * Snap `targetDate` fail-closed onto the nearest open trading date <= `targetDate`.
 * If `targetDate` precedes the earliest known open date, returns the earliest open date.
 */
export function snapToOpenTradingDate(openDates: readonly string[], targetDate: string): string | null {
	if (openDates.length === 0 || !isValidIsoCalendarDate(targetDate)) return null;
	const idx = upperBound(openDates, targetDate) - 1;
	if (idx < 0) return openDates[0] ?? null;
	return openDates[idx] ?? null;
}

function normalizeTradingCalendar(dates: readonly string[]): readonly string[] {
	const valid = new Set<string>();
	for (const item of dates) {
		if (isValidIsoCalendarDate(item)) {
			valid.add(item);
		}
	}
	return Array.from(valid).sort();
}

function clampToLiveBoundary(
	date: string,
	phase: QueryClockPhase,
	liveDate: string | null,
	livePhase: QueryClockPhase,
): { readonly date: string; readonly phase: QueryClockPhase } {
	if (!liveDate) return { date, phase };
	if (compareClock(date, phase, liveDate, livePhase) > 0) {
		return { date: liveDate, phase: livePhase };
	}
	return { date, phase };
}

const INITIAL_DATA = {
	mode: "live" as QueryClockMode,
	asOfDate: null as string | null,
	phase: "POST_CLOSE" as QueryClockPhase,
	liveDate: null as string | null,
	livePhase: "POST_CLOSE" as QueryClockPhase,
	tradingCalendarDates: [] as readonly string[],
	isTradingCalendarReady: false,
	liveRefreshError: null as LiveRefreshError | null,
};

export const useQueryClockStore = create<QueryClockState>()((set, get) => ({
	...INITIAL_DATA,

	setTradingCalendar: (dates) => {
		const sorted = normalizeTradingCalendar(dates);
		set({
			tradingCalendarDates: sorted,
			isTradingCalendarReady: sorted.length > 0,
		});
	},

	setLiveBoundary: (date, phase) => {
		if (!isValidIsoCalendarDate(date)) return;
		set((state) => {
			if (state.mode === "live") {
				return {
					liveDate: date,
					livePhase: phase,
					phase,
				};
			}
			// Historical mode strictly stays locked on user's selected observation point
			// unless the live upper bound itself moved strictly earlier (fail-closed).
			const currentAsOf = state.asOfDate ?? date;
			const clamped = clampToLiveBoundary(currentAsOf, state.phase, date, phase);
			return {
				liveDate: date,
				livePhase: phase,
				asOfDate: clamped.date,
				phase: clamped.phase,
			};
		});
	},

	setLiveRefreshError: (error) => {
		set({ liveRefreshError: error });
	},

	enterHistorical: (date, phase) => {
		if (!isValidIsoCalendarDate(date)) return;
		const state = get();
		const requestedPhase = phase ?? (state.mode === "live" ? state.livePhase : state.phase);
		const snapped = state.isTradingCalendarReady
			? (snapToOpenTradingDate(state.tradingCalendarDates, date) ?? date)
			: date;
		const clamped = clampToLiveBoundary(snapped, requestedPhase, state.liveDate, state.livePhase);
		set({
			mode: "historical",
			asOfDate: clamped.date,
			phase: clamped.phase,
		});
	},

	setPhase: (phase) => {
		const state = get();
		if (state.mode === "live") {
			// Switching from live POST_CLOSE to PRE_OPEN on the same liveDate enters historical mode.
			if (state.liveDate && compareClock(state.liveDate, phase, state.liveDate, state.livePhase) < 0) {
				set({
					mode: "historical",
					asOfDate: state.liveDate,
					phase,
				});
			}
			return;
		}
		if (!state.asOfDate) return;
		const clamped = clampToLiveBoundary(state.asOfDate, phase, state.liveDate, state.livePhase);
		set({
			asOfDate: clamped.date,
			phase: clamped.phase,
		});
	},

	stepTradingDay: (delta) => {
		const state = get();
		if (!state.isTradingCalendarReady) return;

		if (state.mode === "live") {
			if (delta === 1) return;
			const anchor = state.liveDate;
			if (!anchor) return;
			const prevDay = stepOpenTradingDate(state.tradingCalendarDates, anchor, -1);
			if (!prevDay) return;
			set({
				mode: "historical",
				asOfDate: prevDay,
				phase: state.livePhase,
			});
			return;
		}

		const anchor = state.asOfDate ?? state.liveDate;
		if (!anchor) return;
		const nextDay = stepOpenTradingDate(state.tradingCalendarDates, anchor, delta);
		if (!nextDay) return;

		if (delta === 1 && state.liveDate && compareClock(nextDay, state.phase, state.liveDate, state.livePhase) >= 0) {
			set({
				mode: "live",
				asOfDate: null,
				phase: state.livePhase,
			});
			return;
		}
		const clamped = clampToLiveBoundary(nextDay, state.phase, state.liveDate, state.livePhase);
		set({
			mode: "historical",
			asOfDate: clamped.date,
			phase: clamped.phase,
		});
	},

	returnToLive: () => {
		set((state) => ({
			mode: "live",
			asOfDate: null,
			phase: state.livePhase,
			liveRefreshError: null,
		}));
	},

	reset: () => {
		set({ ...INITIAL_DATA });
	},
}));

/** Compute whether prev/next trading-day stepping is enabled, with explicit Chinese reason. */
export function selectClockStepAvailability(
	state: Pick<
		QueryClockState,
		"mode" | "asOfDate" | "phase" | "liveDate" | "livePhase" | "tradingCalendarDates" | "isTradingCalendarReady"
	>,
): ClockStepAvailability {
	if (!state.isTradingCalendarReady) {
		return {
			canStepPrev: false,
			prevDisabledReason: "开市日历尚未就绪，暂无法按交易日步进",
			canStepNext: false,
			nextDisabledReason: "开市日历尚未就绪，暂无法按交易日步进",
		};
	}

	const anchor = state.mode === "historical" ? (state.asOfDate ?? state.liveDate) : state.liveDate;
	if (!anchor) {
		return {
			canStepPrev: false,
			prevDisabledReason: "实时交易边界尚未同步",
			canStepNext: false,
			nextDisabledReason: "实时交易边界尚未同步",
		};
	}

	const prevDay = stepOpenTradingDate(state.tradingCalendarDates, anchor, -1);
	const canStepPrev = prevDay !== null;
	const prevDisabledReason = canStepPrev ? null : "已到达开市日历最早边界";

	if (state.mode === "live") {
		return {
			canStepPrev,
			prevDisabledReason,
			canStepNext: false,
			nextDisabledReason: "已处于最新实时交易边界",
		};
	}

	const nextDay = stepOpenTradingDate(state.tradingCalendarDates, anchor, 1);
	const canStepNext = nextDay !== null;
	const nextDisabledReason = canStepNext ? null : "已到达开市日历最晚边界";

	return {
		canStepPrev,
		prevDisabledReason,
		canStepNext,
		nextDisabledReason,
	};
}

/**
 * Stable TanStack Query key fragment representing the active QueryClock.
 * Live mode anchors to effective `(liveDate, livePhase)` so cross-day rollovers
 * trigger fresh queries; historical mode strictly locks to `(asOfDate, phase)`.
 */
export function selectQueryClockKey(
	state: Pick<QueryClockState, "mode" | "asOfDate" | "phase" | "livePhase"> & {
		readonly liveDate?: string | null;
	},
): QueryClockKey {
	if (state.mode === "historical" && state.asOfDate) {
		return {
			mode: "historical",
			asOfDate: state.asOfDate,
			phase: state.phase,
		};
	}
	return {
		mode: "live",
		asOfDate: state.liveDate ?? null,
		phase: state.livePhase,
	};
}

/**
 * Paired HTTP request params for PIT-truncated endpoints.
 * Live mode returns `null` (server resolves its current clock boundary);
 * historical mode always returns paired `{ as_of_date, phase }`.
 */
export function toQueryClockParams(
	state: Pick<QueryClockState, "mode" | "asOfDate" | "phase">,
): QueryClockParams | null {
	if (state.mode === "historical" && state.asOfDate) {
		return {
			as_of_date: state.asOfDate,
			phase: state.phase,
		};
	}
	return null;
}
