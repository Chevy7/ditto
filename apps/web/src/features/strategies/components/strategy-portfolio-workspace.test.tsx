import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/api/errors";
import * as strategyV3Api from "../api/strategy";
import * as strategyPortfoliosApi from "../api/strategy-portfolios";
import { StrategyListPage } from "./strategy-list-page";

const mockNavigate = vi.fn();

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

function makeActiveStrategy(id: string, name: string): strategyV3Api.StrategySpecResponse {
	return {
		strategy_id: id,
		version: 1,
		name,
		description: "Active test strategy",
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
			exclude_recent_unlock_30d: false,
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
			trailing_stop_rate: null,
			april_small_cap_empty: false,
			benchmark_ma_window: null,
		},
		allocation: {
			allocation_method: "equal_weight",
			rebalance_freq: "weekly",
			rebalance_interval_days: null,
			cash_target: 0,
			max_single_weight: 0.25,
			min_weight: 0,
			enter_rank: 20,
			exit_rank: 30,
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
		state: "active",
		parent_version: null,
		parent_spec_hash: null,
		auto_follow_paper: true,
		paper_price_mode: "next_open",
		source_screener_id: null,
		spec_hash: `hash-${id}`,
		created_at: "2026-12-16T08:00:00Z",
		updated_at: "2026-12-16T08:00:00Z",
	};
}

const ACTIVE_STRATEGIES: readonly strategyV3Api.StrategySpecResponse[] = [
	makeActiveStrategy("strat-etf-rot", "核心 ETF 宏观轮动"),
	makeActiveStrategy("strat-smallcap", "小市值多因子排雷"),
	makeActiveStrategy("strat-dividend", "红利低波底仓"),
];

const INITIAL_PORTFOLIO: strategyPortfoliosApi.StrategyPortfolioResponse = {
	portfolio_id: "sp-existing-1",
	name: "双策略均衡组合",
	weighting_mode: "inverse_vol",
	rebalance_sync_mode: "unified",
	status: "active",
	members: [
		{
			strategy_id: "strat-etf-rot",
			strategy_name: "核心 ETF 宏观轮动",
			strategy_state: "active",
			fixed_weight: null,
			enabled: true,
		},
		{
			strategy_id: "strat-smallcap",
			strategy_name: "小市值多因子排雷",
			strategy_state: "active",
			fixed_weight: null,
			enabled: true,
		},
	],
	created_at: "2026-12-16T08:00:00Z",
	updated_at: "2026-12-16T08:00:00Z",
};

describe("Stage N4 StrategyPortfolio multi-strategy workspace inside /research/strategies", () => {
	beforeEach(() => {
		vi.spyOn(strategyV3Api, "listStrategies").mockResolvedValue(ACTIVE_STRATEGIES);
		vi.spyOn(strategyV3Api, "listSignalStrategies").mockResolvedValue(ACTIVE_STRATEGIES);
	});

	afterEach(() => {
		vi.restoreAllMocks();
		mockNavigate.mockReset();
	});

	it("lazy-loads StrategyPortfolioWorkspace tab, renders correlation/analytics & Wave 2 netted signals savings, and supports create/edit/delete", async () => {
		const portfolios: strategyPortfoliosApi.StrategyPortfolioResponse[] = [INITIAL_PORTFOLIO];
		vi.spyOn(strategyPortfoliosApi, "listStrategyPortfolios").mockImplementation(async () => [...portfolios]);
		const createSpy = vi.spyOn(strategyPortfoliosApi, "createStrategyPortfolio").mockImplementation(async (body) => {
			const created: strategyPortfoliosApi.StrategyPortfolioResponse = {
				portfolio_id: "sp-new-2",
				name: body.name,
				weighting_mode: body.weighting_mode,
				rebalance_sync_mode: body.rebalance_sync_mode,
				status: "active",
				members: body.members.map((m) => ({
					strategy_id: m.strategy_id,
					strategy_name: ACTIVE_STRATEGIES.find((s) => s.strategy_id === m.strategy_id)?.name ?? m.strategy_id,
					strategy_state: "active",
					fixed_weight: m.fixed_weight ?? null,
					enabled: m.enabled ?? true,
				})),
				created_at: "2026-12-16T10:00:00Z",
				updated_at: "2026-12-16T10:00:00Z",
			};
			portfolios.unshift(created);
			return created;
		});
		const updateSpy = vi
			.spyOn(strategyPortfoliosApi, "updateStrategyPortfolio")
			.mockImplementation(async (id, body) => ({
				...INITIAL_PORTFOLIO,
				portfolio_id: id,
				name: body.name,
				weighting_mode: body.weighting_mode,
				rebalance_sync_mode: body.rebalance_sync_mode,
				status: body.status,
			}));
		const deleteSpy = vi.spyOn(strategyPortfoliosApi, "deleteStrategyPortfolio").mockImplementation(async (id) => {
			const idx = portfolios.findIndex((p) => p.portfolio_id === id);
			if (idx >= 0) portfolios.splice(idx, 1);
			return { deleted_id: id, deleted: true };
		});
		vi.spyOn(strategyPortfoliosApi, "getStrategyPortfolioAnalytics").mockResolvedValue({
			portfolio_id: "sp-existing-1",
			weighting_mode: "inverse_vol",
			as_of_date: "2026-12-16",
			lookback_days: 60,
			rolling_window: 20,
			strategy_ids: ["strat-etf-rot", "strat-smallcap"],
			member_weights: { "strat-etf-rot": 0.58, "strat-smallcap": 0.42 },
			correlation_matrix: [
				[1, 0.21],
				[0.21, 1],
			],
			rolling_correlations: [
				{ trade_date: "2026-11-01", strategy_a: "strat-etf-rot", strategy_b: "strat-smallcap", correlation: 0.16 },
				{ trade_date: "2026-12-16", strategy_a: "strat-etf-rot", strategy_b: "strat-smallcap", correlation: 0.21 },
			],
			total_return: 0.184,
			annual_return: 0.215,
			annual_volatility: 0.112,
			sharpe: 1.92,
			max_drawdown: -0.064,
			calmar: 3.36,
			diversification_ratio: 1.28,
			nav_series: [
				["2026-11-01", 1.0],
				["2026-12-16", 1.184],
			],
		});
		const jointSpy = vi.spyOn(strategyPortfoliosApi, "simulateStrategyPortfolioJointCash").mockResolvedValue({
			strategy_ids: ["strat-etf-rot", "strat-smallcap"],
			member_weights: { "strat-etf-rot": 0.58, "strat-smallcap": 0.42 },
			dates: ["2025-01-02", "2026-10-15"],
			netted_nav_series: [
				["2025-01-02", 1.0],
				["2026-10-15", 1.215],
			],
			unnetted_nav_series: [
				["2025-01-02", 1.0],
				["2026-10-15", 1.208],
			],
			hedged_nav_series: [
				["2025-01-02", 1.0],
				["2026-10-15", 1.142],
			],
			gross_turnover: 1.85,
			net_turnover: 1.12,
			saved_turnover: 0.73,
			netting_efficiency_ratio: 0.395,
			unnetted_total_cost_cny: 12_400,
			netted_total_cost_cny: 7_200,
			realized_netting_savings_cny: 5_200,
			gc001_repo_income_cny: 1_850,
			gc001_real_rate_coverage_ratio: 0.92,
			futures_hedge_pnl_cny: -18_000,
			futures_roll_cost_cny: 620,
			futures_roll_basis_spread_cny: 8_600,
			realized_unhedged_beta: 0.96,
			realized_hedged_beta: 0.04,
			netted_total_return: 0.215,
			unnetted_total_return: 0.208,
			netting_alpha_bps: 70.0,
			netted_sharpe: 1.88,
			netted_max_drawdown: -0.055,
			netted_order_count: 44,
			unnetted_order_count: 72,
			peak_locked_futures_margin_cny: 150_000,
			avg_locked_futures_margin_cny: 148_000,
			futures_roll_count: 1,
			signal_source: "pit_generated",
			weighting_mode: "inverse_vol",
			rebalance_sync_mode: "unified",
			blocked_limit_order_count: 0,
			deferred_suspended_order_count: 0,
			cash_dividends_cny: 0,
			margin_call_events: [
				{
					trade_date: "2026-06-15",
					product: "IC",
					contract_count: 1,
					required_margin_cny: 150_000,
					maintenance_margin_cny: 100_000,
					available_cash_cny: 92_000,
					shortfall_cny: 58_000,
				},
			],
		});
		const nettedSpy = vi.spyOn(strategyPortfoliosApi, "generateStrategyPortfolioNettedSignals").mockResolvedValue({
			portfolio_id: "sp-existing-1",
			portfolio_name: "双策略均衡组合",
			package_id: "pkg-net-100",
			signal_date: "2026-12-16",
			intended_trade_date: "2026-12-17",
			weighting_mode: "inverse_vol",
			total_capital_cny: 1_000_000,
			member_weights: { "strat-etf-rot": 0.58, "strat-smallcap": 0.42 },
			gross_turnover: 0.42,
			net_turnover: 0.26,
			saved_turnover: 0.16,
			netting_saved_cny: 160_000,
			netting_saved_cost_cny: 160,
			netting_efficiency_ratio: 0.381,
			items: [
				{
					signal_id: "sig-1",
					instrument_id: 1,
					ticker: "600519.SH",
					name: "贵州茅台",
					direction: "buy",
					target_weight: 0.12,
					score: 1.9,
					rank: 1,
					reference_price: 1620,
					is_one_word_limit: false,
					is_suspended: false,
					has_recent_unlock_30d: false,
					industry: "食品饮料",
				},
			],
			symbol_details: [
				{
					instrument_id: 1,
					ticker: "600519.SH",
					name: "贵州茅台",
					current_net_weight: 0.08,
					target_net_weight: 0.12,
					net_delta_weight: 0.04,
					gross_buy_weight: 0.12,
					gross_sell_weight: 0.08,
					offset_weight: 0.08,
					gross_turnover_weight: 0.2,
					net_turnover_weight: 0.04,
					saved_turnover_weight: 0.16,
					saved_notional_cny: 160_000,
					contributions: [
						{
							strategy_id: "strat-etf-rot",
							strategy_weight: 0.58,
							strategy_current_weight: 0.14,
							strategy_target_weight: 0,
							weighted_current_weight: 0.08,
							weighted_target_weight: 0,
							weighted_delta_weight: -0.08,
						},
					],
				},
			],
		});

		renderWithQuery(<StrategyListPage />);

		// Switch to lazy-loaded Multi-Strategy Portfolio tab inside /research/strategies
		fireEvent.click(screen.getByTestId("strategy-workspace-tab-portfolios"));
		const workspace = await screen.findByTestId("strategy-portfolio-workspace");
		await waitFor(() => expect(workspace).toHaveTextContent("双策略均衡组合"));

		// Analytics panel: combined performance, effective weights, correlation matrix & rolling SVG chart
		const analyticsPanel = await screen.findByTestId("portfolio-analytics-panel");
		await waitFor(() => expect(analyticsPanel).toHaveTextContent("1.92"));
		expect(analyticsPanel).toHaveTextContent("1.28");
		expect(analyticsPanel).toHaveTextContent("58.0%");
		expect(analyticsPanel).toHaveTextContent("42.0%");
		expect(screen.getByTestId("portfolio-correlation-matrix")).toHaveTextContent("0.21");
		expect(screen.getByTestId("portfolio-rolling-corr-chart").querySelector("svg")).not.toBeNull();

		// Trigger Wave 2 Cross-Strategy Netted Signals
		fireEvent.click(screen.getByTestId("portfolio-generate-netted-signals"));
		await waitFor(() => expect(nettedSpy).toHaveBeenCalledTimes(1));
		const nettedPanel = await screen.findByTestId("portfolio-netted-signals-result");
		expect(nettedPanel).toHaveTextContent("42.0%");
		expect(nettedPanel).toHaveTextContent("26.0%");

		// Trigger Stage A4B Joint-Cash Track 2 Netting + GC001 + IC Futures Hedge Simulation
		fireEvent.change(screen.getByTestId("portfolio-joint-hedge-select"), { target: { value: "IC" } });
		fireEvent.click(screen.getByTestId("portfolio-run-joint-sim-btn"));
		await waitFor(() => expect(jointSpy).toHaveBeenCalledTimes(1));
		const jointPanel = await screen.findByTestId("portfolio-joint-sim-result");
		expect(jointPanel).toHaveTextContent("5,200");
		expect(jointPanel).toHaveTextContent("1,850");
		expect(jointPanel).toHaveTextContent("β 0.96→0.04");
		expect(jointPanel).toHaveTextContent("峰值冻结 ¥150,000");
		expect(jointPanel).toHaveTextContent("追保 1 次");
		expect(nettedPanel).toHaveTextContent("160,000");
		expect(nettedPanel).toHaveTextContent("38.1%");
		expect(nettedPanel).toHaveTextContent("600519.SH");
		expect(nettedPanel).toHaveTextContent("贵州茅台");

		// Create new StrategyPortfolio with 3 Active strategies & risk_parity
		fireEvent.click(screen.getByTestId("portfolio-create-open"));
		fireEvent.change(screen.getByLabelText("组合名称"), { target: { value: "三策略全天候组合" } });
		fireEvent.change(screen.getByLabelText("策略配权模式"), { target: { value: "risk_parity" } });
		fireEvent.click(screen.getByTestId("portfolio-member-toggle-strat-etf-rot"));
		fireEvent.click(screen.getByTestId("portfolio-member-toggle-strat-smallcap"));
		fireEvent.click(screen.getByTestId("portfolio-member-toggle-strat-dividend"));
		fireEvent.click(screen.getByTestId("portfolio-form-submit"));

		await waitFor(() => expect(createSpy).toHaveBeenCalledTimes(1));
		expect(createSpy.mock.calls[0]?.[0]).toMatchObject({
			name: "三策略全天候组合",
			weighting_mode: "risk_parity",
		});
		expect(createSpy.mock.calls[0]?.[0].members).toHaveLength(3);

		// Edit existing portfolio
		fireEvent.click(screen.getByTestId("portfolio-edit-sp-existing-1"));
		fireEvent.change(screen.getByLabelText("组合名称"), { target: { value: "双策略均衡组合(修订)" } });
		fireEvent.click(screen.getByTestId("portfolio-form-submit"));
		await waitFor(() => expect(updateSpy).toHaveBeenCalledTimes(1));

		// 2-step delete confirmation
		fireEvent.click(screen.getByTestId("portfolio-delete-sp-existing-1"));
		expect(deleteSpy).not.toHaveBeenCalled();
		fireEvent.click(screen.getByTestId("portfolio-delete-confirm-sp-existing-1"));
		await waitFor(() => expect(deleteSpy).toHaveBeenCalledWith("sp-existing-1"));
	});

	it("handles fixed-weight mode, member cap, analytics/netted controls, warning flags, and empty/error states", async () => {
		const sixStrategies: readonly strategyV3Api.StrategySpecResponse[] = [
			...ACTIVE_STRATEGIES,
			makeActiveStrategy("strat-4", "策略四"),
			makeActiveStrategy("strat-5", "策略五"),
			makeActiveStrategy("strat-6", "策略六"),
		];
		vi.spyOn(strategyV3Api, "listStrategies").mockResolvedValue(sixStrategies);
		vi.spyOn(strategyV3Api, "listSignalStrategies").mockResolvedValue(sixStrategies);

		const fixedPortfolio: strategyPortfoliosApi.StrategyPortfolioResponse = {
			...INITIAL_PORTFOLIO,
			portfolio_id: "sp-fixed-1",
			name: "固定配权组合",
			weighting_mode: "fixed",
			rebalance_sync_mode: "independent",
			members: [
				{
					strategy_id: "strat-etf-rot",
					strategy_name: "核心 ETF 宏观轮动",
					strategy_state: "active",
					fixed_weight: 0.6,
					enabled: true,
				},
				{
					strategy_id: "strat-smallcap",
					strategy_name: "小市值多因子排雷",
					strategy_state: "active",
					fixed_weight: 0.4,
					enabled: true,
				},
				{
					strategy_id: "strat-dividend",
					strategy_name: "红利低波底仓",
					strategy_state: "active",
					fixed_weight: null,
					enabled: false,
				},
			],
		};

		vi.spyOn(strategyPortfoliosApi, "listStrategyPortfolios").mockResolvedValue([fixedPortfolio, INITIAL_PORTFOLIO]);
		const createSpy = vi
			.spyOn(strategyPortfoliosApi, "createStrategyPortfolio")
			.mockRejectedValueOnce(new ApiError({ status: 422, message: "portfolio limit reached", payload: null }))
			.mockResolvedValueOnce(fixedPortfolio);
		const updateSpy = vi.spyOn(strategyPortfoliosApi, "updateStrategyPortfolio").mockResolvedValue({
			...fixedPortfolio,
			status: "paused",
		});
		vi.spyOn(strategyPortfoliosApi, "deleteStrategyPortfolio").mockRejectedValueOnce(
			new ApiError({ status: 409, message: "delete blocked", payload: null }),
		);
		const analyticsSpy = vi
			.spyOn(strategyPortfoliosApi, "getStrategyPortfolioAnalytics")
			.mockResolvedValueOnce({
				portfolio_id: "sp-fixed-1",
				weighting_mode: "fixed",
				as_of_date: "2026-12-16",
				lookback_days: 60,
				rolling_window: 20,
				strategy_ids: ["strat-etf-rot", "strat-smallcap"],
				member_weights: { "strat-etf-rot": 0.6, "strat-smallcap": 0.4 },
				correlation_matrix: [
					[1, -0.15],
					[-0.15, 1],
				],
				rolling_correlations: [],
				total_return: -0.025,
				annual_return: 0,
				annual_volatility: 0.09,
				sharpe: -0.28,
				max_drawdown: -0.08,
				calmar: -0.31,
				diversification_ratio: 1.35,
				nav_series: [],
			})
			.mockRejectedValue(new Error("analytics timeout"));
		const nettedSpy = vi
			.spyOn(strategyPortfoliosApi, "generateStrategyPortfolioNettedSignals")
			.mockRejectedValueOnce(new Error("no signals"))
			.mockResolvedValueOnce({
				portfolio_id: "sp-fixed-1",
				portfolio_name: "固定配权组合",
				package_id: "pkg-warn-1",
				signal_date: "2026-12-15",
				intended_trade_date: "2026-12-16",
				weighting_mode: "fixed",
				total_capital_cny: 2_000_000,
				member_weights: { "strat-etf-rot": 0.6, "strat-smallcap": 0.4 },
				gross_turnover: 0.3,
				net_turnover: 0.2,
				saved_turnover: 0.1,
				netting_saved_cny: 200_000,
				netting_saved_cost_cny: 200,
				netting_efficiency_ratio: 0.333,
				items: [
					{
						signal_id: "sig-warn",
						instrument_id: 2,
						ticker: "000001.SZ",
						name: "平安银行",
						direction: "sell",
						target_weight: 0.05,
						score: -1.2,
						rank: 2,
						reference_price: 10.5,
						is_one_word_limit: true,
						is_suspended: true,
						has_recent_unlock_30d: true,
						industry: "",
					},
				],
				symbol_details: [],
			});

		const { StrategyPortfolioWorkspace } = await import("./strategy-portfolio-workspace");
		renderWithQuery(<StrategyPortfolioWorkspace />);

		// Empty rolling correlation fallback + negative return formatting
		expect(await screen.findByTestId("portfolio-rolling-corr-chart")).toHaveTextContent("暂无成对滚动相关性序列");
		expect(screen.getByTestId("portfolio-analytics-panel")).toHaveTextContent("−2.50%");

		// Adjust lookback/rolling inputs -> triggers subsequent analytics calls which error
		fireEvent.change(screen.getByLabelText("回看天数"), { target: { value: "90" } });
		fireEvent.change(screen.getByLabelText("滚动窗口"), { target: { value: "30" } });
		await waitFor(() => expect(analyticsSpy.mock.calls.length).toBeGreaterThanOrEqual(2));
		expect(await screen.findByText(/组合分析加载失败/)).toBeInTheDocument();

		// Wave 2 netted controls: capital, date, persist checkbox -> first error, then warning flags row
		fireEvent.change(screen.getByLabelText("组合总资金 (¥)"), { target: { value: "2000000" } });
		fireEvent.change(screen.getByLabelText("信号日（可留空取最新）"), { target: { value: "2026-12-15" } });
		fireEvent.click(screen.getByLabelText("保存合并结果"));
		fireEvent.click(screen.getByTestId("portfolio-generate-netted-signals"));
		expect(await screen.findByTestId("portfolio-workspace-feedback")).toHaveTextContent("生成净额轧差信号失败");

		fireEvent.click(screen.getByTestId("portfolio-generate-netted-signals"));
		await waitFor(() => expect(nettedSpy).toHaveBeenCalledTimes(2));
		const nettedRes = await screen.findByTestId("portfolio-netted-signals-result");
		expect(nettedRes).toHaveTextContent("停牌 · 一字板 · 30日解禁");

		// Create form: fixed weights, 5-member cap, deselect, equalize, manual weight input, error then cancel
		fireEvent.click(screen.getByTestId("portfolio-create-open"));
		fireEvent.change(screen.getByLabelText("组合名称"), { target: { value: "固定权重五策略" } });
		fireEvent.change(screen.getByLabelText("策略配权模式"), { target: { value: "fixed" } });
		fireEvent.change(screen.getByLabelText("调仓协同方式"), { target: { value: "independent" } });
		for (const s of sixStrategies) {
			fireEvent.click(screen.getByTestId(`portfolio-member-toggle-${s.strategy_id}`));
		}
		// 6th strategy ignored due to 5-member cap
		expect(screen.getByTestId("portfolio-member-toggle-strat-6")).toHaveAttribute("aria-pressed", "false");
		expect(screen.getByTestId("portfolio-form-submit")).toBeDisabled();
		// Deselect strat-5 -> 4 members
		fireEvent.click(screen.getByTestId("portfolio-member-toggle-strat-5"));
		expect(screen.getByTestId("portfolio-member-toggle-strat-5")).toHaveAttribute("aria-pressed", "false");
		// Equalize button & manual fixed weight input
		fireEvent.click(screen.getByRole("button", { name: "一键等分固定权重" }));
		fireEvent.change(screen.getByLabelText("核心 ETF 宏观轮动 固定权重"), { target: { value: "" } });
		expect(screen.getByTestId("portfolio-form-submit")).toBeDisabled();
		fireEvent.change(screen.getByLabelText("核心 ETF 宏观轮动 固定权重"), { target: { value: "0.4" } });
		fireEvent.change(screen.getByLabelText("小市值多因子排雷 固定权重"), { target: { value: "0.1" } });
		fireEvent.click(screen.getByTestId("portfolio-form-submit"));
		await waitFor(() => expect(createSpy).toHaveBeenCalledTimes(1));
		expect(await screen.findByTestId("portfolio-workspace-feedback")).toHaveTextContent("portfolio limit reached");
		fireEvent.click(screen.getByRole("button", { name: "取消" }));
		expect(screen.queryByTestId("portfolio-editor-form")).toBeNull();

		// Edit status=paused on fixed portfolio
		fireEvent.click(screen.getByTestId("portfolio-edit-sp-fixed-1"));
		fireEvent.change(screen.getByLabelText("组合状态"), { target: { value: "paused" } });
		expect(screen.getByTestId("portfolio-form-submit")).toBeEnabled();
		expect(screen.getByTestId("portfolio-member-toggle-strat-dividend")).toHaveTextContent("已停用");
		fireEvent.click(screen.getByTestId("portfolio-form-submit"));
		await waitFor(() => expect(updateSpy).toHaveBeenCalledTimes(1));
		expect(updateSpy.mock.calls[0]?.[1]).toMatchObject({
			status: "paused",
			members: [
				{ strategy_id: "strat-etf-rot", enabled: true, fixed_weight: 0.6 },
				{ strategy_id: "strat-smallcap", enabled: true, fixed_weight: 0.4 },
				{ strategy_id: "strat-dividend", enabled: false, fixed_weight: null },
			],
		});

		// Switch portfolio card & delete cancel + delete error
		fireEvent.click(screen.getByRole("button", { name: /双策略均衡组合/ }));
		fireEvent.click(screen.getByTestId("portfolio-delete-sp-existing-1"));
		fireEvent.click(screen.getByRole("button", { name: "取消" }));
		fireEvent.click(screen.getByTestId("portfolio-delete-sp-existing-1"));
		fireEvent.click(screen.getByTestId("portfolio-delete-confirm-sp-existing-1"));
		expect(await screen.findByTestId("portfolio-workspace-feedback")).toHaveTextContent("delete blocked");
	});
});
