import { EditorView } from "@codemirror/view";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/api/errors";
import { studioValidation } from "@/features/backtests/model/studio-validation";
import { useQueryClockStore } from "@/features/shell";
import { server } from "@/test/setup-msw";
import { serveStudioRun } from "@/test/studio-validation";
import { StrategyStudioSession as StrategyStudioPage } from "@/workflows/strategy-studio";
import * as strategyV3Api from "../api/strategy";
import { bindStudioResult, bindValidationResult, studioValidationInputs } from "../model/studio-result";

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

function pendingResponse<T>() {
	let resolve!: (response: T) => void;
	const promise = new Promise<T>((accept) => {
		resolve = accept;
	});
	return { resolve, promise };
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
			inputs: {
				strategy_id: "strat-n1c",
				strategy_version: overrides.strategy_version ?? 2,
				spec_hash: overrides.spec_hash ?? "hash-v2-05pct",
				start_date: "2025-12-26",
				end_date: "2026-12-26",
				as_of_date: "2026-12-26",
				phase: "POST_CLOSE",
				effective_start_date: "2026-01-05",
				effective_end_date: "2026-06-05",
				data_generation: 7,
				cost_hash: `fee:${"a".repeat(64)}`,
				price_mode: "next_open",
				initial_cash: 1_000_000,
			},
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
	useQueryClockStore.getState().setLiveBoundary("2026-12-26", "POST_CLOSE");
});

afterEach(() => {
	window.localStorage.clear();
	useQueryClockStore.getState().reset();
	vi.restoreAllMocks();
	mockNavigate.mockReset();
});

const dedicated = {
	account_id: "paper:strat-n1c",
	account_name: "专属模拟盘",
	auto_follow: true,
	account_created: true,
	initial_cash: 1_000_000,
	price_mode: "next_open",
} as const;
const activatedSpec: strategyV3Api.StrategySpecResponse = {
	...BASE_SPEC,
	state: "active",
	auto_follow_paper: true,
	paper_binding: dedicated,
};

function occupiedAccount(id: string, accountId: string = dedicated.account_id) {
	return new ApiError({
		status: 409,
		message: "账户冲突",
		errorCode: "PAPER_ACCOUNT_BOUND_CONFLICT",
		payload: {},
		details: { target_paper_account_id: accountId, bound_strategy_id: id, bound_strategy_name: "同名策略" },
	});
}

function readyStudio(onActivated?: () => void, spec: strategyV3Api.StrategySpecResponse = BASE_SPEC) {
	vi.spyOn(strategyV3Api, "getStrategy").mockResolvedValue(spec);
	vi.spyOn(strategyV3Api, "diffStrategy").mockResolvedValue({
		strategy_id: BASE_SPEC.strategy_id,
		version: BASE_SPEC.version,
		spec_hash: BASE_SPEC.spec_hash,
		parent_version: null,
		parent_spec_hash: null,
		diffs: [],
	});
	const client = createQueryClient();
	const view = renderWithClient(
		<StrategyStudioPage strategyId={BASE_SPEC.strategy_id} onActivated={onActivated} />,
		client,
	);
	return { client, view };
}

describe("StrategyStudioPage Stage N1C Trust Fixes", () => {
	it("waits for a verified clock before saving or calculating and adopts its actual date on arrival", async () => {
		useQueryClockStore.getState().reset();
		const fast = vi.spyOn(strategyV3Api, "runStrategyFastScreen").mockRejectedValue(new Error("reached"));
		const { submitted: full } = serveStudioRun(makeFullBacktestResponse());
		readyStudio();
		const run = await screen.findByTestId("strategy-v3-fast-screen");
		expect(run).toBeDisabled();
		expect(screen.getByTestId("strategy-v3-full-backtest")).toBeDisabled();
		expect(screen.getByText(/业务时钟尚未就绪/)).toBeVisible();
		fireEvent.click(run);
		expect(fast).not.toHaveBeenCalled();
		expect(full).not.toHaveBeenCalled();
		act(() => useQueryClockStore.getState().setLiveBoundary("2026-06-05", "PRE_OPEN"));
		await waitFor(() => expect(run).toBeEnabled());
		fireEvent.click(run);
		await waitFor(() => expect(fast).toHaveBeenCalledOnce());
		expect(fast.mock.lastCall?.[1]).toMatchObject({
			as_of_date: "2026-06-05",
			phase: "PRE_OPEN",
			end_date: "2026-06-05",
		});
	});

	it("holds subsequent writes while auto-saving, keeps the newer edit and only computes the saved revision", async () => {
		const queued = pendingResponse<strategyV3Api.StrategySpecResponse>();
		const a = {
			...BASE_SPEC,
			version: BASE_SPEC.version,
			spec_hash: "cap5",
			allocation: { ...BASE_SPEC.allocation, max_single_weight: 0.05 },
		};
		const b = {
			...BASE_SPEC,
			version: BASE_SPEC.version,
			spec_hash: "cap9",
			allocation: { ...BASE_SPEC.allocation, max_single_weight: 0.09 },
		};
		const update = vi
			.spyOn(strategyV3Api, "updateStrategy")
			.mockReturnValueOnce(queued.promise)
			.mockResolvedValueOnce(b);
		const fast = vi.spyOn(strategyV3Api, "runStrategyFastScreen").mockRejectedValue(new Error("unintended"));
		const { client } = readyStudio();
		const cap = await screen.findByLabelText("单票权重上限");
		fireEvent.change(cap, { target: { value: "0.05" } });
		fireEvent.click(screen.getByTestId("strategy-v3-fast-screen"));
		await waitFor(() => expect(update).toHaveBeenCalledOnce());
		fireEvent.change(cap, { target: { value: "0.09" } });
		const save = screen.getByTestId("strategy-v3-save");
		expect(save).toBeDisabled();
		expect(screen.getByTestId("strategy-v3-full-backtest")).toBeDisabled();
		fireEvent.click(save);
		expect(update).toHaveBeenCalledOnce();
		await act(async () => {
			queued.resolve(a);
			await queued.promise;
		});
		await waitFor(() => expect(save).toBeEnabled());
		expect(cap).toHaveValue(0.09);
		expect(fast).not.toHaveBeenCalled();
		fireEvent.click(save);
		await waitFor(() => expect(update).toHaveBeenCalledTimes(2));
		expect(update.mock.lastCall?.[1].allocation?.max_single_weight).toBe(0.09);
		expect(update.mock.lastCall?.[1]).toMatchObject({ strategy_version: 1, expected_spec_hash: "cap5" });
		await waitFor(() =>
			expect(client.getQueryData(strategyV3Api.strategyKeys.detail(BASE_SPEC.strategy_id))).toMatchObject({
				version: BASE_SPEC.version,
				spec_hash: "cap9",
			}),
		);
		expect(cap).toHaveValue(0.09);
	});

	it("withdraws completed feedback after an in-place strategy refresh", async () => {
		serveStudioRun(
			makeFullBacktestResponse({
				strategy_version: BASE_SPEC.version,
				spec_hash: BASE_SPEC.spec_hash,
				verified_spec_hash: BASE_SPEC.spec_hash,
			}),
		);
		const { client } = readyStudio();
		fireEvent.click(await screen.findByTestId("strategy-v3-full-backtest"));
		expect(await screen.findByText(/写实终验完成/)).toHaveTextContent("18.00%");
		act(() => {
			client.setQueryData(strategyV3Api.strategyKeys.detail(BASE_SPEC.strategy_id), {
				...BASE_SPEC,
				version: 2,
				spec_hash: "updated",
			});
		});
		await screen.findByTestId("strategy-v3-stale-badge");
		expect(screen.queryByText(/写实终验完成/)).not.toBeInTheDocument();
	});

	function installedRun(options: Parameters<typeof serveStudioRun>[1]) {
		const full = makeFullBacktestResponse({
			strategy_version: 1,
			spec_hash: BASE_SPEC.spec_hash,
			verified_spec_hash: BASE_SPEC.spec_hash,
		});
		vi.spyOn(strategyV3Api, "getStrategy").mockResolvedValue(BASE_SPEC);
		vi.spyOn(strategyV3Api, "diffStrategy").mockResolvedValue({
			strategy_id: BASE_SPEC.strategy_id,
			version: 1,
			spec_hash: BASE_SPEC.spec_hash,
			parent_version: null,
			parent_spec_hash: null,
			diffs: [],
		});
		return serveStudioRun(full, options);
	}
	const ticketSlot = "ditto.studio.validation.v1.strat-n1c";
	const priorTicket = {
		strategyId: "strat-n1c",
		key: "original-validation",
		runId: null,
		strategy_version: 1,
		expected_spec_hash: "hash-v1-25pct",
		start_date: "2025-12-26",
		end_date: "2026-12-26",
		as_of_date: "2026-12-26",
		phase: "POST_CLOSE",
		initial_cash: 1_000_000,
	};
	it("recovers a v1 validation with its exact key and writes only the normalized ticket on acceptance", async () => {
		const { submitted, reports } = installedRun({});
		window.localStorage.setItem(ticketSlot, JSON.stringify(priorTicket));
		renderWithClient(<StrategyStudioPage strategyId={BASE_SPEC.strategy_id} />);
		const retry = await screen.findByRole("button", { name: "核对原终验" });
		expect(submitted).not.toHaveBeenCalled();
		fireEvent.click(retry);
		expect(await screen.findByTestId("strategy-v3-backtest-results")).toHaveTextContent("18.00%");
		expect(submitted).toHaveBeenCalledExactlyOnceWith("original-validation", {
			strategy_id: "strat-n1c",
			studio_validation: true,
			strategy_version: 1,
			expected_spec_hash: "hash-v1-25pct",
			start_date: "2025-12-26",
			end_date: "2026-12-26",
			as_of_date: "2026-12-26",
			phase: "POST_CLOSE",
			initial_cash: 1_000_000,
		});
		expect(reports).toHaveBeenCalledOnce();
		expect(JSON.parse(window.localStorage.getItem(ticketSlot) ?? "null")).toEqual({
			strategyId: "strat-n1c",
			key: "original-validation",
			runId: "bt-run-track2-999",
			strategyVersion: 1,
			expectedSpecHash: "hash-v1-25pct",
			startDate: "2025-12-26",
			endDate: "2026-12-26",
			asOfDate: "2026-12-26",
			phase: "POST_CLOSE",
			initialCash: 1_000_000,
		});
	});
	it("rejects a conflicting mixed validation record without overwriting it", async () => {
		const { submitted, reads } = installedRun({});
		const ambiguous = JSON.stringify({ ...priorTicket, initialCash: 50_000 });
		window.localStorage.setItem(ticketSlot, ambiguous);
		renderWithClient(<StrategyStudioPage strategyId={BASE_SPEC.strategy_id} />);
		await screen.findByTestId("studio-validation-run");
		expect(screen.getByTestId("studio-validation-run")).toHaveTextContent("无法读取上次终验记录");
		expect(screen.getByTestId("strategy-v3-full-backtest")).toBeDisabled();
		expect(submitted).not.toHaveBeenCalled();
		expect(reads).not.toHaveBeenCalled();
		expect(window.localStorage.getItem(ticketSlot)).toBe(ambiguous);
	});
	it.each(["loseReceipt", "wrongReceipt"] as const)(
		"recovers %s with the original request even after a remount",
		async (issue) => {
			const { submitted, cancel } = installedRun({ [issue]: true });
			const page = <StrategyStudioPage strategyId={BASE_SPEC.strategy_id} />;
			const first = renderWithClient(page);
			fireEvent.click(await screen.findByTestId("strategy-v3-full-backtest"));
			await screen.findByRole("button", { name: "核对原终验" });
			expect(submitted).toHaveBeenCalledOnce();
			expect(submitted.mock.calls[0]?.[0]).toBeTruthy();
			expect(submitted.mock.calls[0]?.[1]).toMatchObject({
				strategy_id: BASE_SPEC.strategy_id,
				strategy_version: 1,
				expected_spec_hash: BASE_SPEC.spec_hash,
				initial_cash: 1000000,
				studio_validation: true,
				start_date: "2025-12-26",
				end_date: "2026-12-26",
				as_of_date: "2026-12-26",
				phase: "POST_CLOSE",
			});
			first.unmount();
			renderWithClient(page);
			const retry = await screen.findByRole("button", { name: "核对原终验" });
			expect(screen.getByTestId("strategy-v3-full-backtest")).toBeDisabled();
			expect(submitted).toHaveBeenCalledOnce();
			fireEvent.click(retry);
			expect(await screen.findByTestId("strategy-v3-backtest-results")).toHaveTextContent("18.00%");
			expect(submitted).toHaveBeenCalledTimes(2);
			expect(submitted.mock.calls[1]).toEqual(submitted.mock.calls[0]);
			expect(cancel).not.toHaveBeenCalled();
		},
	);
	it("does not follow a different strategy or use a mismatched run as evidence", async () => {
		const { reports } = installedRun({ staleDetail: true });
		renderWithClient(<StrategyStudioPage strategyId={BASE_SPEC.strategy_id} />);
		fireEvent.click(await screen.findByTestId("strategy-v3-full-backtest"));
		expect(await screen.findByText(/任务身份不符/)).toBeVisible();
		expect(reports).not.toHaveBeenCalled();
		expect(screen.queryByTestId("strategy-v3-backtest-results")).toBeNull();
	});
	it.each(["BACKTEST_INPUTS_UNAVAILABLE", "CONFLICT"])(
		"distinguishes a pre-admission refusal from an unresolved %s after remount",
		async (code) => {
			const { submitted } = installedRun({});
			let key: string | null = null;
			server.use(
				http.post(
					"/api/v1/backtests/runs",
					({ request }) => {
						key = request.headers.get("Idempotency-Key");
						return HttpResponse.json({ error_code: code, detail: "核对输入" }, { status: 409 });
					},
					{ once: true },
				),
			);
			const page = <StrategyStudioPage strategyId={BASE_SPEC.strategy_id} />;
			const first = renderWithClient(page);
			fireEvent.click(await screen.findByTestId("strategy-v3-full-backtest"));
			const refused = code === "BACKTEST_INPUTS_UNAVAILABLE";
			await screen.findByText(refused ? /终验未受理/ : /受理结果待核实/);
			expect(key).toBeTruthy();
			first.unmount();
			renderWithClient(page);
			const button = await screen.findByTestId("strategy-v3-full-backtest");
			if (refused) {
				expect(window.localStorage.getItem(ticketSlot)).toBeNull();
				fireEvent.change(screen.getByLabelText("回测初始资金"), { target: { value: "500000" } });
				expect(button).toBeEnabled();
				fireEvent.click(button);
				await waitFor(() => expect(submitted).toHaveBeenCalledOnce());
				expect(submitted.mock.calls[0]?.[0]).not.toEqual(key);
				expect(submitted.mock.calls[0]?.[1]).toMatchObject({ initial_cash: 500000 });
			} else {
				expect(button).toBeDisabled();
				fireEvent.click(await screen.findByRole("button", { name: "核对原终验" }));
				await waitFor(() => expect(submitted).toHaveBeenCalledOnce());
				expect(submitted.mock.calls[0]?.[0]).toBe(key);
			}
		},
	);
	it("returns the editor to a usable state on definitive validation refusal", async () => {
		const { reads } = installedRun({ rejected: true });
		renderWithClient(<StrategyStudioPage strategyId={BASE_SPEC.strategy_id} />);
		fireEvent.click(await screen.findByTestId("strategy-v3-full-backtest"));
		expect(await screen.findByText(/终验未受理/)).toBeVisible();
		expect(screen.getByTestId("strategy-v3-full-backtest")).toBeEnabled();
		expect(reads).not.toHaveBeenCalled();
		expect(screen.queryByRole("button", { name: "核对原终验" })).toBeNull();
	});
	it("keeps the original record and sends nothing when persistence is unavailable", async () => {
		const { submitted } = installedRun({});
		renderWithClient(<StrategyStudioPage strategyId={BASE_SPEC.strategy_id} />);
		const button = await screen.findByTestId("strategy-v3-full-backtest");
		vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
			throw new Error("storage offline");
		});
		fireEvent.click(button);
		expect(await screen.findByText(/本次未提交/)).toBeVisible();
		expect(submitted).not.toHaveBeenCalled();
	});
	it("resumes the same run by id, with measured progress and no submit or cancel on navigation", async () => {
		const { submitted, reads, reports, cancel, finish } = installedRun({ running: true });
		const page = <StrategyStudioPage strategyId={BASE_SPEC.strategy_id} />;
		const first = renderWithClient(page);
		fireEvent.click(await screen.findByTestId("strategy-v3-full-backtest"));
		const status = await screen.findByTestId("studio-validation-run");
		await waitFor(() => expect(status).toHaveTextContent("15 / 30 交易日"));
		expect(status).toHaveTextContent("阶段未记录");
		// Status and submission must remain together when the editor scrolls.
		expect(screen.getByTestId("strategy-v3-full-backtest").closest("header")).toContainElement(status);
		expect(within(status).getByRole("link")).toHaveAttribute("href", "/research/backtests/bt-run-track2-999");
		expect(reports).not.toHaveBeenCalled();
		first.unmount();
		finish();
		renderWithClient(page);
		expect(await screen.findByTestId("strategy-v3-backtest-results")).toHaveTextContent("18.00%");
		expect(submitted).toHaveBeenCalledOnce();
		expect(reads).toHaveBeenCalledTimes(2);
		expect(reports).toHaveBeenCalledOnce();
		expect(cancel).not.toHaveBeenCalled();
	});
	it.each(["missing", "wrongRun"] as const)(
		"keeps the run link but withholds an unverified %s report",
		async (kind) => {
			const { reports } = installedRun({ [kind]: true });
			renderWithClient(<StrategyStudioPage strategyId={BASE_SPEC.strategy_id} />);
			fireEvent.click(await screen.findByTestId("strategy-v3-full-backtest"));
			const status = await screen.findByTestId("studio-validation-run");
			await waitFor(() => expect(status).toHaveTextContent(kind === "missing" ? "原报告缺失" : "终验报告身份不符"));
			expect(screen.queryByTestId("strategy-v3-backtest-results")).toBeNull();
			expect(reports).toHaveBeenCalledTimes(kind === "missing" ? 0 : 1);
		},
	);

	it("keeps one submitted result through Track 2 → different Track 1, absent NAV and failed rerun", async () => {
		const full = makeFullBacktestResponse({
			strategy_version: BASE_SPEC.version,
			spec_hash: BASE_SPEC.spec_hash,
			verified_spec_hash: BASE_SPEC.spec_hash,
		});
		vi.spyOn(strategyV3Api, "getStrategy").mockResolvedValue(BASE_SPEC);
		vi.spyOn(strategyV3Api, "diffStrategy").mockResolvedValue({
			strategy_id: BASE_SPEC.strategy_id,
			version: BASE_SPEC.version,
			spec_hash: BASE_SPEC.spec_hash,
			parent_version: null,
			parent_spec_hash: null,
			diffs: [],
		});
		serveStudioRun(full);
		const fast = vi
			.spyOn(strategyV3Api, "runStrategyFastScreen")
			.mockResolvedValueOnce({
				...full.screen,
				inputs: {
					strategy_id: BASE_SPEC.strategy_id,
					strategy_version: BASE_SPEC.version,
					spec_hash: BASE_SPEC.spec_hash,
					start_date: "2025-12-26",
					end_date: "2026-04-01",
					as_of_date: "2026-12-26",
					phase: "POST_CLOSE",
					effective_start_date: null,
					effective_end_date: null,
					data_generation: 7,
					cost_hash: "cost-a",
					price_mode: "next_open",
					initial_cash: 1_000_000,
				},
				nav_series: [],
				annual_return_rate: -0.08,
				total_return_rate: -0.04,
			})
			.mockRejectedValueOnce(new Error("筛选中断"));
		renderWithClient(<StrategyStudioPage strategyId={BASE_SPEC.strategy_id} />);
		await screen.findByTestId("strategy-studio-v3-page");
		fireEvent.change(screen.getByLabelText("回测开始日"), { target: { value: "2025-12-26" } });
		fireEvent.change(screen.getByLabelText("回测结束日"), { target: { value: "2026-12-26" } });
		fireEvent.click(screen.getByTestId("strategy-v3-full-backtest"));
		const panel = await screen.findByTestId("strategy-v3-backtest-results");
		expect(panel).toHaveTextContent("18.00%");
		const digest = `fee:${"a".repeat(64)}`;
		fireEvent.click(screen.getByTitle(digest));
		expect(screen.getByText(digest)).toBeVisible();
		expect(panel).toHaveTextContent("复制完整标识");
		expect(screen.getByTestId("mock-chart-cockpit")).toBeInTheDocument();
		fireEvent.change(screen.getByLabelText("回测结束日"), { target: { value: "2026-04-01" } });
		expect.soft(screen.queryByTestId("strategy-v3-stale-badge")).toBeInTheDocument();
		fireEvent.click(screen.getByTestId("strategy-v3-fast-screen"));
		await waitFor(() => expect(fast).toHaveBeenCalledTimes(1));
		const current = screen.getByTestId("strategy-v3-backtest-results");
		expect(current).toHaveTextContent("-8.00%");
		expect(current).toHaveTextContent("Track 1");
		expect(current).toHaveTextContent("2026-04-01");
		expect(current).toHaveTextContent("暂无净值曲线");
		expect(current).not.toHaveTextContent("18.00%");
		expect(screen.queryByTestId("mock-chart-cockpit")).not.toBeInTheDocument();
		expect(screen.queryByTestId("strategy-v3-persisted-run-link")).not.toBeInTheDocument();
		fireEvent.change(screen.getByLabelText("回测初始资金"), { target: { value: "500000" } });
		expect(screen.getByTestId("strategy-v3-stale-badge")).toBeInTheDocument();
		fireEvent.click(screen.getByTestId("strategy-v3-fast-screen"));
		expect(await screen.findByText(/请求结果待核实/)).toBeInTheDocument();
		expect(fast.mock.lastCall?.[1].initial_cash).toBe(500000);
		expect(screen.queryByTestId("strategy-v3-backtest-results")).not.toBeInTheDocument();
		fireEvent.change(screen.getByLabelText("回测初始资金"), { target: { value: "1000000" } });
		fireEvent.change(screen.getByLabelText("回测结束日"), { target: { value: "2026-12-26" } });
		fireEvent.click(screen.getByTestId("strategy-v3-full-backtest"));
		expect(await screen.findByText(/写实终验完成/)).toHaveTextContent("18.00%");
		expect(screen.getByTestId("strategy-v3-backtest-results")).toHaveTextContent("Track 2");
		expect(screen.getByTestId("mock-chart-cockpit")).toBeInTheDocument();
		expect(screen.getByTestId("strategy-v3-persisted-run-link")).toBeInTheDocument();
		expect(screen.queryByText(/-8\.00%/)).toBeNull();
	});

	it("keeps missing experiment evidence distinct from measured zeros", () => {
		const result = makeFullBacktestResponse({
			strategy_version: BASE_SPEC.version,
			spec_hash: BASE_SPEC.spec_hash,
			verified_spec_hash: BASE_SPEC.spec_hash,
		});
		const inputs = result.screen.inputs;
		if (!inputs || !result.walk_forward) throw new Error("missing test inputs");
		const request = studioValidationInputs(BASE_SPEC, inputs);
		function bind(report: strategyV3Api.StrategyFullBacktestResponse) {
			const projection = studioValidation({ run_id: "bt-run-track2-999", studio_result: report });
			if (!projection) throw new Error("missing validation projection");
			expect(projection).not.toHaveProperty("screen");
			expect(projection.inputs).not.toHaveProperty("spec_hash");
			return bindValidationResult(BASE_SPEC, request, projection);
		}
		const withGap = bind({
			...result,
			walk_forward: { ...result.walk_forward, observed_days: null, required_min_days: null },
		});
		expect(withGap.walkForward?.notice).toContain("样本不足");
		expect(withGap.walkForward?.notice).not.toMatch(/0 个交易日|180|null/);
		expect(withGap.metrics).toContainEqual(["年化收益", "18.00%"]);
		expect(withGap.chart?.identity.snapshotId).toContain(inputs.cost_hash);
		const measured = bind({
			...result,
			walk_forward: { ...result.walk_forward, observed_days: 0 },
		});
		expect(measured.walkForward?.notice).toContain("已观测 0 个交易日");
	});

	it("refuses to attach unverified report metadata or a mismatched execution price to a run", () => {
		const result = makeFullBacktestResponse({
			strategy_version: BASE_SPEC.version,
			spec_hash: BASE_SPEC.spec_hash,
			verified_spec_hash: BASE_SPEC.spec_hash,
		});
		const request = result.screen.inputs;
		if (!request) throw new Error("missing test request");
		const wrongMode = { ...result.screen, screen: result.screen };
		expect(() => bindStudioResult(BASE_SPEC, request, wrongMode)).toThrow();
		for (const track of [undefined, "other", null, "track1"]) {
			const reply = structuredClone(result);
			Object.defineProperty(reply, "engine_track", { value: track });
			expect(studioValidation({ run_id: "bt-run-track2-999", studio_result: reply })).toBeNull();
		}
		for (const stale of [
			{ verified_spec_hash: null },
			{ strategy_version: 2 },
			{ strategy_id: "different" },
			{ spec_hash: "changed" },
		]) {
			expect(studioValidation({ run_id: "bt-run-track2-999", studio_result: { ...result, ...stale } })).toBeNull();
		}
		const validation = studioValidation({ run_id: "bt-run-track2-999", studio_result: result });
		if (!validation) throw new Error("missing test report");
		const intent = studioValidationInputs(BASE_SPEC, request);
		expect(() => bindValidationResult(BASE_SPEC, { ...intent, initialCash: 600_000 }, validation)).toThrow();
		expect(() => bindValidationResult(BASE_SPEC, { ...intent, expectedSpecHash: "wrong" }, validation)).toThrow();
		expect(() =>
			bindStudioResult(BASE_SPEC, request, {
				...result.screen,
				inputs: { ...request, price_mode: "next_vwap" },
			}),
		).toThrow();
		expect(() =>
			bindStudioResult(BASE_SPEC, request, { ...result.screen, inputs: { ...request, data_generation: 0 } }),
		).toThrow();
		expect(() =>
			bindStudioResult(BASE_SPEC, request, { ...result.screen, inputs: { ...request, strategy_version: 2 } }),
		).toThrow();
		expect(() => bindStudioResult(BASE_SPEC, request, { ...result.screen, nav_series: [["2026-12-27", 1]] })).toThrow();
	});

	it("skips computation on a failed save, retaining the dirty strategy", async () => {
		vi.spyOn(strategyV3Api, "getStrategy").mockResolvedValue(BASE_SPEC);
		vi.spyOn(strategyV3Api, "diffStrategy").mockResolvedValue({
			strategy_id: BASE_SPEC.strategy_id,
			version: 1,
			spec_hash: BASE_SPEC.spec_hash,
			parent_version: null,
			parent_spec_hash: null,
			diffs: [],
		});
		const save = vi.spyOn(strategyV3Api, "updateStrategy").mockRejectedValue(new Error("无法保存"));
		const fast = vi.spyOn(strategyV3Api, "runStrategyFastScreen");
		renderWithClient(<StrategyStudioPage strategyId={BASE_SPEC.strategy_id} />);
		const input = await screen.findByLabelText("单票权重上限");
		fireEvent.change(input, { target: { value: "0.05" } });
		fireEvent.click(screen.getByTestId("strategy-v3-fast-screen"));
		await screen.findByText(/无法保存/);
		expect(save).toHaveBeenCalledOnce();
		expect(fast).not.toHaveBeenCalled();
		expect(input).toHaveValue(0.05);
	});

	it.each(["draft", "version", "capital"])("does not let a late request own the current %s", async (change) => {
		const deferred = pendingResponse<strategyV3Api.StrategyFullBacktestResponse>();
		vi.spyOn(strategyV3Api, "getStrategy").mockImplementation(async (id) => ({ ...BASE_SPEC, strategy_id: id }));
		vi.spyOn(strategyV3Api, "diffStrategy").mockResolvedValue({
			strategy_id: BASE_SPEC.strategy_id,
			version: 1,
			spec_hash: BASE_SPEC.spec_hash,
			parent_version: null,
			parent_spec_hash: null,
			diffs: [],
		});
		const { reads: run } = serveStudioRun(deferred.promise);
		const qc = createQueryClient();
		const view = renderWithClient(<StrategyStudioPage strategyId={BASE_SPEC.strategy_id} />, qc);
		await screen.findByTestId("strategy-studio-v3-page");
		fireEvent.click(screen.getByTestId("strategy-v3-full-backtest"));
		await waitFor(() => expect(run).toHaveBeenCalledOnce());
		if (change === "capital") fireEvent.change(screen.getByLabelText("回测初始资金"), { target: { value: "500000" } });
		else if (change === "draft")
			view.rerender(
				<QueryClientProvider client={qc}>
					<StrategyStudioPage strategyId="other" />
				</QueryClientProvider>,
			);
		else
			act(() => {
				qc.setQueryData(strategyV3Api.strategyKeys.detail(BASE_SPEC.strategy_id), {
					...BASE_SPEC,
					version: 2,
					spec_hash: "refreshed",
				});
			});
		await act(async () => {
			deferred.resolve(
				makeFullBacktestResponse({
					strategy_version: 1,
					spec_hash: BASE_SPEC.spec_hash,
					verified_spec_hash: BASE_SPEC.spec_hash,
				}),
			);
			await deferred.promise;
		});
		expect(screen.queryByText(/写实终验完成/)).toBeNull();
		expect(screen.queryByTestId("strategy-v3-persisted-run-link")).toBeNull();
	});

	it("uses the real historical phase and ignores a response after switching clocks", async () => {
		const didRun = pendingResponse<strategyV3Api.FastScreenResponse>();
		vi.spyOn(strategyV3Api, "getStrategy").mockResolvedValue(BASE_SPEC);
		vi.spyOn(strategyV3Api, "diffStrategy").mockResolvedValue({
			strategy_id: BASE_SPEC.strategy_id,
			version: BASE_SPEC.version,
			spec_hash: BASE_SPEC.spec_hash,
			parent_version: null,
			parent_spec_hash: null,
			diffs: [],
		});
		const fast = vi.spyOn(strategyV3Api, "runStrategyFastScreen").mockReturnValue(didRun.promise);
		useQueryClockStore.getState().setLiveBoundary("2026-12-26", "POST_CLOSE");
		useQueryClockStore.getState().enterHistorical("2026-06-05", "PRE_OPEN");
		renderWithClient(<StrategyStudioPage strategyId={BASE_SPEC.strategy_id} />);
		await screen.findByTestId("strategy-studio-v3-page");
		fireEvent.click(screen.getByTestId("strategy-v3-fast-screen"));
		await waitFor(() => expect(fast).toHaveBeenCalledTimes(1));
		expect
			.soft(fast.mock.lastCall?.[1])
			.toMatchObject({ as_of_date: "2026-06-05", phase: "PRE_OPEN", end_date: "2026-06-05" });
		act(() => useQueryClockStore.getState().enterHistorical("2026-06-05", "POST_CLOSE"));
		await act(async () => {
			const old = makeFullBacktestResponse({
				strategy_version: BASE_SPEC.version,
				spec_hash: BASE_SPEC.spec_hash,
			}).screen;
			if (!old.inputs) throw new Error("missing fixture clock");
			const original = {
				...old,
				inputs: {
					...old.inputs,
					start_date: "2025-06-05",
					end_date: "2026-06-05",
					as_of_date: "2026-06-05",
					phase: "PRE_OPEN" as const,
					effective_end_date: "2026-06-04",
				},
				nav_series: [
					["2026-01-05", 1],
					["2026-06-04", 1.18],
				],
			} satisfies strategyV3Api.FastScreenResponse;
			const firstRequest = fast.mock.calls[0]?.[1];
			if (!firstRequest?.as_of_date || !firstRequest.phase || firstRequest.initial_cash == null)
				throw new Error("missing original submission");
			const { as_of_date, phase, initial_cash, start_date, end_date } = firstRequest;
			expect(() =>
				bindStudioResult(BASE_SPEC, { as_of_date, phase, initial_cash, start_date, end_date }, original),
			).not.toThrow();
			didRun.resolve(original);
			await didRun.promise;
		});
		expect(screen.queryByTestId("strategy-v3-backtest-results")).not.toBeInTheDocument();
		expect(screen.queryByText(/极速初筛完成/)).not.toBeInTheDocument();
	});

	it("preserves auto-saved 5% cap in cache without reverting to 25%, renders Track 2 triggers + run link + honest insufficient WF, and marks edited KPIs stale blocking activation", async () => {
		vi.spyOn(strategyV3Api, "getStrategy").mockResolvedValue({ ...BASE_SPEC, version: 2 });
		vi.spyOn(strategyV3Api, "diffStrategy").mockResolvedValue({
			strategy_id: "strat-n1c",
			version: 2,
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
		serveStudioRun(makeFullBacktestResponse());

		renderWithClient(<StrategyStudioPage strategyId="strat-n1c" />);
		await screen.findByTestId("strategy-studio-v3-page");

		// Edit max_single_weight from 0.25 to 0.05 and run Track 2 full backtest (triggers auto-save)
		const weightCapInput = screen.getByLabelText("单票权重上限");
		fireEvent.change(weightCapInput, { target: { value: "0.05" } });
		fireEvent.change(screen.getByLabelText("回测开始日"), { target: { value: "2025-12-26" } });
		fireEvent.change(screen.getByLabelText("回测结束日"), { target: { value: "2026-12-26" } });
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

	it.each(["fresh", "warm"] as const)(
		"persists unsaved local draft in sessionStorage and allows restoring after navigation remount (%s cache)",
		async (cache) => {
			vi.spyOn(strategyV3Api, "getStrategy").mockResolvedValue(BASE_SPEC);
			vi.spyOn(strategyV3Api, "diffStrategy").mockResolvedValue({
				strategy_id: "strat-n1c",
				version: 1,
				spec_hash: "hash-v1-25pct",
				parent_version: null,
				parent_spec_hash: null,
				diffs: [],
			});

			const qc = new QueryClient({ defaultOptions: { queries: { staleTime: 60_000, retry: false } } });
			const { unmount } = renderWithClient(<StrategyStudioPage strategyId="strat-n1c" />, qc);
			await screen.findByTestId("strategy-studio-v3-page");

			fireEvent.change(screen.getByLabelText("Buffer 买入秩 K1"), { target: { value: "12" } });
			expect(screen.getByLabelText("Buffer 买入秩 K1")).toHaveValue(12);
			unmount();

			// Remounting offers draft recovery banner and restores K1=12
			renderWithClient(<StrategyStudioPage strategyId="strat-n1c" />, cache === "warm" ? qc : createQueryClient());
			await screen.findByTestId("strategy-studio-v3-page");
			expect(screen.getByTestId("strategy-v3-archive")).toBeDisabled();
			expect(screen.getByTestId("strategy-v3-activate")).toBeDisabled();
			expect(screen.getByTestId("strategy-v3-delete-draft")).toBeDisabled();
			expect(screen.getByLabelText("Buffer 买入秩 K1")).toBeDisabled();
			const banner = await screen.findByTestId("strategy-v3-draft-restore-banner");
			fireEvent.click(within(banner).getByRole("button", { name: "恢复未保存修改" }));
			expect(screen.getByLabelText("Buffer 买入秩 K1")).toHaveValue(12);
			expect(screen.getByLabelText("Buffer 买入秩 K1")).toBeEnabled();
			expect(screen.getByTestId("strategy-v3-save")).toBeEnabled();
			expect(screen.getByTestId("strategy-v3-archive")).toBeDisabled();
		},
	);

	it.each(["cloned", "changed", "active"] as const)(
		"keeps a local draft isolated when the cached base was %s",
		async (kind) => {
			const save = vi.spyOn(strategyV3Api, "updateStrategy");
			const { client, view } = readyStudio();
			const input = await screen.findByLabelText("Buffer 买入秩 K1");
			fireEvent.change(input, { target: { value: "12" } });
			view.unmount();
			const latest = {
				...BASE_SPEC,
				version: kind === "cloned" ? 2 : 1,
				spec_hash: kind === "changed" ? "same-version-new-hash" : BASE_SPEC.spec_hash,
				state: kind === "active" ? ("active" as const) : ("draft" as const),
			};
			client.setDefaultOptions({ queries: { retry: false, staleTime: 60_000 } });
			client.setQueryData(strategyV3Api.strategyKeys.detail(BASE_SPEC.strategy_id), latest);
			renderWithClient(<StrategyStudioPage strategyId={BASE_SPEC.strategy_id} />, client);
			const banner = await screen.findByTestId("strategy-v3-draft-restore-banner");
			expect(banner).toHaveTextContent("本地稿与当前版本不一致");
			expect(within(banner).queryByRole("button", { name: "恢复未保存修改" })).toBeNull();
			expect(within(banner).getByLabelText("保留的本地草稿")).toHaveDisplayValue(/"enter_rank": 12/);
			expect(screen.getByTestId("strategy-v3-archive")).toBeDisabled();
			if (kind !== "active") {
				expect(screen.getByTestId("strategy-v3-save")).toBeDisabled();
				expect(screen.getByTestId("strategy-v3-activate")).toBeDisabled();
			}
			fireEvent.click(within(banner).getByRole("button", { name: "丢弃本地草稿" }));
			expect(screen.queryByTestId("strategy-v3-draft-restore-banner")).toBeNull();
			expect(screen.getByLabelText("Buffer 买入秩 K1")).toHaveValue(20);
			expect(save).not.toHaveBeenCalled();
		},
	);

	it("keeps a partial legacy draft readable without applying it to the current strategy", async () => {
		const key = "ditto:strategy-v3-draft:" + BASE_SPEC.strategy_id;
		const broken = JSON.stringify({
			baseVersion: BASE_SPEC.version,
			baseSpecHash: BASE_SPEC.spec_hash,
			draft: { ...BASE_SPEC, alpha: { factors: null } },
		});
		window.sessionStorage.setItem(key, broken);
		readyStudio();
		expect(await screen.findByLabelText("保留的本地草稿")).toHaveDisplayValue(/"factors": null/);
		expect(screen.queryByRole("button", { name: "恢复未保存修改" })).toBeNull();
		expect(screen.getByTestId("strategy-v3-save")).toBeDisabled();
		expect(window.sessionStorage.getItem(key)).toBe(broken);
	});
	it.each([
		[
			"only a hidden factor edited",
			{ alpha: { ...BASE_SPEC.alpha, factors: BASE_SPEC.alpha.factors.map((f) => ({ ...f, expression: "close" })) } },
		],
		["only the visible formula edited", { alpha: { ...BASE_SPEC.alpha, composite_expression: "close" } }],
		["missing commission", { execution: { ...BASE_SPEC.execution, commission_rate: undefined } }],
		["missing universe", { universe: { ...BASE_SPEC.universe, instrument_ids: undefined } }],
		["incomplete factor", { alpha: { ...BASE_SPEC.alpha, factors: [{ expression: "close" }] } }],
		["missing rank", { allocation: { ...BASE_SPEC.allocation, exit_rank: undefined } }],
		["invalid name", { name: {} }],
		["invalid regime", { regime: { ...BASE_SPEC.regime, trailing_stop_rate: "0.1" } }],
	] as const)("does not default a local draft with %s", async (_kind, partial) => {
		const base = {
			...BASE_SPEC,
			universe: { ...BASE_SPEC.universe, instrument_ids: [101, 102] },
			execution: { ...BASE_SPEC.execution, commission_rate: 0.0001 },
		};
		const key = "ditto:strategy-v3-draft:" + base.strategy_id;
		const broken = JSON.stringify({
			baseVersion: base.version,
			baseSpecHash: base.spec_hash,
			draft: { ...base, allocation: { ...base.allocation, enter_rank: 12 }, ...partial },
		});
		window.sessionStorage.setItem(key, broken);
		readyStudio(undefined, base);
		await screen.findByTestId("strategy-v3-draft-restore-banner");
		expect(screen.queryByRole("button", { name: "恢复未保存修改" })).toBeNull();
		expect(screen.getByLabelText("保留的本地草稿")).toBeInTheDocument();
		expect(window.sessionStorage.getItem(key)).toBe(broken);
	});
	it.each([false, true])("restores valid single-factor formulas after a linked edit (%s)", async (editFormula) => {
		const base = { ...BASE_SPEC, alpha: { ...BASE_SPEC.alpha, composite_expression: "cs_rank(close)" } };
		const alpha = editFormula
			? {
					...base.alpha,
					composite_expression: "close",
					factors: base.alpha.factors.map((f) => ({ ...f, expression: "close" })),
				}
			: base.alpha;
		const draft = { ...base, alpha, allocation: { ...base.allocation, enter_rank: 12 } };
		window.sessionStorage.setItem(
			"ditto:strategy-v3-draft:" + base.strategy_id,
			JSON.stringify({ baseVersion: base.version, baseSpecHash: base.spec_hash, draft }),
		);
		const save = vi.spyOn(strategyV3Api, "updateStrategy").mockResolvedValue({ ...draft, spec_hash: "changed" });
		readyStudio(undefined, base);
		fireEvent.click(await screen.findByRole("button", { name: "恢复未保存修改" }));
		fireEvent.click(screen.getByTestId("strategy-v3-save"));
		await screen.findByText(/已保存草稿/);
		expect(save.mock.calls[0]?.[1]).toMatchObject({ alpha });
	});
	it("restores a deliberate zero fee, a cleared stop and an unchanged instrument restriction", async () => {
		const base = { ...BASE_SPEC, universe: { ...BASE_SPEC.universe, instrument_ids: [101, 102] } };
		const { client, view } = readyStudio(undefined, base);
		fireEvent.change(await screen.findByLabelText("佣金费率"), { target: { value: "0" } });
		fireEvent.change(screen.getByLabelText(/移动止损/), { target: { value: "" } });
		view.unmount();
		renderWithClient(<StrategyStudioPage strategyId={base.strategy_id} />, client);
		fireEvent.click(await screen.findByRole("button", { name: "恢复未保存修改" }));
		expect(screen.getByLabelText("佣金费率")).toHaveValue(0);
		expect(screen.getByLabelText(/移动止损/)).toHaveValue(null);
		const save = vi.spyOn(strategyV3Api, "updateStrategy").mockResolvedValue({
			...base,
			spec_hash: "no-fee",
			regime: { ...base.regime, trailing_stop_rate: null },
			execution: { ...base.execution, commission_rate: 0 },
		});
		fireEvent.click(screen.getByTestId("strategy-v3-save"));
		await screen.findByText(/已保存草稿/);
		expect(save.mock.calls[0]?.[1]).toMatchObject({
			universe: { instrument_ids: [101, 102] },
			execution: { commission_rate: 0 },
			regime: { trailing_stop_rate: null },
		});
	});
	it.each(["save", "fast-screen", "activate"] as const)(
		"keeps a 503 draft %s uncertain and shows only the safe request ID",
		async (action) => {
			const requestId = "52ae5171-4ea7-4232-ab56-89fed7342c86";
			const save = vi
				.spyOn(strategyV3Api, "updateStrategy")
				.mockRejectedValue(new ApiError({ status: 503, message: "raw secret", payload: null, requestId }));
			const fast = vi.spyOn(strategyV3Api, "runStrategyFastScreen");
			const activate = vi.spyOn(strategyV3Api, "activateStrategy");
			readyStudio();
			fireEvent.change(await screen.findByLabelText("Buffer 买入秩 K1"), { target: { value: "12" } });
			fireEvent.click(screen.getByTestId("strategy-v3-" + action));
			await waitFor(() => expect(save).toHaveBeenCalledOnce());
			const feedback = await screen.findByTestId("strategy-v3-feedback");
			expect(feedback).toHaveTextContent("待核对");
			expect(feedback).toHaveTextContent(requestId);
			expect(feedback).not.toHaveTextContent("raw secret");
			expect(fast).not.toHaveBeenCalled();
			expect(activate).not.toHaveBeenCalled();
			expect(screen.getByLabelText("Buffer 买入秩 K1")).toHaveValue(12);
		},
	);
	it("retains the draft and both diagnostics when a failed write is followed by a failed refresh", async () => {
		const writeId = "52ae5171-4ea7-4232-ab56-89fed7342c86";
		const readId = "b371f1c2-99a2-4d45-930f-16da4196cc84";
		const failure = (requestId: string) =>
			new ApiError({ status: 503, message: "private content", payload: null, requestId });
		const save = vi.spyOn(strategyV3Api, "updateStrategy").mockRejectedValue(failure(writeId));
		const run = vi.spyOn(strategyV3Api, "runStrategyFastScreen");
		readyStudio();
		const rank = await screen.findByLabelText("Buffer 买入秩 K1");
		fireEvent.change(rank, { target: { value: "12" } });
		const get = vi.mocked(strategyV3Api.getStrategy).mockRejectedValueOnce(failure(readId));
		fireEvent.click(screen.getByTestId("strategy-v3-fast-screen"));
		const retry = await screen.findByRole("button", { name: "重新读取策略" });
		expect(screen.getByTestId("strategy-v3-feedback")).toHaveTextContent(writeId);
		expect(screen.getByText(new RegExp(readId))).toBeVisible();
		expect(screen.queryByText(/private content/)).toBeNull();
		expect(screen.getByRole("button", { name: "复制策略研究诊断" })).toBeEnabled();
		expect(screen.getByLabelText("Buffer 买入秩 K1")).toBe(rank);
		expect(rank).toHaveValue(12);
		for (const name of ["save", "activate", "archive", "clone", "fast-screen", "full-backtest"]) {
			const action = screen.getByTestId("strategy-v3-" + name);
			expect(action).toBeDisabled();
			fireEvent.click(action);
		}
		expect(get).toHaveBeenCalledTimes(2);
		fireEvent.click(retry);
		await waitFor(() => expect(screen.getByTestId("strategy-v3-save")).toBeEnabled());
		expect(screen.getByLabelText("Buffer 买入秩 K1")).toBe(rank);
		expect(rank).toHaveValue(12);
		expect(get).toHaveBeenCalledTimes(3);
		expect(save).toHaveBeenCalledOnce();
		expect(run).not.toHaveBeenCalled();
	});
	it("guards a hot remount while the refreshed version is still in flight", async () => {
		const { client, view } = readyStudio();
		fireEvent.change(await screen.findByLabelText("Buffer 买入秩 K1"), { target: { value: "12" } });
		view.unmount();
		const read = pendingResponse<strategyV3Api.StrategySpecResponse>();
		vi.mocked(strategyV3Api.getStrategy).mockReturnValueOnce(read.promise);
		renderWithClient(<StrategyStudioPage strategyId={BASE_SPEC.strategy_id} />, client);
		const banner = await screen.findByTestId("strategy-v3-draft-restore-banner");
		expect(within(banner).queryByRole("button", { name: "恢复未保存修改" })).toBeNull();
		await act(async () => {
			read.resolve({ ...BASE_SPEC, version: 2 });
			await read.promise;
		});
		await screen.findByText(/本地稿与当前版本不一致/);
		expect(screen.getByTestId("strategy-v3-activate")).toBeDisabled();
	});

	it("does not submit a stale local edit or auto-save it after the server draft changes", async () => {
		const save = vi.spyOn(strategyV3Api, "updateStrategy");
		const { client } = readyStudio();
		fireEvent.change(await screen.findByLabelText("Buffer 买入秩 K1"), { target: { value: "12" } });
		expect(screen.getByTestId("strategy-v3-clone")).toBeDisabled();
		act(() => {
			client.setQueryData(strategyV3Api.strategyKeys.detail(BASE_SPEC.strategy_id), { ...BASE_SPEC, version: 2 });
		});
		await screen.findByText(/本地稿与当前版本不一致/);
		for (const action of ["activate", "save", "fast-screen", "full-backtest", "archive"]) {
			const button = screen.getByTestId("strategy-v3-" + action);
			expect(button).toBeDisabled();
			fireEvent.click(button);
		}
		expect(save).not.toHaveBeenCalled();
		expect(screen.getByLabelText("保留的本地草稿")).toHaveDisplayValue(/"enter_rank": 12/);
	});

	it.each([
		["a different version", { ...BASE_SPEC, version: 2 }],
		["the old input", BASE_SPEC],
		["the old input with a new hash", { ...BASE_SPEC, spec_hash: "different" }],
		["a changed input with the old hash", { ...BASE_SPEC, allocation: { ...BASE_SPEC.allocation, enter_rank: 12 } }],
	] as const)("refuses a draft receipt for %s before invoking the engine", async (_kind, receipt) => {
		const save = vi.spyOn(strategyV3Api, "updateStrategy").mockResolvedValue(receipt);
		const fast = vi.spyOn(strategyV3Api, "runStrategyFastScreen").mockRejectedValue(new Error("unexpected"));
		readyStudio();
		fireEvent.change(await screen.findByLabelText("Buffer 买入秩 K1"), { target: { value: "12" } });
		fireEvent.click(screen.getByTestId("strategy-v3-fast-screen"));
		await waitFor(() => expect(save).toHaveBeenCalledTimes(1));
		expect(save.mock.calls[0]?.[1]).toMatchObject({ strategy_version: 1, expected_spec_hash: BASE_SPEC.spec_hash });
		await screen.findByText(/草稿回执.*版本/);
		expect(fast).not.toHaveBeenCalled();
		expect(screen.getByLabelText("Buffer 买入秩 K1")).toHaveValue(12);
	});

	it.each(["save", "fast-screen", "full-backtest", "activate"] as const)(
		"stops %s before submitting a blank composite formula",
		async (action) => {
			const spec: strategyV3Api.StrategySpecResponse = {
				...BASE_SPEC,
				alpha: {
					...BASE_SPEC.alpha,
					factors: [...BASE_SPEC.alpha.factors, { name: "value", expression: "close", weight: 0.5, direction: "asc" }],
				},
			};
			const save = vi
				.spyOn(strategyV3Api, "updateStrategy")
				.mockResolvedValue({ ...spec, spec_hash: "fixed", alpha: { ...spec.alpha, composite_expression: "close" } });
			const activate = vi.spyOn(strategyV3Api, "activateStrategy");
			const fast = vi.spyOn(strategyV3Api, "runStrategyFastScreen");
			const { submitted: full } = serveStudioRun(makeFullBacktestResponse());
			readyStudio(undefined, spec);
			const editor = await screen.findByTestId("strategy-v3-alpha-codemirror");
			const node = editor.querySelector<HTMLElement>(".cm-editor");
			const view = node && EditorView.findFromDOM(node);
			if (!view) throw new Error("Missing formula editor");
			const blank = { save: "", "fast-screen": "  ", "full-backtest": "\u0085", activate: "\u001c\u001d\u001e\u001f" }[
				action
			];
			act(() => view.dispatch({ changes: { from: 0, to: view.state.doc.length, insert: blank } }));
			fireEvent.click(screen.getByTestId("strategy-v3-" + action));
			await screen.findByText(/请填写复合打分公式/);
			expect(view.state.doc.toString()).toBe(blank);
			expect(save).not.toHaveBeenCalled();
			expect(activate).not.toHaveBeenCalled();
			expect(fast).not.toHaveBeenCalled();
			expect(full).not.toHaveBeenCalled();
			act(() => view.dispatch({ changes: { from: 0, to: view.state.doc.length, insert: "\u0085close\u001f" } }));
			fireEvent.click(screen.getByTestId("strategy-v3-save"));
			await screen.findByText(/已保存草稿/);
			expect(save).toHaveBeenCalledTimes(1);
		},
	);
	it.each([
		[50.048828125, 0.5004882812, true],
		[50.146484375, 0.5014648438, true],
		[50.048828125, 0.5004882813, false],
		[40, 0.43, false],
	] as const)("checks market breadth %s%% against the server receipt %s", async (percent, reply, ok) => {
		vi.spyOn(strategyV3Api, "updateStrategy").mockResolvedValue({
			...BASE_SPEC,
			spec_hash: "breadth",
			regime: { ...BASE_SPEC.regime, breadth_min_ratio: reply },
		});
		readyStudio();
		fireEvent.change(await screen.findByLabelText("市场宽度下限（%）"), { target: { value: String(percent) } });
		fireEvent.click(screen.getByTestId("strategy-v3-save"));
		await screen.findByText(ok ? /已保存草稿/ : /草稿回执.*版本/);
	});
	it("activates only the draft revision used by the selected report", async () => {
		serveStudioRun(
			makeFullBacktestResponse({
				strategy_version: BASE_SPEC.version,
				spec_hash: BASE_SPEC.spec_hash,
				verified_spec_hash: BASE_SPEC.spec_hash,
			}),
		);
		const activate = vi.spyOn(strategyV3Api, "activateStrategy").mockRejectedValue(
			new ApiError({
				status: 409,
				errorCode: "STRATEGY_VERSION_CONFLICT",
				message: "草稿已变化",
				detail: "草稿已变化",
				payload: {},
			}),
		);
		readyStudio();
		fireEvent.click(await screen.findByTestId("strategy-v3-full-backtest"));
		await screen.findByText(/写实终验完成/);
		fireEvent.click(screen.getByTestId("strategy-v3-activate"));
		await waitFor(() => expect(activate).toHaveBeenCalledTimes(1));
		expect(activate).toHaveBeenCalledWith(
			BASE_SPEC.strategy_id,
			expect.objectContaining({ strategy_version: BASE_SPEC.version, expected_spec_hash: BASE_SPEC.spec_hash }),
		);
		expect(await screen.findByText(/激活失败.*草稿已变化/)).toBeVisible();
		expect(screen.queryByTestId("strategy-v3-activation-readback")).toBeNull();
	});

	it.each([
		{ target_paper_account_id: "paper:alpha" },
		{ target_paper_account_id: "paper:wrong", bound_strategy_id: "strat-other" },
	])("does not offer a confirmation for incomplete or mismatched binding evidence %o", async (details) => {
		const activate = vi.spyOn(strategyV3Api, "activateStrategy").mockRejectedValue(
			new ApiError({
				status: 409,
				errorCode: "PAPER_ACCOUNT_BOUND_CONFLICT",
				message: "账户冲突",
				payload: {},
				details,
			}),
		);
		vi.spyOn(strategyV3Api, "getStrategy").mockResolvedValue(BASE_SPEC);
		vi.spyOn(strategyV3Api, "diffStrategy").mockResolvedValue({
			strategy_id: BASE_SPEC.strategy_id,
			version: BASE_SPEC.version,
			spec_hash: BASE_SPEC.spec_hash,
			parent_version: null,
			parent_spec_hash: null,
			diffs: [],
		});
		renderWithClient(
			<StrategyStudioPage
				strategyId={BASE_SPEC.strategy_id}
				paperAccounts={[{ accountId: "paper:alpha", accountName: "Alpha", boundStrategyName: "Alpha Core" }]}
			/>,
		);
		fireEvent.change(await screen.findByLabelText("Paper 绑定方式"), { target: { value: "bind_existing" } });
		fireEvent.change(screen.getByLabelText("目标已有 Paper 账户"), { target: { value: "paper:alpha" } });
		fireEvent.click(screen.getByTestId("strategy-v3-activate"));
		await screen.findByText(/激活失败/);
		expect(screen.queryByTestId("strategy-v3-confirm-rebind")).toBeNull();
		expect(activate).toHaveBeenCalledTimes(1);
		expect(screen.getByLabelText("目标已有 Paper 账户")).toBeEnabled();
	});

	it("rejects a dedicated 409 for a different account", async () => {
		vi.spyOn(strategyV3Api, "activateStrategy").mockRejectedValue(occupiedAccount("original", "paper:other"));
		readyStudio();
		fireEvent.click(await screen.findByTestId("strategy-v3-activate"));
		await screen.findByText(/激活失败/);
		expect(screen.queryByTestId("strategy-v3-confirm-rebind")).toBeNull();
	});

	it("requires a fresh, identifiable decision on a second conflict with the same name", async () => {
		const activate = vi
			.spyOn(strategyV3Api, "activateStrategy")
			.mockRejectedValueOnce(occupiedAccount("original-X"))
			.mockRejectedValueOnce(occupiedAccount("latest-Y"))
			.mockResolvedValueOnce({
				...activatedSpec,
				paper_binding: {
					...dedicated,
					account_created: false,
					initial_cash: null,
					rebound_from_strategy_id: "original-X",
					rebound_from_strategy_name: "同名策略",
				},
			});
		const navigate = vi.fn();
		readyStudio(navigate);
		fireEvent.click(await screen.findByTestId("strategy-v3-activate"));
		expect(await screen.findByText("original-X")).toBeVisible();
		fireEvent.click(screen.getByTestId("strategy-v3-confirm-rebind"));
		expect(await screen.findByText(/绑定已变更/)).toBeVisible();
		expect(screen.getByText("latest-Y")).toBeVisible();
		expect(activate).toHaveBeenCalledTimes(2);
		fireEvent.click(screen.getByTestId("strategy-v3-confirm-rebind"));
		expect(await screen.findByText(/激活结果待核对/)).toBeVisible();
		expect(activate).toHaveBeenLastCalledWith(
			BASE_SPEC.strategy_id,
			expect.objectContaining({ expected_bound_strategy_id: "latest-Y" }),
		);
		expect(navigate).not.toHaveBeenCalled();
	});

	it.each([
		["同版异稿", { spec_hash: "other-spec" }],
		["缺少绑定", { paper_binding: null }],
		["错户", { paper_binding: { ...dedicated, account_id: "paper:other" } }],
		["错价", { paper_binding: { ...dedicated, price_mode: "next_vwap" } }],
		["起始现金", { paper_binding: { ...dedicated, initial_cash: 1 } }],
		["跟随关闭", { auto_follow_paper: false }],
		["换绑对象", { paper_binding: { ...dedicated, rebound_from_strategy_id: "other" } }],
		["断连", null],
	] as const)("rereads the strategy without claiming success or posting again after %s", async (_, patch) => {
		const activate = vi.spyOn(strategyV3Api, "activateStrategy");
		if (patch) activate.mockResolvedValue({ ...activatedSpec, ...patch });
		else activate.mockRejectedValue(new TypeError("Failed to fetch"));
		const navigate = vi.fn();
		const { client } = readyStudio(navigate);
		fireEvent.click(await screen.findByTestId("strategy-v3-activate"));
		expect(await screen.findByText(/激活结果待核对/)).toBeVisible();
		await waitFor(() => expect(strategyV3Api.getStrategy).toHaveBeenCalledTimes(2));
		expect(activate).toHaveBeenCalledTimes(1);
		expect(navigate).not.toHaveBeenCalled();
		expect(client.getQueryData(strategyV3Api.strategyKeys.detail(BASE_SPEC.strategy_id))).toEqual(BASE_SPEC);
		expect(screen.queryByTestId("strategy-v3-activation-readback")).toBeNull();
	});

	it.each([{ account_created: "false" }, { account_created: 1 }, { account_created: false, initial_cash: "300000" }])(
		"does not accept a malformed binding %o",
		async (wire) => {
			server.use(
				http.post("/api/v1/strategies/:id/activate", () =>
					HttpResponse.json({ data: { ...activatedSpec, paper_binding: { ...dedicated, ...wire } } }),
				),
			);
			const navigate = vi.fn();
			readyStudio(navigate);
			fireEvent.click(await screen.findByTestId("strategy-v3-activate"));
			expect(await screen.findByText(/激活结果待核对/)).toBeVisible();
			expect(navigate).not.toHaveBeenCalled();
		},
	);

	it("keeps an unsaved draft out of archive until it is reconciled", async () => {
		const archive = vi.spyOn(strategyV3Api, "archiveStrategy");
		readyStudio();
		const cap = await screen.findByLabelText("单票权重上限");
		fireEvent.change(cap, { target: { value: "0.05" } });
		expect(screen.getByTestId("strategy-v3-save")).toBeEnabled();
		const button = screen.getByTestId("strategy-v3-archive");
		expect(button).toBeDisabled();
		fireEvent.click(button);
		expect(screen.queryByTestId("strategy-v3-archive-confirm")).toBeNull();
		expect(archive).not.toHaveBeenCalled();
	});

	it.each([
		["329c44b0-f880-7452-887d-2c3818f01ae1", true],
		["private-note-do-not-copy", false],
	] as const)("keeps only diagnostic request IDs on an uncertain activation (%s)", async (requestId, visible) => {
		const activate = vi.spyOn(strategyV3Api, "activateStrategy").mockRejectedValue(
			new ApiError({
				status: 503,
				errorCode: "BACKEND_UNAVAILABLE",
				message: "sensitive exception",
				requestId,
				payload: {},
			}),
		);
		readyStudio();
		fireEvent.click(await screen.findByTestId("strategy-v3-activate"));
		const feedback = await screen.findByText(/激活结果待核对/);
		if (visible) expect(feedback).toHaveTextContent(requestId);
		else {
			expect(feedback).not.toHaveTextContent(requestId);
			expect(feedback).not.toHaveTextContent("请求 ID");
		}
		expect(screen.queryByText(/sensitive exception/)).toBeNull();
		expect(activate).toHaveBeenCalledTimes(1);
	});

	it.each([
		[null, "未核实跟跑绑定"],
		[{ ...dedicated, auto_follow: false, account_created: false }, "自动跟跑已关闭"],
		[{ ...dedicated, price_mode: "next_vwap", account_created: false }, "自动跟跑已开启（次日 VWAP）"],
	] as const)("reads the current binding rather than the old preference %o", async (paper_binding, label) => {
		readyStudio(undefined, { ...activatedSpec, paper_binding });
		await screen.findByTestId("strategy-v3-state-pill");
		expect(screen.getByText(label, { exact: false })).toBeVisible();
		expect(screen.queryByText(/自动跟跑已开启（次日开盘）/)).toBeNull();
		expect(Boolean(screen.queryByText(/下次信号预期/))).toBe(paper_binding?.auto_follow === true);
	});
	it.each([{ account_created: "false" }, { auto_follow: "true" }, { initial_cash: "500000" }, { price_mode: "close" }])(
		"does not display malformed account data on reopening %o",
		async (fields) => {
			server.use(
				http.get("/api/v1/strategies/:id", () =>
					HttpResponse.json({
						data: {
							...activatedSpec,
							paper_binding: { ...dedicated, ...fields },
						},
					}),
				),
			);
			renderWithClient(<StrategyStudioPage strategyId={BASE_SPEC.strategy_id} />, createQueryClient());
			await screen.findByTestId("strategy-v3-state-pill");
			expect(screen.queryByText(/自动跟跑已开启|下次信号预期|新建专属 1:1 账户/)).toBeNull();
			expect(screen.getByText(/未核实跟跑绑定/)).toBeVisible();
		},
	);

	it("distinguishes metadata-only activation and the disabled account when reopening", async () => {
		const only = { ...activatedSpec, auto_follow_paper: false, paper_binding: null };
		const activate = vi.spyOn(strategyV3Api, "activateStrategy").mockResolvedValue(only);
		const { view } = readyStudio();
		fireEvent.change(await screen.findByLabelText("Paper 绑定方式"), { target: { value: "none" } });
		fireEvent.click(screen.getByTestId("strategy-v3-activate"));
		expect(await screen.findByText(/策略已激活 · 未绑定/)).not.toHaveTextContent("自动生成");
		expect(activate).toHaveBeenCalledWith(
			BASE_SPEC.strategy_id,
			expect.objectContaining({ paper_binding_mode: "none", auto_follow_paper: false }),
		);
		view.unmount();
		readyStudio(undefined, {
			...only,
			paper_binding: { ...dedicated, auto_follow: false, account_created: false, next_signal_date: "2027-01-04" },
		});
		expect(await screen.findByText(/自动跟跑已关闭/)).toBeVisible();
		expect(screen.queryByText(/已绑定模拟账户|下次信号预期|2027-01-04/)).toBeNull();
	});

	it("accepts the exact dedicated account after checking the activation receipt", async () => {
		vi.spyOn(strategyV3Api, "activateStrategy").mockResolvedValue(activatedSpec);
		const navigate = vi.fn();
		readyStudio(navigate);
		fireEvent.click(await screen.findByTestId("strategy-v3-activate"));
		expect(await screen.findByTestId("strategy-v3-activation-readback")).toHaveTextContent("专属模拟盘");
		expect(navigate).toHaveBeenCalledTimes(1);
	});

	it("locks edits while activating and does not attach a late success to a different draft", async () => {
		const waiting = pendingResponse<strategyV3Api.StrategySpecResponse>();
		const activate = vi.spyOn(strategyV3Api, "activateStrategy").mockReturnValue(waiting.promise);
		const { view } = readyStudio();
		fireEvent.click(await screen.findByTestId("strategy-v3-activate"));
		await waitFor(() => expect(activate).toHaveBeenCalledTimes(1));
		expect(screen.getByLabelText("Buffer 买入秩 K1")).toBeDisabled();
		expect(screen.getByLabelText("回测初始资金")).toBeDisabled();
		view.unmount();
		readyStudio();
		fireEvent.change(await screen.findByLabelText("Buffer 买入秩 K1"), { target: { value: "12" } });
		await act(async () => {
			waiting.resolve({ ...BASE_SPEC, state: "active" });
			await waiting.promise;
		});
		expect(window.sessionStorage.getItem("ditto:strategy-v3-draft:strat-n1c")).toContain('"draft":');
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

		const occupied = pendingResponse<void>();
		const activateSpy = vi
			.spyOn(strategyV3Api, "activateStrategy")
			.mockImplementationOnce(async () => {
				await occupied.promise;
				throw new ApiError({
					status: 409,
					message: "Paper account already bound",
					errorCode: "PAPER_ACCOUNT_BOUND_CONFLICT",
					detail: "Paper account 'paper:alpha' is already bound to strategy 'Alpha Core'",
					payload: {},
					details: {
						target_paper_account_id: "paper:alpha",
						bound_strategy_id: "strat-alpha",
						bound_strategy_name: "Alpha Core",
					},
				});
			})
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
					{ accountId: "paper:beta", accountName: "Beta 专属模拟盘", boundStrategyName: "New" },
				]}
			/>,
		);
		await screen.findByTestId("strategy-studio-v3-page");

		// Switch binding mode to bind_existing, pick paper:alpha, edit initial cash, click activate
		fireEvent.change(screen.getByLabelText("Paper 绑定方式"), { target: { value: "bind_existing" } });
		fireEvent.change(screen.getByLabelText("目标已有 Paper 账户"), { target: { value: "paper:alpha" } });
		fireEvent.click(screen.getByTestId("strategy-v3-activate"));

		await waitFor(() => expect(activateSpy).toHaveBeenCalledTimes(1));
		expect(screen.getByLabelText("目标已有 Paper 账户")).toBeDisabled();
		expect(screen.getByLabelText("回测初始资金")).toBeDisabled();
		await act(async () => occupied.resolve());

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
				expected_bound_strategy_id: "strat-alpha",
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
