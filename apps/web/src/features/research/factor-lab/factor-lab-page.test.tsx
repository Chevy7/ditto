import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useQueryClockStore } from "@/features/shell";
import { server } from "@/test/setup-msw";
import * as factorLabApi from "../api/factor-lab";
import { parseDslErrorLocation, tokenizeDslExpression } from "./dsl-syntax";
import { FactorLabPage } from "./factor-lab-page";
import { loadScratchpadHistory, readStrategyBlock2Draft, SCRATCHPAD_STORAGE_KEY } from "./scratchpad-storage";

const mockNavigate = vi.fn();

vi.mock("@tanstack/react-router", () => ({
	useNavigate: () => mockNavigate,
}));

vi.mock("@/components/chart", () => ({
	ChartCockpit: ({ chartId, ariaLabel }: { chartId: string; ariaLabel: string }) => (
		<section data-testid={`mock-chart-${chartId}`} aria-label={ariaLabel} />
	),
}));

let mockUniverseMembersData: readonly { readonly instrumentId: number }[] = [{ instrumentId: 1 }, { instrumentId: 2 }];
const mockUniverseUpdate = vi.fn((_args: unknown, opts?: { onSuccess?: () => void }) => opts?.onSuccess?.());
const mockUniverseRemove = vi.fn((_id: unknown, opts?: { onSuccess?: () => void }) => opts?.onSuccess?.());
const mockUniverseRefetch = vi.fn(async () => ({}));

vi.mock("../hooks/use-universes", () => ({
	useUniverses: () => ({
		isLoading: false,
		isError: false,
		data: [
			{ universeId: "hs300", name: "沪深300", universeType: "index", description: "", sourceRef: "" },
			{ universeId: "custom_core", name: "自选核心", universeType: "custom", description: "核心", sourceRef: "" },
		],
	}),
	useUniverseMembers: () => ({
		isLoading: false,
		isError: false,
		data: mockUniverseMembersData,
		refetch: mockUniverseRefetch,
	}),
	useUniverseCommands: () => ({
		create: { mutate: vi.fn(), isPending: false, isError: false, error: null },
		update: { mutate: mockUniverseUpdate, isPending: false, isError: false, error: null },
		remove: { mutate: mockUniverseRemove, isPending: false, isError: false, error: null },
	}),
}));

vi.mock("../hooks/use-factor-catalog", () => ({
	useFactorCatalog: () => ({
		isLoading: false,
		isError: false,
		data: [
			{
				factorId: "etf_slope_r2_momentum_20d",
				expression: "ts_slope(etf.close, 20) * ts_r2(etf.close, 20)",
				lanes: ["etf"],
				lookback: "20 days",
				pitRequirement: "POST_CLOSE",
				diagnosticPreview: {
					rankIc: 0.048,
					icIr: 0.72,
					sharpe: 1.4,
					turnover: 0.18,
					decay: 5,
					coverage: 0.99,
					universe: "etf_core",
					status: "ready",
				},
			},
		],
	}),
}));

const MOCK_EVAL_RESULT: factorLabApi.FactorEvaluateResult = {
	expression: "ts_slope(etf.close, 20) * ts_r2(etf.close, 20)",
	dependencies: ["etf.close"],
	lookback: 20,
	elapsedMs: 380,
	nDates: 244,
	avgCrossSection: 120,
	latestDate: "2024-11-15",
	maskSummary: {
		totalRows: 30000,
		eligibleRows: 28500,
		excludedSt: 500,
		excludedSuspended: 400,
		excludedNewListing: 200,
		excludedOneWordLimit: 100,
		excludedBoard: 150,
		excludedLowAdv: 150,
		excludedUnlock: 0,
		excludedHolderReduce: 0,
		excludedEarningsLoss: 0,
	},
	meanRankIc: 0.051,
	icStd: 0.072,
	icIr: 0.71,
	icTStat: 3.4,
	icWinRate: 0.63,
	meanPearsonIc: 0.048,
	longOnlyTopAnnualReturn: 0.21,
	longOnlyExcessAnnual: 0.125,
	longOnlyNetExcessAnnual: 0.104,
	longOnlyExcessSharpe: 1.48,
	avgTopTurnover: 0.22,
	monotonicity: 0.92,
	dates: ["2024-11-14", "2024-11-15"],
	icSeries: [
		{ tradeDate: "2024-11-14", ic: 0.04, rollingIr: 0.65 },
		{ tradeDate: "2024-11-15", ic: 0.06, rollingIr: 0.71 },
	],
	monthlyIc: [
		{ year: 2024, month: 10, days: 18, meanIc: -0.02 },
		{ year: 2024, month: 11, days: 11, meanIc: 0.06 },
	],
	annualIcMatrix: [{ year: 2024, meanIc: 0.051, icIr: 0.71, hitRate: 0.63, days: 244 }],
	famaMacbeth: { meanSlope: 0.004, nwTStat: 2.9, pValue: 0.004, periods: 244, nwLags: 5, rSquaredAvg: 0.02 },
	quantiles: [
		{ quantile: 1, annualReturn: -0.04, meanPeriodReturn: -0.001, avgCount: 24 },
		{ quantile: 5, annualReturn: 0.21, meanPeriodReturn: 0.004, avgCount: 24 },
	],
	quantileNav: { Q1: [1, 0.99], Q5: [1, 1.03] },
	longOnlyExcessNav: [1, 1.02],
	longOnlyNetExcessNav: [1, 1.015],
	holdingPeriod: 5,
	decayHorizons: [1, 5, 10],
	horizonDecay: [
		{ horizon: 1, meanIc: 0.032, icIr: 0.45, longOnlyExcessAnnual: 0.08 },
		{ horizon: 5, meanIc: 0.051, icIr: 0.71, longOnlyExcessAnnual: 0.125 },
		{ horizon: 10, meanIc: 0.046, icIr: 0.66, longOnlyExcessAnnual: 0.11 },
	],
	rankAutocorrelation: [
		{ lag: 1, autocorr: 0.89 },
		{ lag: 5, autocorr: 0.74 },
	],
	regimeIc: [
		{ regime: "低波上行", meanIc: 0.062, icIr: 0.84, longOnlyExcessAnnual: 0.14, days: 140 },
		{ regime: "高波震荡", meanIc: -0.012, icIr: -0.18, longOnlyExcessAnnual: -0.02, days: 104 },
	],
	regimeDimension: "erp",
	regimeSource: "macro_quadrant",
	regimeFallbackReason: null,
	topHoldings: [
		{
			instrumentId: 101,
			tsCode: "510300.SH",
			name: "沪深300ETF",
			industry: "宽基ETF",
			factorValue: 2.45,
			close: 4.12,
			circMv: 3.2e11,
			pctChange: 1.24,
		},
	],
	bottomHoldings: [
		{
			instrumentId: 102,
			tsCode: "512100.SH",
			name: "中证1000ETF",
			industry: "宽基ETF",
			factorValue: -1.88,
			close: 2.34,
			circMv: 4.8e10,
			pctChange: -0.75,
		},
	],
	industryDeviations: [{ label: "电子", topWeight: 0.25, universeWeight: 0.12, deviation: 0.13 }],
	mcapDeviations: [{ label: "小市值", topWeight: 0.4, universeWeight: 0.22, deviation: 0.18 }],
};

function renderWithQuery(ui: ReactNode) {
	const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
	return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

describe("FactorLabPage v2 (Batch 2B)", () => {
	beforeEach(() => {
		vi.restoreAllMocks();
		window.localStorage.clear();
		mockNavigate.mockReset();
		mockUniverseMembersData = [{ instrumentId: 1 }, { instrumentId: 2 }];
		useQueryClockStore.setState({ mode: "live", asOfDate: null, phase: "POST_CLOSE" });

		vi.spyOn(factorLabApi, "fetchFactorSchemaDictionary").mockResolvedValue({
			fields: [
				{
					name: "eq.close",
					namespace: "eq",
					label: "收盘价",
					unit: "CNY",
					dataset: "eq_bar_daily",
					wave: "W1",
					pitRule: "POST_CLOSE",
				},
			],
			operators: [
				{
					name: "ts_slope",
					category: "ts",
					signature: "ts_slope(x, w)",
					description: "滚动 OLS 斜率",
					minArgs: 2,
					maxArgs: 2,
				},
			],
		});
		vi.spyOn(factorLabApi, "fetchFactorPresets").mockResolvedValue([
			{
				presetId: "etf-slope-r2",
				name: "ETF 斜率×R²动量",
				expression: "ts_slope(etf.close, 20) * ts_r2(etf.close, 20)",
				description: "经典动量质量配方",
				assetClass: "etf",
				holdingPeriod: 5,
				nQuantiles: 5,
			},
			{
				presetId: "small-cap-rev",
				name: "小市值反转",
				expression: "-cs_rank(eq.close / ts_delay(eq.close, 10) - 1)",
				description: "10日反转",
				assetClass: "stock",
				holdingPeriod: 5,
				nQuantiles: 5,
			},
		]);
	});

	it("inserts fields from collapsible dictionary, runs preset evaluation, links horizon decay, and uses isolated statistics palette", async () => {
		const mathRandomSpy = vi.spyOn(Math, "random");
		const evalSpy = vi.spyOn(factorLabApi, "evaluateFactorExpression").mockResolvedValue(MOCK_EVAL_RESULT);
		const onOpenQuickChart = vi.fn();

		renderWithQuery(<FactorLabPage onOpenQuickChart={onOpenQuickChart} />);

		// Expand collapsed dictionary drawer, then click field to insert at cursor
		fireEvent.click(screen.getByTestId("factor-dict-toggle"));
		const fieldBtn = await screen.findByTestId("factor-insert-field-eq.close");
		fireEvent.mouseEnter(fieldBtn);
		expect(screen.getByTestId("factor-dict-doc-hint")).toHaveTextContent("POST_CLOSE");
		fireEvent.click(fieldBtn);
		expect((screen.getByLabelText(/Polars 跨表 DSL 表达式/u) as HTMLTextAreaElement).value).toContain("eq.close");

		// Click cold-start classic preset -> immediate evaluation
		const presetBtn = await screen.findByTestId("factor-preset-etf-slope-r2");
		fireEvent.click(presetBtn);

		await waitFor(() => expect(screen.getByTestId("factor-quadrant-diagnostics")).toBeInTheDocument());
		expect(screen.getByTestId("factor-collapsed-summary-bar")).toBeInTheDocument();
		expect(evalSpy).toHaveBeenCalledTimes(1);
		expect(mathRandomSpy).not.toHaveBeenCalled();
		const firstHistory = loadScratchpadHistory();
		expect(firstHistory).toHaveLength(1);
		expect(firstHistory[0]?.id).toMatch(/^\d+-[0-9a-f]{8}$/u);
		fireEvent.click(screen.getByTestId("factor-view-tab-secondary"));
		expect(screen.getByTestId("factor-monthly-ic-heatmap")).toHaveAttribute("data-palette", "statistics-diverging");
		expect(screen.getByTestId("factor-regime-ic-heatmap")).toHaveAttribute("data-palette", "statistics-diverging");
		expect(document.body.textContent).not.toContain("红正绿负");

		// Click horizon H=10d on primary decay card -> triggers re-evaluation with holdingPeriod=10
		fireEvent.click(screen.getByTestId("factor-view-tab-primary"));
		fireEvent.click(screen.getByTestId("factor-decay-horizon-10"));
		await waitFor(() => expect(evalSpy).toHaveBeenCalledTimes(2));
		expect(evalSpy.mock.calls[1]?.[0].holdingPeriod).toBe(10);
		const updatedHistory = loadScratchpadHistory();
		expect(updatedHistory).toHaveLength(2);
		expect(updatedHistory[0]?.id).toMatch(/^\d+-[0-9a-f]{8}$/u);
		expect(updatedHistory[0]?.id).not.toBe(firstHistory[0]?.id);

		// Collapsed summary bar controls: formula expand, horizon pill, expand/collapse editor, stale badge, re-eval
		const summaryBar = screen.getByTestId("factor-collapsed-summary-bar");
		const formulaBtn = summaryBar.querySelector("button")!;
		fireEvent.click(formulaBtn);
		expect(formulaBtn.className).toContain("break-all");
		fireEvent.click(screen.getByTestId("factor-horizon-btn-20"));
		await waitFor(() => expect(evalSpy).toHaveBeenCalledTimes(3));
		expect(evalSpy.mock.calls[2]?.[0].holdingPeriod).toBe(20);

		fireEvent.click(screen.getByTestId("factor-expand-editor-btn"));
		fireEvent.click(screen.getByTestId("factor-asset-stock"));
		fireEvent.click(screen.getByTestId("factor-collapse-editor-btn"));
		expect(screen.getByTestId("factor-stale-inputs-badge")).toBeInTheDocument();
		fireEvent.click(screen.getByRole("button", { name: "重新评估" }));
		await waitFor(() => expect(evalSpy).toHaveBeenCalledTimes(4));
		expect(screen.queryByTestId("factor-stale-inputs-badge")).toBeNull();

		// Cross-section Top 20 / Bottom 20 toggle (in secondary diagnostics tab) -> Space opens linked quick-chart split
		fireEvent.click(screen.getByTestId("factor-view-tab-secondary"));
		fireEvent.click(screen.getByTestId("factor-cross-bottom-btn"));
		expect(screen.getByText("512100.SH")).toBeInTheDocument();
		fireEvent.click(screen.getByTestId("factor-cross-top-btn"));
		const row = screen.getByText("510300.SH").closest("tr")!;
		fireEvent.click(row);
		fireEvent.keyDown(row, { key: " " });
		expect(onOpenQuickChart).toHaveBeenCalledWith(expect.objectContaining({ tsCode: "510300.SH" }));
		expect(screen.getByTestId("factor-industry-deviation")).toHaveTextContent("+13.0 pp");

		// Scratchpad recorded runs and restores on click
		fireEvent.click(screen.getByTestId("factor-subtab-scratchpad"));
		expect(screen.getByTestId("factor-scratchpad-panel")).toBeInTheDocument();
		const restoreButtons = screen.getAllByRole("button", { name: "回退恢复" });
		expect(restoreButtons.length).toBeGreaterThanOrEqual(1);
	});

	it("renders inline line:col error, runs correlation & combiner Drop-One, and hands off Block 2 draft", async () => {
		const evalSpy = vi
			.spyOn(factorLabApi, "evaluateFactorExpression")
			.mockRejectedValueOnce(new Error("Syntax error at line 1, col 12: unexpected token"))
			.mockResolvedValueOnce(MOCK_EVAL_RESULT);
		const corrSpy = vi.spyOn(factorLabApi, "computeFactorCorrelationMatrix").mockResolvedValue({
			factorNames: ["current_factor", "etf-slope-r2"],
			matrix: [
				[1, 0.78],
				[0.78, 1],
			],
			nDates: 244,
		});
		const combineSpy = vi.spyOn(factorLabApi, "combineFactors").mockResolvedValue({
			method: "sequential_orthogonalize",
			weights: { current_factor: 0.55, "etf-slope-r2": 0.45 },
			compositeIc: 0.064,
			compositeIr: 0.91,
			compositeLongOnlyExcess: 0.15,
			nDates: 244,
			rollingWeights: [],
			dropOne: [
				{
					factorName: "current_factor",
					weight: 0.55,
					fullIc: 0.064,
					withoutIc: 0.041,
					deltaIc: 0.023,
					fullIr: 0.91,
					withoutIr: 0.62,
					deltaIr: 0.29,
					fullLongOnlyExcess: 0.15,
					withoutLongOnlyExcess: 0.1,
					deltaLongOnlyExcess: 0.05,
				},
			],
			block2Draft: {
				combineMethod: "sequential_orthogonalize",
				assetClass: "stock",
				factors: [{ name: "current_factor", expression: "eq.close", weight: 0.55 }],
				holdingPeriod: 5,
				compositeExpression: "0.55 * eq.close",
			},
		});

		useQueryClockStore.setState({ mode: "historical", asOfDate: "2024-10-31", phase: "POST_CLOSE" });
		renderWithQuery(<FactorLabPage />);

		expect(screen.getByTestId("factor-clock-cutoff")).toHaveTextContent("2024-10-31");

		// Trigger via Cmd+Enter -> shows inline line:col error (independent window does not clamp to historical QueryClock)
		await screen.findByTestId("factor-dsl-codemirror");
		const editor = screen.getByRole("textbox", { name: /Polars 跨表 DSL 表达式/u });
		fireEvent.keyDown(editor, { key: "Enter", metaKey: true });
		await waitFor(() => expect(screen.getByTestId("factor-dsl-error")).toHaveTextContent("第 1 行，第 12 列"));
		expect(evalSpy.mock.calls[0]?.[0].asOfDate).toBeNull();

		// Re-run succeeds -> switch to secondary diagnostics tab for correlation & combiner
		fireEvent.click(screen.getByTestId("factor-eval-run"));
		await waitFor(() => expect(screen.getByTestId("factor-quadrant-diagnostics")).toBeInTheDocument());
		fireEvent.click(screen.getByTestId("factor-view-tab-secondary"));

		fireEvent.click(screen.getByTestId("factor-run-correlation"));
		await waitFor(() => expect(corrSpy).toHaveBeenCalledTimes(1));
		expect(screen.getByTestId("factor-correlation-matrix")).toHaveTextContent("发现 1 对高共线因子");

		fireEvent.click(screen.getByTestId("factor-subtab-combiner"));
		fireEvent.click(screen.getByTestId("combiner-method-sequential_orthogonalize"));
		fireEvent.click(screen.getByTestId("factor-run-combine"));
		await waitFor(() => expect(combineSpy).toHaveBeenCalledTimes(1));
		expect(screen.getByTestId("factor-combine-result")).toHaveTextContent("+0.0230");

		fireEvent.click(screen.getByTestId("factor-send-block2"));
		expect(readStrategyBlock2Draft()?.combineMethod).toBe("sequential_orthogonalize");
		expect(mockNavigate).toHaveBeenCalledWith({ to: "/research/strategies" });
	});

	it.each([3, "2"])("原池摘要一致但保存数量为 %j 时，须明确改用当前参数才能试算", async (memberCount) => {
		const evaluate = vi.spyOn(factorLabApi, "evaluateFactorExpression").mockResolvedValue(MOCK_EVAL_RESULT);
		const draft = {
			study_id: "inconsistent-pool",
			preset_key: "custom-factor",
			universe_scope: "custom_core",
			start_date: "2025-11-03",
			end_date: "2026-06-05",
			formula: "eq.close",
			origin_snapshot: {
				asset_class: "stock",
				holding_period: 20,
				regime_dimension: "erp",
				mask: factorLabApi.DEFAULT_FACTOR_MASK,
				preprocess: factorLabApi.DEFAULT_FACTOR_PREPROCESS,
				member_digest: "17f8af97ad4a7f7639a4c9171d5185cbafb85462877a4746c21bdb0a4f940ca0",
				member_count: memberCount,
			},
			validation_scope: "full",
			observation_months: [],
			ablated_months: [],
		};
		server.use(http.get("/api/v1/research/study-drafts/inconsistent-pool", () => HttpResponse.json({ data: draft })));
		renderWithQuery(<FactorLabPage initialStudyId={draft.study_id} />);
		await screen.findByText(/当前成员摘要 · 17f8af97/);
		await act(async () => {
			fireEvent.click(screen.getByTestId("factor-eval-run"));
		});
		expect(evaluate).not.toHaveBeenCalled();
		expect(screen.queryByText(/原池成员已核对/)).toBeNull();
		expect(screen.getByText(/原池成员数与摘要不符/)).toBeVisible();
		fireEvent.click(screen.getByRole("button", { name: "改用当前参数独立试算" }));
		expect(screen.queryByText(/原池成员已核对/)).toBeNull();
		fireEvent.click(screen.getByTestId("factor-eval-run"));
		await screen.findByTestId("factor-collapsed-summary-bar");
		expect(evaluate).toHaveBeenCalledTimes(1);
		expect(evaluate.mock.calls[0]?.[0].instrumentIds).toEqual([1, 2]);
	});

	it.each([2, 11])(
		"saves and reopens a custom pool with %i members, refusing changed members with the same ID",
		async (size) => {
			const members = Array.from({ length: size }, (_, i) => ({ instrumentId: i + 1 }));
			mockUniverseMembersData = members;
			const evaluate = vi.spyOn(factorLabApi, "evaluateFactorExpression").mockResolvedValue(MOCK_EVAL_RESULT);
			let saved: Record<string, unknown> | null = null;
			server.use(
				http.post("/api/v1/research/study-drafts", async ({ request }) => {
					const body = await request.json();
					if (!body || typeof body !== "object") return HttpResponse.error();
					saved = { ...body, study_id: "saved-pool", updated_at: "2026-12-01T13:00:00Z" };
					return HttpResponse.json({ data: saved }, { status: 201 });
				}),
				http.get("/api/v1/research/study-drafts/saved-pool", () => HttpResponse.json({ data: saved })),
			);
			const editor = renderWithQuery(<FactorLabPage />);
			fireEvent.click(screen.getByTestId("factor-open-universe-drawer"));
			const custom = (await screen.findAllByRole("button", { name: "选用" })).at(1);
			if (!custom) throw new Error("missing custom pool");
			fireEvent.click(custom);
			fireEvent.click(screen.getByTestId("factor-mask-preprocess-trigger"));
			fireEvent.click(screen.getByTestId("factor-mask-excludeSt"));
			fireEvent.click(screen.getByTestId("factor-preprocess-winsorizeMad"));
			fireEvent.click(screen.getByTestId("factor-eval-run"));
			fireEvent.click(await screen.findByTestId("factor-save-study-draft"));
			await screen.findByTestId("factor-study-draft-receipt");
			expect(saved).toMatchObject({
				universe_scope: "custom_core",
				origin_snapshot: {
					member_digest: expect.stringMatching(/^[a-f0-9]{64}$/),
					member_count: size,
					mask: { excludeSt: false },
					preprocess: { winsorizeMad: false },
				},
			});
			editor.unmount();
			mockUniverseMembersData = [...members].reverse();
			const reopened = renderWithQuery(<FactorLabPage initialStudyId="saved-pool" />);
			await screen.findByText(/原池成员已核对/);
			fireEvent.click(screen.getByTestId("factor-horizon-btn-20"));
			fireEvent.click(screen.getByTestId("factor-eval-run"));
			await screen.findByTestId("factor-collapsed-summary-bar");
			expect(evaluate.mock.calls.at(-1)?.[0]).toMatchObject({
				holdingPeriod: 20,
				mask: { excludeSt: false },
				preprocess: { winsorizeMad: false },
			});
			const source = screen.getByText(/独立试算，未修改原研究或策略/);
			expect(source).toHaveTextContent("持有 5 日");
			expect(source).toHaveTextContent("未绑定策略版本");
			reopened.unmount();
			mockUniverseMembersData = [...members.slice(0, -1), { instrumentId: size + 1 }];
			renderWithQuery(<FactorLabPage initialStudyId="saved-pool" />);
			await screen.findByText(/原池成员已变化/);
			fireEvent.click(screen.getByTestId("factor-eval-run"));
			expect(evaluate).toHaveBeenCalledTimes(2);
			expect(mockNavigate).not.toHaveBeenCalled();
		},
	);

	it("opens Catalog and Universe drawers, switches mask & preprocessing controls, and restores scratchpad entries", async () => {
		const evalSpy = vi.spyOn(factorLabApi, "evaluateFactorExpression").mockResolvedValue(MOCK_EVAL_RESULT);
		renderWithQuery(<FactorLabPage />);

		// Switch asset class & holding period & expand dictionary drawer
		fireEvent.click(screen.getByTestId("factor-asset-etf"));
		fireEvent.click(screen.getByTestId("factor-horizon-btn-10"));
		fireEvent.click(screen.getByTestId("factor-dict-toggle"));

		// Open Factor Catalog Drawer, filter, and derive real DSL expression into CodeMirror editor
		await screen.findByTestId("factor-dsl-codemirror");
		fireEvent.click(screen.getByTestId("factor-open-catalog-drawer"));
		expect(await screen.findByRole("dialog")).toBeInTheDocument();
		fireEvent.change(screen.getByLabelText("筛选因子库"), { target: { value: "slope" } });
		fireEvent.click(screen.getByRole("button", { name: "派生试算" }));
		await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
		expect(screen.getByRole("textbox", { name: /Polars 跨表 DSL 表达式/u })).toHaveTextContent(
			"ts_slope(etf.close, 20) * ts_r2(etf.close, 20)",
		);

		// Open Universe Drawer, select universe (auto-resolves PIT members in FactorLabPage)
		fireEvent.click(screen.getByTestId("factor-open-universe-drawer"));
		expect(await screen.findByRole("dialog")).toBeInTheDocument();
		fireEvent.click(screen.getAllByRole("button", { name: "选用" })[0]!);
		await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
		expect(screen.getByTestId("factor-open-universe-drawer")).toHaveTextContent("沪深300 (2)");

		// Re-open Universe Drawer to clear filter & submit new universe form
		fireEvent.click(screen.getByTestId("factor-open-universe-drawer"));
		expect(await screen.findByRole("dialog")).toBeInTheDocument();
		fireEvent.change(screen.getByPlaceholderText(/池 ID/), { target: { value: "custom_pool" } });
		fireEvent.change(screen.getByPlaceholderText(/名称/), { target: { value: "自定义核心池" } });
		fireEvent.click(screen.getByRole("button", { name: "创建资产池" }));
		fireEvent.click(screen.getByRole("button", { name: "清除过滤" }));
		fireEvent.keyDown(document, { key: "Escape" });

		// Open V15 collapsed mask & preprocess drawer, then toggle controls
		fireEvent.click(screen.getByTestId("factor-mask-preprocess-trigger"));
		fireEvent.click(screen.getByTestId("factor-mask-excludeSt"));
		fireEvent.click(screen.getByTestId("factor-board-STAR"));
		fireEvent.change(screen.getByLabelText("次新上市天数阈值"), { target: { value: "90" } });
		fireEvent.change(screen.getByLabelText("最低20日日均成交额（万元）"), { target: { value: "3000" } });
		fireEvent.click(screen.getByTestId("factor-preprocess-winsorizeMad"));
		fireEvent.click(screen.getByTestId("factor-preprocess-standardize"));

		// Dictionary operator tab, search, and click-to-insert operator directly into CodeMirror cursor
		fireEvent.click(screen.getByTestId("factor-dict-group-op"));
		fireEvent.change(screen.getByLabelText("搜索字段或算子"), { target: { value: "slope" } });
		const opBtn = screen.getByTestId("factor-insert-op-ts_slope");
		fireEvent.mouseEnter(opBtn);
		fireEvent.focus(opBtn);
		fireEvent.click(opBtn);
		expect(screen.getByRole("textbox", { name: /Polars 跨表 DSL 表达式/u })).toHaveTextContent("ts_slope(");

		// Edit start/end dates and run evaluation
		fireEvent.change(screen.getByLabelText("评估起始日"), { target: { value: "2022-01-01" } });
		fireEvent.change(screen.getByLabelText("评估截止日"), { target: { value: "2024-11-15" } });
		fireEvent.click(screen.getByTestId("factor-eval-run"));
		await waitFor(() => expect(evalSpy).toHaveBeenCalledTimes(1));
		expect(evalSpy.mock.calls[0]?.[0].mask?.excludeSt).toBe(false);
		expect(evalSpy.mock.calls[0]?.[0].mask?.minListingDays).toBe(90);
		expect(evalSpy.mock.calls[0]?.[0].preprocess?.winsorizeMad).toBe(false);

		await screen.findByTestId("factor-quadrant-diagnostics");
		fireEvent.click(screen.getByTestId("factor-view-tab-secondary"));
		const bottomToggle = screen.queryByRole("button", { name: /Bottom 20/i });
		if (bottomToggle) fireEvent.click(bottomToggle);

		// Restore a scratchpad run
		fireEvent.click(screen.getByTestId("factor-subtab-scratchpad"));
		fireEvent.click(screen.getAllByRole("button", { name: "回退恢复" })[0]!);
		await waitFor(() => expect(evalSpy).toHaveBeenCalledTimes(2));
		expect(await screen.findByTestId("factor-quadrant-diagnostics")).toBeInTheDocument();
	});

	it("parses backend expression:L:C error format, tokenizes DSL syntax, and fails closed on empty universe / cross-asset errors", async () => {
		expect(parseDslErrorLocation("  --> expression:2:8\nunknown fn", "a = 1;\nb = bad(a)")).toMatchObject({
			line: 2,
			column: 8,
			lineText: "b = bad(a)",
		});
		expect(parseDslErrorLocation("Syntax error at 2:5", "a = 1;\nb = ???")).toMatchObject({
			line: 2,
			column: 5,
			lineText: "b = ???",
		});
		expect(parseDslErrorLocation("Unexpected token at position 9", "a = 1;\nb = ???")).toMatchObject({
			line: 2,
			column: 3,
		});
		expect(parseDslErrorLocation("Generic failure", "eq.close")).toMatchObject({ line: 1, column: 1 });
		expect(parseDslErrorLocation("", "eq.close")).toBeNull();

		const tokens = tokenizeDslExpression("ts_slope(etf.close, 20)");
		expect(tokens.some((t) => t.kind === "operator" && t.text === "ts_slope")).toBe(true);
		expect(tokens.some((t) => t.kind === "field" && t.text === "etf.close")).toBe(true);

		window.localStorage.setItem(SCRATCHPAD_STORAGE_KEY, "{bad-json");
		expect(loadScratchpadHistory()).toEqual([]);
		window.localStorage.setItem(SCRATCHPAD_STORAGE_KEY, JSON.stringify({ not: "array" }));
		expect(loadScratchpadHistory()).toEqual([]);

		// Empty universe at PIT cutoff fails closed instead of querying the whole market
		mockUniverseMembersData = [];
		const evalSpy = vi.spyOn(factorLabApi, "evaluateFactorExpression").mockResolvedValue(MOCK_EVAL_RESULT);
		const corrSpy = vi
			.spyOn(factorLabApi, "computeFactorCorrelationMatrix")
			.mockRejectedValue(new Error("correlation backend 500"));
		const combineSpy = vi.spyOn(factorLabApi, "combineFactors").mockRejectedValue(new Error("combine backend 422"));

		// Historical QueryClock keeps Factor Lab independent window while leap-day start normalization stays valid
		useQueryClockStore.setState({ mode: "historical", asOfDate: "2024-02-29", phase: "POST_CLOSE" });
		renderWithQuery(<FactorLabPage />);
		const startInput = screen.getByLabelText("评估起始日") as HTMLInputElement;
		const endInput = screen.getByLabelText("评估截止日") as HTMLInputElement;
		expect(startInput.value).not.toBe("2021-02-29");
		expect(endInput.getAttribute("max")).toBeNull();

		fireEvent.click(screen.getByTestId("factor-open-universe-drawer"));
		const chooseButtons = await screen.findAllByRole("button", { name: "选用" });
		fireEvent.click(chooseButtons[0]!);
		fireEvent.click(screen.getByTestId("factor-eval-run"));
		expect(await screen.findByTestId("factor-pool-issue")).toHaveTextContent(/无有效成员|正在按分析截止日/);
		expect(screen.queryByTestId("factor-dsl-error")).toBeNull();
		expect(evalSpy).not.toHaveBeenCalled();

		// Clear empty universe via drawer, evaluate, verify stock mode excludes etf preset, chip toggle doesn't invert, and errors surface
		fireEvent.click(screen.getByTestId("factor-open-universe-drawer"));
		fireEvent.click(await screen.findByRole("button", { name: "清除过滤" }));
		fireEvent.keyDown(document, { key: "Escape" });
		fireEvent.click(screen.getByTestId("factor-eval-run"));
		await screen.findByTestId("factor-quadrant-diagnostics");
		fireEvent.click(screen.getByTestId("factor-view-tab-secondary"));

		fireEvent.click(screen.getByTestId("factor-subtab-combiner"));
		expect(screen.queryByTestId("combiner-pick-etf-slope-r2")).toBeNull();
		expect(screen.getByTestId("combiner-pick-small-cap-rev")).toHaveAttribute("aria-pressed", "true");

		// Uncheck down to <2 factors -> stays unchecked without inverting back to all
		fireEvent.click(screen.getByTestId("combiner-pick-small-cap-rev"));
		expect(screen.getByTestId("combiner-pick-small-cap-rev")).toHaveAttribute("aria-pressed", "false");
		fireEvent.click(screen.getByTestId("combiner-pick-current_factor"));
		expect(screen.getByTestId("combiner-pick-current_factor")).toHaveAttribute("aria-pressed", "false");
		expect(screen.getByTestId("factor-run-combine")).toBeDisabled();

		// Re-check -> trigger correlation & combine errors -> visible role=alert banners
		fireEvent.click(screen.getByTestId("combiner-pick-current_factor"));
		fireEvent.click(screen.getByTestId("combiner-pick-small-cap-rev"));
		fireEvent.click(screen.getByTestId("factor-run-correlation"));
		expect(await screen.findByTestId("factor-correlation-error")).toHaveTextContent("correlation backend 500");
		fireEvent.click(screen.getByTestId("factor-run-combine"));
		expect(await screen.findByTestId("factor-combine-error")).toHaveTextContent("combine backend 422");
		expect(corrSpy).toHaveBeenCalledTimes(1);
		expect(combineSpy).toHaveBeenCalledTimes(1);
	});

	it("exports Factor Lab IC CSV, toggles Open Research panel with default MSW handlers, and edits/deletes custom universe members", async () => {
		mockUniverseMembersData = [{ instrumentId: 1000001 }, { instrumentId: 1000002 }];
		mockUniverseUpdate.mockClear();
		mockUniverseRemove.mockClear();
		vi.spyOn(factorLabApi, "evaluateFactorExpression").mockResolvedValue(MOCK_EVAL_RESULT);
		const createUrlSpy = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:factor-ic-csv");
		const revokeUrlSpy = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
		const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});

		renderWithQuery(<FactorLabPage />);

		// Evaluate then export IC CSV
		fireEvent.click(screen.getByTestId("factor-eval-run"));
		await screen.findByTestId("factor-quadrant-diagnostics");
		fireEvent.click(screen.getByTestId("factor-export-csv-btn"));
		expect(createUrlSpy).toHaveBeenCalledTimes(1);
		expect(clickSpy).toHaveBeenCalledTimes(1);
		expect(revokeUrlSpy).toHaveBeenCalledWith("blob:factor-ic-csv");

		// Open SQLite custom factor library & external signals panel via default MSW handlers
		fireEvent.click(screen.getByTestId("factor-open-research-toggle"));
		expect(await screen.findByTestId("factor-open-research-panel")).toBeInTheDocument();
		fireEvent.change(screen.getByTestId("factor-library-name-input"), { target: { value: "default_msw_factor" } });
		fireEvent.click(screen.getByTestId("factor-library-save-btn"));
		const loadBtn = await screen.findByRole("button", { name: "载入" });
		fireEvent.click(loadBtn);
		fireEvent.change(screen.getByTestId("ext-signal-name-input"), { target: { value: "msw_sig" } });
		fireEvent.change(screen.getByTestId("ext-signal-path-input"), { target: { value: "/tmp/msw_sig.parquet" } });
		fireEvent.click(screen.getByTestId("ext-signal-register-btn"));
		const insertBtn = await screen.findByTestId("ext-signal-insert-msw_sig");
		fireEvent.click(insertBtn);
		fireEvent.click(screen.getByTestId("ext-signal-delete-msw_sig"));

		// Expand editor after evaluation auto-collapse, then select custom universe in drawer
		fireEvent.click(screen.getByTestId("factor-expand-editor-btn"));
		fireEvent.click(screen.getByTestId("factor-open-universe-drawer"));
		const chooseBtns = await screen.findAllByRole("button", { name: "选用" });
		fireEvent.click(chooseBtns[1]!);
		fireEvent.click(screen.getByTestId("factor-open-universe-drawer"));
		expect(await screen.findByTestId("factor-universe-member-editor")).toBeInTheDocument();
		fireEvent.click(screen.getByTestId("factor-universe-remove-member-1000001"));
		expect(mockUniverseUpdate).toHaveBeenCalled();
		fireEvent.click(screen.getByTestId("factor-universe-delete-btn"));
		expect(mockUniverseRemove).not.toHaveBeenCalled();
		fireEvent.click(screen.getByRole("button", { name: "确认删除 custom_core" }));
		expect(mockUniverseRemove).toHaveBeenCalledWith("custom_core", expect.anything());
	});
});
