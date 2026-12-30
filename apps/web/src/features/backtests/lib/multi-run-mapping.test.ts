import { describe, expect, it } from "vitest";
import { MAX_COMPARE_RUNS } from "@/lib/recent-research";
import type { BacktestReport, BacktestRun } from "../types";
import { legacyBacktestUsage } from "../types";
import {
	buildPinnedDaySecurityComparison,
	computeIntervalComparison,
	formatNavPointDiff,
	formatSignedPct4,
	formatSignedPp,
	hasPinnedFeeEvidence,
	metricsRows,
	multiRunSeries,
	runColor,
	runLineStyle,
	variantMinusBaselinePointSeries,
} from "./multi-run-mapping";

function run(runId: string): BacktestRun {
	return {
		runId,
		strategyId: "seed_etf_industry_rotation",
		strategyVersion: "4",
		mode: "backtest",
		status: "completed",
		startedAt: "2026-08-28T09:00:00Z",
		completedAt: "2026-08-28T09:14:00Z",
		errorMessage: "",
		parentRunId: "",
		benchmarkReturn: null,
		progressPct: 100,
		currentStep: "completed",
		completedDays: 244,
		totalDays: 244,
	};
}

const report = (runId: string): BacktestReport => ({
	runId,
	periodStart: "2025-01-02",
	periodEnd: "2025-12-31",
	initialCash: 1_000_000,
	finalNav: 1_182_000,
	yearlyPerformance: null,
	yearlyDroppedRows: 0,
	rebalanceFreq: "weekly",
	engineVersion: "0.2.0",
	alphaStats: {
		annualizedReturn: 18.2,
		annualizedVolatility: 12.4,
		sharpeRatio: 1.47,
		sortinoRatio: 2.1,
		maxDrawdown: -12.5,
		maxDrawdownDurationDays: 48,
		calmarRatio: 1.46,
		informationRatio: null,
		trackingError: null,
		beta: null,
		alphaAnnualized: null,
		totalTurnover: 9.8,
		avgTurnoverPerRebalance: 0.4,
		totalFees: 5400,
		netReturnAfterCost: 17.1,
		costDrag: 1.1,
	},
	tradeStats: null,
	usageContext: legacyBacktestUsage,
	strategyPromotion: null,
	pitPolicy: null,
});

describe("multi-run-mapping", () => {
	it("colors runs by the 8-slot sequential palette and caps selection", () => {
		expect(runColor(0)).toBe("var(--chart-run-1)");
		expect(runColor(7)).toBe("var(--chart-run-8)");
		expect(MAX_COMPARE_RUNS).toBe(8);
	});

	it("normalizes each run nav to its own first point and keeps empty navs honest", () => {
		const series = multiRunSeries([
			{
				runId: "r1",
				nav: [
					{ tradeDate: "2026-01-05", nav: 2 },
					{ tradeDate: "2026-01-06", nav: 3 },
				],
			},
			{ runId: "r2", nav: [] },
		]);
		expect(series[0]?.bars.map((bar) => bar.close)).toEqual([1, 1.5]);
		expect(series[0]?.color).toBe("var(--chart-run-1)");
		// nav₀ 为 0 的序列同样映射为空（不虚构归一基准）
		expect(multiRunSeries([{ runId: "r3", nav: [{ tradeDate: "2026-01-05", nav: 0 }] }])[0]?.bars).toEqual([]);
		// 空 nav 保留序列位（图例可见、图上无曲线）
		expect(series[1]?.bars).toEqual([]);
		expect(series[1]?.id).toBe("r2");
	});

	it("keeps palette slots explicit and builds the union only from the passed set", () => {
		const day = (iso: string) => Date.parse(`${iso}T00:00:00Z`) / 1000;
		// 过滤后的可见集：仅 run-b（原勾选序 slot 1）；其自身日期不因缺席的 run-a 产生断口
		const series = multiRunSeries([
			{
				runId: "b",
				slot: 1,
				nav: [
					{ tradeDate: "2026-01-06", nav: 5 },
					{ tradeDate: "2026-01-07", nav: 6 },
				],
			},
		]);
		expect(series[0]?.color).toBe("var(--chart-run-2)");
		expect(series[0]?.bars.map((bar) => [bar.time, bar.close])).toEqual([
			[day("2026-01-06"), 1],
			[day("2026-01-07"), 1.2],
		]);
	});

	it("inserts whitespace gaps on the union timeline without extending a run's own range", () => {
		const day = (iso: string) => Date.parse(`${iso}T00:00:00Z`) / 1000;
		const series = multiRunSeries([
			{
				runId: "a",
				// 自身缺 01-06：被另一 run 覆盖 → 内部补 null 断口，不视觉插值
				nav: [
					{ tradeDate: "2026-01-05", nav: 1 },
					{ tradeDate: "2026-01-07", nav: 2 },
				],
			},
			{
				runId: "b",
				// 晚开始的 run：并集里的 01-05 不外延为前导 null
				nav: [
					{ tradeDate: "2026-01-06", nav: 5 },
					{ tradeDate: "2026-01-07", nav: 6 },
				],
			},
		]);
		expect(series[0]?.bars.map((bar) => [bar.time, bar.close])).toEqual([
			[day("2026-01-05"), 1],
			[day("2026-01-06"), null],
			[day("2026-01-07"), 2],
		]);
		expect(series[1]?.bars.map((bar) => bar.time)).toEqual([day("2026-01-06"), day("2026-01-07")]);
	});

	it("builds metrics rows from published reports and distinguishes pending/failed/unpublished", () => {
		const rows = metricsRows(
			[run("r1"), run("r2"), run("r3"), run("r4")],
			new Map([
				["r1", { report: report("r1"), pending: false, failed: false }],
				["r2", { report: undefined, pending: true, failed: false }],
				["r3", { report: undefined, pending: false, failed: true }],
				["r4", { report: undefined, pending: false, failed: false }],
			]),
		);
		expect(rows[0]).toMatchObject({
			runId: "r1",
			period: "2025-01-02 → 2025-12-31",
			annualizedReturn: "18.20%",
			maxDrawdown: "-12.50%",
			sharpe: "1.47",
			reportPublished: true,
		});
		// 查询未定/失败是「未知」：不提前标「未发布」（404 落定才是）
		expect(rows[1]).toMatchObject({ runId: "r2", annualizedReturn: "读取中…", reportPublished: false });
		expect(rows[2]).toMatchObject({ runId: "r3", annualizedReturn: "读取失败", reportPublished: false });
		expect(rows[3]).toMatchObject({ runId: "r4", annualizedReturn: "未发布", reportPublished: false });
		// 缓存 report + 重取失败：failed 优先，不把 stale 缓存当已发布（与 fetch-error alert 一致）
		const staleRows = metricsRows(
			[run("r5")],
			new Map([["r5", { report: report("r5"), pending: false, failed: true }]]),
		);
		expect(staleRows[0]).toMatchObject({ runId: "r5", annualizedReturn: "读取失败", reportPublished: false });
	});

	it("locks lineStyle by slot, rebases to 100, and computes exact 12-03 −0.2142 pp interval diff", () => {
		expect(runLineStyle(0)).toBe("solid");
		expect(runLineStyle(1)).toBe("dashed");
		expect(runLineStyle(2)).toBe("dotted");
		expect(runLineStyle(3)).toBe("solid");

		const baseNav = [
			{ tradeDate: "2024-10-08", nav: 1000000 },
			{ tradeDate: "2024-11-15", nav: 994298 },
		];
		const varNav = [
			{ tradeDate: "2024-10-08", nav: 1000000 },
			{ tradeDate: "2024-11-15", nav: 992156 },
		];

		const rebased = multiRunSeries(
			[
				{ runId: "base", slot: 0, nav: baseNav },
				{ runId: "var", slot: 1, nav: varNav },
			],
			{ base100: true, rebaseDate: "2024-10-08" },
		);
		expect(rebased[0]?.lineStyle).toBe("solid");
		expect(rebased[1]?.lineStyle).toBe("dashed");
		expect(rebased[0]?.bars[0]?.close).toBeCloseTo(100, 6);

		const spread = variantMinusBaselinePointSeries(baseNav, varNav, "2024-10-08");
		expect(spread[1]?.close).toBeCloseTo(-0.2142, 4);

		const interval = computeIntervalComparison(baseNav, varNav, "2024-10-08", "2024-11-15");
		expect(interval.baselineReturnPct).toBeCloseTo(-0.5702, 4);
		expect(interval.variantReturnPct).toBeCloseTo(-0.7844, 4);
		expect(interval.diffPp).toBeCloseTo(-0.2142, 4);
		expect(formatSignedPp(interval.diffPp!)).toBe("−0.2142 pp");

		const missing = computeIntervalComparison(baseNav, [], "2024-10-08", "2024-11-15");
		expect(missing.diffPp).toBeNull();
		expect(missing.missingReason).toContain("变体在所选区间内缺端点");
	});

	it("keeps proportional NAVs flat without hiding small spreads or changing their direction", () => {
		const series = (nav: number) => [
			{ tradeDate: "2026-04-13", nav: 100 },
			{ tradeDate: "2026-04-21", nav },
		];
		const base = series(100.41997605268409);
		const matched = series(100.41997605268412);
		const changed = series(100.41997605278412);
		expect(variantMinusBaselinePointSeries(base, matched).map((row) => row.close)).toEqual([0, 0]);
		expect(variantMinusBaselinePointSeries(matched, base)[1]?.close).toBe(0);
		expect(computeIntervalComparison(base, matched, "2026-04-13", "2026-04-21").navPointDiff).toBe(0);
		const interval = (left: typeof base, right: typeof base) =>
			computeIntervalComparison(left, right, "2026-04-13", "2026-04-21");
		expect(interval(base, matched).diffPp).toBe(0);
		expect(interval(matched, base).diffPp).toBe(0);
		expect(interval(base, changed).diffPp).toBeGreaterThan(0);
		expect(interval(changed, base).diffPp).toBeLessThan(0);
		const a = series(100.008);
		const b = series(100.00800000000008);
		expect(interval(a, b).navPointDiff).toBe(variantMinusBaselinePointSeries(a, b)[1]?.close);
		expect(variantMinusBaselinePointSeries(base, changed)[1]?.close).toBeGreaterThan(0);
		expect(variantMinusBaselinePointSeries(changed, base)[1]?.close).toBeLessThan(0);
	});

	describe("hasPinnedFeeEvidence", () => {
		const closedTrade = {
			tradeDate: "2024-11-09",
			instrumentId: 1,
			direction: "sell",
			entryDate: "2024-11-08",
			exitDate: "2024-11-09",
			entryPrice: 10,
			exitPrice: 11,
			quantity: 100,
			pnl: 100,
		};
		const freeFill = { ...closedTrade, commission: 0, stampDuty: 0, transferFee: 0, totalFee: 0 };

		it("shows both source codes if distinct directions have the same display name", () => {
			const [row] = buildPinnedDaySecurityComparison({
				pinnedDate: freeFill.tradeDate,
				baselineTrades: [{ ...freeFill, direction: "BUY" }],
				variantTrades: [{ ...freeFill, direction: "buy" }],
			});
			expect(row).toMatchObject({ hasDifference: true, diffSummary: "方向 买入（BUY）→买入（buy）" });
		});

		it("compares a mixed day by direction regardless of page order", () => {
			const trades = [
				{ ...freeFill, direction: "buy" },
				{ ...freeFill, quantity: 200 },
			];
			const [row] = buildPinnedDaySecurityComparison({
				pinnedDate: freeFill.tradeDate,
				baselineTrades: trades,
				variantTrades: trades.toReversed(),
			});
			expect(row).toMatchObject({ hasDifference: false, diffSummary: "两侧一致" });
		});

		it("distinguishes opposite net fills even with the same directions, count, gross quantity and fees", () => {
			const buy = { ...freeFill, direction: "buy" };
			const [row] = buildPinnedDaySecurityComparison({
				pinnedDate: freeFill.tradeDate,
				baselineTrades: [buy, { ...freeFill, quantity: 200 }],
				variantTrades: [{ ...buy, quantity: 200 }, freeFill],
			});
			expect(row?.hasDifference).toBe(true);
			expect(row?.diffSummary).toMatch(/买入.*100 股.*卖出.*200 股→买入.*200 股.*卖出.*100 股/);
		});

		it("keeps identical fees equal when the same fills arrive in reverse order", () => {
			const trades = [...Array<number>(10).fill(5.35), 35.1].map((amount) => ({
				...freeFill,
				commission: amount,
				totalFee: amount,
			}));
			const [row] = buildPinnedDaySecurityComparison({
				pinnedDate: freeFill.tradeDate,
				baselineTrades: trades,
				variantTrades: trades.toReversed(),
			});
			expect(row).toMatchObject({
				hasDifference: false,
				diffSummary: "两侧一致",
				feeDiff: 0,
				baseline: { billedFee: 88.6, commission: 88.6 },
				variant: { billedFee: 88.6, commission: 88.6 },
			});
		});

		it.each([
			[[5.02, 32.02], [5.01, 32.04], 0.01],
			[[5.01, 32.04], [5.02, 32.02], -0.01],
			[[5.04, 8.04], [5.03, 8.05], 0],
			[[5.03, 8.05], [5.04, 8.04], 0],
		] as const)("keeps cent boundaries for multiple fills %j → %j", (baseline, variant, expected) => {
			const fills = (amounts: readonly number[]) =>
				amounts.map((amount) => ({
					...freeFill,
					commission: amount,
					totalFee: amount,
				}));
			const [row] = buildPinnedDaySecurityComparison({
				pinnedDate: freeFill.tradeDate,
				baselineTrades: fills(baseline),
				variantTrades: fills(variant),
			});
			expect(row?.feeDiff).toBe(expected);
		});

		it.each([
			[32, 32.01, "费用 +0.01 元"],
			[32.01, 32, "费用 −0.01 元"],
			[24.32, 24.33, "费用 +0.01 元"],
			[1000.01, 1000, "费用 −0.01 元"],
			[32, 32.009999, "费用 增加不足 0.01 元"],
			[32.009999, 32, "费用 减少不足 0.01 元"],
			[32, 32.0101, "费用 +0.0101 元"],
			[0.5849, 0.5851, "费用 增加不足 0.01 元"],
			[0.5851, 0.5849, "费用 减少不足 0.01 元"],
			[0, 0.005, "费用 增加不足 0.01 元"],
			[0.005, 0, "费用 减少不足 0.01 元"],
			[0, 0, "两侧一致"],
			[0.1 + 0.2, 0.3, "两侧一致"],
		] as const)("distinguishes sub-cent fees %s → %s from equal bills", (base, variant, expected) => {
			const [row] = buildPinnedDaySecurityComparison({
				pinnedDate: freeFill.tradeDate,
				baselineTrades: [{ ...freeFill, transferFee: base, totalFee: base }],
				variantTrades: [{ ...freeFill, transferFee: variant, totalFee: variant }],
			});
			expect(row?.diffSummary).toBe(expected);
		});

		it("distinguishes a confirmed empty bill from an empty legacy trade log", () => {
			expect(hasPinnedFeeEvidence([], null)).toBe(false);
			expect(
				hasPinnedFeeEvidence([], {
					currency: "CNY",
					policy: "policy",
					rulesObservedAt: "2024-11-09",
					sourceRef: "report",
					finalCash: 100,
					fills: [],
				}),
			).toBe(true);
		});

		it("requires actual fees for every trade when there is no bill, preserving explicit zeros", () => {
			expect(hasPinnedFeeEvidence([closedTrade], null)).toBe(false);
			expect(hasPinnedFeeEvidence([freeFill, { ...freeFill, commission: 5, totalFee: 5 }], null)).toBe(true);
			expect(hasPinnedFeeEvidence([freeFill, { ...closedTrade, slippage: 1 }], null)).toBe(false);
			expect(hasPinnedFeeEvidence([{ ...freeFill, totalFee: Number.NaN }], null)).toBe(false);
		});

		it.each(["commission", "stampDuty", "transferFee", "totalFee"])("rejects a missing %s", (key) => {
			expect(hasPinnedFeeEvidence([freeFill, { ...freeFill, [key]: null }], null)).toBe(false);
		});
	});

	it("orders pinned-day security diffs first and computes +5.00 CNY billed fee delta", () => {
		const rows = buildPinnedDaySecurityComparison({
			pinnedDate: "2024-11-09",
			baselineTrades: [
				{
					tradeDate: "2024-11-09",
					instrumentId: 1,
					symbol: "000001.SZ",
					direction: "buy",
					entryDate: "2024-11-09",
					exitDate: "2024-11-09",
					entryPrice: 10,
					exitPrice: 10,
					quantity: 1000,
					pnl: 0,
					commission: 5,
					stampDuty: 0,
					transferFee: 0.06,
					slippage: 2,
					totalFee: 5.06,
				},
				{
					tradeDate: "2024-11-09",
					instrumentId: 2,
					symbol: "000002.SZ",
					direction: "sell",
					entryDate: "2024-11-01",
					exitDate: "2024-11-09",
					entryPrice: 20,
					exitPrice: 21,
					quantity: 1000,
					pnl: 1000,
					commission: 10,
					stampDuty: 20,
					transferFee: 0,
					slippage: 3,
					totalFee: 30.0,
				},
			],
			variantTrades: [
				{
					tradeDate: "2024-11-09",
					instrumentId: 1,
					symbol: "000001.SZ",
					direction: "buy",
					entryDate: "2024-11-09",
					exitDate: "2024-11-09",
					entryPrice: 10,
					exitPrice: 10,
					quantity: 1000,
					pnl: 0,
					commission: 5,
					stampDuty: 0,
					transferFee: 0.06,
					slippage: 2,
					totalFee: 5.06,
				},
				{
					tradeDate: "2024-11-09",
					instrumentId: 2,
					symbol: "000002.SZ",
					direction: "sell",
					entryDate: "2024-11-01",
					exitDate: "2024-11-09",
					entryPrice: 20,
					exitPrice: 21,
					quantity: 1000,
					pnl: 1000,
					commission: 10,
					stampDuty: 20,
					transferFee: 0,
					slippage: 3,
					totalFee: 30.0,
				},
				{
					tradeDate: "2024-11-09",
					instrumentId: 3,
					symbol: "600519.SH",
					direction: "buy",
					entryDate: "2024-11-09",
					exitDate: "2024-11-09",
					entryPrice: 1500,
					exitPrice: 1500,
					quantity: 100,
					pnl: 0,
					commission: 5.0,
					stampDuty: 0,
					transferFee: 0,
					slippage: 1.5,
					totalFee: 5.0,
				},
			],
		});
		expect(rows).toHaveLength(3);
		expect(rows[0]?.symbol).toBe("600519.SH");
		expect(rows[0]?.hasDifference).toBe(true);
		expect(rows[0]?.feeDiff).toBeCloseTo(5.0, 2);
		expect(rows[0]?.countDiff).toBe(1);
		const totalBaseFee = rows.reduce((s, r) => s + r.baseline.billedFee, 0);
		const totalVarFee = rows.reduce((s, r) => s + r.variant.billedFee, 0);
		expect(totalBaseFee).toBeCloseTo(35.06, 2);
		expect(totalVarFee).toBeCloseTo(40.06, 2);
		expect(totalVarFee - totalBaseFee).toBeCloseTo(5.0, 2);
	});

	it("handles missing endpoints, zero anchors, formatting signs, and empty pinned trades", () => {
		const nav = [
			{ tradeDate: "2024-10-08", nav: 100 },
			{ tradeDate: "2024-11-15", nav: 105 },
		];
		expect(computeIntervalComparison([], nav, "2024-10-08", "2024-11-15").missingReason).toContain("基线");
		expect(computeIntervalComparison(nav, nav, "", "").missingReason).toContain("起止日期");
		expect(
			computeIntervalComparison(
				[
					{ tradeDate: "2024-10-08", nav: 0 },
					{ tradeDate: "2024-11-15", nav: 10 },
				],
				nav,
				"2024-10-08",
				"2024-11-15",
			).diffPp,
		).toBeNull();
		expect(variantMinusBaselinePointSeries([], nav, "2024-10-08")).toEqual([]);
		expect(formatSignedPct4(1.23456)).toBe("+1.2346%");
		expect(formatSignedPct4(-0.5)).toBe("−0.5000%");
		expect(formatSignedPct4(0)).toBe("0.0000%");
		expect(formatSignedPp(0.25)).toBe("+0.2500 pp");
		expect(formatSignedPp(0)).toBe("0.0000 pp");
		expect(formatSignedPp(-1e-10)).toBe("减少不足 0.0001 pp");
		expect(formatSignedPp(1e-10)).toBe("增加不足 0.0001 pp");
		expect(formatNavPointDiff(-0.001)).toBe("减少不足 0.01 点");
		expect(formatSignedPct4(0.00001)).toBe("增加不足 0.0001%");
		expect(formatNavPointDiff(1.5)).toBe("+1.50 点");
		expect(formatNavPointDiff(-0.25)).toBe("−0.25 点");
		expect(formatNavPointDiff(0)).toBe("0.00 点");
		expect(
			buildPinnedDaySecurityComparison({
				pinnedDate: "2024-11-09",
				baselineTrades: [],
				variantTrades: [],
			}),
		).toEqual([]);

		const feeSchedule = {
			instrumentId: 10,
			asOfDate: "2024-01-01",
			commissionRate: 0.0003,
			minCommission: 5,
			stampDutyRate: 0.001,
			transferFeeRate: 0.00001,
			transferFeePerShare: 0,
		};
		const withStatement = buildPinnedDaySecurityComparison({
			pinnedDate: "2024-11-09",
			baselineTrades: [],
			variantTrades: [],
			baselineFeeStatement: {
				currency: "CNY",
				policy: "policy",
				rulesObservedAt: "2024-11-09",
				sourceRef: "ref",
				finalCash: 100,
				fills: [
					{
						fillId: "f1",
						orderId: "o1",
						instrumentId: 10,
						symbol: "600519.SH",
						tradeDate: "2024-11-09",
						direction: "buy",
						quantity: 100,
						price: 1500,
						commission: 5,
						stampDuty: 0,
						transferFee: 0.1,
						totalFee: 5.1,
						schedule: feeSchedule,
					},
				],
			},
			variantFeeStatement: {
				currency: "CNY",
				policy: "policy",
				rulesObservedAt: "2024-11-09",
				sourceRef: "ref",
				finalCash: 90,
				fills: [
					{
						fillId: "f2",
						orderId: "o2",
						instrumentId: 10,
						symbol: "600519.SH",
						tradeDate: "2024-11-09",
						direction: "buy",
						quantity: 100,
						price: 1500,
						commission: 10,
						stampDuty: 0,
						transferFee: 0.1,
						totalFee: 10.1,
						schedule: feeSchedule,
					},
				],
			},
		});
		expect(withStatement).toHaveLength(1);
		expect(withStatement[0]?.feeDiff).toBeCloseTo(5.0, 2);
	});

	it("refuses mismatched interval endpoints and anchors base100 runs to earliest common date", () => {
		const baseNav = [
			{ tradeDate: "2024-10-08", nav: 100 },
			{ tradeDate: "2024-10-09", nav: 102 },
			{ tradeDate: "2024-10-10", nav: 105 },
		];
		for (const broken of [
			baseNav.slice(1),
			[...baseNav, ...baseNav.slice(-1)],
			baseNav.filter((r) => r.tradeDate !== "2024-10-09"),
			baseNav.map((r) => (r.tradeDate === "2024-10-09" ? { ...r, nav: 0 } : r)),
		]) {
			expect(computeIntervalComparison(baseNav, broken, "2024-10-08", "2024-10-10").diffPp).toBeNull();
			expect(variantMinusBaselinePointSeries(baseNav, broken, "2024-10-08")).toEqual([]);
		}
		expect(computeIntervalComparison(baseNav, baseNav, "2024-10-07", "2024-10-10").diffPp).toBeNull();
		const earlyEndedVar = [
			{ tradeDate: "2024-10-08", nav: 100 },
			{ tradeDate: "2024-10-09", nav: 101 },
		];
		const mismatched = computeIntervalComparison(baseNav, earlyEndedVar, "2024-10-08", "2024-10-10");
		expect(mismatched.diffPp).toBeNull();
		expect(mismatched.missingReason).toContain("未对齐");

		// Staggered start dates with base100:true rebase both runs to earliest common date (2024-10-09)
		const lateVar = [
			{ tradeDate: "2024-10-09", nav: 50 },
			{ tradeDate: "2024-10-10", nav: 55 },
		];
		const rebased = multiRunSeries(
			[
				{ runId: "base", slot: 0, nav: baseNav },
				{ runId: "var", slot: 1, nav: lateVar },
			],
			{ base100: true },
		);
		const oct09Unix = Date.parse("2024-10-09T00:00:00Z") / 1000;
		const baseAtCommon = rebased[0]?.bars.find((b) => b.time === oct09Unix)?.close;
		const varAtCommon = rebased[1]?.bars.find((b) => b.time === oct09Unix)?.close;
		expect(baseAtCommon).toBeCloseTo(100, 6);
		expect(varAtCommon).toBeCloseTo(100, 6);
	});
});
