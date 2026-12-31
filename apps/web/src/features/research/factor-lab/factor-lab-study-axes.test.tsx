import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { useEffect, useState } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { CommandPalette } from "@/components/shell";
import * as researchWorkspaceApi from "@/entities/query-clock";
import { useQueryClockStore } from "@/features/shell";
import { parseFactorLabRouteSearch, saveRecentResearchSnapshot } from "@/lib/recent-research";
import { server } from "@/test/setup-msw";
import * as factorLabApi from "../api/factor-lab";
import { universeKeys } from "../queries/universe-queries";
import { FactorLabPage } from "./factor-lab-page";

const mockNavigate = vi.fn();

vi.mock("@tanstack/react-router", () => ({
	useNavigate: () => mockNavigate,
}));

vi.mock("@/components/chart", () => ({
	ChartCockpit: ({
		chartId,
		ariaLabel,
		series,
	}: {
		chartId: string;
		ariaLabel: string;
		series?: readonly { readonly id: string; readonly label: string }[];
	}) => (
		<section
			data-testid={`mock-chart-${chartId}`}
			data-series-ids={(series ?? []).map((s) => s.id).join(",")}
			aria-label={ariaLabel}
		/>
	),
}));

vi.mock("../hooks/use-factor-catalog", () => ({
	useFactorCatalog: () => ({ isLoading: false, isError: false, data: [] }),
}));

const N3C_EVAL_RESULT: factorLabApi.FactorEvaluateResult = {
	expression: "cs_rank(fin.roe_ttm) - cs_rank(eq.close / ts_delay(eq.close, 20) - 1)",
	dependencies: ["fin.roe_ttm", "eq.close"],
	lookback: 20,
	elapsedMs: 240,
	nDates: 180,
	avgCrossSection: 300,
	latestDate: "2026-10-15",
	maskSummary: {
		totalRows: 54000,
		eligibleRows: 51000,
		excludedSt: 800,
		excludedSuspended: 600,
		excludedNewListing: 400,
		excludedOneWordLimit: 200,
		excludedBoard: 500,
		excludedLowAdv: 500,
		excludedUnlock: 0,
		excludedHolderReduce: 0,
		excludedEarningsLoss: 0,
	},
	meanRankIc: 0.036,
	icStd: 0.068,
	icIr: 0.53,
	icTStat: 2.9,
	icWinRate: 0.61,
	meanPearsonIc: 0.033,
	longOnlyTopAnnualReturn: 0.184,
	longOnlyExcessAnnual: 0.112,
	longOnlyNetExcessAnnual: 0.094,
	longOnlyExcessSharpe: 1.32,
	avgTopTurnover: 0.19,
	monotonicity: 0.78,
	dates: ["2026-01-30", "2026-02-27", "2026-03-31", "2026-06-30", "2026-08-31", "2026-09-30", "2026-10-15"],
	icSeries: [
		{ tradeDate: "2026-03-31", ic: -0.062, rollingIr: -0.2 },
		{ tradeDate: "2026-09-30", ic: 0.1, rollingIr: 0.72 },
	],
	monthlyIc: [
		{
			year: 2026,
			month: 1,
			days: 20,
			meanIc: 0.042,
			q5Return: 0.0234,
			regime: "oscillation",
			ruleVersion: "regime_rule_v1",
		},
		{
			year: 2026,
			month: 2,
			days: 18,
			meanIc: 0.088,
			q5Return: 0.0234,
			regime: "uptrend",
			ruleVersion: "regime_rule_v1",
		},
		{
			year: 2026,
			month: 3,
			days: 22,
			meanIc: -0.062,
			regime: "crash",
			q4Return: 0.02,
			q5Return: -0.01,
			ruleVersion: "regime_rule_v1",
		},
		{
			year: 2026,
			month: 6,
			days: 21,
			meanIc: -0.048,
			regime: "crash",
			q4Return: 0.01,
			q5Return: -0.02,
			ruleVersion: "regime_rule_v1",
		},
		{
			year: 2026,
			month: 8,
			days: 21,
			meanIc: 0.075,
			q5Return: 0.0234,
			regime: "uptrend",
			ruleVersion: "regime_rule_v1",
		},
		{
			year: 2026,
			month: 9,
			days: 20,
			meanIc: 0.1,
			regime: "crash",
			q4Return: 0.04,
			q5Return: 0.018,
			ruleVersion: "regime_rule_v1",
		},
		{
			year: 2026,
			month: 10,
			days: 10,
			meanIc: 0.034,
			q5Return: 0.0234,
			regime: "oscillation",
			ruleVersion: "regime_rule_v1",
		},
	],
	annualIcMatrix: [{ year: 2026, meanIc: 0.036, icIr: 0.53, hitRate: 0.61, days: 180 }],
	famaMacbeth: { meanSlope: 0.003, nwTStat: 2.4, pValue: 0.017, periods: 180, nwLags: 5, rSquaredAvg: 0.018 },
	quantiles: [
		{ quantile: 1, annualReturn: -0.04, meanPeriodReturn: -0.002, avgCount: 60 },
		{ quantile: 2, annualReturn: 0.02, meanPeriodReturn: 0.001, avgCount: 60 },
		{ quantile: 3, annualReturn: 0.06, meanPeriodReturn: 0.002, avgCount: 60 },
		{ quantile: 4, annualReturn: 0.15, meanPeriodReturn: 0.005, avgCount: 60 },
		{ quantile: 5, annualReturn: 0.13, meanPeriodReturn: 0.004, avgCount: 60 },
	],
	quantileNav: {
		Q1: [1, 0.99, 0.98, 0.97, 0.96, 0.96, 0.95],
		Q4: [1, 1.03, 1.04, 1.08, 1.11, 1.13, 1.15],
		Q5: [1, 1.068, 1.045, 1.057, 1.12, 1.155, 1.184],
	},
	longOnlyExcessNav: [1, 1.03, 1.02, 1.03, 1.07, 1.09, 1.112],
	longOnlyNetExcessNav: [1, 1.025, 1.015, 1.02, 1.055, 1.075, 1.094],
	holdingPeriod: 5,
	decayHorizons: [1, 5, 10, 20],
	horizonDecay: [
		{ horizon: 1, meanIc: 0.021, icIr: 0.31, longOnlyExcessAnnual: 0.05 },
		{ horizon: 5, meanIc: 0.036, icIr: 0.53, longOnlyExcessAnnual: 0.112 },
		{ horizon: 10, meanIc: 0.029, icIr: 0.44, longOnlyExcessAnnual: 0.088 },
		{ horizon: 20, meanIc: -0.008, icIr: -0.12, longOnlyExcessAnnual: -0.014 },
	],
	rankAutocorrelation: [{ lag: 1, autocorr: 0.84 }],
	regimeIc: [
		{ regime: "erp_high", meanIc: -0.035, icIr: -0.42, longOnlyExcessAnnual: -0.06, days: 60 },
		{ regime: "erp_low", meanIc: 0.072, icIr: 0.91, longOnlyExcessAnnual: 0.18, days: 80 },
		{ regime: "erp_neutral", meanIc: 0.031, icIr: 0.45, longOnlyExcessAnnual: 0.07, days: 40 },
	],
	regimeDimension: "erp",
	regimeSource: "macro_quadrant",
	regimeFallbackReason: null,
	topHoldings: [],
	bottomHoldings: [],
	industryDeviations: [],
	mcapDeviations: [],
};

function renderWithQuery(ui: ReactNode) {
	const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
	return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

describe("Stage N3C Factor Lab: 3-axis decoupling, 3 inline questions, keyboard IC, ablation & falsified archive", () => {
	beforeEach(() => {
		vi.restoreAllMocks();
		mockNavigate.mockReset();
		useQueryClockStore.getState().reset();
		vi.spyOn(factorLabApi, "evaluateFactorExpression").mockResolvedValue(N3C_EVAL_RESULT);
	});

	it("validates ?month=YYYY-MM and ?studyId in parseFactorLabRouteSearch", () => {
		expect(parseFactorLabRouteSearch({ month: "2026-09", studyId: "study-1" })).toEqual({
			month: "2026-09",
			studyId: "study-1",
		});
		expect(parseFactorLabRouteSearch({ month: "2026-13" })).toEqual({});
		expect(parseFactorLabRouteSearch({ month: "invalid" })).toEqual({});
	});

	it.each([
		{
			holdingPeriod: 20,
			rates: [0.004265, 0.01593671, 0.01585535, 0.01430443, 0.03150379, 0.0461286, 0.02786027],
			removed: ["2026-03", "2026-04"],
			summary: "16.60% → 压力 8.06%",
		},
		{
			holdingPeriod: 5,
			rates: [0.00231152, 0.00136725, 0.00118202, 0.00263124, 0.0004784, 0.02288393, 0.02553877],
			removed: ["2026-04", "2026-05"],
			summary: "5.74% → 压力 0.80%",
		},
	])(
		"preserves every monthly Q5 point in the $holdingPeriod-session evaluation",
		async ({ holdingPeriod, rates, removed, summary }) => {
			const user = userEvent.setup();
			const monthlyIc = N3C_EVAL_RESULT.monthlyIc.map((point, i) => ({
				...point,
				year: i < 2 ? 2025 : 2026,
				month: ((i + 10) % 12) + 1,
				q5Return: rates[i] ?? null,
			}));
			vi.spyOn(factorLabApi, "evaluateFactorExpression").mockResolvedValue({
				...N3C_EVAL_RESULT,
				holdingPeriod,
				dates: ["2025-11-28", "2025-12-31", "2026-01-30", "2026-02-27", "2026-03-31", "2026-04-30", "2026-05-29"],
				monthlyIc,
			});
			const compute = vi.spyOn(researchWorkspaceApi, "computeFactorConcentrationAblation");
			renderWithQuery(<FactorLabPage />);
			await user.click(screen.getByTestId("factor-eval-run"));
			await user.click(await screen.findByTestId("factor-top2-ablation-toggle"));
			expect(await screen.findByTestId("factor-ablation-summary")).toHaveTextContent(summary);
			const call = compute.mock.settledResults[0];
			if (call?.type !== "fulfilled") throw new Error("Missing pressure curve");
			const result = call.value.ablation;
			expect(result.ablated_months).toEqual(removed);
			let full = 1,
				stressed = 1;
			for (const [index, rate] of rates.entries()) {
				const month = new Date(Date.UTC(2025, 10 + index, 1)).toISOString().slice(0, 7);
				full *= 1 + rate;
				if (!removed.includes(month)) stressed *= 1 + rate;
				const row = result.curve_points[index];
				expect(row).toMatchObject({ month, q5_return_rate: rate, is_ablated: removed.includes(month) });
				expect(row?.full_q5_nav).toBeCloseTo(full, 7);
				expect(row?.ablated_q5_nav).toBeCloseTo(stressed, 7);
			}
		},
	);

	it("explains the negative concentration using unrounded Q5 returns and labels both NAV endpoints", async () => {
		const rates = [0.02, 0.012020198, -0.0162962075, 0, -0.0323, 0, 0];
		const monthlyIc = N3C_EVAL_RESULT.monthlyIc.map((point, i) => ({
			...point,
			month: i + 1,
			meanIc: i === 4 ? -0.117 : point.meanIc,
			q4Return: i === 4 ? -0.0181 : null,
			q5Return: rates[i] ?? null,
		}));
		vi.spyOn(factorLabApi, "evaluateFactorExpression").mockResolvedValue({
			...N3C_EVAL_RESULT,
			monthlyIc,
			dates: ["2026-01-30", "2026-02-27", "2026-03-31", "2026-04-30", "2026-05-29", "2026-06-30", "2026-07-31"],
			quantileNav: { Q5: [1.02, 1.0322606, 1.01544, 1.01544, 0.98264, 0.98264, 0.98264] },
		});
		renderWithQuery(<FactorLabPage initialMonth="2026-05" />);
		fireEvent.click(screen.getByTestId("factor-eval-run"));
		fireEvent.click(await screen.findByTestId("factor-top2-ablation-toggle"));
		const summary = await screen.findByTestId("factor-ablation-summary");
		expect(summary).toHaveTextContent("收益置零 · 2026-01、2026-02");
		expect(summary).toHaveTextContent("全样本 -1.74% → 压力 -4.81%");
		expect(summary).toHaveTextContent("压力变化 −3.07 pp");
		expect(summary).toHaveTextContent("原收益 − 压力收益 = +3.07 pp");
		expect(summary).toHaveTextContent("集中度 −176.9%");
		expect(summary).toHaveTextContent("原收益为负");
		expect(summary).toHaveTextContent("未舍入");
		expect(summary).toHaveTextContent("Q5 期末净值 0.983 → 压力 0.952");
		expect(screen.getByTestId("factor-monthly-ic-readout")).toHaveTextContent("IC −0.117");
		expect(screen.getByTestId("holding-decay-bracket")).toHaveTextContent("+1.42 pp");
	});

	it.each([
		[null, "集中度不可计算，原收益为零或接近零"],
		[0, "集中度 0.0%"],
		[1, "集中度 +100.0%"],
	] as const)("keeps the analysis-layer ratio %s when the displayed return rounds to zero", async (ratio, label) => {
		const rates = ratio === null ? [0, 0] : ratio === 0 ? [0, 0, -2e-11] : [2e-11, 0];
		const monthlyIc = N3C_EVAL_RESULT.monthlyIc
			.slice(0, rates.length)
			.map((point, index) => ({ ...point, q5Return: rates[index] ?? null }));
		vi.spyOn(factorLabApi, "evaluateFactorExpression").mockResolvedValue({
			...N3C_EVAL_RESULT,
			monthlyIc,
			dates: N3C_EVAL_RESULT.dates.slice(0, rates.length),
		});
		renderWithQuery(<FactorLabPage />);
		fireEvent.click(screen.getByTestId("factor-eval-run"));
		fireEvent.click(await screen.findByTestId("factor-top2-ablation-toggle"));
		const summary = await screen.findByTestId("factor-ablation-summary");
		expect(summary).toHaveTextContent("全样本 0.00%");
		expect(summary).toHaveTextContent(label);
	});

	it("keeps failed-only at zero of two through color and pin changes, with a missing benchmark separate", async () => {
		const user = userEvent.setup();
		const monthlyIc = N3C_EVAL_RESULT.monthlyIc.map((row, index) => ({
			...row,
			meanIc: index === 0 ? 0 : 0.03,
			regime: index < 2 ? "crash" : index === 6 ? "undetermined" : "uptrend",
			regimeReason: index === 6 ? "基准缺测" : null,
		}));
		vi.spyOn(factorLabApi, "evaluateFactorExpression").mockResolvedValue({ ...N3C_EVAL_RESULT, monthlyIc });
		renderWithQuery(<FactorLabPage />);
		await user.click(screen.getByTestId("factor-eval-run"));
		await user.click(await screen.findByTestId("factor-axis-scope-failed_only"));
		const panel = screen.getByTestId("factor-research-questions");
		expect(panel).toHaveTextContent("末月预览 2026-10");
		expect(panel).toHaveTextContent("急跌时，因子有几个月失效？");
		expect(panel).toHaveTextContent("过滤后 IC 待对照");
		expect(panel).toHaveTextContent("基准缺测");
		expect(screen.getByText("未固定对照月")).toBeVisible();
		await user.click(screen.getByRole("button", { name: "固定 2026-10" }));
		expect(screen.queryByText("未固定对照月")).toBeNull();
		for (const display of ["none", "上行", "震荡"]) {
			await user.click(screen.getByTestId(`factor-axis-regime-${display}`));
			expect(screen.getByTestId("factor-axis-scope-failed_only")).toHaveTextContent("(0/2)");
			expect(panel).toHaveTextContent("环境覆盖 2/7");
			expect(panel).toHaveTextContent("已固定 2026-10");
		}
		await user.selectOptions(screen.getByLabelText("验证环境"), "修复");
		expect(screen.getByTestId("factor-axis-scope-failed_only")).toHaveTextContent("—");
		expect(panel).toHaveTextContent("有未判定月份");
		expect(panel).not.toHaveTextContent("0/0");
	});
	it("never reuses a late pressure curve after switching from 5 to 20 sessions", async () => {
		const user = userEvent.setup();
		const twenty = {
			...N3C_EVAL_RESULT,
			holdingPeriod: 20,
			monthlyIc: N3C_EVAL_RESULT.monthlyIc.map((m) => ({ ...m, q5Return: m.month === 3 ? 0.12 : 0.01 })),
		};
		vi.spyOn(factorLabApi, "evaluateFactorExpression")
			.mockResolvedValueOnce(N3C_EVAL_RESULT)
			.mockResolvedValueOnce(twenty);
		const release: { done?: () => void } = {};
		const gate = new Promise<void>((resolve) => {
			release.done = resolve;
		});
		const compute = researchWorkspaceApi.computeFactorConcentrationAblation;
		const spy = vi
			.spyOn(researchWorkspaceApi, "computeFactorConcentrationAblation")
			.mockImplementationOnce(async (input) => {
				const old = await compute(input);
				await gate;
				return old;
			});
		renderWithQuery(<FactorLabPage />);
		await user.click(screen.getByTestId("factor-eval-run"));
		await user.click(await screen.findByTestId("factor-top2-ablation-toggle"));
		await user.click(screen.getByTestId("factor-horizon-btn-20"));
		await user.click(await screen.findByTestId("factor-top2-ablation-toggle"));
		expect(await screen.findByTestId("factor-ablation-summary")).toHaveTextContent("2026-03");
		await act(async () => {
			release.done?.();
			await spy.mock.results[0]?.value;
		});
		expect(screen.getByTestId("factor-ablation-summary")).toHaveTextContent("2026-03");
		expect(spy).toHaveBeenCalledTimes(2);
	});

	it("keeps a removed recent pool blocked even after closing the resume banner", async () => {
		saveRecentResearchSnapshot(
			{
				title: "旧池研究",
				kind: "factor",
				href: "/research/factors?resume=1",
				dateRange: "2026-01-01 → 2026-10-15",
				baselineLabel: "原收益",
				variantLabel: "压力收益",
				dates: ["2026-10-15"],
				baselineValues: [1],
				variantValues: [1],
				factorResumeContext: {
					expression: "eq.close",
					assetClass: "stock",
					holdingPeriod: 20,
					universeId: "deleted_pool",
					universeName: "旧池",
					startDate: "2026-01-01",
					endDate: "2026-10-15",
					bottomTab: "cross-section",
					summary: null,
				},
			},
			{ force: true },
		);
		renderWithQuery(<FactorLabPage resumeFromRecent />);
		fireEvent.click(screen.getByTestId("factor-lab-resumed-rerun-btn"));
		await waitFor(() =>
			expect(screen.getByTestId("factor-pool-issue")).toHaveTextContent("原资产池 deleted_pool 尚未匹配"),
		);
		fireEvent.click(screen.getByRole("button", { name: "收起" }));
		fireEvent.click(screen.getByTestId("factor-eval-run"));
		expect(factorLabApi.evaluateFactorExpression).not.toHaveBeenCalled();
		expect(mockNavigate).not.toHaveBeenCalled();
	});

	it("blocks a successful response for a different saved study", async () => {
		server.use(
			http.get("/api/v1/research/study-drafts/second", () =>
				HttpResponse.json({
					data: {
						study_id: "first",
						formula: "eq.close",
						universe_scope: "all_stock",
						start_date: "2026-01-01",
						end_date: "2026-06-05",
						validation_scope: "full",
						origin_snapshot: {},
						observation_months: [],
						ablated_months: [],
						requires_reevaluation: true,
					},
				}),
			),
		);
		renderWithQuery(<FactorLabPage initialStudyId="second" />);
		expect(await screen.findByText(/指定研究草稿读取失败/)).toBeInTheDocument();
		expect(screen.queryByText(/原研究的验证条件待核/)).not.toBeInTheDocument();
		await userEvent.click(screen.getByTestId("factor-eval-run"));
		expect(factorLabApi.evaluateFactorExpression).not.toHaveBeenCalled();
	});
	it("retains an old judgment without a horizon and requires a separate trial before using current parameters", async () => {
		server.use(
			http.get("/api/v1/research/study-drafts/unknown-period", () =>
				HttpResponse.json({
					data: {
						study_id: "unknown-period",
						question_type: "concentration",
						preset_key: "custom-factor",
						universe_scope: "all_stock",
						formula: "eq.close",
						start_date: "2025-10-01",
						end_date: "2026-10-15",
						validation_scope: "full",
						active_month: "2026-03",
						observation_months: ["2026-03"],
						ablated_months: ["2026-01", "2026-02"],
						origin_snapshot: { asset_class: "stock", pinned_month: "2026-05" },
						scope_evaluation: {
							validation_scope: "full",
							rows: [{ month: "2026-03", raw_ic: 0, post_filter_ic: null, included: true }],
							mean_ic_delta: null,
						},
					},
				}),
			),
		);
		renderWithQuery(<FactorLabPage initialStudyId="unknown-period" />);
		await screen.findByText(/缺少有效的原持有期/);
		fireEvent.click(screen.getByTestId("factor-eval-run"));
		expect(factorLabApi.evaluateFactorExpression).not.toHaveBeenCalled();
		expect(screen.getByTestId("saved-observation-2026-03")).toHaveTextContent("0.000");
		fireEvent.click(screen.getByRole("button", { name: "改用当前参数独立试算" }));
		fireEvent.click(screen.getByTestId("factor-eval-run"));
		await screen.findByTestId("factor-collapsed-summary-bar");
		const source = screen.getByText(/独立试算，未修改原研究或策略/);
		expect(source).toHaveTextContent("收益是否依赖少数月份？");
		expect(source).toHaveTextContent("未绑定策略版本");
		expect(source).toHaveTextContent("持有期待核");
		expect(source).toHaveTextContent("原固定 2026-05");
		expect(source).toHaveTextContent("原压力置零 2026-01、2026-02");
		expect(screen.getByTestId("factor-top2-ablation-toggle")).toHaveTextContent("剔除表现最好的两个月");
		expect(mockNavigate).not.toHaveBeenCalled();
	});

	it("reloads the requested study instead of using a cached copy after its formula changes or it disappears", async () => {
		const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: 60000 } } });
		const open = () =>
			render(
				<QueryClientProvider client={client}>
					<FactorLabPage initialStudyId="changing" />
				</QueryClientProvider>,
			);
		let formula: string | null = "eq.close";
		server.use(
			http.get("/api/v1/research/study-drafts/changing", () =>
				formula === null
					? new HttpResponse(null, { status: 404 })
					: HttpResponse.json({
							data: {
								study_id: "changing",
								formula,
								universe_scope: "all_stock",
								start_date: "2026-01-01",
								end_date: "2026-06-05",
								validation_scope: "full",
								origin_snapshot: {
									holding_period: 20,
									mask: factorLabApi.DEFAULT_FACTOR_MASK,
									preprocess: factorLabApi.DEFAULT_FACTOR_PREPROCESS,
									regime_dimension: "erp",
								},
								observation_months: [],
								ablated_months: [],
								requires_reevaluation: true,
							},
						}),
			),
		);
		const first = open();
		await screen.findByText(/原研究的验证条件待核/);
		first.unmount();
		formula = "eq.open";
		const changed = open();
		await waitFor(() =>
			expect(screen.getByRole("textbox", { name: /Polars 跨表 DSL 表达式/ })).toHaveTextContent("eq.open"),
		);
		changed.unmount();
		formula = null;
		open();
		await screen.findByText(/指定研究草稿读取失败/);
		expect(screen.queryByText(/原研究的验证条件待核/)).toBeNull();
		fireEvent.click(screen.getByTestId("factor-eval-run"));
		expect(factorLabApi.evaluateFactorExpression).not.toHaveBeenCalled();
	});
	it("rechecks a restored pool at the saved cutoff without editing the study or falling back to another pool", async () => {
		const pool = { universe_id: "saved", name: "原池", universe_type: "custom" };
		const other = { ...pool, universe_id: "other" };
		let available = false;
		let members: number[] | null = [1, 3];
		const dates: string[] = [];
		server.use(
			http.get("/api/v1/research/study-drafts/pool", () =>
				HttpResponse.json({
					data: {
						study_id: "pool",
						preset_key: "s",
						universe_scope: "saved",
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
						},
						validation_scope: "full",
						observation_months: ["2026-03"],
						ablated_months: [],
						scope_evaluation: {
							validation_scope: "full",
							rows: [{ month: "2026-03", raw_ic: 0.02, post_filter_ic: null, included: true }],
							mean_ic_delta: null,
						},
					},
				}),
			),
			http.get("/api/v1/markets/universes", () => HttpResponse.json({ data: available ? [other, pool] : [other] })),
			http.get("/api/v1/markets/universes/saved/members", ({ request }) => {
				dates.push(new URL(request.url).searchParams.get("as_of_date") ?? "");
				return members
					? HttpResponse.json({ data: members.map((instrument_id) => ({ instrument_id })) })
					: new HttpResponse(null, { status: 503 });
			}),
		);
		useQueryClockStore.setState({ mode: "historical", asOfDate: "2026-05-08", phase: "POST_CLOSE" });
		const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: 60_000 } } });
		const open = () =>
			render(
				<QueryClientProvider client={client}>
					<FactorLabPage initialStudyId="pool" initialMonth="2026-03" />
				</QueryClientProvider>,
			);
		const first = open();
		const run = () => fireEvent.click(screen.getByTestId("factor-eval-run"));
		const retry = async () => fireEvent.click(await screen.findByRole("button", { name: "重查原池" }));
		await waitFor(() => expect(screen.getByTestId("factor-pool-issue")).toHaveTextContent("原资产池 saved 尚未匹配"));
		run();
		fireEvent.click(screen.getByTestId("factor-open-universe-drawer"));
		expect(await screen.findByRole("dialog")).toHaveTextContent("原池 saved · 截至 2026-06-05");
		await userEvent.keyboard("{Escape}");
		available = true;
		await retry();
		await screen.findByText(/原池成员已变化/);
		run();
		members = [2, 1];
		await retry();
		await screen.findByText(/原池成员已核对/);
		fireEvent.click(screen.getByText("查看成员依据"));
		expect(screen.getByText("1,2")).toBeVisible();
		members = null;
		await retry();
		await waitFor(() => expect(screen.getByTestId("factor-pool-issue")).toHaveTextContent(/读取失败/));
		expect(screen.queryByText(/原池成员已核对/)).toBeNull();
		run();
		expect(factorLabApi.evaluateFactorExpression).not.toHaveBeenCalled();
		members = [1, 2];
		await retry();
		await screen.findByText(/原池成员已核对/);
		expect(screen.getByTestId("saved-observation-2026-03")).toHaveAttribute("aria-selected", "true");
		fireEvent.click(screen.getByTestId("factor-open-universe-drawer"));
		await screen.findByText(/成员 2 只（截至 2026-06-05）/);
		await userEvent.keyboard("{Escape}");
		expect([...new Set(dates)]).toEqual(["2026-06-05"]);
		run();
		await waitFor(() => expect(factorLabApi.evaluateFactorExpression).toHaveBeenCalledTimes(1));
		expect(vi.mocked(factorLabApi.evaluateFactorExpression).mock.calls[0]?.[0]).toMatchObject({
			expression: "eq.close",
			holdingPeriod: 20,
			instrumentIds: [1, 2],
			endDate: "2026-06-05",
		});
		await screen.findByTestId("factor-collapsed-summary-bar");
		available = false;
		await act(() => client.invalidateQueries({ queryKey: universeKeys.list() }));
		await waitFor(() =>
			expect(screen.getByTestId("factor-collapsed-summary-bar")).toHaveTextContent("原池待核 · saved"),
		);
		expect(screen.getByTestId("factor-collapsed-summary-bar")).not.toHaveTextContent("A 股全市场");
		first.unmount();
		available = true;
		members = [];
		const empty = open();
		await waitFor(() => expect(screen.getByTestId("factor-pool-issue")).toHaveTextContent("无有效成员"));
		run();
		empty.unmount();
		available = false;
		open();
		await waitFor(() => expect(screen.getByTestId("factor-pool-issue")).toHaveTextContent("原资产池 saved 尚未匹配"));
		run();
		expect(factorLabApi.evaluateFactorExpression).toHaveBeenCalledTimes(1);
	});
	it("reopens the exact stored month without broadening a missing custom universe", async () => {
		const user = userEvent.setup();
		server.use(
			http.get("/api/v1/research/study-drafts/custom", () =>
				HttpResponse.json({
					data: {
						study_id: "custom",
						preset_key: "s",
						universe_scope: "custom_removed",
						start_date: "2025-11-03",
						end_date: "2026-06-05",
						formula: "-ts_pct_change(eq.close, 5)",
						origin_snapshot: { target_regime: "急跌", holding_period: 20, asset_class: "stock" },
						validation_scope: "failed_only",
						regime_highlight: "上行",
						active_month: "2026-03",
						observation_months: ["2026-03", "2026-05"],
						ablated_months: ["2026-05"],
						scope_evaluation: {
							validation_scope: "failed_only",
							target_regime: "crash",
							scope_ratio_label: "1 / 2",
							coverage_ratio_label: "2 / 2",
							paired_ratio_label: "0 / 1",
							mean_ic_delta: null,
							rows: [
								{
									month: "2026-03",
									raw_ic: -0.03,
									q5_return: 0.025,
									post_filter_ic: null,
									regime: "crash",
									included: true,
								},
								{
									month: "2026-05",
									q5_return: 0.05,
									raw_ic: 0.1,
									post_filter_ic: null,
									regime: "crash",
									included: false,
									exclusion_reason: "读数为正",
								},
							],
						},
					},
				}),
			),
		);
		renderWithQuery(<FactorLabPage initialStudyId="custom" initialMonth="2026-05" />);
		const row = await screen.findByTestId("saved-observation-2026-05");
		expect(row).toHaveTextContent("收益置零");
		expect(screen.queryByTestId("factor-lab-empty-state")).toBeNull();
		expect(await screen.findByText("1.07625000 / 1.02500000")).toBeInTheDocument();
		expect(screen.getByRole("button", { name: "2026-05" })).toHaveFocus();
		await user.click(screen.getByText(/查看保存时的压力试算/));
		expect(screen.getByTestId("factor-ablation-summary")).toBeVisible();
		expect(screen.getByTestId("factor-ablation-summary")).toHaveTextContent("收益置零 · 2026-05");
		expect(screen.getByRole("region", { name: "保存的研究月表" })).toHaveTextContent("配对变化未知");
		await user.click(screen.getByRole("button", { name: "2026-05" }));
		await user.keyboard("{Home}");
		await waitFor(() => expect(screen.getByRole("button", { name: "2026-03" })).toHaveFocus());
		await user.keyboard("{End}");
		await waitFor(() => expect(screen.getByRole("button", { name: "2026-05" })).toHaveFocus());
		expect(row).toHaveTextContent("+0.100");
		expect(row).toHaveTextContent("读数为正");
		expect(row).toHaveTextContent("待对照");
		await user.click(screen.getByTestId("factor-eval-run"));
		expect(factorLabApi.evaluateFactorExpression).not.toHaveBeenCalled();
		expect(screen.getByTestId("saved-observation-2026-03")).toHaveTextContent("-0.030");
		fireEvent.keyDown(screen.getByRole("button", { name: "2026-05" }), { key: "ArrowLeft" });
		await waitFor(() => expect(screen.getByRole("button", { name: "2026-03" })).toHaveFocus());
		fireEvent.keyDown(screen.getByRole("button", { name: "2026-03" }), { key: "ArrowRight" });
		await waitFor(() => expect(screen.getByRole("button", { name: "2026-05" })).toHaveFocus());
	});
	it("refuses to compound only the months with an IC when another Q5 month has NAV", async () => {
		vi.spyOn(factorLabApi, "evaluateFactorExpression").mockResolvedValue({
			...N3C_EVAL_RESULT,
			monthlyIc: N3C_EVAL_RESULT.monthlyIc.filter((item) => item.month !== 3),
		});
		renderWithQuery(<FactorLabPage />);
		fireEvent.click(screen.getByTestId("factor-eval-run"));
		expect(await screen.findByTestId("factor-top2-ablation-toggle")).toBeDisabled();
		expect(screen.getByTestId("factor-research-questions")).toHaveTextContent("2026-03 的月度 IC");
	});
	it("retains the same validation and pin on reversible edits without re-evaluation", async () => {
		const user = userEvent.setup();
		const evalSpy = vi.spyOn(factorLabApi, "evaluateFactorExpression").mockResolvedValue(N3C_EVAL_RESULT);
		renderWithQuery(<FactorLabPage />);
		await user.click(screen.getByTestId("factor-eval-run"));
		await user.click(await screen.findByRole("button", { name: "固定 2026-10" }));
		await user.click(screen.getByRole("button", { name: "排除 2026-10 验证" }));
		await user.click(screen.getByTestId("factor-expand-editor-btn"));
		const end = screen.getByLabelText("评估截止日");
		if (!(end instanceof HTMLInputElement)) throw new Error("评估截止日缺少输入框");
		const initial = end.value;
		fireEvent.change(end, { target: { value: initial === "2026-04-30" ? "2026-04-29" : "2026-04-30" } });
		await user.click(screen.getByTestId("factor-collapse-editor-btn"));
		expect(await screen.findByTestId("factor-stale-inputs-badge")).toBeInTheDocument();
		await user.click(screen.getByTestId("factor-expand-editor-btn"));
		fireEvent.change(screen.getByLabelText("评估截止日"), { target: { value: initial } });
		expect(await screen.findByTestId("factor-research-questions")).toHaveTextContent("已固定 2026-10");
		expect(screen.getByRole("button", { name: "恢复 2026-10 验证" })).toBeEnabled();
		expect(evalSpy).toHaveBeenCalledTimes(1);
	});
	it("requires a real chart session for every pressure month", async () => {
		const user = userEvent.setup();
		vi.spyOn(factorLabApi, "evaluateFactorExpression").mockResolvedValue({
			...N3C_EVAL_RESULT,
			dates: N3C_EVAL_RESULT.dates.slice(1),
		});
		renderWithQuery(<FactorLabPage />);
		await user.click(screen.getByTestId("factor-eval-run"));
		expect(await screen.findByTestId("factor-top2-ablation-toggle")).toBeDisabled();
		expect(screen.getByTestId("factor-research-questions")).toHaveTextContent("缺少 2026-01 的净值日期");
	});
	it("does not invent a session date when an entire Q5 month has no NAV", async () => {
		const user = userEvent.setup();
		vi.spyOn(factorLabApi, "evaluateFactorExpression").mockResolvedValue({
			...N3C_EVAL_RESULT,
			quantileNav: { "5": [1, 1.068, null, 1.057, 1.12, 1.155, 1.184] },
		});
		renderWithQuery(<FactorLabPage />);
		await user.click(screen.getByTestId("factor-eval-run"));
		expect(await screen.findByTestId("factor-top2-ablation-toggle")).toBeDisabled();
		expect(screen.getByTestId("factor-research-questions")).toHaveTextContent("缺少 2026-03 的净值日期");
	});
	it("leaves no simulated current month, ratio or draft when observations are unavailable", async () => {
		vi.spyOn(factorLabApi, "evaluateFactorExpression").mockResolvedValue({ ...N3C_EVAL_RESULT, monthlyIc: [] });
		renderWithQuery(<FactorLabPage />);
		await userEvent.click(screen.getByTestId("factor-eval-run"));
		const panel = await screen.findByTestId("factor-research-questions");
		expect(screen.getAllByText(/暂无有效月份/)).toHaveLength(2);
		expect(panel).not.toHaveTextContent("0/0");
		expect(screen.getByTestId("factor-save-study-draft")).toBeDisabled();
		expect(screen.queryByTestId("factor-monthly-ic-slider")).toBeNull();
	});
	it("keeps pinned IC and Q4/Q5 readings separate from the last preview and hover", async () => {
		const user = userEvent.setup();
		renderWithQuery(<FactorLabPage initialMonth="2026-03" />);
		await user.click(screen.getByTestId("factor-eval-run"));
		const pin = await screen.findByRole("button", { name: "固定 2026-03" });
		const status = screen.getByText("未固定，Q4 / Q5 跟随当前月");
		await user.click(pin);
		expect(status).toHaveTextContent("已固定 2026-03 · IC −0.062");
		const slider = screen.getByTestId("factor-monthly-ic-slider");
		fireEvent.keyDown(slider, { key: "End" });
		const readout = screen.getByTestId("factor-monthly-ic-readout");
		expect(readout).toHaveTextContent("观察月 2026-10 IC +0.034");
		expect(readout).toHaveTextContent("已固定 2026-03 IC −0.062");
		const september = slider.querySelector('[data-month-ym="2026-09"]');
		if (!september) throw new Error("Missing September observation");
		fireEvent.pointerMove(september);
		expect(readout).toHaveTextContent("悬停 2026-09 IC +0.100");
		const panel = screen.getByTestId("factor-research-questions");
		expect(panel).toHaveTextContent("已固定 2026-03 · IC −0.062");
		const inset = screen.getByTestId("factor-q4q5-inversion-inset");
		expect(inset).toHaveTextContent("固定月 2026-03");
		expect(inset).toHaveTextContent("Q4 − Q5 = +3.00 pp");
		fireEvent.pointerLeave(slider);
		expect(inset).toHaveTextContent("固定月 2026-03");
		await user.click(screen.getByRole("button", { name: "取消固定 2026-03" }));
		expect(inset).toHaveTextContent("当前月缺少");
		expect(status).toHaveTextContent("未固定，Q4 / Q5 跟随当前月");
	});

	it("keeps an observation pinned while browsing, and refuses incomplete Q5 series", async () => {
		const user = userEvent.setup();
		vi.spyOn(factorLabApi, "evaluateFactorExpression").mockResolvedValue({
			...N3C_EVAL_RESULT,
			monthlyIc: N3C_EVAL_RESULT.monthlyIc.map((m) => (m.month === 1 ? { ...m, q5Return: null } : m)),
		});
		renderWithQuery(<FactorLabPage />);
		await user.click(screen.getByTestId("factor-eval-run"));
		const current = await screen.findByTestId("factor-monthly-ic-readout");
		expect(current).toHaveTextContent("末月预览 2026-10");
		await user.click(screen.getByRole("button", { name: "固定 2026-10" }));
		const slider = screen.getByTestId("factor-monthly-ic-slider");
		fireEvent.keyDown(slider, { key: "Home" });
		expect(current).toHaveTextContent("2026-01");
		expect(current).toHaveTextContent("已固定 2026-10");
		const march = slider.querySelector('[data-month-ym="2026-03"]');
		if (!march) throw new Error("Missing March observation");
		fireEvent.pointerMove(march);
		expect(current).toHaveTextContent("悬停 2026-03");
		expect(screen.getByTestId("factor-research-questions")).toHaveTextContent("悬停 2026-03");
		expect(current).toHaveTextContent("已固定 2026-10");
		fireEvent.pointerLeave(slider);
		expect(current).toHaveTextContent("观察月 2026-01");
		fireEvent.click(march);
		expect(slider).toHaveFocus();
		expect(current).toHaveTextContent("观察月 2026-03");
		expect(current).toHaveTextContent("已固定 2026-10");
		expect(screen.getByTestId("factor-research-questions")).toHaveTextContent("已固定 2026-10");
		expect(screen.getByTestId("factor-top2-ablation-toggle")).toBeDisabled();
		expect(screen.getByTestId("factor-research-questions")).toHaveTextContent("缺少 2026-01 的 Q5");
		await user.click(screen.getByRole("button", { name: "取消固定 2026-10" }));
		expect(screen.getByTestId("factor-research-questions")).not.toHaveTextContent("已固定");
	});

	it("decouples regime highlight, observation month, and validation scope without cross-resetting", async () => {
		const user = userEvent.setup();
		renderWithQuery(<FactorLabPage initialMonth="2026-09" />);

		await user.click(screen.getByTestId("factor-eval-run"));
		const slider = await screen.findByTestId("factor-monthly-ic-slider");
		expect(slider).toHaveAttribute("aria-valuetext", expect.stringContaining("2026-09"));
		expect(document.activeElement).toBe(slider);

		// Axis 1: change regime highlight -> must NOT reset observation month or validation scope
		await user.click(screen.getByTestId("factor-axis-regime-急跌"));
		expect(screen.getByTestId("factor-axis-regime-急跌")).toHaveAttribute("aria-pressed", "true");
		expect(screen.getByTestId("factor-monthly-ic-slider")).toHaveAttribute(
			"aria-valuetext",
			expect.stringContaining("2026-09"),
		);

		// Axis 3: change validation scope to 2/3 -> must NOT reset regime highlight or observation month
		await user.click(screen.getByTestId("factor-axis-scope-failed_only"));
		expect(screen.getByTestId("factor-axis-scope-failed_only")).toHaveAttribute("aria-pressed", "true");
		expect(screen.getByTestId("factor-axis-regime-急跌")).toHaveAttribute("aria-pressed", "true");
		expect(screen.getByTestId("factor-monthly-ic-slider")).toHaveAttribute(
			"aria-valuetext",
			expect.stringContaining("2026-09"),
		);

		// Axis 2: ArrowRight advances observation month -> must NOT reset regime highlight or validation scope
		fireEvent.keyDown(slider, { key: "ArrowRight" });
		expect(slider).toHaveAttribute("aria-valuetext", expect.stringContaining("2026-10"));
		expect(screen.getByTestId("factor-axis-regime-急跌")).toHaveAttribute("aria-pressed", "true");
		expect(screen.getByTestId("factor-axis-scope-failed_only")).toHaveAttribute("aria-pressed", "true");

		// Home / End keys navigate cleanly
		fireEvent.keyDown(slider, { key: "Home" });
		expect(slider).toHaveAttribute("aria-valuetext", expect.stringContaining("2026-01"));
		fireEvent.keyDown(slider, { key: "End" });
		expect(slider).toHaveAttribute("aria-valuetext", expect.stringContaining("2026-10"));
	});

	it("restores exact month focus after opening Cmd+K and cancelling with Esc so next Arrow key continues", async () => {
		const user = userEvent.setup();

		function Harness() {
			const [paletteOpen, setPaletteOpen] = useState(false);
			useEffect(() => {
				const onKey = (e: KeyboardEvent) => {
					if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
						e.preventDefault();
						setPaletteOpen(true);
					}
				};
				window.addEventListener("keydown", onKey);
				return () => window.removeEventListener("keydown", onKey);
			}, []);
			return (
				<div>
					<FactorLabPage initialMonth="2026-09" />
					<CommandPalette open={paletteOpen} onOpenChange={setPaletteOpen} items={[]} />
				</div>
			);
		}

		renderWithQuery(<Harness />);
		await user.click(screen.getByTestId("factor-eval-run"));
		const slider = await screen.findByTestId("factor-monthly-ic-slider");
		slider.focus();
		expect(document.activeElement).toBe(slider);
		expect(slider).toHaveAttribute("aria-valuetext", expect.stringContaining("2026-09"));

		// Open Cmd+K via Meta+K while slider holds focus (no pointer click stealing focus!)
		fireEvent.keyDown(slider, { key: "k", metaKey: true });
		const paletteInput = await screen.findByTestId("command-palette-input");
		await waitFor(() => {
			expect(document.activeElement).toBe(paletteInput);
		});

		// Cancel Cmd+K with Escape -> focus returns directly to monthly IC slider at 2026-09
		fireEvent.keyDown(paletteInput, { key: "Escape" });
		await waitFor(() => {
			expect(screen.queryByTestId("command-palette-input")).not.toBeInTheDocument();
			expect(document.activeElement).toBe(slider);
		});

		// Next ArrowRight continues seamlessly from 2026-09 to 2026-10
		fireEvent.keyDown(slider, { key: "ArrowRight" });
		expect(slider).toHaveAttribute("aria-valuetext", expect.stringContaining("2026-10"));
	});

	it("runs Top-2 concentration ablation toggle, renders Q4/Q5 HoldingDecayZeroBars, saves study draft & archives falsified hypothesis", async () => {
		const user = userEvent.setup();
		let savedStudyPayload: Record<string, unknown> | null = null;
		let createdFalsified = false;
		const ablationSpy = vi.spyOn(researchWorkspaceApi, "computeFactorConcentrationAblation");

		server.use(
			http.post("/api/v1/research/study-drafts", async ({ request }) => {
				savedStudyPayload = (await request.json()) as Record<string, unknown>;
				return HttpResponse.json(
					{
						data: {
							study_id: "study-saved-1",
							preset_key: String(savedStudyPayload["preset_key"]),
							formula: String(savedStudyPayload["formula"]),
							universe_scope: "csi800",
							date_start: "2024-01-01",
							date_end: "2026-10-15",
							cost_bps: 15,
							question_type: "crash_breadth",
							regime_highlight: "急跌",
							validation_scope: "all_target_regime",
							ablated_months: [],
							observation_months: ["2026-03", "2026-06", "2026-09"],
							active_month: savedStudyPayload["active_month"],
							trial_max_weight: null,
							checked_at: null,
							origin_snapshot: savedStudyPayload["origin_snapshot"],
							updated_at: "2026-10-15T10:00:00Z",
							scope_evaluation: null,
						},
					},
					{ status: 201 },
				);
			}),
			http.post("/api/v1/research/falsified-hypotheses", async ({ request }) => {
				createdFalsified = true;
				const body = (await request.json()) as Record<string, unknown>;
				return HttpResponse.json(
					{
						data: {
							hypothesis_id: "fh-saved-1",
							formula: String(body["formula"]),
							universe_scope: String(body["universe_scope"]),
							evidence_summary: String(body["evidence_summary"]),
							archived_date: "2026-10-15",
							created_at: "2026-10-15T10:00:00Z",
						},
					},
					{ status: 201 },
				);
			}),
		);

		renderWithQuery(<FactorLabPage initialMonth="2026-09" />);
		await user.click(screen.getByTestId("factor-eval-run"));

		// Inline Question 2: Q4/Q5 HoldingDecayZeroBars with difference bracket
		expect(await screen.findByTestId("factor-q4q5-inversion-inset")).toBeInTheDocument();
		expect(screen.getByTestId("holding-decay-bracket")).toBeInTheDocument();

		// Inline Question 3: Top-2 concentration ablation toggle
		const ablationToggle = screen.getByTestId("factor-top2-ablation-toggle");
		expect(ablationToggle).toHaveTextContent("剔除表现最好的两个月");
		await user.click(ablationToggle);

		await waitFor(() => {
			expect(screen.getByTestId("factor-top2-ablation-toggle")).toHaveTextContent("恢复全样本");
		});
		expect(ablationSpy).toHaveBeenCalledWith(
			expect.objectContaining({
				top_k: 2,
				monthly_points: N3C_EVAL_RESULT.monthlyIc.map((m) =>
					expect.objectContaining({ month: `${m.year}-${String(m.month).padStart(2, "0")}`, q5_return: m.q5Return }),
				),
			}),
		);
		expect(ablationSpy.mock.calls[0]?.[0]).not.toHaveProperty("expression");
		expect(screen.getByTestId("factor-ablation-summary")).toHaveTextContent("pp");
		expect(screen.getByTestId("mock-chart-factor-lab-quantiles").getAttribute("data-series-ids")).toContain(
			"q5-top2-ablated",
		);

		// Toggle back to full sample
		await user.click(screen.getByTestId("factor-top2-ablation-toggle"));
		expect(screen.getByTestId("factor-top2-ablation-toggle")).toHaveTextContent("剔除表现最好的两个月");

		// A pinned comparison does not change which month is saved as the observation.
		await user.click(screen.getByRole("button", { name: "固定 2026-09" }));
		fireEvent.keyDown(screen.getByTestId("factor-monthly-ic-slider"), { key: "Home" });
		await user.click(screen.getByTestId("factor-save-study-draft"));
		await waitFor(() => {
			expect(savedStudyPayload).not.toBeNull();
		});
		// N3-2: study draft must forward origin_snapshot.monthly_observations for 3/3 vs 2/3 scope_evaluation
		const originSnapshot = savedStudyPayload?.["origin_snapshot"] as Record<string, unknown> | undefined;
		const monthlyObs = originSnapshot?.["monthly_observations"];
		expect(Array.isArray(monthlyObs) && monthlyObs.length > 0).toBe(true);
		expect(originSnapshot?.["target_regime"]).toBe("急跌");
		expect(savedStudyPayload).toMatchObject({ active_month: "2026-01", origin_snapshot: { pinned_month: "2026-09" } });
		const receipt = await screen.findByTestId("factor-study-draft-receipt");
		expect(receipt).toHaveTextContent("study-saved-1");
		expect(receipt).toHaveTextContent("观察月 2026-01 · 原固定 2026-09");
		await user.click(screen.getByRole("button", { name: "取消固定 2026-09" }));
		await user.click(screen.getByTestId("factor-save-study-draft"));
		await waitFor(() =>
			expect(screen.getByTestId("factor-study-draft-receipt")).toHaveTextContent("观察月 2026-01 · 未固定对照月"),
		);
		server.use(
			http.post("/api/v1/research/study-drafts", () => HttpResponse.json({ detail: "test failure" }, { status: 409 })),
		);
		await user.click(screen.getByTestId("factor-save-study-draft"));
		expect(await screen.findByText(/研究草稿未保存/)).toBeInTheDocument();
		expect(screen.queryByTestId("factor-study-draft-receipt")).toBeNull();

		// Open live-mode private research notes toggle
		await user.click(screen.getByTestId("factor-private-notes-toggle"));
		expect(await screen.findByTestId("private-notes-panel")).toBeInTheDocument();

		// Open Falsified Hypotheses Archive drawer, archive current formula, and delete a record
		await user.click(screen.getByTestId("factor-falsified-archive-trigger"));
		expect(await screen.findByTestId("factor-falsified-archive-panel")).toBeInTheDocument();
		await user.type(screen.getByTestId("falsified-evidence-input"), "剔除前两个月后年化显著缩水");
		await user.click(screen.getByTestId("falsified-archive-submit"));
		await waitFor(() => {
			expect(createdFalsified).toBe(true);
		});
		const deleteButtons = screen.queryAllByTestId(/^falsified-delete-(?!confirm-)/);
		if (deleteButtons.length > 0) {
			await user.click(deleteButtons[0]!);
			const confirmButtons = screen.queryAllByTestId(/^falsified-delete-confirm-/);
			if (confirmButtons.length > 0) {
				await user.click(confirmButtons[0]!);
			}
		}
	});

	it("renders HistoricalIndependentBanner and writable PrivateResearchNotesPanel in historical QueryClock mode without clamping independent date range (C6)", async () => {
		const evalSpy = vi.spyOn(factorLabApi, "evaluateFactorExpression").mockResolvedValue(N3C_EVAL_RESULT);
		useQueryClockStore.getState().setLiveBoundary("2026-10-15", "POST_CLOSE");

		renderWithQuery(<FactorLabPage />);

		const startInput = screen.getByLabelText("评估起始日") as HTMLInputElement;
		const endInput = screen.getByLabelText("评估截止日") as HTMLInputElement;
		fireEvent.change(startInput, { target: { value: "2025-01-01" } });
		fireEvent.change(endInput, { target: { value: "2026-06-05" } });
		expect(startInput.value).toBe("2025-01-01");
		expect(endInput.value).toBe("2026-06-05");

		// Roll QueryClock back to historical 2024-10-31 -> Factor Lab keeps its independent analysis window!
		act(() => {
			useQueryClockStore.getState().enterHistorical("2024-10-31", "POST_CLOSE");
		});

		expect(await screen.findByTestId("historical-independent-banner")).toHaveTextContent("独立时段 · 账本与计划只读");
		expect(screen.getByTestId("private-notes-panel")).toBeInTheDocument();
		expect(screen.getByTestId("private-notes-snapshot-badge")).toHaveTextContent("2024-10-31");

		expect(startInput.value).toBe("2025-01-01");
		expect(endInput.value).toBe("2026-06-05");
		expect(endInput.getAttribute("max")).toBeNull();

		fireEvent.click(screen.getByTestId("factor-eval-run"));
		await waitFor(() => expect(evalSpy).toHaveBeenCalledTimes(1));
		expect(evalSpy.mock.calls[0]?.[0].startDate).toBe("2025-01-01");
		expect(evalSpy.mock.calls[0]?.[0].endDate).toBe("2026-06-05");
		expect(evalSpy.mock.calls[0]?.[0].asOfDate).toBeNull();
	});

	it("keeps validation scope independent from highlighting and concentration pressure", async () => {
		const user = userEvent.setup();
		const e4Result: factorLabApi.FactorEvaluateResult = {
			...N3C_EVAL_RESULT,
			dates: ["2026-01-30", "2026-02-27", "2026-03-31", "2026-04-30", "2026-05-29", "2026-06-30", "2026-07-31"],
			monthlyIc: [
				{
					year: 2026,
					month: 1,
					days: 20,
					meanIc: 0.04,
					q5Return: 0.0234,
					regime: "oscillation",
					ruleVersion: "regime_rule_v1",
				},
				{
					year: 2026,
					month: 2,
					days: 18,
					meanIc: 0.08,
					q5Return: 0.0234,
					regime: "uptrend",
					ruleVersion: "regime_rule_v1",
				},
				{
					year: 2026,
					month: 3,
					days: 22,
					meanIc: -0.06,
					regime: "急跌",
					q4Return: 0.02,
					q5Return: -0.01,
					ruleVersion: "regime_rule_v1",
				},
				{
					year: 2026,
					month: 4,
					days: 20,
					meanIc: 0.05,
					regime: "crash",
					q4Return: 0.01,
					q5Return: 0.09,
					ruleVersion: "regime_rule_v1",
				},
				{
					year: 2026,
					month: 5,
					days: 21,
					meanIc: 0.03,
					q5Return: 0.0234,
					regime: "recovery",
					ruleVersion: "regime_rule_v1",
				},
				{
					year: 2026,
					month: 6,
					days: 20,
					meanIc: 0.07,
					q5Return: 0.0234,
					regime: "uptrend",
					ruleVersion: "regime_rule_v1",
				},
				{
					year: 2026,
					month: 7,
					days: 5,
					meanIc: 0.02,
					q5Return: 0.0234,
					regime: "undetermined",
					ruleVersion: "regime_rule_v1",
				},
			],
			// Realistic daily macro quadrant labels must NEVER leak into Axis 1 buttons
			regimeIc: [
				{ regime: "erp_high", meanIc: 0.02, icIr: 0.3, longOnlyExcessAnnual: 0.04, days: 60 },
				{ regime: "erp_low", meanIc: 0.05, icIr: 0.6, longOnlyExcessAnnual: 0.09, days: 80 },
			],
		};
		vi.spyOn(factorLabApi, "evaluateFactorExpression").mockResolvedValue(e4Result);
		renderWithQuery(<FactorLabPage initialMonth="2026-03" />);
		await user.click(screen.getByTestId("factor-eval-run"));
		await screen.findByTestId("factor-research-questions");

		for (const label of ["急跌", "修复", "上行", "震荡"]) {
			expect(screen.getByTestId(`factor-axis-regime-${label}`)).toBeInTheDocument();
		}
		expect(screen.queryByTestId("factor-axis-regime-erp_high")).not.toBeInTheDocument();
		expect(screen.getByTestId("factor-undetermined-months-badge")).toHaveTextContent("待判 1 月");
		expect(screen.getByTestId("factor-axis-scope-full")).toHaveTextContent("(7/7)");
		expect(screen.getByTestId("factor-axis-scope-all_target_regime")).toHaveTextContent("(2/2)");
		expect(screen.getByTestId("factor-axis-scope-failed_only")).toHaveTextContent("(1/2)");

		for (const highlight of ["上行", "震荡", "none"]) {
			await user.click(screen.getByTestId(`factor-axis-regime-${highlight}`));
			expect(screen.getByTestId("factor-axis-scope-all_target_regime")).toHaveTextContent("(2/2)");
			expect(screen.getByTestId("factor-axis-scope-failed_only")).toHaveTextContent("(1/2)");
		}
		await user.selectOptions(screen.getByLabelText("验证环境"), "修复");
		expect(screen.getByTestId("factor-axis-scope-failed_only")).toHaveTextContent("(0/1)");
		await user.selectOptions(screen.getByLabelText("验证环境"), "急跌");
		await user.click(screen.getByRole("button", { name: "排除 2026-03 验证" }));
		expect(screen.getByTestId("factor-axis-scope-failed_only")).toHaveTextContent("(0/2)");
		await user.click(screen.getByRole("button", { name: "恢复 2026-03 验证" }));
		// Concentration excludes only Q5 return contributions.
		await user.click(screen.getByTestId("factor-top2-ablation-toggle"));
		expect(await screen.findByTestId("factor-ablation-summary")).toHaveTextContent("2026-04");
		await waitFor(() => {
			expect(screen.getByTestId("factor-axis-scope-all_target_regime")).toHaveTextContent("(2/2)");
		});
		expect(screen.getByTestId("factor-axis-scope-failed_only")).toHaveTextContent("(1/2)");
	});
});
