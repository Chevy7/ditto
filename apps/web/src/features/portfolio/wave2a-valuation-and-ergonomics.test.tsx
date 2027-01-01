import { fireEvent, render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { describe, expect, it, vi } from "vitest";

vi.mock("@tanstack/react-router", async (importOriginal) => ({
	...(await importOriginal<typeof import("@tanstack/react-router")>()),
	useNavigate: () => vi.fn(),
	Link: ({ to, children, ...rest }: { to: string; children?: ReactNode; [key: string]: unknown }) => (
		<a href={to} {...rest}>
			{children}
		</a>
	),
}));

import { DittoTable, type DittoTableColumn } from "@/components/data";
import { FatTailHistogram } from "@/components/data/vis-primitives/fat-tail-histogram";
import { computeHistogramBins } from "@/components/data/vis-primitives/scales";
import type { TodayAccountPnlViewModel } from "@/features/today/api/today-summary";
import { TodayAccountSection } from "@/features/today/components/today-account-section";
import { TodayHeroBand } from "@/features/today/components/today-hero-band";
import { AccountPerformanceStrip } from "./accounts/components/account-performance-strip";
import type { ReviewCockpitResponse, TradeReplayMetricsResponse } from "./api/review-cockpit";
import type { PortfolioRiskOverviewResponse } from "./api/risk";
import {
	buildReviewConclusionHeadline,
	buildReviewMarkdown,
	buildTradesCsv,
	MISSING_COMPARATOR_LABELS,
} from "./reviews/model/review-view-model";
import { RiskExposureRuler } from "./risk/components/risk-exposure-ruler";
import { buildRiskConstraintRows } from "./risk/model/risk-view-model";

function missingQuoteCockpit(): ReviewCockpitResponse {
	return {
		account_id: "manual-a",
		account_kind: "manual",
		start_date: "2026-05-29",
		end_date: "2026-06-16",
		cash_reconciled: true,
		opening_valuation_complete: true,
		ending_valuation_complete: false,
		daily_valuation_complete: false,
		missing_quote_instruments: [1001],
		required_position_count: 1,
		valued_position_count: 0,
		cash_identity: {
			opening_equity: 0,
			net_external_inflow: 327868,
			net_pnl_after_fees: null,
			ending_equity: null,
			total_change: null,
			is_zero_change: false,
			reconciles: false,
			cash_reconciled: true,
			opening_valuation_complete: true,
			ending_valuation_complete: false,
			daily_valuation_complete: false,
			missing_quote_instruments: [1001],
			discrepancy: null,
		},
		comparability: {
			is_comparable: false,
			missing_comparators: ["paper_account_missing"],
			model_basis: "rebalanced_signals",
			veto_counterfactual_rule: "fixed_horizon_with_paper_costs",
			veto_evaluated_count: 0,
			veto_total_count: 0,
			veto_coverage_ratio: null,
		},
		alpha_waterfall: null,
		brinson: {
			benchmark_caliber: "index_weights",
			benchmark_code: "000300.SH",
			benchmark_fallback_reason: null,
			portfolio_return: 0,
			benchmark_return: 0,
			excess_return: 0,
			total_allocation: 0,
			total_selection: 0,
			total_interaction: 0,
			residual_error: 0,
			periods_count: 0,
			buckets: [],
		},
		mae_mfe_sample_count: 0,
		plan_deviations: [],
		r_sample_count: 0,
		segment_returns: [],
		top_contributors: [],
		trade_count: 1,
		veto_records: [],
	};
}

describe("local-240 Wave 2A: valuation honesty, dates, risk states, histogram & table", () => {
	it("R01: never reports deceptive 0.00 closure on missing quotes in headline, markdown or CSV", () => {
		const cockpit = missingQuoteCockpit();
		const headline = buildReviewConclusionHeadline(cockpit);
		expect(headline.title).toContain("缺价");
		expect(headline.title).not.toContain("持平 0.00");
		expect(headline.subtitle).toContain("现金流水守恒");
		expect(headline.subtitle).not.toContain("资金恒等式已闭环");

		const md = buildReviewMarkdown({
			accountId: "manual-a",
			startDate: "2026-05-29",
			endDate: "2026-06-16",
			cockpit,
			tagRows: [],
		});
		expect(md).toContain("缺价");
		expect(md).toContain("缺日待核");
		expect(md).toContain("现金流水守恒：已核对一致");
		expect(md).not.toContain("= 期末 0");

		const pendingTrade: TradeReplayMetricsResponse = {
			trade_id: "t-open",
			instrument_id: 1001,
			ticker: "600519.SH",
			name: "贵州茅台",
			entry_date: "2026-06-02",
			exit_date: null,
			entry_price: 106.9,
			exit_price: null,
			quantity: 400,
			is_closed: false,
			net_pnl: null,
			return_rate: null,
			mtm_valuation_complete: false,
			mtm_quote_date: null,
			mae_rate: null,
			mae_price: null,
			mae_r: null,
			mfe_rate: null,
			mfe_price: null,
			mfe_r: null,
			planned_stop: null,
			planned_target: null,
			risk_1r: null,
			realized_r: null,
			signal_id: null,
			tags: [],
			attachment_refs: [],
			note: "",
		};
		const csv = buildTradesCsv("manual-a", "2026-05-29", "2026-06-16", [pendingTrade]);
		expect(csv).toContain("PENDING_QUOTE");
		expect(csv).toContain("false");
	});

	it("R01: AccountPerformanceStrip withdraws green 7-term conservation badge on missing quotes while keeping cash reconciliation visible", () => {
		render(
			<AccountPerformanceStrip
				summary={{
					accountId: "manual-a",
					accountKind: "manual",
					startDate: "2026-05-29",
					endDate: "2026-06-16",
					valuationEndDate: "2026-06-16",
					endingLedgerHash: "h1",
					endingValuations: [],
					dataGeneration: 18,
					ledgerHash: "h1",
					twrRate: null,
					mwrXirrRate: null,
					cashReconciled: true,
					openingValuationComplete: true,
					endingValuationComplete: false,
					missingQuoteInstruments: [1001],
					conservation: {
						openingAsOf: "2026-05-28",
						endingAsOf: "2026-06-16",
						openingEquity: 0,
						netExternalInflow: 327868,
						realizedPricePnl: 0,
						unrealizedPnlDelta: 0,
						pretaxCashDividends: 0,
						dividendAndWithholdingTaxes: 0,
						tradingFeesAndCharges: 0,
						endingEquity: 327868,
						expectedEndingEquity: 327868,
						residual: 0,
						isReconciled: false,
						cashReconciled: true,
						openingValuationComplete: true,
						endingValuationComplete: false,
						discrepancySources: [],
					},
				}}
			/>,
		);
		expect(screen.getByTestId("account-perf-conservation-badge")).toHaveTextContent("缺价待核");
		expect(screen.getByTestId("account-perf-conservation-badge")).not.toHaveTextContent("7 项净值守恒");
		expect(screen.getByTestId("account-perf-cash-reconciled-badge")).toHaveTextContent("现金流水守恒");
	});

	it("D01: TodayHeroBand and TodayAccountSection attribute P&L to valuation date rather than 今日 when stale, and show 待核 when incomplete", () => {
		const vm: TodayAccountPnlViewModel = {
			accountId: "manual-a",
			accountKind: "manual",
			accountName: "手工甲",
			asOf: "2026-06-05",
			prevAsOf: "2026-06-04",
			prevEquity: 300000,
			currEquity: 301833.93,
			equityChange: 1833.93,
			grossHoldingPnl: 1833.93,
			feesAndTaxes: 0,
			dailyHoldingPnlAfterFees: 1833.93,
			netExternalFlow: 0,
			netSecurityTransfers: 0,
			cashIncome: 0,
			reconciles: true,
			valuationComplete: true,
			missingPriceInstruments: [],
			contributions: [
				{
					instrumentId: 1,
					tsCode: "600519.SH",
					name: "贵州茅台",
					preFeePnl: 1833.93,
					heldContribution: 1833.93,
					soldContribution: 0,
				},
			],
		};
		const { rerender } = render(
			<>
				<TodayHeroBand
					accountAction={null}
					accountPnl={vm}
					activeClockDate="2026-12-27"
					csi300ChangeRate={0.01}
					onOpenQueue={vi.fn()}
					queue={{ label: "无待办", description: "", retryable: false, search: null, strategyAction: null }}
					onRetry={vi.fn()}
					triggerCount={0}
					liveQuotesActive={false}
					liveQuotesFetching={false}
					reconcileOpen={false}
					onToggleReconcile={vi.fn()}
				/>
				<TodayAccountSection
					accountPnl={vm}
					activeInstrumentId={1}
					onFocusInstrument={vi.fn()}
					onToggleQuickChart={vi.fn()}
				/>
			</>,
		);
		expect(screen.getByTestId("today-hero-band")).toHaveTextContent("06-05 收盘 · 当日持仓损益（费后）");
		expect(screen.getByTestId("today-hero-band")).not.toHaveTextContent("今日");
		expect(screen.getByTestId("today-account-section")).toHaveTextContent("06-05 持仓损益贡献");

		rerender(
			<TodayHeroBand
				accountAction={null}
				accountPnl={{ ...vm, valuationComplete: false, missingPriceInstruments: [1] }}
				activeClockDate="2026-12-27"
				csi300ChangeRate={0.01}
				onOpenQueue={vi.fn()}
				queue={{ label: "无待办", description: "", retryable: false, search: null, strategyAction: null }}
				onRetry={vi.fn()}
				triggerCount={0}
				liveQuotesActive={false}
				liveQuotesFetching={false}
				reconcileOpen={false}
				onToggleReconcile={vi.fn()}
			/>,
		);
		expect(screen.getByTestId("today-account-pnl-primary")).toHaveTextContent("待核");
	});

	it("D02 & 评15: missing_account verdicts never say 空仓, and unclassified industries never plot fake bars against 30% cap", () => {
		const missingOverview: PortfolioRiskOverviewResponse = {
			account_id: "",
			account_state: "missing_account",
			funding_state: "missing_account",
			as_of_date: "2026-06-05",
			phase: "POST_CLOSE",
			lake_generation_id: 1,
			ledger_event_count: 0,
			ledger_hash: "",
			is_valuation_complete: false,
			total_equity: null,
			cash_weight: null,
			position_count: 0,
			top1_weight: null,
			top3_weight: null,
			top5_weight: null,
			hhi: null,
			max_drawdown_rate: null,
			annualized_volatility_rate: null,
			var_95_daily_rate: null,
			realized_account_max_drawdown_rate: null,
			realized_account_observation_days: 0,
			realized_drawdown_min_days: 20,
			scenario_var_status: "uncomputed",
			industry_exposures: [],
			market_cap_exposures: [],
			factor_health: [],
			crowding_alerts: [],
			missing_price_instruments: [],
			unclassified_industry_count: 0,
			current_holdings_simulated_120d_risk: {
				label: "120日现仓回推",
				window_days: 120,
				min_days: 2,
				moments_min_days: 4,
				adjustment_min_days: 20,
				sample_days: 0,
				max_drawdown_rate: null,
				annualized_volatility_rate: null,
				var_95_daily_rate: null,
				cvar_95_daily_rate: null,
				var_99_daily_rate: null,
				cvar_99_daily_rate: null,
				cornish_fisher_var_95_rate: null,
				return_skewness: null,
				return_excess_kurtosis: null,
				daily_return_rates: [],
			},
		};
		const rows = buildRiskConstraintRows({ overview: missingOverview });
		expect(rows.every((r) => r.verdictText !== "空仓")).toBe(true);
		expect(rows.every((r) => r.verdictText === "未建账")).toBe(true);

		render(
			<RiskExposureRuler
				title="申万一级行业暴露标尺"
				items={[{ label: "Unclassified", weight: 0.45, market_value: 45000, position_count: 2 }]}
				unclassifiedCount={2}
				unclassifiedWeight={0.45}
			/>,
		);
		expect(screen.getByTestId("risk-unclassified-industry-note")).toHaveTextContent("2 只持仓暂缺申万一级行业分类");
		expect(screen.queryByRole("button", { name: /Unclassified/ })).toBeNull();
	});

	it("V02 & V03: computeHistogramBins returns strictly 20 equal-width buckets and FatTailHistogram syncs DOM focus across zero-count buckets", () => {
		const sample = [-0.04, -0.039, 0.0, 0.001, 0.002, 0.04];
		const bins = computeHistogramBins(sample, 20);
		expect(bins).toHaveLength(20);
		expect(bins.some((b) => b.count === 0)).toBe(true);

		render(<FatTailHistogram returns={sample} var95={-0.025} cvar99={-0.038} />);
		const bin0 = screen.getByTestId("fat-tail-bin-0");
		const bin1 = screen.getByTestId("fat-tail-bin-1");
		const bin19 = screen.getByTestId("fat-tail-bin-19");

		bin0.focus();
		fireEvent.keyDown(bin0, { key: "ArrowRight" });
		expect(bin1).toHaveFocus();
		expect(screen.getByTestId("fat-tail-histogram-readout")).toHaveTextContent("第 2 / 20 桶");

		fireEvent.keyDown(bin1, { key: "End" });
		expect(bin19).toHaveFocus();
		expect(screen.getByTestId("fat-tail-histogram-readout")).toHaveTextContent("第 20 / 20 桶");

		fireEvent.keyDown(bin19, { key: "Home" });
		expect(bin0).toHaveFocus();
		expect(screen.getByTestId("fat-tail-histogram-readout")).toHaveTextContent("第 1 / 20 桶");

		// Confirm readout is below the SVG chart (Tab exits in 1 stop)
		const svg = screen.getByLabelText("120日肥尾收益分布与VaR/CVaR直方图");
		const readout = screen.getByTestId("fat-tail-histogram-readout");
		expect(svg.compareDocumentPosition(readout) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
	});

	it("02.1 DittoTable focusRow returns true for present rows and false for filtered-out rows", () => {
		const ref = { current: null as { focusRow: (key: string) => boolean } | null };
		const rows = Array.from({ length: 5 }, (_, i) => ({ id: `r-${i}`, label: `Row ${i}` }));
		const cols: readonly DittoTableColumn<(typeof rows)[number]>[] = [
			{ id: "label", header: "名称", sticky: true, alwaysVisible: true, render: (r) => r.label },
		];
		render(
			<DittoTable
				ref={ref}
				tableId="wave2a-focus"
				caption="测试表"
				rows={rows}
				columns={cols}
				getRowKey={(r) => r.id}
			/>,
		);
		expect(ref.current?.focusRow("r-3")).toBe(true);
		expect(ref.current?.focusRow("r-missing")).toBe(false);
	});

	it("maps opening_quote_missing and ending_quote_missing to distinct non-duplicate comparator labels", () => {
		expect(MISSING_COMPARATOR_LABELS["opening_quote_missing"]).toBe("期初持仓缺有效收盘价");
		expect(MISSING_COMPARATOR_LABELS["ending_quote_missing"]).toBe("期末持仓缺有效收盘价");
		expect(MISSING_COMPARATOR_LABELS["opening_quote_missing"]).not.toBe(
			MISSING_COMPARATOR_LABELS["ending_quote_missing"],
		);
	});
});
