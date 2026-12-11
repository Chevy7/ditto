import { describe, expect, it } from "vitest";
import type { FactorEvaluationSeries } from "../api/factor-evaluation-runs";
import { decisionDayGroups, heatmapBucket, icSeries, monthlyIcRows, quantileSeries } from "./factor-series-mapping";

const RESPONSE: FactorEvaluationSeries = {
	nQuantiles: 5,
	rollingIrWindow: 20,
	grossForwardReturns: null,
	dates: ["2026-01-05", "2026-01-06", "2026-01-07"],
	ic: [0.1, null, -0.2],
	rollingIr: [null, null, 1.5],
	quantileNav: [
		{ quantile: 1, nav: [0.99, 0.98, 0.97] },
		{ quantile: 5, nav: [1.01, 1.02, 1.03] },
	],
	lsNav: [1.0, 1.01, 1.02],
	monthlyIc: [
		{ year: 2026, month: 1, meanIc: 0.05, days: 20 },
		{ year: 2026, month: 3, meanIc: -0.02, days: 22 },
		{ year: 2025, month: 12, meanIc: 0.0, days: 10 },
	],
};

describe("icSeries", () => {
	it("maps IC to the left axis and rolling IR to the right with gap semantics", () => {
		const specs = icSeries(RESPONSE);
		expect(specs.map((spec) => spec.id)).toEqual(["ic", "rolling_ir"]);
		expect(specs[0]).toMatchObject({ priceScaleId: "left" });
		expect(specs[1]).toMatchObject({ priceScaleId: "right" });
		// null（IC 缺失日 / IR warm-up）保留为断口
		expect(specs[0]?.bars.map((bar) => bar.close)).toEqual([0.1, null, -0.2]);
		expect(specs[1]?.bars.map((bar) => bar.close)).toEqual([null, null, 1.5]);
	});
});

describe("quantileSeries", () => {
	it("renders quantile tokens plus the LS spread line", () => {
		const specs = quantileSeries(RESPONSE);
		expect(specs.map((spec) => spec.id)).toEqual(["q_1", "q_5", "ls_spread"]);
		expect(specs[0]).toMatchObject({ color: "var(--chart-quantile-1)" });
		expect(specs[1]).toMatchObject({ color: "var(--chart-quantile-5)" });
		expect(specs[2]).toMatchObject({ color: "var(--chart-ls-spread)" });
	});
});

describe("monthlyIcRows", () => {
	it("builds year rows with a 12-month grid and null holes", () => {
		const rows = monthlyIcRows(RESPONSE);
		expect(rows.map((row) => row.year)).toEqual([2025, 2026]);
		const y2026 = rows[1]!;
		expect(y2026.cells).toHaveLength(12);
		expect(y2026.cells[0]).toMatchObject({ month: 1, meanIc: 0.05, days: 20 });
		expect(y2026.cells[1]?.meanIc).toBeNull();
		expect(y2026.cells[2]).toMatchObject({ month: 3, meanIc: -0.02 });
	});
});

describe("heatmapBucket", () => {
	it("buckets by statistical sign and magnitude with distinct zero and missing holes", () => {
		expect(heatmapBucket(null)).toBe("none");
		expect(heatmapBucket(0)).toBe("zero");
		expect(heatmapBucket(-0)).toBe("zero");
		expect(heatmapBucket(0.001)).toBe("pos-1");
		expect(heatmapBucket(-0.001)).toBe("neg-1");
		expect(heatmapBucket(0.05)).toBe("pos-3");
		expect(heatmapBucket(-0.05)).toBe("neg-3");
	});

	it("caps the magnitude bucket at level 5", () => {
		expect(heatmapBucket(0.4)).toBe("pos-5");
		expect(heatmapBucket(-0.9)).toBe("neg-5");
	});
});

describe("decisionDayGroups", () => {
	const grouped: FactorEvaluationSeries["grossForwardReturns"] = {
		labelEndDates: ["2026-01-12"],
		quantiles: [
			{ quantile: 1, returns: [0.01], sampleCounts: [4], expectedCounts: [5] },
			{ quantile: 5, returns: [0.05], sampleCounts: [5], expectedCounts: [5] },
		],
		spread: [0.04],
		instruments: ["A", "B"],
	};

	it("is true only when every group carries its decision-day members", () => {
		expect(decisionDayGroups(RESPONSE)).toBe(false);
		expect(decisionDayGroups({ ...RESPONSE, grossForwardReturns: grouped })).toBe(true);
		expect(
			decisionDayGroups({
				...RESPONSE,
				grossForwardReturns: { ...grouped, quantiles: [{ ...grouped.quantiles[0]!, expectedCounts: null }] },
			}),
		).toBe(false);
	});
});
