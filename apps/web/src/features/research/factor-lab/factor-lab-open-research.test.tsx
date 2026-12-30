import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useQueryClockStore } from "@/features/shell";
import * as factorLabApi from "../api/factor-lab";
import { FactorLabPage } from "./factor-lab-page";
import { RollingRidgeWeightsChart } from "./rolling-ridge-weights-chart";

const mockNavigate = vi.fn();

vi.mock("@tanstack/react-router", () => ({
	useNavigate: () => mockNavigate,
}));

vi.mock("@/components/chart", () => ({
	ChartCockpit: ({ chartId, ariaLabel }: { chartId: string; ariaLabel: string }) => (
		<section data-testid={`mock-chart-${chartId}`} aria-label={ariaLabel} />
	),
}));

vi.mock("../hooks/use-universes", () => ({
	useUniverses: () => ({ isLoading: false, isError: false, data: [] }),
	useUniverseMembers: () => ({ isLoading: false, isError: false, data: [] }),
	useUniverseCommands: () => ({
		create: { mutate: vi.fn(), isPending: false, isError: false, error: null },
		update: { isPending: false },
		remove: { isPending: false },
	}),
}));

vi.mock("../hooks/use-factor-catalog", () => ({
	useFactorCatalog: () => ({ isLoading: false, isError: false, data: [] }),
}));

function makeEvalResult(overrides: Partial<factorLabApi.FactorEvaluateResult> = {}): factorLabApi.FactorEvaluateResult {
	return {
		expression: "cs_rank(fin.roe_ttm)",
		dependencies: ["fin.roe_ttm"],
		lookback: 20,
		elapsedMs: 195,
		nDates: 488,
		avgCrossSection: 2800,
		latestDate: "2026-10-15",
		maskSummary: {
			totalRows: 30000,
			eligibleRows: 28000,
			excludedSt: 500,
			excludedSuspended: 400,
			excludedNewListing: 200,
			excludedOneWordLimit: 100,
			excludedBoard: 400,
			excludedLowAdv: 400,
			excludedUnlock: 0,
			excludedHolderReduce: 0,
			excludedEarningsLoss: 0,
		},
		meanRankIc: 0.045,
		icStd: 0.068,
		icIr: 0.66,
		icTStat: 3.5,
		icWinRate: 0.64,
		meanPearsonIc: 0.041,
		longOnlyTopAnnualReturn: 0.195,
		longOnlyExcessAnnual: 0.122,
		longOnlyNetExcessAnnual: 0.101,
		longOnlyExcessSharpe: 1.44,
		avgTopTurnover: 0.19,
		monotonicity: 0.93,
		dates: ["2026-10-14", "2026-10-15"],
		icSeries: [
			{ tradeDate: "2026-10-14", ic: 0.04, rollingIr: 0.62 },
			{ tradeDate: "2026-10-15", ic: 0.05, rollingIr: 0.66 },
		],
		monthlyIc: [{ year: 2026, month: 10, days: 10, meanIc: 0.045 }],
		annualIcMatrix: [
			{ year: 2024, meanIc: 0.039, icIr: 0.58, hitRate: 0.6, days: 242 },
			{ year: 2025, meanIc: 0.051, icIr: 0.74, hitRate: 0.67, days: 246 },
		],
		famaMacbeth: {
			meanSlope: 0.0036,
			nwTStat: 2.88,
			pValue: 0.004,
			periods: 488,
			nwLags: 5,
			rSquaredAvg: 0.025,
		},
		quantiles: [
			{ quantile: 1, annualReturn: -0.03, meanPeriodReturn: -0.001, avgCount: 560 },
			{ quantile: 5, annualReturn: 0.195, meanPeriodReturn: 0.004, avgCount: 560 },
		],
		quantileNav: { Q1: [1, 0.99], Q5: [1, 1.03] },
		longOnlyExcessNav: [1, 1.02],
		longOnlyNetExcessNav: [1, 1.015],
		holdingPeriod: 5,
		decayHorizons: [5],
		horizonDecay: [{ horizon: 5, meanIc: 0.045, icIr: 0.66, longOnlyExcessAnnual: 0.122 }],
		rankAutocorrelation: [{ lag: 1, autocorr: 0.9 }],
		regimeIc: [
			{ regime: "高ERP低估区", meanIc: 0.058, icIr: 0.84, longOnlyExcessAnnual: 0.15, days: 260 },
			{ regime: "低ERP拥挤区", meanIc: 0.012, icIr: 0.18, longOnlyExcessAnnual: 0.02, days: 228 },
		],
		regimeDimension: "erp",
		regimeSource: "macro_quadrant",
		regimeFallbackReason: null,
		topHoldings: [],
		bottomHoldings: [],
		industryDeviations: [],
		mcapDeviations: [],
		...overrides,
	};
}

function renderWithQuery(ui: ReactNode) {
	const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
	return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

describe("Stage N4 Factor Lab: CNE6-Lite neutralization, Fama-MacBeth, Annual IC, Macro Regime & Rolling Ridge", () => {
	beforeEach(() => {
		vi.restoreAllMocks();
		window.localStorage.clear();
		mockNavigate.mockReset();
		useQueryClockStore.setState({ mode: "live", asOfDate: null, phase: "POST_CLOSE" });

		vi.spyOn(factorLabApi, "fetchFactorSchemaDictionary").mockResolvedValue({ fields: [], operators: [] });
		vi.spyOn(factorLabApi, "fetchFactorPresets").mockResolvedValue([
			{
				presetId: "roe-quality",
				name: "ROE 质量",
				expression: "cs_rank(fin.roe_ttm)",
				description: "质量因子",
				assetClass: "stock",
				holdingPeriod: 5,
				nQuantiles: 5,
			},
			{
				presetId: "rev-20d",
				name: "20日反转",
				expression: "-cs_rank(eq.close / ts_delay(eq.close, 20) - 1)",
				description: "短期反转",
				assetClass: "stock",
				holdingPeriod: 5,
				nQuantiles: 5,
			},
		]);
	});

	it("wires neutralization_mode selector into evaluate & combine and renders Fama-MacBeth + Annual IC matrix", async () => {
		const evalSpy = vi.spyOn(factorLabApi, "evaluateFactorExpression").mockResolvedValue(makeEvalResult());
		const combineSpy = vi.spyOn(factorLabApi, "combineFactors").mockResolvedValue({
			method: "rolling_ridge",
			weights: { current_factor: 0.62, "roe-quality": 0.38 },
			compositeIc: 0.062,
			compositeIr: 0.91,
			compositeLongOnlyExcess: 0.16,
			nDates: 488,
			dropOne: [
				{
					factorName: "current_factor",
					weight: 0.62,
					fullIc: 0.062,
					withoutIc: 0.04,
					deltaIc: 0.022,
					fullIr: 0.91,
					withoutIr: 0.6,
					deltaIr: 0.31,
					fullLongOnlyExcess: 0.16,
					withoutLongOnlyExcess: 0.1,
					deltaLongOnlyExcess: 0.06,
				},
			],
			rollingWeights: [
				{
					effectiveDate: "2024-06-03",
					trainStartDate: "2024-03-01",
					trainEndDate: "2024-05-31",
					alpha: 1.0,
					weights: { current_factor: 0.54, "roe-quality": 0.46 },
				},
				{
					effectiveDate: "2024-09-02",
					trainStartDate: "2024-06-03",
					trainEndDate: "2024-08-30",
					alpha: 10.0,
					weights: { current_factor: 0.62, "roe-quality": 0.38 },
				},
				{
					effectiveDate: "2024-12-02",
					trainStartDate: "2024-09-02",
					trainEndDate: "2024-11-29",
					alpha: 10.0,
					weights: { current_factor: 0.58, "roe-quality": 0.42 },
				},
			],
			block2Draft: {
				combineMethod: "rolling_ridge",
				assetClass: "stock",
				factors: [{ name: "current_factor", expression: "cs_rank(fin.roe_ttm)", weight: 0.62 }],
				holdingPeriod: 5,
				compositeExpression: "0.62 * cs_rank(fin.roe_ttm)",
			},
		});

		renderWithQuery(<FactorLabPage />);

		// Open V15 collapsed mask & preprocess drawer, then select CNE6-Lite neutralization mode
		fireEvent.click(screen.getByTestId("factor-mask-preprocess-trigger"));
		const cne6Btn = screen.getByTestId("factor-neutralization-cne6_lite");
		expect(cne6Btn).toHaveTextContent("CNE6-Lite 6 风格+行业");
		fireEvent.click(cne6Btn);
		expect(cne6Btn).toHaveAttribute("aria-pressed", "true");

		// Run evaluation -> passes neutralizationMode="cne6_lite"
		fireEvent.click(screen.getByTestId("factor-eval-run"));
		await waitFor(() => expect(evalSpy).toHaveBeenCalledTimes(1));
		expect(evalSpy.mock.calls[0]?.[0].preprocess?.neutralizationMode).toBe("cne6_lite");
		fireEvent.click(await screen.findByTestId("factor-view-tab-secondary"));

		// Fama-MacBeth Newey-West HAC card
		const fmCard = await screen.findByTestId("factor-fama-macbeth-card");
		expect(fmCard).toHaveTextContent("+0.0036");
		expect(fmCard).toHaveTextContent("2.88");
		expect(fmCard).toHaveTextContent("0.0040");
		expect(fmCard).toHaveTextContent("488");

		// Annual IC/IR Stability Matrix
		const annualMatrix = screen.getByTestId("factor-annual-ic-matrix");
		expect(annualMatrix).toHaveTextContent("2024");
		expect(annualMatrix).toHaveTextContent("2025");
		expect(annualMatrix).toHaveTextContent("+0.051");
		expect(annualMatrix).toHaveTextContent("0.74");
		expect(annualMatrix).toHaveTextContent("67.0%");

		// Switch to Combiner, choose Walk-Forward Rolling Ridge, run combine
		fireEvent.click(screen.getByTestId("factor-subtab-combiner"));
		const ridgeBtn = screen.getByTestId("combiner-method-rolling_ridge");
		expect(ridgeBtn).toHaveTextContent("滚动岭回归 (Walk-Forward Ridge)");
		fireEvent.click(ridgeBtn);
		fireEvent.click(screen.getByTestId("factor-run-combine"));

		await waitFor(() => expect(combineSpy).toHaveBeenCalledTimes(1));
		expect(combineSpy.mock.calls[0]?.[0].method).toBe("rolling_ridge");
		expect(combineSpy.mock.calls[0]?.[0].preprocess?.neutralizationMode).toBe("cne6_lite");

		// Pure-SVG rolling weight curve rendered with fold dates & alphas
		const ridgeChart = await screen.findByTestId("factor-rolling-ridge-chart");
		expect(ridgeChart.querySelector("svg")).not.toBeNull();
		expect(ridgeChart).toHaveTextContent("2024-06-03");
		expect(ridgeChart).toHaveTextContent("2024-12-02");
		expect(ridgeChart).toHaveTextContent("α=");
	});

	it("switches 4-quadrant Macro Regime IC dimension and surfaces regime_source & regime_fallback_reason when falling back", async () => {
		const evalSpy = vi
			.spyOn(factorLabApi, "evaluateFactorExpression")
			.mockResolvedValueOnce(makeEvalResult({ regimeDimension: "erp", regimeSource: "macro_quadrant" }))
			.mockResolvedValueOnce(
				makeEvalResult({
					regimeDimension: "net_liquidity",
					regimeSource: "return_20d_fallback",
					regimeFallbackReason: "宏观净流动性表在所选区间覆盖率低于 50%，已回退至 20 日涨跌切片。",
					famaMacbeth: null,
					annualIcMatrix: [],
					regimeIc: [{ regime: "20日上行", meanIc: 0.04, icIr: 0.55, longOnlyExcessAnnual: 0.1, days: 120 }],
				}),
			);

		renderWithQuery(<FactorLabPage />);
		fireEvent.click(screen.getByTestId("factor-eval-run"));
		await waitFor(() => expect(evalSpy).toHaveBeenCalledTimes(1));
		fireEvent.click(await screen.findByTestId("factor-view-tab-secondary"));

		expect(screen.getByTestId("factor-regime-source-badge")).toHaveTextContent("真实宏观四象限");
		expect(screen.queryByTestId("factor-regime-fallback-notice")).toBeNull();

		// Switch dimension to 净流动性 -> triggers re-eval with regimeDimension="net_liquidity"
		const netLiqBtn = screen.getByTestId("factor-regime-dim-net_liquidity");
		expect(netLiqBtn).toHaveTextContent("净流动性");
		fireEvent.click(netLiqBtn);

		await waitFor(() => expect(evalSpy).toHaveBeenCalledTimes(2));
		expect(evalSpy.mock.calls[1]?.[0].regimeDimension).toBe("net_liquidity");

		expect(await screen.findByTestId("factor-regime-source-badge")).toHaveTextContent("20日涨跌回退切片");
		expect(screen.getByTestId("factor-regime-fallback-notice")).toHaveTextContent("覆盖率低于 50%");
		expect(screen.getByTestId("factor-fama-macbeth-card")).toHaveTextContent("样本不足");
	});

	it("renders RollingRidgeWeightsChart across empty, single-fold, and multi-fold signed-weight trajectories", () => {
		const { container, rerender } = render(<RollingRidgeWeightsChart folds={[]} />);
		expect(container.firstChild).toBeNull();

		rerender(
			<RollingRidgeWeightsChart
				folds={[
					{
						effectiveDate: "2025-01-02",
						trainStartDate: "2024-10-01",
						trainEndDate: "2024-12-31",
						alpha: 1,
						weights: { roe: 0.7 },
					},
				]}
			/>,
		);
		expect(screen.getByTestId("factor-rolling-ridge-chart")).toHaveTextContent("1 折");

		const eightFolds = Array.from({ length: 8 }, (_, idx) => ({
			effectiveDate: `2025-0${idx + 1}-01`,
			trainStartDate: `2024-0${idx + 1}-01`,
			trainEndDate: `2024-12-31`,
			alpha: idx % 2 === 0 ? 1 : 10,
			weights: idx === 0 ? { roe: 0.65, rev: -0.25 } : { roe: 0.55 - idx * 0.03 },
		}));
		rerender(<RollingRidgeWeightsChart folds={eightFolds} />);
		const chartEl = screen.getByTestId("factor-rolling-ridge-chart");
		expect(chartEl).toHaveTextContent("8 折");
		expect(chartEl.querySelectorAll("polyline").length).toBe(2);
	});
});
