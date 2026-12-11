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

export interface QueryClockState {
	readonly mode: QueryClockMode;
	readonly asOfDate: string | null;
	readonly phase: QueryClockPhase;
	readonly liveDate: string | null;
	readonly livePhase: QueryClockPhase;
	readonly setLiveBoundary: (date: string, phase: QueryClockPhase) => void;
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

/** Shift an ISO YYYY-MM-DD date by `delta` weekdays (skips Saturday/Sunday). */
export function shiftWeekday(isoDate: string, delta: -1 | 1): string {
	const cursor = new Date(`${isoDate}T00:00:00Z`);
	do {
		cursor.setUTCDate(cursor.getUTCDate() + delta);
	} while (cursor.getUTCDay() === 0 || cursor.getUTCDay() === 6);
	return cursor.toISOString().slice(0, 10);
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
};

export const useQueryClockStore = create<QueryClockState>()((set, get) => ({
	...INITIAL_DATA,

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
			// Keep historical view fail-closed within the updated live boundary.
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

	enterHistorical: (date, phase) => {
		if (!isValidIsoCalendarDate(date)) return;
		const state = get();
		const requestedPhase = phase ?? state.phase;
		const clamped = clampToLiveBoundary(date, requestedPhase, state.liveDate, state.livePhase);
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
		if (state.mode === "live") {
			if (delta === 1) return;
			const anchor = state.liveDate;
			if (!anchor) return;
			const prevDay = shiftWeekday(anchor, -1);
			set({
				mode: "historical",
				asOfDate: prevDay,
				phase: "POST_CLOSE",
			});
			return;
		}
		const anchor = state.asOfDate ?? state.liveDate;
		if (!anchor) return;
		const nextDay = shiftWeekday(anchor, delta);
		if (delta === 1 && state.liveDate && compareClock(nextDay, state.phase, state.liveDate, state.livePhase) >= 0) {
			set({
				mode: "live",
				asOfDate: null,
				phase: state.livePhase,
			});
			return;
		}
		set({
			mode: "historical",
			asOfDate: nextDay,
		});
	},

	returnToLive: () => {
		set((state) => ({
			mode: "live",
			asOfDate: null,
			phase: state.livePhase,
		}));
	},

	reset: () => {
		set({ ...INITIAL_DATA });
	},
}));

/** Stable TanStack Query key fragment representing the active QueryClock. */
export function selectQueryClockKey(
	state: Pick<QueryClockState, "mode" | "asOfDate" | "phase" | "livePhase">,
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
		asOfDate: null,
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
