import { describe, expect, it } from "vitest";
import { alignedBenchmarkPoints, drawdownBands, drawdownPoints, normalizedNavPoints } from "./nav-chart-mapping";
import { benchmarkPath, reportPath } from "./report-evidence";

const days = ["2026-06-03", "2026-06-04", "2026-06-05"];
const nav = days.map((tradeDate, i) => ({ tradeDate, nav: [90, 89, 105][i] ?? 0 }));
const basis = {
	initialCash: 100,
	finalNav: 105,
	currency: "CNY",
	reportedDrawdownPct: -11,
	plannedSessions: days,
	periodStart: days[0],
	periodEnd: days[2],
};
const bench = { dates: days, navs: [1, 1.04, 1.092], benchmarkReturn: 9.2 };
describe("auditable account NAV and frozen benchmark", () => {
	it("includes initial cash in underwater returns but rebases the overlay at the first close", () => {
		const replay = reportPath(nav, basis);
		expect(replay.status).toBe("matched");
		expect(replay.peakDay).toBe("初始资金");
		expect(replay.troughDay).toBe(days[1]);
		expect(replay.deepestPct).toBeCloseTo(-11);
		const bars = normalizedNavPoints(nav);
		expect(bars[0]?.close).toBe(1);
		expect(drawdownPoints(bars, replay.initialPeak)[0]?.close).toBeCloseTo(-0.1);
		expect(drawdownBands(bars, replay.initialPeak)[0]?.from).toEqual(bars[0]?.time);
		expect(reportPath(nav, { ...basis, reportedDrawdownPct: 11 }).status).toBe("conflict");
		expect(reportPath(nav, { ...basis, reportedDrawdownPct: -6.8 }).status).toBe("conflict");
		expect(reportPath(nav, { ...basis, reportedDrawdownPct: null }).status).toBe("unverified");
		expect(reportPath(nav, { ...basis, plannedSessions: null }).status).toBe("unverified");
		expect(reportPath(nav, { ...basis, currency: null }).status).toBe("unverified");
		expect(reportPath(nav, { ...basis, periodStart: "2026-06-01" }).status).toBe("partial");
		expect(reportPath(nav, { ...basis, finalNav: 1050000 }).status).toBe("different");
		expect(
			reportPath(
				[
					{ tradeDate: "2026-06-03", nav: 90 },
					{ tradeDate: "2026-06-05", nav: 105 },
				],
				basis,
			).status,
		).toBe("partial");
	});
	it("keeps zero separate from no usable dates and never accepts invalid or duplicated observations", () => {
		expect(reportPath([], basis).deepestPct).toBeNull();
		const flat = nav.map((p) => ({ ...p, nav: 100 }));
		expect(reportPath(flat, { ...basis, finalNav: 100, reportedDrawdownPct: 0 }).deepestPct).toBe(0);
		for (const rows of [
			[...nav, ...nav],
			nav.slice().reverse(),
			nav.map((p) => ({ ...p, tradeDate: "2026-02-31" })),
			...[0, -2, NaN, Infinity].map((value) => nav.map((p, i) => (i === 0 ? { ...p, nav: value } : p))),
		]) {
			expect(normalizedNavPoints(rows)).toEqual([]);
			expect(reportPath(rows, basis).deepestPct).toBeNull();
		}
	});
	it("refuses to infer a return or an excess series from a summary, a gap or a different period", () => {
		const bars = normalizedNavPoints(nav);
		expect(benchmarkPath(nav, bench, [...days, "2026-06-08"])).toMatchObject({ status: "partial", periodPct: null });
		expect(benchmarkPath(nav, bench, days).status).toBe("matched");
		expect(benchmarkPath(nav, bench).periodPct).toBeCloseTo(9.2);
		expect(benchmarkPath(nav, { ...bench, benchmarkReturn: 0 }).status).toBe("conflict");
		expect(benchmarkPath(nav, { ...bench, navs: [1, 1, 1], benchmarkReturn: 0 }).periodPct).toBe(0);
		expect(benchmarkPath(nav, { ...bench, dates: [], navs: [] }).periodPct).toBeNull();
		expect(benchmarkPath(nav, { ...bench, dates: days.slice(0, 2), navs: [1, 1.04] }).status).toBe("partial");
		expect(
			benchmarkPath(nav, { ...bench, dates: ["2026-06-03", "2026-06-05"], navs: [1, 1.092] }).periodPct,
		).toBeNull();
		for (const invalid of [
			{ ...bench, dates: [...days, "2026-06-05"] },
			{ ...bench, dates: ["2026-06-03", "2026-06-03", "2026-06-05"] },
			{ ...bench, navs: [0, 1, 1] },
			{ ...bench, navs: [1, NaN, 2] },
		]) {
			expect(benchmarkPath(nav, invalid).status).toBe("invalid");
			expect(alignedBenchmarkPoints(bars, invalid)).toEqual([]);
		}
	});
});
