import { beforeEach, describe, expect, it } from "vitest";
import {
	computeIntradaySessionSeamTimes,
	computeLimitProximityLines,
	computePinnedAnchorDelta,
	readPersistedDrawings,
	snapTrialPrice,
	writePersistedDrawings,
} from "./quant-canvas-primitives";

describe("quant-canvas-primitives (ChartCockpit 5.3+ quantitative canvas primitives)", () => {
	beforeEach(() => {
		window.localStorage.clear();
	});

	it("persists and restores chart drawings per instrument key and clears cleanly", () => {
		const key = "ditto.chart-drawings.v1.600519";
		expect(readPersistedDrawings(key)).toEqual([]);
		writePersistedDrawings(key, [
			{ id: "h-1", kind: "horizontal", price: 1750.5, label: "阻力" },
			{ id: "t-1", kind: "trendline", startTime: 1000, startPrice: 1700, endTime: 2000, endPrice: 1780 },
		]);
		expect(readPersistedDrawings(key)).toHaveLength(2);
		writePersistedDrawings(key, []);
		expect(window.localStorage.getItem(key)).toBeNull();
		expect(readPersistedDrawings(key)).toEqual([]);
	});

	it("snaps draggable trial prices cleanly to stock 0.01 and ETF 0.001 ticks", () => {
		expect(snapTrialPrice(60.124, 0.01)).toBe(60.12);
		expect(snapTrialPrice(60.126, 0.01)).toBe(60.13);
		expect(snapTrialPrice(4.1236, 0.001)).toBe(4.124);
	});

	it("detects A-share 09:30 day-open and 13:00 afternoon-reopen session seams", () => {
		const t = (iso: string) => Date.parse(iso) / 1000;
		const seams = computeIntradaySessionSeamTimes([
			{ time: t("2026-10-15T11:25:00+08:00"), close: 10, volume: 100 },
			{ time: t("2026-10-15T11:30:00+08:00"), close: 10.1, volume: 100 },
			{ time: t("2026-10-15T13:00:00+08:00"), close: 10.2, volume: 100 },
			{ time: t("2026-10-16T09:30:00+08:00"), close: 10.3, volume: 100 },
		]);
		expect(seams).toEqual([t("2026-10-15T13:00:00+08:00"), t("2026-10-16T09:30:00+08:00")]);
	});

	it("surfaces limit-up and limit-down lines only within 2.5% proximity", () => {
		const nearUp = computeLimitProximityLines({ lastClose: 10.85, prevClose: 10.0, limitRatio: 0.1 });
		expect(nearUp).toHaveLength(1);
		expect(nearUp[0]?.id).toBe("limit-up-ceiling");
		expect(nearUp[0]?.price).toBe(11.0);

		const midRange = computeLimitProximityLines({ lastClose: 10.2, prevClose: 10.0, limitRatio: 0.1 });
		expect(midRange).toEqual([]);

		const nearDown = computeLimitProximityLines({ lastClose: 9.15, prevClose: 10.0, limitRatio: 0.1 });
		expect(nearDown).toHaveLength(1);
		expect(nearDown[0]?.id).toBe("limit-down-floor");
		expect(nearDown[0]?.price).toBe(9.0);
	});

	it("computes pinned anchor interval Δ return and excess Δ vs benchmark", () => {
		const t1 = Date.parse("2026-10-10T00:00:00Z") / 1000;
		const t2 = Date.parse("2026-10-15T00:00:00Z") / 1000;
		const delta = computePinnedAnchorDelta({
			pinnedTime: t1,
			targetTime: t2,
			primarySeries: {
				id: "ohlc",
				bars: [
					{ time: t1, close: 100, volume: 1000 },
					{ time: t2, close: 112, volume: 1000 },
				],
			},
			comparisonSeries: {
				id: "hs300",
				label: "沪深300",
				bars: [
					{ time: t1, close: 4000, volume: 1000 },
					{ time: t2, close: 4160, volume: 1000 },
				],
			},
			timeVisible: false,
		});
		expect(delta).not.toBeNull();
		expect(delta?.primaryReturnPct).toBeCloseTo(12.0, 2);
		expect(delta?.excessReturnPct).toBeCloseTo(8.0, 2);
		expect(delta?.comparisonLabel).toBe("沪深300");
	});
});
