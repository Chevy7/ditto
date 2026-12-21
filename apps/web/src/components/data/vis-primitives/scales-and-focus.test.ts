import { describe, expect, it } from "vitest";
import { resolveRovingChartIndex } from "./roving-focus";
import {
	buildAreaPath,
	buildLinePath,
	computeHistogramBins,
	computeZeroAlignedExtent,
	createBandScale,
	createLinearScale,
} from "./scales";

describe("vis-primitives scales & roving focus", () => {
	it("computes linear and band scales accurately", () => {
		const lin = createLinearScale({ domain: [0, 100], range: [0, 200], clamp: true });
		expect(lin(50)).toBe(100);
		expect(lin(150)).toBe(200);

		const band = createBandScale(["A", "B"], [0, 100], 0.2);
		expect(band("A")).toBeTypeOf("number");
		expect(band.bandwidth()).toBeGreaterThan(0);
	});

	it("handles zero-aligned, symmetric, empty, and degenerate numeric extents", () => {
		expect(computeZeroAlignedExtent([])).toEqual([-1, 1]);
		expect(computeZeroAlignedExtent([5, 5], { includeZero: false })).toEqual([4, 6]);
		const [symLo, symHi] = computeZeroAlignedExtent([-2, 5], { symmetric: true, padRatio: 0 });
		expect(symLo).toBe(-5);
		expect(symHi).toBe(5);
		const [posLo, posHi] = computeZeroAlignedExtent([2, 10], { includeZero: true, padRatio: 0.1 });
		expect(posLo).toBe(0);
		expect(posHi).toBeGreaterThan(10);
	});

	it("bins histograms and builds line/area SVG paths", () => {
		expect(computeHistogramBins([])).toEqual([]);
		const singleBins = computeHistogramBins([0.05, 0.05], 4);
		expect(singleBins.length).toBeGreaterThan(0);
		const multiBins = computeHistogramBins([-0.03, -0.01, 0.0, 0.02, 0.04], 5);
		expect(multiBins.reduce((sum, b) => sum + b.count, 0)).toBe(5);

		const pts = [
			{ x: 0, y: 10 },
			{ x: 50, y: 20 },
			{ x: 100, y: 5 },
		];
		expect(
			buildLinePath(
				pts,
				(d) => d.x,
				(d) => d.y,
				(d) => d.y > 0,
			),
		).toContain("M0,10");
		expect(
			buildAreaPath(
				pts,
				(d) => d.x,
				30,
				(d) => d.y,
			),
		).toContain("L100,30");
		expect(
			buildAreaPath(
				pts,
				(d) => d.x,
				(d) => d.y + 5,
				(d) => d.y,
			),
		).toContain("M0,10");
	});

	it("resolves roving chart focus indices for arrow, home, end, and unknown keys", () => {
		expect(resolveRovingChartIndex(0, "ArrowRight", 0)).toBeNull();
		expect(resolveRovingChartIndex(-1, "ArrowRight", 5)).toBe(0);
		expect(resolveRovingChartIndex(2, "ArrowDown", 5)).toBe(3);
		expect(resolveRovingChartIndex(-1, "ArrowLeft", 5)).toBe(4);
		expect(resolveRovingChartIndex(2, "ArrowUp", 5)).toBe(1);
		expect(resolveRovingChartIndex(3, "Home", 5)).toBe(0);
		expect(resolveRovingChartIndex(1, "End", 5)).toBe(4);
		expect(resolveRovingChartIndex(1, "Enter", 5)).toBeNull();
	});
});
