import { beforeEach, describe, expect, it } from "vitest";
import { selectQueryClockKey, shiftWeekday, toQueryClockParams, useQueryClockStore } from "./query-clock-store";

describe("useQueryClockStore", () => {
	beforeEach(() => {
		useQueryClockStore.getState().reset();
	});

	it("starts in live mode with null HTTP params", () => {
		const state = useQueryClockStore.getState();
		expect(state.mode).toBe("live");
		expect(state.asOfDate).toBeNull();
		expect(toQueryClockParams(state)).toBeNull();
		expect(selectQueryClockKey(state)).toEqual({
			mode: "live",
			asOfDate: null,
			phase: "POST_CLOSE",
		});
	});

	it("records live boundary and ignores invalid dates", () => {
		useQueryClockStore.getState().setLiveBoundary("2026-12-31-bad", "POST_CLOSE");
		expect(useQueryClockStore.getState().liveDate).toBeNull();

		useQueryClockStore.getState().setLiveBoundary("2026-10-16", "POST_CLOSE");
		expect(useQueryClockStore.getState().liveDate).toBe("2026-10-16");
		expect(useQueryClockStore.getState().livePhase).toBe("POST_CLOSE");
	});

	it("enters historical mode with paired params and clamps future dates fail-closed", () => {
		useQueryClockStore.getState().setLiveBoundary("2026-10-16", "POST_CLOSE");

		useQueryClockStore.getState().enterHistorical("2026-02-30", "PRE_OPEN");
		expect(useQueryClockStore.getState().mode).toBe("live");

		useQueryClockStore.getState().enterHistorical("2026-10-14", "PRE_OPEN");
		expect(useQueryClockStore.getState().mode).toBe("historical");
		expect(toQueryClockParams(useQueryClockStore.getState())).toEqual({
			as_of_date: "2026-10-14",
			phase: "PRE_OPEN",
		});
		expect(selectQueryClockKey(useQueryClockStore.getState())).toEqual({
			mode: "historical",
			asOfDate: "2026-10-14",
			phase: "PRE_OPEN",
		});

		// Attempting to jump past live boundary clamps to live boundary.
		useQueryClockStore.getState().enterHistorical("2026-11-01", "POST_CLOSE");
		expect(useQueryClockStore.getState().asOfDate).toBe("2026-10-16");
		expect(useQueryClockStore.getState().phase).toBe("POST_CLOSE");
	});

	it("supports PRE_OPEN / POST_CLOSE phase switching and clamping", () => {
		useQueryClockStore.getState().setLiveBoundary("2026-10-16", "POST_CLOSE");
		// Switching to PRE_OPEN from live POST_CLOSE enters historical same-day PRE_OPEN.
		useQueryClockStore.getState().setPhase("PRE_OPEN");
		expect(useQueryClockStore.getState().mode).toBe("historical");
		expect(useQueryClockStore.getState().asOfDate).toBe("2026-10-16");
		expect(useQueryClockStore.getState().phase).toBe("PRE_OPEN");

		useQueryClockStore.getState().setPhase("POST_CLOSE");
		expect(useQueryClockStore.getState().phase).toBe("POST_CLOSE");

		// If live boundary moves earlier while in historical mode, historical clock clamps.
		useQueryClockStore.getState().setLiveBoundary("2026-10-15", "PRE_OPEN");
		expect(useQueryClockStore.getState().asOfDate).toBe("2026-10-15");
		expect(useQueryClockStore.getState().phase).toBe("PRE_OPEN");
	});

	it("steps weekdays across weekends and returns to live at boundary", () => {
		// 2026-10-19 is Monday; previous weekday is Friday 2026-10-16.
		expect(shiftWeekday("2026-10-19", -1)).toBe("2026-10-16");
		expect(shiftWeekday("2026-10-16", 1)).toBe("2026-10-19");

		useQueryClockStore.getState().setLiveBoundary("2026-10-19", "POST_CLOSE");

		// Stepping forward from live is a no-op (never peeks into future).
		useQueryClockStore.getState().stepTradingDay(1);
		expect(useQueryClockStore.getState().mode).toBe("live");

		// Stepping back from live enters historical on previous weekday.
		useQueryClockStore.getState().stepTradingDay(-1);
		expect(useQueryClockStore.getState().mode).toBe("historical");
		expect(useQueryClockStore.getState().asOfDate).toBe("2026-10-16");

		// Stepping back again reaches Thursday 2026-10-15.
		useQueryClockStore.getState().stepTradingDay(-1);
		expect(useQueryClockStore.getState().asOfDate).toBe("2026-10-15");

		// Stepping forward twice returns to live cleanly at boundary.
		useQueryClockStore.getState().stepTradingDay(1);
		expect(useQueryClockStore.getState().asOfDate).toBe("2026-10-16");
		useQueryClockStore.getState().stepTradingDay(1);
		expect(useQueryClockStore.getState().mode).toBe("live");
		expect(useQueryClockStore.getState().asOfDate).toBeNull();
	});

	it("returns to live via returnToLive and ignores step when liveDate is unset", () => {
		useQueryClockStore.getState().stepTradingDay(-1);
		expect(useQueryClockStore.getState().mode).toBe("live");

		useQueryClockStore.getState().enterHistorical("2026-10-10", "PRE_OPEN");
		useQueryClockStore.getState().returnToLive();
		expect(useQueryClockStore.getState().mode).toBe("live");
		expect(useQueryClockStore.getState().asOfDate).toBeNull();
	});
});
