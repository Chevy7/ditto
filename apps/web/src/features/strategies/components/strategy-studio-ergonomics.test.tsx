import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/api/errors";
import { useQueryClockStore } from "@/features/shell";
import * as strategyV3Api from "../api/strategy";
import { StrategyStudioPage } from "./strategy-studio-page";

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

function createQueryClient() {
	return new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
}

function renderWithClient(ui: ReactNode, qc = createQueryClient()) {
	return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

const BASE_SPEC: strategyV3Api.StrategySpecResponse = {
	strategy_id: "strat-n1c",
	version: 1,
	name: "核验动量策略",
	description: "N1C 测试策略",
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
		macro_regime_filter: "none",
		breadth_min_ratio: null,
		trailing_stop_mode: "none",
		trailing_stop_rate: 0.1,
		april_small_cap_empty: true,
		benchmark_ma_window: 60,
	},
	allocation: {
		allocation_method: "equal_weight",
		rebalance_freq: "weekly",
		rebalance_interval_days: null,
		cash_target: 0,
		max_single_weight: 0.25,
		min_weight: 0,
		enter_rank: 20,
		exit_rank: 35,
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
	spec_hash: "hash-v1-25pct",
	created_at: "2026-12-12T10:00:00Z",
	updated_at: "2026-12-12T10:00:00Z",
};

function makeFullBacktestResponse(
	overrides: Partial<strategyV3Api.StrategyFullBacktestResponse> = {},
): strategyV3Api.StrategyFullBacktestResponse {
	return {
		strategy_id: "strat-n1c",
		strategy_version: 2,
		spec_hash: "hash-v2-05pct",
		verified_spec_hash: "hash-v2-05pct",
		engine_track: "track2",
		run_id: "bt-run-track2-999",
		total_trades: 24,
		final_nav: 1.18,
		rule_triggers: {
			single_weight_cap_clips: 7,
			breadth_de_risk_days: 3,
			april_empty_days: 0,
			benchmark_ma_de_risk_days: 1,
			macro_de_risk_days: 0,
			min_weight_drops: 0,
			trailing_stop_exits: 2,
			one_word_limit_blocks: 1,
			limit_blocks: 0,
			suspension_deferrals: 2,
			adv_capped_orders: 0,
			vol_target_de_risk_days: 0,
		},
		screen: {
			strategy_family: "strat-n1c",
			trial_count: 2,
			trial_incremented: true,
			trial_note: "新参数指纹，试验计数 +1",
			elapsed_ms: 1200,
			total_return_rate: 0.18,
			annual_return_rate: 0.18,
			annual_volatility_rate: 0.115,
			sharpe: 1.55,
			calmar: 2.1,
			max_drawdown_rate: -0.085,
			total_turnover: 1.8,
			total_fees: 850,
			total_slippage: 410,
			cost_drag_rate: 0.0013,
			adv_capped_orders: 0,
			blocked_orders: 1,
			nav_series: [
				["2026-01-05", 1.0],
				["2026-06-05", 1.18],
			],
			dsr: {
				observed_sharpe: 1.55,
				expected_max_sharpe: 0.35,
				deflated_sharpe_prob: 0.96,
				sharpe_std_error: 0.12,
				skewness: 0.05,
				excess_kurtosis: 0.1,
				n_observations: 200,
				n_trials: 2,
				is_statistically_significant: true,
				trial_incremented: true,
				trial_note: "新参数指纹，试验计数 +1",
			},
			tearsheet: {
				top_drawdowns: [],
				monthly_returns: [],
				rolling_metrics: [],
				regime_performance: [],
				capacity_curve: [],
			},
		},
		walk_forward: {
			verification_status: "insufficient_window",
			observed_days: 60,
			required_min_days: 180,
			folds: [],
			combined_oos_return_rate: 0,
			combined_oos_sharpe: 0,
			is_oos_sharpe_ratio: 0,
			oos_sharpe_mean: 0,
			oos_sharpe_median: 0,
			oos_positive_fold_ratio: 0,
			elapsed_ms: 100,
			dsr: {
				observed_sharpe: 0,
				expected_max_sharpe: 0,
				deflated_sharpe_prob: 0,
				sharpe_std_error: 0,
				skewness: 0,
				excess_kurtosis: 0,
				n_observations: 0,
				n_trials: 2,
				is_statistically_significant: false,
				trial_incremented: false,
			},
		},
		capacity: null,
		...overrides,
	};
}

beforeEach(() => {
	window.sessionStorage.clear();
	useQueryClockStore.getState().reset();
});

afterEach(() => {
	vi.restoreAllMocks();
	mockNavigate.mockReset();
});

describe("StrategyStudioPage Stage N1C Trust Fixes", () => {
	it("preserves auto-saved 5% cap in cache without reverting to 25%, renders Track 2 triggers + run link + honest insufficient WF, and marks edited KPIs stale blocking activation", async () => {
		vi.spyOn(strategyV3Api, "getStrategy").mockResolvedValue(BASE_SPEC);
		vi.spyOn(strategyV3Api, "diffStrategy").mockResolvedValue({
			strategy_id: "strat-n1c",
			version: 1,
			spec_hash: "hash-v1-25pct",
			parent_version: null,
			parent_spec_hash: null,
			diffs: [],
		});
		const savedV2: strategyV3Api.StrategySpecResponse = {
			...BASE_SPEC,
			version: 2,
			spec_hash: "hash-v2-05pct",
			allocation: { ...BASE_SPEC.allocation, max_single_weight: 0.05 },
		};
		vi.spyOn(strategyV3Api, "updateStrategy").mockResolvedValue(savedV2);
		vi.spyOn(strategyV3Api, "runStrategyFullBacktest").mockResolvedValue(makeFullBacktestResponse());

		renderWithClient(<StrategyStudioPage strategyId="strat-n1c" />);
		await screen.findByTestId("strategy-studio-v3-page");

		// Edit max_single_weight from 0.25 to 0.05 and run Track 2 full backtest (triggers auto-save)
		const weightCapInput = screen.getByLabelText("单票权重上限");
		fireEvent.change(weightCapInput, { target: { value: "0.05" } });
		fireEvent.click(screen.getByTestId("strategy-v3-full-backtest"));

		// Verify Track 2 results rendered AND cache updated so input stays 0.05 (never reverts to 0.25!)
		await screen.findByTestId("strategy-v3-backtest-results");
		expect(weightCapInput).toHaveValue(0.05);

		// Track 2 persisted run link & rule trigger counters
		const runLink = screen.getByTestId("strategy-v3-persisted-run-link");
		expect(runLink).toHaveAttribute("href", "/research/backtests/bt-run-track2-999");
		expect(screen.getByTestId("strategy-v3-rule-triggers")).toHaveTextContent("单票裁剪 7");
		expect(screen.getByTestId("strategy-v3-rule-triggers")).toHaveTextContent("宽度降仓 3");
		expect(screen.getByTestId("strategy-v3-rule-triggers")).toHaveTextContent("一字拦截 1");
		expect(screen.getByTestId("strategy-v3-rule-triggers")).toHaveTextContent("停牌顺延 2");

		// Honest 0-fold Walk-Forward: "样本不足 · 未验证" with required_min_days (NO fake 0.00 Sharpe / 0%)
		const wfBlock = screen.getByTestId("strategy-v3-wf-summary");
		expect(wfBlock).toHaveTextContent("样本不足 · 未验证");
		expect(wfBlock).toHaveTextContent("180");
		expect(wfBlock).not.toHaveTextContent("0.00");

		// Editing any parameter after verification immediately marks KPIs stale and blocks activation
		fireEvent.change(screen.getByLabelText("Buffer 卖出秩 K2"), { target: { value: "45" } });
		expect(screen.getByTestId("strategy-v3-stale-badge")).toHaveTextContent("配置已变更 · 结果过期");
		expect(screen.getByTestId("strategy-v3-activate")).toBeDisabled();

		// Historical QueryClock also disables activation
		act(() => {
			useQueryClockStore.getState().setLiveBoundary("2026-06-05", "POST_CLOSE");
			useQueryClockStore.getState().enterHistorical("2026-05-20", "POST_CLOSE");
		});
		expect(screen.getByTestId("strategy-v3-activate")).toBeDisabled();
	});

	it("persists unsaved local draft in sessionStorage and allows restoring after navigation remount", async () => {
		vi.spyOn(strategyV3Api, "getStrategy").mockResolvedValue(BASE_SPEC);
		vi.spyOn(strategyV3Api, "diffStrategy").mockResolvedValue({
			strategy_id: "strat-n1c",
			version: 1,
			spec_hash: "hash-v1-25pct",
			parent_version: null,
			parent_spec_hash: null,
			diffs: [],
		});

		const { unmount } = renderWithClient(<StrategyStudioPage strategyId="strat-n1c" />);
		await screen.findByTestId("strategy-studio-v3-page");

		fireEvent.change(screen.getByLabelText("Buffer 买入秩 K1"), { target: { value: "12" } });
		expect(screen.getByLabelText("Buffer 买入秩 K1")).toHaveValue(12);
		unmount();

		// Remounting offers draft recovery banner and restores K1=12
		renderWithClient(<StrategyStudioPage strategyId="strat-n1c" />);
		const banner = await screen.findByTestId("strategy-v3-draft-restore-banner");
		fireEvent.click(within(banner).getByRole("button", { name: "恢复未保存修改" }));
		expect(screen.getByLabelText("Buffer 买入秩 K1")).toHaveValue(12);
	});

	it("supports 1:1 dedicated Paper activation with editable initial cash, conflict confirmation dialog on bind_existing, and step readback", async () => {
		vi.spyOn(strategyV3Api, "getStrategy").mockResolvedValue(BASE_SPEC);
		vi.spyOn(strategyV3Api, "diffStrategy").mockResolvedValue({
			strategy_id: "strat-n1c",
			version: 1,
			spec_hash: "hash-v1-25pct",
			parent_version: null,
			parent_spec_hash: null,
			diffs: [],
		});

		const activateSpy = vi
			.spyOn(strategyV3Api, "activateStrategy")
			// First call: bind_existing hits 409 conflict
			.mockRejectedValueOnce(
				new ApiError({
					status: 409,
					message: "Paper account already bound",
					errorCode: "PAPER_ACCOUNT_BOUND_CONFLICT",
					detail: "Paper account 'paper:alpha' is already bound to strategy 'Alpha Core'",
					payload: {
						error_code: "PAPER_ACCOUNT_BOUND_CONFLICT",
						details: {
							target_paper_account_id: "paper:alpha",
							bound_strategy_id: "strat-alpha",
							bound_strategy_name: "Alpha Core",
						},
					},
				}),
			)
			// Second call: confirm_rebind=true succeeds and returns full receipt
			.mockResolvedValueOnce({
				...BASE_SPEC,
				state: "active",
				auto_follow_paper: true,
				paper_binding: {
					account_id: "paper:alpha",
					account_name: "Alpha 专属模拟盘",
					account_created: false,
					auto_follow: true,
					initial_cash: 300_000,
					next_signal_date: "2026-12-18",
					price_mode: "next_open",
					rebound_from_strategy_id: "strat-alpha",
					rebound_from_strategy_name: "Alpha Core",
				},
			});

		renderWithClient(
			<StrategyStudioPage
				strategyId="strat-n1c"
				paperAccounts={[
					{
						accountId: "paper:alpha",
						accountName: "Alpha 专属模拟盘",
						boundStrategyName: "Alpha Core",
					},
				]}
			/>,
		);
		await screen.findByTestId("strategy-studio-v3-page");

		// Switch binding mode to bind_existing, pick paper:alpha, edit initial cash, click activate
		fireEvent.change(screen.getByLabelText("Paper 绑定方式"), { target: { value: "bind_existing" } });
		fireEvent.change(screen.getByLabelText("目标已有 Paper 账户"), { target: { value: "paper:alpha" } });
		fireEvent.click(screen.getByTestId("strategy-v3-activate"));

		// Conflict confirmation dialog must surface displaced strategy name "Alpha Core"
		const conflictDialog = await screen.findByTestId("strategy-v3-rebind-conflict-dialog");
		expect(conflictDialog).toHaveTextContent("Alpha Core");
		expect(activateSpy).toHaveBeenCalledWith(
			"strat-n1c",
			expect.objectContaining({
				paper_binding_mode: "bind_existing",
				target_paper_account_id: "paper:alpha",
				confirm_rebind: false,
			}),
		);

		// Confirm rebind -> sends confirm_rebind: true -> displays 3-step activation readback
		fireEvent.click(within(conflictDialog).getByTestId("strategy-v3-confirm-rebind"));
		await waitFor(() => expect(activateSpy).toHaveBeenCalledTimes(2));
		expect(activateSpy).toHaveBeenLastCalledWith(
			"strat-n1c",
			expect.objectContaining({
				paper_binding_mode: "bind_existing",
				target_paper_account_id: "paper:alpha",
				confirm_rebind: true,
			}),
		);

		const receipt = await screen.findByTestId("strategy-v3-activation-readback");
		expect(receipt).toHaveTextContent("策略已激活");
		expect(receipt).toHaveTextContent("已绑定模拟账户");
		expect(receipt).toHaveTextContent("Alpha 专属模拟盘");
		expect(receipt).toHaveTextContent("2026-12-18 · 次日开盘");
		expect(receipt).not.toHaveTextContent("next_open");
		expect(screen.queryByText(/策略已激活（已激活）/)).not.toBeInTheDocument();
		const identity = screen.getByRole("button", { name: "版本标识" });
		expect(identity).toHaveAttribute("aria-expanded", "false");
		fireEvent.click(identity);
		expect(identity).toHaveAttribute("aria-expanded", "true");
	});
});
