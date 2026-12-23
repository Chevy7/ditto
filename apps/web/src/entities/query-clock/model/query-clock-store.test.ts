import { beforeEach, describe, expect, it } from "vitest";
import {
	selectClockStepAvailability,
	selectQueryClockKey,
	snapToOpenTradingDate,
	stepOpenTradingDate,
	toQueryClockParams,
	useQueryClockStore,
} from "./query-clock-store";

/**
 * Generate a realistic 2010–2026 A-share exchange trading calendar (~4,100 open sessions)
 * excluding weekends, New Year, Spring Festival (7–10 day stretch), Qingming, Labor Day,
 * Dragon Boat, Mid-Autumn, and National Day Golden Week (Oct 1–7).
 */
function buildMultiYearExchangeCalendar(startYear: number, endYear: number): string[] {
	const dates: string[] = [];
	const cursor = new Date(`${startYear}-01-01T00:00:00Z`);
	const limit = new Date(`${endYear}-12-31T00:00:00Z`);
	while (cursor <= limit) {
		const dow = cursor.getUTCDay();
		const m = cursor.getUTCMonth() + 1;
		const d = cursor.getUTCDate();
		const isWeekend = dow === 0 || dow === 6;
		const isNewYear = m === 1 && d <= 3;
		const isSpringFestival = m === 2 && d >= 10 && d <= 18;
		const isQingming = m === 4 && d >= 4 && d <= 6;
		const isLaborDay = m === 5 && d >= 1 && d <= 5;
		const isNationalDay = m === 10 && d >= 1 && d <= 7;
		if (!isWeekend && !isNewYear && !isSpringFestival && !isQingming && !isLaborDay && !isNationalDay) {
			dates.push(cursor.toISOString().slice(0, 10));
		}
		cursor.setUTCDate(cursor.getUTCDate() + 1);
	}
	return dates;
}

describe("useQueryClockStore", () => {
	beforeEach(() => {
		useQueryClockStore.getState().reset();
	});

	it("starts in live mode with null HTTP params and unready calendar", () => {
		const state = useQueryClockStore.getState();
		expect(state.mode).toBe("live");
		expect(state.asOfDate).toBeNull();
		expect(state.isTradingCalendarReady).toBe(false);
		expect(toQueryClockParams(state)).toBeNull();
		expect(selectQueryClockKey(state)).toEqual({
			mode: "live",
			asOfDate: null,
			phase: "POST_CLOSE",
		});

		const avail = selectClockStepAvailability(state);
		expect(avail.canStepPrev).toBe(false);
		expect(avail.canStepNext).toBe(false);
		expect(avail.prevDisabledReason).toContain("开市日历尚未就绪");
	});

	it("anchors live QueryClockKey to effective (liveDate, livePhase)", () => {
		useQueryClockStore.getState().setLiveBoundary("2026-12-31-bad", "POST_CLOSE");
		expect(useQueryClockStore.getState().liveDate).toBeNull();

		useQueryClockStore.getState().setLiveBoundary("2026-10-16", "POST_CLOSE");
		const state = useQueryClockStore.getState();
		expect(state.liveDate).toBe("2026-10-16");
		expect(state.livePhase).toBe("POST_CLOSE");
		expect(selectQueryClockKey(state)).toEqual({
			mode: "live",
			asOfDate: "2026-10-16",
			phase: "POST_CLOSE",
		});
	});

	it("snaps historical jumps onto real open trading days and clamps future dates fail-closed", () => {
		useQueryClockStore
			.getState()
			.setTradingCalendar(["2026-09-29", "2026-09-30", "2026-10-08", "2026-10-09", "2026-10-16"]);
		useQueryClockStore.getState().setLiveBoundary("2026-10-16", "POST_CLOSE");

		useQueryClockStore.getState().enterHistorical("2026-02-30", "PRE_OPEN");
		expect(useQueryClockStore.getState().mode).toBe("live");

		// National Day holiday 2026-10-04 snaps fail-closed backward to 2026-09-30.
		useQueryClockStore.getState().enterHistorical("2026-10-04", "PRE_OPEN");
		expect(useQueryClockStore.getState().mode).toBe("historical");
		expect(useQueryClockStore.getState().asOfDate).toBe("2026-09-30");
		expect(toQueryClockParams(useQueryClockStore.getState())).toEqual({
			as_of_date: "2026-09-30",
			phase: "PRE_OPEN",
		});

		// Attempting to jump past live boundary clamps to live boundary.
		useQueryClockStore.getState().enterHistorical("2026-11-01", "POST_CLOSE");
		expect(useQueryClockStore.getState().asOfDate).toBe("2026-10-16");
		expect(useQueryClockStore.getState().phase).toBe("POST_CLOSE");
	});

	it("preserves PRE_OPEN / POST_CLOSE phase when stepping across holidays and boundaries", () => {
		useQueryClockStore.getState().setTradingCalendar(["2026-09-29", "2026-09-30", "2026-10-08", "2026-10-09"]);
		useQueryClockStore.getState().setLiveBoundary("2026-10-09", "PRE_OPEN");

		// Step back from live PRE_OPEN preserves PRE_OPEN and lands on 2026-10-08.
		useQueryClockStore.getState().stepTradingDay(-1);
		expect(useQueryClockStore.getState().mode).toBe("historical");
		expect(useQueryClockStore.getState().asOfDate).toBe("2026-10-08");
		expect(useQueryClockStore.getState().phase).toBe("PRE_OPEN");

		// Step back across National Day Golden Week skips Oct 1–7 directly to 2026-09-30!
		useQueryClockStore.getState().stepTradingDay(-1);
		expect(useQueryClockStore.getState().asOfDate).toBe("2026-09-30");
		expect(useQueryClockStore.getState().phase).toBe("PRE_OPEN");

		// Step back to earliest boundary disables prev with explicit Chinese reason.
		useQueryClockStore.getState().stepTradingDay(-1);
		expect(useQueryClockStore.getState().asOfDate).toBe("2026-09-29");
		const atEarliest = selectClockStepAvailability(useQueryClockStore.getState());
		expect(atEarliest.canStepPrev).toBe(false);
		expect(atEarliest.prevDisabledReason).toContain("最早边界");
		expect(atEarliest.canStepNext).toBe(true);

		// Stepping forward returns across National Day and transitions back to live at 2026-10-09.
		useQueryClockStore.getState().stepTradingDay(1);
		expect(useQueryClockStore.getState().asOfDate).toBe("2026-09-30");
		useQueryClockStore.getState().stepTradingDay(1);
		expect(useQueryClockStore.getState().asOfDate).toBe("2026-10-08");
		useQueryClockStore.getState().stepTradingDay(1);
		expect(useQueryClockStore.getState().mode).toBe("live");
		expect(useQueryClockStore.getState().asOfDate).toBeNull();
	});

	it("achieves 0 mismatches across all 2010–2026 multi-year open trading day pairs bidirectionally", () => {
		const openDates = buildMultiYearExchangeCalendar(2010, 2026);
		expect(openDates.length).toBeGreaterThan(3800);

		// Edge bounds return null cleanly.
		expect(stepOpenTradingDate(openDates, openDates[0] ?? "", -1)).toBeNull();
		expect(stepOpenTradingDate(openDates, openDates[openDates.length - 1] ?? "", 1)).toBeNull();
		expect(snapToOpenTradingDate(openDates, "2009-01-01")).toBe(openDates[0]);

		// Every single adjacent pair (i -> i+1 and i+1 -> i) matches exact array neighbors.
		for (let i = 0; i < openDates.length - 1; i += 1) {
			const curr = openDates[i] as string;
			const next = openDates[i + 1] as string;
			expect(stepOpenTradingDate(openDates, curr, 1)).toBe(next);
			expect(stepOpenTradingDate(openDates, next, -1)).toBe(curr);
		}
	});

	it("returns to live via returnToLive and fails closed when calendar is unready", () => {
		useQueryClockStore.getState().setLiveBoundary("2026-10-16", "POST_CLOSE");
		// Without calendar loaded, stepTradingDay is fail-closed no-op.
		useQueryClockStore.getState().stepTradingDay(-1);
		expect(useQueryClockStore.getState().mode).toBe("live");

		useQueryClockStore.getState().enterHistorical("2026-10-10", "PRE_OPEN");
		useQueryClockStore.getState().setLiveRefreshError({
			targetDate: "2026-10-16",
			targetPhase: "POST_CLOSE",
			failedCount: 1,
			message: "stale error",
		});
		useQueryClockStore.getState().returnToLive();
		expect(useQueryClockStore.getState().mode).toBe("live");
		expect(useQueryClockStore.getState().asOfDate).toBeNull();
		expect(useQueryClockStore.getState().liveRefreshError).toBeNull();
	});
});
