import { describe, expect, it } from "vitest";
import { chartObservation, chartObservationTarget } from "./chart-observation";

const weekend = {
	clock: { as_of_date: "2026-12-26", phase: "PRE_OPEN" },
	is_trading_day: false,
	next_trading_date: "2026-12-28",
	candidate_object: null,
} as const;
const day = { ...weekend, is_trading_day: true, clock: { as_of_date: "2026-12-25", phase: "POST_CLOSE" } } as const;
const hit = {
	source: "screener",
	screening_phase: "POST_CLOSE",
	temporal_context: {
		observation_date: "2026-12-25",
		basis_close_date: "2026-12-25",
		earliest_executable_date: "2026-12-28",
	},
} as const;

describe("chart quote and candidate clocks", () => {
	it("never infers a candidate from the latest completed daily bar or a watchlist row", () => {
		const current = chartObservation(weekend, "2026-12-25");
		expect(current).toContain("12-26 休市");
		expect(current).toContain("12-25 未见筛选候选");
		expect(current).toContain("下一交易日 12-28");
		expect(current).not.toContain("待收盘");
		expect(
			chartObservation(
				{ ...day, candidate_object: { ...hit, source: "watchlist", screening_phase: null } },
				"2026-12-25",
			),
		).toContain("12-25 未见筛选候选");
		expect(chartObservation({ ...weekend, is_trading_day: null, next_trading_date: null }, null)).toContain("日历待核");
	});
	it("separates the D-1 close from the D screening and trade date", () => {
		const prior = {
			...hit,
			screening_phase: "PRE_OPEN",
			temporal_context: {
				observation_date: "2026-12-25",
				basis_close_date: "2026-12-24",
				earliest_executable_date: "2026-12-25",
			},
		} as const;
		const actual = { ...day, clock: { ...day.clock, phase: "PRE_OPEN" }, candidate_object: prior } as const;
		const message = chartObservation(actual, "2026-12-24");
		expect(message).toContain("12-25 盘前候选");
		expect(message).toContain("依据 12-24 收盘");
		expect(message).not.toContain("未见");
		expect(chartObservationTarget(actual, "2026-12-24").ready).toBe(true);
		expect(chartObservationTarget({ ...day, candidate_object: hit, next_trading_date: null }, "2026-12-25").ready).toBe(
			false,
		);
		expect(
			chartObservationTarget({ ...day, candidate_object: hit, next_trading_date: "2026-12-29" }, "2026-12-25").ready,
		).toBe(false);
		expect(chartObservationTarget({ ...weekend, candidate_object: hit }, "2026-12-25").ready).toBe(true);
		expect(chartObservation(day, "2026-12-24", { forming: true })).toContain("盘中");
		expect(chartObservation(day, null, { dailyState: "error" })).not.toContain("待 12-25 日线发布");
	});
	it("uses the saved run phase and its own basis even before the next open", () => {
		expect(chartObservation({ ...weekend, candidate_object: hit }, "2026-12-25")).toContain("12-25 盘后候选已确认");
		expect(
			chartObservation({ ...day, candidate_object: { ...hit, screening_phase: "PRE_OPEN" } }, "2026-12-25"),
		).toContain("未见 12-25 盘后确认");
		expect(chartObservation(day, "2026-12-24")).toContain("待 12-25 日线发布");
		expect(
			chartObservation({ ...day, clock: { ...day.clock, phase: "PRE_OPEN" } }, "2026-12-24", { forming: true }),
		).toContain("盘中");
		expect(chartObservation(day, null, { halted: true })).toContain("停牌");
	});
});
