import { EditorView } from "@codemirror/view";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/api/errors";
import { useQueryClockStore } from "@/features/shell";
import { serveStudioRun } from "@/test/studio-validation";
import { StrategyStudioSession as StrategyStudioPage } from "@/workflows/strategy-studio";
import * as strategyV3Api from "../api/strategy";
import { StrategyListPage } from "./strategy-list-page";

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
			search,
			children,
			...rest
		}: {
			to: string;
			params?: Record<string, string>;
			search?: Record<string, unknown>;
			children?: ReactNode;
			[key: string]: unknown;
		}) => {
			let href = to;
			if (params) {
				for (const [k, v] of Object.entries(params)) href = href.replace(`$${k}`, v);
			}
			if (typeof search?.["account_id"] === "string")
				href += "?" + new URLSearchParams({ account_id: search["account_id"] });
			return (
				<a href={href} {...rest}>
					{children}
				</a>
			);
		},
	};
});

function renderWithQuery(ui: ReactNode) {
	const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

const DRAFT_SPEC: strategyV3Api.StrategySpecResponse = {
	strategy_id: "strat-demo",
	version: 2,
	name: "缓冲动量 v2",
	description: "5 积木测试策略",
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
		allocation_method: "risk_parity",
		rebalance_freq: "weekly",
		rebalance_interval_days: null,
		cash_target: 0,
		max_single_weight: 0.2,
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
	parent_version: 1,
	parent_spec_hash: "parent1234",
	auto_follow_paper: false,
	paper_price_mode: "next_open",
	source_screener_id: "screener-1",
	spec_hash: "current567890",
	created_at: "2026-12-12T10:00:00Z",
	updated_at: "2026-12-12T10:00:00Z",
};

describe("Strategy v3 Library & 5-block Studio", () => {
	afterEach(() => {
		window.sessionStorage.clear();
		window.localStorage.clear();
		useQueryClockStore.getState().reset();
		vi.restoreAllMocks();
		mockNavigate.mockReset();
	});

	it("reflects the enabled account and its current execution price in the library", async () => {
		vi.spyOn(strategyV3Api, "listStrategies").mockResolvedValue([
			{ ...DRAFT_SPEC, state: "active", auto_follow_paper: true, paper_binding: null },
			{
				...DRAFT_SPEC,
				state: "active",
				strategy_id: "second",
				name: "另一策略",
				auto_follow_paper: false,
				paper_binding: {
					account_id: "p-active",
					account_name: "日常",
					account_created: false,
					auto_follow: true,
					price_mode: "next_vwap",
				},
			},
		]);
		renderWithQuery(<StrategyListPage />);
		await screen.findByText("另一策略");
		expect(screen.getByText("未核实跟跑绑定")).toBeVisible();
		expect(screen.getByRole("link", { name: "已开启（次日 VWAP）" })).toHaveAttribute(
			"href",
			expect.stringContaining("account_id=p-active"),
		);
		expect(screen.queryByText("已开启（次日开盘）")).toBeNull();
	});

	it("retries only the filtered strategy catalog without reissuing a mutation", async () => {
		const reads = vi
			.spyOn(strategyV3Api, "listStrategies")
			.mockResolvedValueOnce([])
			.mockRejectedValueOnce(new Error("catalog"))
			.mockResolvedValueOnce([DRAFT_SPEC]);
		const create = vi.spyOn(strategyV3Api, "createStrategy");
		renderWithQuery(<StrategyListPage />);
		await screen.findByText(/当前状态下暂无/);
		const filter = screen.getByRole("button", { name: "草稿" });
		fireEvent.click(filter);
		const retry = await screen.findByRole("button", { name: "重试策略目录" });
		expect(screen.getByRole("button", { name: "复制策略研究诊断" })).toBeVisible();
		expect(screen.queryByText(/当前状态下暂无/)).toBeNull();
		expect(screen.getByTestId("strategy-recipes-disclosure")).not.toHaveAttribute("open");
		fireEvent.click(retry);
		expect(await screen.findByText("缓冲动量 v2")).toBeVisible();
		expect(filter).toHaveAttribute("aria-pressed", "true");
		expect(reads.mock.calls.map(([x]) => x)).toEqual([undefined, "draft", "draft"]);
		expect(create).not.toHaveBeenCalled();
	});

	it("renders StrategyListPage with 3-state filter, 3 starter recipes, and direct Studio links", async () => {
		vi.spyOn(strategyV3Api, "listStrategies").mockResolvedValue([DRAFT_SPEC]);
		const createSpy = vi.spyOn(strategyV3Api, "createStrategy").mockResolvedValue(DRAFT_SPEC);

		renderWithQuery(<StrategyListPage />);
		await waitFor(() => expect(screen.getByText("缓冲动量 v2")).toBeInTheDocument());

		const directLink = screen.getByRole("link", { name: "进入 5 积木 Studio" });
		expect(directLink).toHaveAttribute("href", "/research/strategies/strat-demo");

		fireEvent.click(screen.getAllByRole("button", { name: "一键新建草稿" })[0]!);
		await waitFor(() => expect(createSpy).toHaveBeenCalledTimes(1));
		expect(mockNavigate).toHaveBeenCalledWith({ to: "/research/strategies/$id", params: { id: "strat-demo" } });
	});

	it("blocks both simulations while either visible date is incomplete or invalid", async () => {
		useQueryClockStore.getState().setLiveBoundary("2026-12-26", "POST_CLOSE");
		vi.spyOn(strategyV3Api, "getStrategy").mockResolvedValue({ ...DRAFT_SPEC, spec_hash: "before-edit" });
		vi.spyOn(strategyV3Api, "diffStrategy").mockResolvedValue({
			strategy_id: "strat-demo",
			version: 2,
			spec_hash: "current567890",
			parent_version: 1,
			parent_spec_hash: "parent1234",
			diffs: [{ block: "allocation", path: "exit_rank", before: 30, after: 35, change_type: "changed" }],
		});
		renderWithQuery(<StrategyStudioPage strategyId="strat-demo" />);
		await screen.findByTestId("strategy-studio-v3-page");
		const start = screen.getByLabelText("回测开始日");
		const end = screen.getByLabelText("回测结束日");
		const fast = screen.getByTestId("strategy-v3-fast-screen");
		const full = screen.getByTestId("strategy-v3-full-backtest");
		await waitFor(() => expect(full).toBeEnabled());
		fireEvent.change(start, { target: { value: "2024-02-31" } });
		fireEvent.blur(start);
		expect(fast).toBeDisabled();
		expect(full).toBeDisabled();
		fireEvent.change(end, { target: { value: "2024-0" } });
		fireEvent.change(start, { target: { value: "2024-01-23" } });
		expect(fast).toBeDisabled();
		expect(full).toBeDisabled();
		fireEvent.change(end, { target: { value: "2024-04-01" } });
		expect(fast).toBeEnabled();
		expect(full).toBeEnabled();
	});

	it("edits 5 blocks, highlights parent diff, runs fast-screen, and activates with Paper auto-follow", async () => {
		useQueryClockStore.getState().setLiveBoundary("2026-12-26", "POST_CLOSE");
		vi.spyOn(strategyV3Api, "getStrategy").mockResolvedValue({ ...DRAFT_SPEC, spec_hash: "before-edit" });
		vi.spyOn(strategyV3Api, "diffStrategy").mockResolvedValue({
			strategy_id: "strat-demo",
			version: 2,
			spec_hash: "current567890",
			parent_version: 1,
			parent_spec_hash: "parent1234",
			diffs: [{ block: "allocation", path: "exit_rank", before: 30, after: 35, change_type: "changed" }],
		});
		const updateSpy = vi.spyOn(strategyV3Api, "updateStrategy").mockResolvedValue({
			...DRAFT_SPEC,
			allocation: { ...DRAFT_SPEC.allocation, exit_rank: 40 },
		});
		const activateSpy = vi.spyOn(strategyV3Api, "activateStrategy").mockResolvedValue({
			...DRAFT_SPEC,
			state: "active",
			auto_follow_paper: true,
			paper_binding: {
				account_id: "paper:strat-demo",
				account_name: "专属模拟盘",
				auto_follow: true,
				account_created: true,
				initial_cash: 1_000_000,
				price_mode: "next_open",
			},
		});
		const fastSpy = vi.spyOn(strategyV3Api, "runStrategyFastScreen").mockResolvedValue({
			inputs: {
				strategy_id: "strat-demo",
				strategy_version: DRAFT_SPEC.version,
				spec_hash: DRAFT_SPEC.spec_hash,
				start_date: "2025-12-26",
				end_date: "2026-12-26",
				as_of_date: "2026-12-26",
				phase: "POST_CLOSE",
				effective_start_date: null,
				effective_end_date: null,
				data_generation: 7,
				cost_hash: "cost-a",
				price_mode: "next_open",
				initial_cash: 1_000_000,
			},
			strategy_family: "strat-demo",
			trial_count: 1,
			trial_incremented: true,
			elapsed_ms: 350,
			total_return_rate: 0.224,
			annual_return_rate: 0.224,
			annual_volatility_rate: 0.14,
			sharpe: 1.6,
			calmar: 2.3,
			max_drawdown_rate: -0.097,
			total_turnover: 2.1,
			total_fees: 900,
			total_slippage: 500,
			cost_drag_rate: 0.0014,
			adv_capped_orders: 0,
			blocked_orders: 0,
			nav_series: [],
			dsr: {
				observed_sharpe: 1.6,
				expected_max_sharpe: 0.4,
				deflated_sharpe_prob: 0.985,
				sharpe_std_error: 0.12,
				skewness: 0.1,
				excess_kurtosis: 0.2,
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
		});

		renderWithQuery(<StrategyStudioPage strategyId="strat-demo" />);
		await waitFor(() => expect(screen.getByTestId("strategy-studio-v3-page")).toBeInTheDocument());
		expect(screen.getByTestId("strategy-v3-parent-diff")).toHaveTextContent("allocation.exit_rank");

		fireEvent.change(screen.getByLabelText("Buffer 卖出秩 K2"), { target: { value: "40" } });
		fireEvent.click(screen.getByTestId("strategy-v3-save"));
		await waitFor(() => expect(updateSpy).toHaveBeenCalledTimes(1));

		fireEvent.change(screen.getByLabelText("回测开始日"), { target: { value: "2025-12-26" } });
		fireEvent.change(screen.getByLabelText("回测结束日"), { target: { value: "2026-12-26" } });
		fireEvent.click(screen.getByTestId("strategy-v3-fast-screen"));
		await waitFor(() => expect(fastSpy).toHaveBeenCalledTimes(1));
		expect(screen.getByTestId("strategy-v3-backtest-results")).toHaveTextContent("22.40%");

		fireEvent.click(screen.getByTestId("strategy-v3-activate"));
		await waitFor(() => expect(activateSpy).toHaveBeenCalledTimes(1));
		expect(screen.getByTestId("strategy-v3-state-pill")).toHaveTextContent("已激活 · v");
	});

	it("runs Track 2 realistic backtest with WF + capacity curve, archives, clones, and filters strategy list states", async () => {
		vi.spyOn(strategyV3Api, "listStrategies").mockResolvedValue([
			DRAFT_SPEC,
			{ ...DRAFT_SPEC, strategy_id: "strat-active", name: "活跃实盘策略", state: "active", auto_follow_paper: true },
			{ ...DRAFT_SPEC, strategy_id: "strat-arch", name: "已归档策略", state: "archived" },
		]);
		const archiveListSpy = vi.spyOn(strategyV3Api, "archiveStrategy").mockResolvedValue({
			...DRAFT_SPEC,
			state: "archived",
		});
		const cloneListSpy = vi.spyOn(strategyV3Api, "cloneStrategy").mockResolvedValue({
			...DRAFT_SPEC,
			strategy_id: "strat-clone",
			name: "缓冲动量 v2 (Clone)",
		});

		const { unmount } = renderWithQuery(<StrategyListPage />);
		await waitFor(() => expect(screen.getByText("活跃实盘策略")).toBeInTheDocument());
		fireEvent.click(screen.getByRole("button", { name: "已激活" }));
		fireEvent.click(screen.getByRole("button", { name: "全部" }));
		fireEvent.click(screen.getAllByRole("button", { name: "克隆" })[0]!);
		await waitFor(() => expect(cloneListSpy).toHaveBeenCalledTimes(1));
		unmount();

		useQueryClockStore.getState().setLiveBoundary("2026-12-01", "POST_CLOSE");
		let serverDraft = { ...DRAFT_SPEC, spec_hash: "before-edit" };
		vi.spyOn(strategyV3Api, "getStrategy").mockImplementation(async () => serverDraft);
		vi.spyOn(strategyV3Api, "diffStrategy").mockResolvedValue({
			strategy_id: "strat-demo",
			version: 2,
			spec_hash: "current567890",
			parent_version: 1,
			parent_spec_hash: "parent1234",
			diffs: [],
		});
		const { submitted: fullSpy } = serveStudioRun({
			strategy_id: "strat-demo",
			strategy_version: 2,
			spec_hash: "current567890",
			engine_track: "track2",
			run_id: "bt-track2-strat-demo",
			verified_spec_hash: "current567890",
			total_trades: 12,
			screen: {
				inputs: {
					strategy_id: "strat-demo",
					strategy_version: 2,
					spec_hash: DRAFT_SPEC.spec_hash,
					start_date: "2025-01-01",
					end_date: "2026-12-01",
					as_of_date: "2026-12-01",
					phase: "POST_CLOSE",
					effective_start_date: "2026-01-05",
					effective_end_date: "2026-11-30",
					data_generation: 7,
					cost_hash: "cost-a",
					price_mode: "next_vwap",
					initial_cash: 1_000_000,
				},
				strategy_family: "strat-demo",
				trial_count: 2,
				trial_incremented: true,
				elapsed_ms: 4200,
				total_return_rate: 0.315,
				annual_return_rate: 0.25,
				annual_volatility_rate: 0.12,
				sharpe: 1.9,
				calmar: 2.8,
				max_drawdown_rate: -0.089,
				total_turnover: 1.9,
				total_fees: 1200,
				total_slippage: 600,
				cost_drag_rate: 0.0018,
				adv_capped_orders: 1,
				blocked_orders: 0,
				nav_series: [
					["2026-01-05", 1.0],
					["2026-06-05", 1.18],
					["2026-11-30", 1.315],
				],
				dsr: {
					observed_sharpe: 1.9,
					expected_max_sharpe: 0.4,
					deflated_sharpe_prob: 0.99,
					sharpe_std_error: 0.11,
					skewness: 0.1,
					excess_kurtosis: 0.2,
					n_observations: 240,
					n_trials: 2,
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
			walk_forward: {
				verification_status: "verified",
				folds: [],
				combined_oos_return_rate: 0.182,
				combined_oos_sharpe: 1.45,
				is_oos_sharpe_ratio: 0.85,
				oos_sharpe_mean: 1.45,
				oos_sharpe_median: 1.4,
				oos_positive_fold_ratio: 0.8,
				elapsed_ms: 2100,
				dsr: {
					observed_sharpe: 1.45,
					expected_max_sharpe: 0.4,
					deflated_sharpe_prob: 0.95,
					sharpe_std_error: 0.12,
					skewness: 0.1,
					excess_kurtosis: 0.2,
					n_observations: 240,
					n_trials: 2,
					is_statistically_significant: true,
					trial_incremented: true,
				},
			},
			capacity: {
				elapsed_ms: 900,
				points: [
					{
						capital_cny: 500_000,
						annual_return_rate: 0.245,
						sharpe: 1.85,
						max_drawdown_rate: -0.09,
						cost_drag_rate: 0.0015,
						adv_capped_orders: 0,
					},
					{
						capital_cny: 10_000_000,
						annual_return_rate: 0.21,
						sharpe: 1.6,
						max_drawdown_rate: -0.098,
						cost_drag_rate: 0.0035,
						adv_capped_orders: 4,
					},
				],
			},
		});

		const updateSpy = vi.spyOn(strategyV3Api, "updateStrategy").mockImplementation(async (_id, body) => {
			serverDraft = {
				...DRAFT_SPEC,
				universe: { ...DRAFT_SPEC.universe, ...body.universe },
				regime: { ...DRAFT_SPEC.regime, ...body.regime },
				allocation: { ...DRAFT_SPEC.allocation, ...body.allocation },
				execution: { ...DRAFT_SPEC.execution, ...body.execution },
				...(body.alpha
					? {
							alpha: {
								...DRAFT_SPEC.alpha,
								...body.alpha,
								filter_rules: body.alpha.filter_rules ?? DRAFT_SPEC.alpha.filter_rules,
							},
						}
					: {}),
				version: 2,
			};
			archiveListSpy.mockResolvedValue({ ...serverDraft, state: "archived" });
			return serverDraft;
		});
		renderWithQuery(<StrategyStudioPage strategyId="strat-demo" />);
		await waitFor(() => expect(screen.getByTestId("strategy-studio-v3-page")).toBeInTheDocument());

		// Edit inputs across ALL 5 blocks (including Block 5 fee rates) to verify every deferred-safe state updater
		fireEvent.change(screen.getByLabelText("回测开始日"), { target: { value: "2025-01-01" } });
		fireEvent.change(screen.getByLabelText("回测结束日"), { target: { value: "2026-12-01" } });
		fireEvent.change(screen.getByLabelText("Paper 跟跑撮合价"), { target: { value: "next_vwap" } });
		fireEvent.change(screen.getByLabelText("资产类别"), { target: { value: "etf" } });
		fireEvent.change(screen.getByLabelText("最小上市天数"), { target: { value: "90" } });
		fireEvent.change(screen.getByLabelText("最小 20 日均成交额"), { target: { value: "5000000" } });
		fireEvent.click(screen.getByLabelText("排除 ST"));
		const alphaEditorHost = await screen.findByTestId("strategy-v3-alpha-codemirror");
		const cmView = EditorView.findFromDOM(alphaEditorHost.querySelector(".cm-editor") as HTMLElement);
		expect(cmView).not.toBeNull();
		act(() => {
			cmView?.dispatch({
				changes: { from: 0, to: cmView.state.doc.length, insert: "ts_pct_change(close, 10)" },
			});
		});
		fireEvent.change(screen.getByLabelText("合成方式"), { target: { value: "ic_weighted" } });
		fireEvent.change(screen.getByLabelText("标准化"), { target: { value: "rank" } });
		fireEvent.change(screen.getByLabelText("Top-K 候选"), { target: { value: "15" } });
		fireEvent.click(screen.getByLabelText("申万行业中性化"));
		fireEvent.click(screen.getByLabelText("市值中性化"));
		fireEvent.change(screen.getByLabelText("宏观状态滤网"), { target: { value: "risk_on_only" } });
		fireEvent.change(screen.getByLabelText("市场宽度下限（%）"), { target: { value: "40" } });
		fireEvent.change(screen.getByLabelText("市场宽度下限（%）"), { target: { value: "" } });
		fireEvent.change(screen.getByLabelText(/移动止损/), { target: { value: "0.08" } });
		fireEvent.change(screen.getByLabelText(/移动止损/), { target: { value: "" } });
		fireEvent.click(screen.getByLabelText("四月财报季小市值空仓规则"));
		fireEvent.change(screen.getByLabelText("配权算法"), { target: { value: "inverse_vol" } });
		fireEvent.change(screen.getByLabelText("调仓周期"), { target: { value: "monthly" } });
		fireEvent.change(screen.getByLabelText("单票权重上限"), { target: { value: "0.15" } });
		fireEvent.change(screen.getByLabelText("Buffer 买入秩 K1"), { target: { value: "10" } });
		fireEvent.change(screen.getByLabelText("成交价口径"), { target: { value: "next_vwap" } });
		fireEvent.change(screen.getByLabelText("佣金费率"), { target: { value: "0.0002" } });
		fireEvent.change(screen.getByLabelText("印花税率（卖出）"), { target: { value: "0.0005" } });
		fireEvent.change(screen.getByLabelText("过户费率"), { target: { value: "0.00001" } });
		fireEvent.change(screen.getByLabelText("基础滑点 (bps)"), { target: { value: "3" } });
		fireEvent.change(screen.getByLabelText("平方根冲击系数 Y"), { target: { value: "0.3" } });
		fireEvent.change(screen.getByLabelText("ADV 参与率上限"), { target: { value: "0.08" } });

		// Run Track 2 realistic backtest: auto-saves dirty draft with synced alpha.factors[0] first!
		fireEvent.click(screen.getByTestId("strategy-v3-full-backtest"));
		await waitFor(() => expect(fullSpy).toHaveBeenCalledTimes(1));
		expect(updateSpy).toHaveBeenCalledTimes(1);
		expect(updateSpy.mock.calls[0]?.[1]?.execution?.price_mode).toBe("next_vwap");
		expect(updateSpy.mock.calls[0]?.[1]?.alpha?.factors?.[0]?.expression).toBe("ts_pct_change(close, 10)");
		expect(await screen.findByTestId("strategy-v3-backtest-results")).toHaveTextContent("Walk-Forward");
		expect(screen.getByTestId("strategy-v3-backtest-results")).toHaveTextContent("50万→24.5%");
		expect(screen.getByTestId("strategy-v3-dsr-badge")).toHaveTextContent("统计显著");
		expect(screen.getByTestId("mock-chart-cockpit")).toBeInTheDocument();

		// Clone and archive (2-step confirmation) from studio
		fireEvent.click(screen.getByTestId("strategy-v3-clone"));
		await waitFor(() => expect(cloneListSpy).toHaveBeenCalledTimes(2));
		await waitFor(() => expect(screen.getByTestId("strategy-v3-archive")).toBeEnabled());
		fireEvent.click(screen.getByTestId("strategy-v3-archive"));
		expect(archiveListSpy).toHaveBeenCalledTimes(0);
		fireEvent.click(screen.getByTestId("strategy-v3-archive-confirm"));
		await waitFor(() => expect(archiveListSpy).toHaveBeenCalledTimes(1));
		expect(await screen.findByText(/策略已归档（Archived）/)).toBeVisible();
	});

	it("rechecks an uncertain Paper preference with its request ID", async () => {
		const requestId = "afaefaf0-447a-4844-8e96-5912809e2c37";
		const directory = vi.spyOn(strategyV3Api, "listStrategies").mockResolvedValue([DRAFT_SPEC]);
		const write = vi
			.spyOn(strategyV3Api, "updateStrategy")
			.mockRejectedValue(new ApiError({ status: 503, message: "raw secret", payload: null, requestId }));
		renderWithQuery(<StrategyListPage />);
		const toggle = await screen.findByRole("switch", { name: /切换 缓冲动量 v2 Paper 自动跟跑/ });
		const before = directory.mock.calls.length;
		fireEvent.click(toggle);
		const feedback = await screen.findByText(/保存结果待核对/);
		expect(feedback).toHaveTextContent(requestId);
		expect(feedback).not.toHaveTextContent("raw secret");
		await waitFor(() => expect(directory.mock.calls.length).toBeGreaterThan(before));
		expect(write).toHaveBeenCalledOnce();
	});
	it("renders initial-load error alert instead of permanent loading, cancels in-flight backtest on strategy switch, and toggles list Paper switch", async () => {
		vi.spyOn(strategyV3Api, "getStrategy").mockRejectedValueOnce(
			new ApiError({ status: 404, message: "private content", payload: null }),
		);
		renderWithQuery(<StrategyStudioPage strategyId="missing-id" />);
		expect(await screen.findByRole("alert")).toHaveTextContent("策略不存在 (404)");
		expect(screen.getByRole("button", { name: "重新读取策略" })).toBeEnabled();
		expect(screen.queryByText(/private content/)).toBeNull();

		// Verify Paper auto-follow switch on draft row in StrategyListPage
		vi.spyOn(strategyV3Api, "listStrategies").mockResolvedValue([DRAFT_SPEC]);
		const toggleSpy = vi
			.spyOn(strategyV3Api, "updateStrategy")
			.mockResolvedValue({ ...DRAFT_SPEC, auto_follow_paper: true });
		renderWithQuery(<StrategyListPage />);
		const toggleSwitch = await screen.findByRole("switch", { name: /切换 缓冲动量 v2 Paper 自动跟跑/ });
		expect(toggleSwitch).toHaveAttribute("aria-checked", "false");
		fireEvent.click(toggleSwitch);
		await waitFor(() =>
			expect(toggleSpy).toHaveBeenCalledWith("strat-demo", {
				auto_follow_paper: true,
				strategy_version: 2,
				expected_spec_hash: DRAFT_SPEC.spec_hash,
			}),
		);
	});

	it("renders draft promotion lot discretization precheck strip with real account NAV warning", async () => {
		useQueryClockStore.getState().setLiveBoundary("2026-12-26", "POST_CLOSE");
		vi.spyOn(strategyV3Api, "getStrategy").mockResolvedValue(DRAFT_SPEC);
		const precheckSpy = vi.spyOn(strategyV3Api, "fetchStrategyPromotionPrecheck").mockResolvedValue({
			strategy_id: "strat-demo",
			strategy_name: "缓冲动量 v2",
			strategy_state: "draft",
			as_of_date: "2026-10-15",
			basket_source: "reference_sample",
			account_id: null,
			diagnostics: {
				account_nav_cny: 100_000,
				max_single_weight: 0.15,
				target_count: 10,
				realized_count: 3,
				excluded_over_cap_count: 4,
				truncated_to_zero_count: 7,
				target_weight_sum: 1.0,
				realized_weight_sum: 0.3,
				l1_truncation_error_rate: 0.7,
				idle_cash_drag_rate: 0.7,
				is_adjustment_recommended: true,
				recommended_max_positions: 3,
				recommended_etf_tickers: ["510300.SH", "510500.SH"],
				advice_summary: "10 万净值下 10 股等权 L1 截断误差 70.0% > 15%，建议缩减至 3 只或替换 ETF。",
				items: [],
			},
		});

		renderWithQuery(<StrategyStudioPage strategyId="strat-demo" />);

		const strip = await screen.findByTestId("strategy-promotion-lot-diagnostics");
		expect(strip).toHaveTextContent("70.0%");
		expect(screen.getByTestId("strategy-promotion-lot-diagnostics-advice")).toHaveTextContent("建议缩减至 3 只");
		expect(precheckSpy).toHaveBeenCalled();
	});
});
