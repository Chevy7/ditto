import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useQueryClockStore } from "@/features/shell";
import { server } from "@/test/setup-msw";
import { serveStudioRun } from "@/test/studio-validation";
import { StrategyStudioSession as StrategyStudioPage } from "@/workflows/strategy-studio";
import * as strategyV3Api from "../api/strategy";

const mockNavigate = vi.fn();

vi.mock("@/components/chart", async () => {
	const actual = await vi.importActual<typeof import("@/components/chart")>("@/components/chart");
	return {
		...actual,
		ChartCockpit: ({ ariaLabel }: { readonly ariaLabel?: string }) => (
			<section data-testid="mock-chart-cockpit" aria-label={ariaLabel} />
		),
	};
});

vi.mock("@tanstack/react-router", async () => {
	const actual = await vi.importActual<typeof import("@tanstack/react-router")>("@tanstack/react-router");
	return {
		...actual,
		useNavigate: () => mockNavigate,
		Link: ({
			to,
			params,
			children,
			...rest
		}: {
			to: string;
			params?: Record<string, string>;
			children?: ReactNode;
			[key: string]: unknown;
		}) => {
			let href = to;
			if (params) {
				for (const [k, v] of Object.entries(params)) href = href.replace(`$${k}`, v);
			}
			return (
				<a href={href} {...rest}>
					{children}
				</a>
			);
		},
	};
});

function renderWithQuery(ui: ReactNode) {
	const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
	return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

const BASE_SPEC: strategyV3Api.StrategySpecResponse = {
	strategy_id: "strat-n4-defense",
	version: 2,
	name: "跨资产防御测试策略",
	description: "N4 Block 3/4 防御与优化验证",
	universe: {
		asset_class: "stock",
		universe_id: null,
		instrument_ids: null,
		exclude_st: true,
		exclude_suspended: true,
		min_listing_days: 60,
		exclude_one_word_limit: true,
		allowed_boards: ["MAIN"],
		min_adv_20d: 10_000_000,
		exclude_recent_unlock_30d: true,
		exclude_recent_holder_reduce_30d: false,
		exclude_recent_earnings_loss_30d: false,
		min_market_cap: null,
		max_market_cap: null,
	},
	alpha: {
		factors: [{ name: "mom20", expression: "ts_pct_change(close, 20)", weight: 1, direction: "desc" }],
		composite_expression: "ts_pct_change(close, 20)",
		combine_method: "equal_weight",
		holding_period: 5,
		winsorize_mad: 3,
		standardize: "zscore",
		neutralize_industry: false,
		neutralize_size: false,
		top_k: 20,
		filter_rules: [],
	},
	regime: {
		macro_regime_filter: "defensive_cash",
		breadth_min_ratio: 0.35,
		trailing_stop_mode: "none",
		trailing_stop_value: null,
		trailing_stop_rate: null,
		target_vol_annual: null,
		defensive_asset_instrument_id: null,
		april_small_cap_empty: true,
		benchmark_ma_window: 60,
	},
	allocation: {
		allocation_method: "equal_weight",
		rebalance_freq: "weekly",
		rebalance_interval_days: null,
		cash_target: 0,
		max_single_weight: 0.15,
		min_weight: 0,
		enter_rank: 20,
		exit_rank: 35,
		turnover_penalty_lambda: null,
		max_industry_weight: null,
	},
	execution: {
		price_mode: "next_open",
		commission_rate: 0.0003,
		stamp_duty_rate: 0.0005,
		transfer_fee_rate: 0.00001,
		base_slippage_bps: 2,
		impact_model: "square_root",
		impact_y: 0.25,
		max_adv_participation: 0.05,
	},
	state: "draft",
	parent_version: null,
	parent_spec_hash: null,
	auto_follow_paper: false,
	paper_price_mode: "next_open",
	source_screener_id: null,
	spec_hash: "n4hash0001",
	created_at: "2026-12-16T10:00:00Z",
	updated_at: "2026-12-16T10:00:00Z",
};

describe("Stage N4 Strategy Studio Block 3/4 defense, CVXPY turnover optimizer & vol_target_de_risk_days", () => {
	beforeEach(() => {
		useQueryClockStore.getState().setLiveBoundary("2026-12-26", "POST_CLOSE");
		window.sessionStorage.clear();
	});

	afterEach(() => {
		window.localStorage.clear();
		useQueryClockStore.getState().reset();
		vi.restoreAllMocks();
		mockNavigate.mockReset();
	});

	it("edits Block 3 trailing_stop_mode/value, target_vol_annual, defensive_asset_instrument_id and Block 4 cvxpy_turnover_penalized/lambda/max_industry_weight, and renders vol_target_de_risk_days", async () => {
		vi.spyOn(strategyV3Api, "getStrategy").mockResolvedValue(BASE_SPEC);
		vi.spyOn(strategyV3Api, "diffStrategy").mockResolvedValue({
			strategy_id: BASE_SPEC.strategy_id,
			version: 2,
			spec_hash: BASE_SPEC.spec_hash,
			parent_version: null,
			parent_spec_hash: null,
			diffs: [],
		});
		const updateSpy = vi.spyOn(strategyV3Api, "updateStrategy").mockImplementation(async (_id, body) => ({
			...BASE_SPEC,
			regime: body.regime ? { ...BASE_SPEC.regime, ...body.regime } : BASE_SPEC.regime,
			allocation: body.allocation ? { ...BASE_SPEC.allocation, ...body.allocation } : BASE_SPEC.allocation,
			version: 2,
			spec_hash: body.regime?.trailing_stop_mode === "none" ? "n4hash0003" : "n4hash0002",
		}));
		const { submitted: fullSpy } = serveStudioRun({
			strategy_id: BASE_SPEC.strategy_id,
			strategy_version: 2,
			spec_hash: "n4hash0002",
			verified_spec_hash: "n4hash0002",
			engine_track: "track2",
			run_id: "bt-n4-defense-001",
			total_trades: 18,
			final_nav: 1.24,
			rule_triggers: {
				single_weight_cap_clips: 2,
				breadth_de_risk_days: 5,
				april_empty_days: 20,
				benchmark_ma_de_risk_days: 0,
				macro_de_risk_days: 4,
				min_weight_drops: 0,
				trailing_stop_exits: 6,
				one_word_limit_blocks: 1,
				limit_blocks: 0,
				suspension_deferrals: 0,
				adv_capped_orders: 0,
				vol_target_de_risk_days: 14,
			},
			screen: {
				inputs: {
					strategy_id: BASE_SPEC.strategy_id,
					strategy_version: 2,
					spec_hash: "n4hash0002",
					start_date: "2025-12-26",
					end_date: "2026-12-26",
					as_of_date: "2026-12-26",
					phase: "POST_CLOSE",
					effective_start_date: "2026-01-05",
					effective_end_date: "2026-12-16",
					data_generation: 7,
					cost_hash: "cost-a",
					price_mode: "next_open",
					initial_cash: 1_000_000,
				},
				strategy_family: BASE_SPEC.strategy_id,
				trial_count: 1,
				trial_incremented: true,
				elapsed_ms: 820,
				total_return_rate: 0.24,
				annual_return_rate: 0.24,
				annual_volatility_rate: 0.125,
				sharpe: 1.92,
				calmar: 3.1,
				max_drawdown_rate: -0.077,
				total_turnover: 1.4,
				total_fees: 720,
				total_slippage: 310,
				cost_drag_rate: 0.001,
				adv_capped_orders: 0,
				blocked_orders: 1,
				nav_series: [
					["2026-01-05", 1.0],
					["2026-12-16", 1.24],
				],
				dsr: {
					observed_sharpe: 1.92,
					expected_max_sharpe: 0.35,
					deflated_sharpe_prob: 0.98,
					sharpe_std_error: 0.11,
					skewness: 0.05,
					excess_kurtosis: 0.1,
					n_observations: 240,
					n_trials: 1,
					is_statistically_significant: true,
					trial_incremented: true,
				},
				tearsheet: {
					top_drawdowns: [],
					monthly_returns: [],
					rolling_metrics: [],
					regime_performance: [],
					capacity_curve: [],
				},
			},
			walk_forward: null,
			capacity: null,
		});

		server.use(
			http.get("/api/v1/instruments", () =>
				HttpResponse.json({
					data: [
						{
							instrument_id: 511010,
							ticker: "511010",
							exchange: "SSE",
							name: "国债ETF",
							asset_class: "ETF",
							is_active: true,
						},
					],
				}),
			),
		);

		renderWithQuery(<StrategyStudioPage strategyId={BASE_SPEC.strategy_id} />);
		await screen.findByTestId("strategy-studio-v3-page");

		// Block 3 controls
		fireEvent.change(screen.getByLabelText("追踪止损模式"), { target: { value: "hwm_pct" } });
		fireEvent.change(screen.getByLabelText(/追踪止损阈值/), { target: { value: "0.1" } });
		fireEvent.change(screen.getByLabelText("追踪止损模式"), { target: { value: "atr_multiple" } });
		fireEvent.change(screen.getByLabelText(/追踪止损阈值/), { target: { value: "2.5" } });
		fireEvent.change(screen.getByLabelText(/目标波动率/), { target: { value: "0.15" } });
		const defensiveBox = screen.getByTestId("strategy-v3-defensive-asset-autocomplete");
		const defensiveInput = within(defensiveBox).getByRole("combobox", { name: /防御替代资产/ });
		fireEvent.focus(defensiveInput);
		fireEvent.change(defensiveInput, { target: { value: "511010" } });
		const defensiveOpt = await within(defensiveBox).findByRole("option", { name: /国债ETF/ });
		fireEvent.mouseDown(defensiveOpt);

		// Block 4 controls
		fireEvent.change(screen.getByLabelText("配权算法"), { target: { value: "cvxpy_turnover_penalized" } });
		fireEvent.change(screen.getByLabelText(/换手惩罚系数/), { target: { value: "0.02" } });
		fireEvent.change(screen.getByLabelText(/行业集中度上限/), { target: { value: "0.25" } });

		fireEvent.click(screen.getByTestId("strategy-v3-save"));
		await waitFor(() => expect(updateSpy).toHaveBeenCalledTimes(1));

		const savedBody = updateSpy.mock.calls[0]?.[1];
		expect(savedBody).toMatchObject({ strategy_version: BASE_SPEC.version, expected_spec_hash: BASE_SPEC.spec_hash });
		expect(savedBody?.regime).toMatchObject({
			trailing_stop_mode: "atr_multiple",
			trailing_stop_value: 2.5,
			target_vol_annual: 0.15,
			defensive_asset_instrument_id: 511010,
		});
		expect(savedBody?.allocation).toMatchObject({
			allocation_method: "cvxpy_turnover_penalized",
			turnover_penalty_lambda: 0.02,
			max_industry_weight: 0.25,
		});

		// Run Track 2 full backtest -> rule triggers display vol_target_de_risk_days
		fireEvent.change(screen.getByLabelText("回测开始日"), { target: { value: "2025-12-26" } });
		fireEvent.change(screen.getByLabelText("回测结束日"), { target: { value: "2026-12-26" } });
		fireEvent.click(screen.getByTestId("strategy-v3-full-backtest"));
		await waitFor(() => expect(fullSpy).toHaveBeenCalledTimes(1));
		expect(await screen.findByTestId("strategy-v3-rule-triggers")).toHaveTextContent("目标波动降仓 14 天");

		// Clear optional Block 3/4 numeric inputs and reset trailing_stop_mode back to none
		fireEvent.change(screen.getByLabelText("追踪止损模式"), { target: { value: "none" } });
		fireEvent.change(screen.getByLabelText(/目标波动率/), { target: { value: "" } });
		fireEvent.change(screen.getByLabelText(/防御替代资产/), { target: { value: "" } });
		fireEvent.change(screen.getByLabelText(/换手惩罚系数/), { target: { value: "" } });
		fireEvent.change(screen.getByLabelText(/行业集中度上限/), { target: { value: "" } });
		fireEvent.click(screen.getByTestId("strategy-v3-save"));
		await waitFor(() => expect(updateSpy).toHaveBeenCalledTimes(2));
		expect(updateSpy.mock.calls[1]?.[1]).toMatchObject({
			strategy_version: BASE_SPEC.version,
			expected_spec_hash: "n4hash0002",
		});
		expect(updateSpy.mock.calls[1]?.[1]?.regime).toMatchObject({
			trailing_stop_mode: "none",
			trailing_stop_value: null,
			target_vol_annual: null,
			defensive_asset_instrument_id: null,
		});
		expect(updateSpy.mock.calls[1]?.[1]?.allocation).toMatchObject({
			turnover_penalty_lambda: null,
			max_industry_weight: null,
		});
	});
});
