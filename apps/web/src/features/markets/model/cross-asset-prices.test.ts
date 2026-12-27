import { describe, expect, it } from "vitest";
import { compareAssetPrices, readAssetPrices } from "./cross-asset-prices";

const clock = { as_of_date: "2026-12-26", phase: "PRE_OPEN" } as const;
const quote = (obs_date: string, gold_close: number | null, nasdaq_close: number | null) => ({
	obs_date,
	gold_close,
	nasdaq_close,
});

describe("three-year cross-asset chart", () => {
	it("retains individual quotation dates without manufacturing a comparison or showing a future spot", () => {
		const prior = quote("2026-12-22", 2300, null);
		const last = quote("2026-12-24", null, 17050);
		const future = quote("2026-12-26", 5000, 9000);
		const result = readAssetPrices([quote("2022-01-01", 1, 1), prior, last, future], clock, 3);
		expect(result.relative).toBeNull();
		expect(result.gold).toEqual({ date: "2026-12-22", value: 2300 });
		expect(result.nasdaq).toEqual({ date: "2026-12-24", value: 17050 });

		const chart = readAssetPrices([quote("2026-12-21", 2000, 18000), prior, last], clock, 3);
		expect(chart.relative?.caption).toContain("黄金截至 2026-12-22");
		expect(chart.relative?.gold.at(-1)).toBeNull();
		expect(readAssetPrices([last, prior], clock, 3).gold).toBeNull();
		expect(readAssetPrices([last], null, 3).nasdaq).toBeNull();
	});

	it("does not suggest a comparison when the optional observation series was omitted", () => {
		expect(compareAssetPrices(undefined, clock, 3)).toBeNull();
	});

	it("clips before choosing a joint positive base, leaves missing days blank, and excludes opening-day quotes", () => {
		const points = [
			quote("2016-12-26", 999999, 1),
			quote("2023-12-25", 2, 1000000),
			quote("2023-12-26", null, 50),
			quote("2023-12-27", 100, 0),
			quote("2023-12-28", 100, 200),
			quote("2026-12-21", null, 195),
			quote("2026-12-22", NaN, null),
			quote("2026-12-24", 110, 180),
			quote("2026-12-26", 999999, 999999),
		];
		const result = compareAssetPrices(points, clock, 3);
		expect(result?.dates).toEqual(["2023-12-28", "2026-12-21", "2026-12-24"]);
		expect(result?.gold[0]).toBe(100);
		expect(result?.gold[1]).toBeNull();
		expect(result?.gold[2]).toBeCloseTo(110);
		expect(result?.nasdaq).toEqual([100, 97.5, 90]);
		expect(result?.caption).toContain("2023-12-28");
		expect(result?.caption).toContain("2026-12-24");
		expect(compareAssetPrices(points.slice(2), clock, 3)).toEqual(result);
		expect(compareAssetPrices(points, { ...clock, phase: "POST_CLOSE" }, 3)?.dates.at(-1)).toBe("2026-12-26");
	});

	it("limits the 2597 point ten-year input without mutating macro data", () => {
		const first = Date.parse("2016-12-26");
		const last = Date.parse("2026-12-24");
		const points = Array.from({ length: 2597 }, (_, i) =>
			quote(new Date(first + ((last - first) * i) / 2596).toISOString().slice(0, 10), i + 1, 10),
		);
		const before = structuredClone(points);
		const cropped = compareAssetPrices(points, clock, 3);
		expect(cropped?.dates).toEqual(points.filter((p) => p.obs_date >= "2023-12-26").map((p) => p.obs_date));
		expect(cropped?.dates.at(-1)).toBe("2026-12-24");
		expect(cropped?.gold[0]).toBe(100);
		expect(compareAssetPrices(points, clock, 10)?.dates).toHaveLength(2597);
		expect(points).toEqual(before);
	});
	it("clamps the leap-day start to February 28 in a non-leap year", () => {
		const points = [quote("2021-02-27", 1, 1), quote("2021-02-28", 100, 200), quote("2024-02-29", 110, 180)];
		expect(compareAssetPrices(points, { as_of_date: "2024-02-29", phase: "POST_CLOSE" }, 3)?.dates).toEqual([
			"2021-02-28",
			"2024-02-29",
		]);
	});
	it("shows a single joint base without inventing a trend, rejects disjoint samples and unknown cutoffs", () => {
		const a = quote("2026-12-21", 100, 200);
		const b = quote("2026-12-22", 110, 180);
		expect(compareAssetPrices([a], clock, 3)).toEqual({
			dates: ["2026-12-21"],
			gold: [100],
			nasdaq: [100],
			caption: "近 3 年 · 单点 · 基准日 2026-12-21 = 100 · 暂无趋势",
		});
		expect(compareAssetPrices([a, b], null, 3)).toBeNull();
		expect(compareAssetPrices([a, b], { ...clock, as_of_date: "2026-02-30" }, 3)).toBeNull();
		expect(compareAssetPrices([], clock, 3)).toBeNull();
		expect(
			compareAssetPrices(
				[
					{ ...a, gold_close: null },
					{ ...b, nasdaq_close: null },
				],
				clock,
				3,
			),
		).toBeNull();
		expect(compareAssetPrices([a, { ...b, nasdaq_close: null }], clock, 3)).toBeNull();
	});
});
