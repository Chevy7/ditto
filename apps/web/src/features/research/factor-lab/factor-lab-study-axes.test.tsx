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
import { parseFactorLabRouteSearch } from "@/lib/recent-research";
import { server } from "@/test/setup-msw";
import * as factorLabApi from "../api/factor-lab";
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

vi.mock("../hooks/use-universes", () => ({
	useUniverses: () => ({ isLoading: false, isError: false, data: [] }),
	useUniverseMembers: () => ({ isLoading: false, isError: false, data: [] }),
	useUniverseCommands: () => ({ create: { mutate: vi.fn(), isPending: false, isError: false, error: null } }),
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
		{ year: 2026, month: 1, days: 20, meanIc: 0.042, regime: "oscillation", ruleVersion: "regime_rule_v1" },
		{ year: 2026, month: 2, days: 18, meanIc: 0.088, regime: "uptrend", ruleVersion: "regime_rule_v1" },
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
		{ year: 2026, month: 8, days: 21, meanIc: 0.075, regime: "uptrend", ruleVersion: "regime_rule_v1" },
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
		{ year: 2026, month: 10, days: 10, meanIc: 0.034, regime: "oscillation", ruleVersion: "regime_rule_v1" },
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
							active_month: "2026-09",
							trial_max_weight: null,
							checked_at: null,
							origin_snapshot: {},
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
		// N3-1: frontend must send real factor expression + dates to backend, never synthetic monthly_points
		expect(ablationSpy).toHaveBeenCalledWith(
			expect.objectContaining({
				expression: N3C_EVAL_RESULT.expression,
				asset_class: "stock",
				top_k: 2,
			}),
		);
		expect(ablationSpy.mock.calls[0]?.[0]).not.toHaveProperty("monthly_points");
		expect(screen.getByTestId("factor-ablation-summary")).toHaveTextContent("pp");
		expect(screen.getByTestId("mock-chart-factor-lab-quantiles").getAttribute("data-series-ids")).toContain(
			"q5-top2-ablated",
		);

		// Toggle back to full sample
		await user.click(screen.getByTestId("factor-top2-ablation-toggle"));
		expect(screen.getByTestId("factor-top2-ablation-toggle")).toHaveTextContent("剔除表现最好的两个月");

		// Save study draft from Question 1
		await user.click(screen.getByTestId("factor-save-study-draft"));
		await waitFor(() => {
			expect(savedStudyPayload).not.toBeNull();
		});
		// N3-2: study draft must forward origin_snapshot.monthly_observations for 3/3 vs 2/3 scope_evaluation
		const originSnapshot = savedStudyPayload?.["origin_snapshot"] as Record<string, unknown> | undefined;
		const monthlyObs = originSnapshot?.["monthly_observations"];
		expect(Array.isArray(monthlyObs) && monthlyObs.length > 0).toBe(true);
		expect(screen.getByTestId("factor-study-draft-receipt")).toHaveTextContent("study-saved-1");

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

	it("renders canonical regime_rule_v1 4-state buttons, undetermined badge, and dynamic K/E ablation ratios (E4)", async () => {
		const user = userEvent.setup();
		const e4Result: factorLabApi.FactorEvaluateResult = {
			...N3C_EVAL_RESULT,
			monthlyIc: [
				{ year: 2026, month: 1, days: 20, meanIc: 0.04, regime: "oscillation", ruleVersion: "regime_rule_v1" },
				{ year: 2026, month: 2, days: 18, meanIc: 0.08, regime: "uptrend", ruleVersion: "regime_rule_v1" },
				{
					year: 2026,
					month: 3,
					days: 22,
					meanIc: -0.06,
					regime: "crash",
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
				{ year: 2026, month: 5, days: 21, meanIc: 0.03, regime: "recovery", ruleVersion: "regime_rule_v1" },
				{ year: 2026, month: 6, days: 20, meanIc: 0.07, regime: "uptrend", ruleVersion: "regime_rule_v1" },
				{ year: 2026, month: 7, days: 5, meanIc: 0.02, regime: "undetermined", ruleVersion: "regime_rule_v1" },
			],
			// Realistic daily macro quadrant labels must NEVER leak into Axis 1 buttons
			regimeIc: [
				{ regime: "erp_high", meanIc: 0.02, icIr: 0.3, longOnlyExcessAnnual: 0.04, days: 60 },
				{ regime: "erp_low", meanIc: 0.05, icIr: 0.6, longOnlyExcessAnnual: 0.09, days: 80 },
			],
		};
		vi.spyOn(factorLabApi, "evaluateFactorExpression").mockResolvedValue(e4Result);
		vi.spyOn(researchWorkspaceApi, "computeFactorConcentrationAblation").mockResolvedValue({
			ablation: {
				top_k: 1,
				ablated_months: ["2026-04"],
				full_total_return_rate: 0.12,
				ablated_total_return_rate: 0.03,
				return_reduction_pp: 9.0,
				concentration_share_ratio: 0.75,
				curve_points: [],
			},
			q4_q5_inversions: [],
		});

		renderWithQuery(<FactorLabPage initialMonth="2026-03" />);
		await user.click(screen.getByTestId("factor-eval-run"));
		await screen.findByTestId("factor-research-questions");

		for (const label of ["急跌", "修复", "上行", "震荡"]) {
			expect(screen.getByTestId(`factor-axis-regime-${label}`)).toBeInTheDocument();
		}
		expect(screen.queryByTestId("factor-axis-regime-erp_high")).not.toBeInTheDocument();
		expect(screen.getByTestId("factor-undetermined-months-badge")).toHaveTextContent("待判 1 月");
		expect(screen.getByTestId("factor-axis-scope-full")).toHaveTextContent("(6/7)");
		expect(screen.getByTestId("factor-axis-scope-all_target_regime")).toHaveTextContent("(2/2)");
		expect(screen.getByTestId("factor-axis-scope-failed_only")).toHaveTextContent("(1/2)");

		// Ablating 1 of the 2 crash months dynamically shifts K/E from (2/2) to (1/2)
		await user.click(screen.getByTestId("factor-top2-ablation-toggle"));
		await waitFor(() => {
			expect(screen.getByTestId("factor-axis-scope-all_target_regime")).toHaveTextContent("(1/2)");
		});
		expect(screen.getByTestId("factor-axis-scope-failed_only")).toHaveTextContent("(1/2)");
	});
});
