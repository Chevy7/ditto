import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useNavigationTrailStore } from "@/features/navigation";
import { useQueryClockStore } from "@/features/shell";
import { server } from "@/test/setup-msw";
import * as screenerApi from "../api/screener";
import { ScreenerPage } from "./screener-page";

function renderWithQuery(ui: React.ReactNode) {
	const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

describe("ScreenerPage", () => {
	beforeEach(() => {
		sessionStorage.clear();
		useQueryClockStore.getState().setLiveBoundary("2026-12-12", "POST_CLOSE");
	});
	afterEach(() => {
		useQueryClockStore.getState().reset();
		vi.restoreAllMocks();
	});

	it("aggregates multi-screener changes per instrument, converts to strategy draft, and preserves §1.4 next-day plan contract", async () => {
		const planClocks: string[] = [];
		server.use(
			http.get("/api/v1/portfolio/signal-plans", ({ request }) => {
				const q = new URL(request.url).searchParams;
				planClocks.push(`${q.get("as_of_date")} ${q.get("phase")}`);
				return HttpResponse.json({ data: { plans: [] } });
			}),
		);
		vi.spyOn(screenerApi, "listWatchedScreeners").mockResolvedValue([]);
		vi.spyOn(screenerApi, "fetchScreenerDailyChanges").mockResolvedValue({
			observation_date: "2026-12-12",
			status: "changes_found",
			comparable_screener_count: 2,
			watched_screener_count: 2,
			items: [
				{
					instrument_id: 600519,
					ticker: "600519.SH",
					name: "贵州茅台",
					close: 1520.5,
					sparkline_10d: [1480, 1490, 1500, 1510, 1520.5],
					sources: [
						{
							screener_id: "mom-20",
							screener_name: "动量精选",
							change_kind: "added",
							current_date: "2026-12-12",
							comparison_date: "2026-12-10",
							rank: 1,
							prev_rank: 14,
							entry_rank_threshold: 10,
							exit_rank_threshold: 30,
							score: 1.85,
							hit_value: 1.85,
							threshold: 1.0,
							metric_label: "mom_20d",
						},
						{
							screener_id: "low-vol",
							screener_name: "低波反转",
							change_kind: "exited",
							current_date: "2026-12-12",
							comparison_date: "2026-12-11",
							rank: null,
							prev_rank: 19,
							entry_rank_threshold: 5,
							exit_rank_threshold: 20,
							score: null,
							hit_value: 0.42,
							threshold: 0.5,
							metric_label: "vol_20d",
						},
					],
				},
			],
		});
		const convertSpy = vi.spyOn(screenerApi, "convertScreenerToStrategyDraft").mockResolvedValue({
			strategy_id: "strat-screener-momentum-clean",
			version: 1,
			name: "动量与排雷精选 策略草稿",
		} as never);
		const mathRandomSpy = vi.spyOn(Math, "random");
		const uuidSpy = vi.spyOn(globalThis.crypto, "randomUUID").mockReturnValue("aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee");

		const onNavigateToStrategyDraft = vi.fn();
		const onRecordNextDayPlan = vi.fn().mockResolvedValue({ planId: "next-day-plan:sha256:abc123" });

		renderWithQuery(
			<ScreenerPage
				manualAccounts={[{ accountId: "manual-main", accountName: "实盘主账户" }]}
				onRecordNextDayPlan={onRecordNextDayPlan}
				onNavigateToStrategyDraft={onNavigateToStrategyDraft}
			/>,
		);

		await waitFor(() => expect(screen.getByText("600519.SH")).toBeInTheDocument());
		expect(screen.getByText("动量精选 · 新增")).toBeInTheDocument();
		expect(screen.getByText("低波反转 · 退出")).toBeInTheDocument();
		expect(screen.getByTestId("screener-change-status")).toHaveTextContent("发现候选变化");

		expect(screen.getByRole("button", { name: /收盘价/ })).toBeVisible();
		useQueryClockStore.getState().setLiveBoundary("2026-12-12", "PRE_OPEN");
		expect(await screen.findByRole("button", { name: /观察价/ })).toBeVisible();
		expect(screen.getByText(/观察价.*1520\.50/u)).toBeVisible();
		useQueryClockStore.getState().setLiveBoundary("2026-12-12", "POST_CLOSE");
		expect(await screen.findByRole("button", { name: /收盘价/ })).toBeVisible();

		const trajectory = () => screen.getByTestId("rank-crossing-plot").parentElement;
		expect(trajectory()).toHaveTextContent("14 → 1 · 进入前 10");
		fireEvent.click(screen.getByTestId("screener-filter-exited"));
		expect(trajectory()).toHaveTextContent("19 → 榜外 · 跌出前 20");
		expect(screen.getByTestId("rank-crossing-legend")).toHaveTextContent("20");
		expect(screen.getByTestId("ditto-table-row")).toHaveTextContent("0.420 / 0.50");
		fireEvent.click(screen.getByTestId("screener-filter-all"));
		// Expand row via Enter to inspect individual screener provenance & open Next-Day Plan modal.
		await waitFor(() => expect(planClocks).toEqual(["2026-12-12 POST_CLOSE", "2026-12-12 PRE_OPEN"]));
		const row = screen.getByTestId("ditto-table-row");
		fireEvent.keyDown(row, { key: "Enter", isComposing: true, keyCode: 229 });
		expect(screen.queryByTestId("screener-expanded-600519")).toBeNull();
		fireEvent.keyDown(row, { key: "Enter" });
		await waitFor(() => expect(screen.getByTestId("screener-expanded-600519")).toBeInTheDocument());

		fireEvent.click(screen.getByTestId("screener-plan-btn-600519-mom-20"));
		const modal = screen.getByTestId("screener-next-day-plan-modal");
		expect(modal).toBeInTheDocument();

		// §1.4 checks:
		// 1) Account defaults to empty (pure observation plan), NEVER auto-bound.
		const accountSelect = screen.getByLabelText("次日计划账户归属") as HTMLSelectElement;
		expect(accountSelect.value).toBe("");
		// 2) Verification textarea defaults to empty.
		const verifyInput = screen.getByLabelText(/明天要验证什么/) as HTMLTextAreaElement;
		expect(verifyInput.value).toBe("");
		// 3) Freehand text does NOT populate structuredCondition; only clicking "沿用筛选条件" does.
		fireEvent.change(verifyInput, { target: { value: "观察明日早盘放量回踩" } });
		expect(screen.queryByTestId("screener-structured-condition")).not.toBeInTheDocument();
		fireEvent.click(screen.getByTestId("screener-adopt-filter-rule"));
		expect(screen.getByTestId("screener-structured-condition")).toHaveTextContent("动量精选(新增)");

		// Save plan: verifies only the clicked source (mom-20) was checked by default, accountId is null.
		fireEvent.click(screen.getByTestId("screener-save-plan-submit"));
		await waitFor(() => expect(onRecordNextDayPlan).toHaveBeenCalledTimes(1));
		expect(onRecordNextDayPlan).toHaveBeenCalledWith(
			expect.objectContaining({
				accountId: null,
				nextDayPlan: "观察明日早盘放量回踩",
				screenerSources: [expect.objectContaining({ screenerId: "mom-20" })],
				structuredCondition: expect.stringContaining("动量精选(新增)"),
			}),
		);

		// One-click lossless conversion to 5-block Strategy Draft.
		mathRandomSpy.mockClear();
		fireEvent.click(screen.getByTestId("screener-to-strategy-draft"));
		await waitFor(() => expect(onNavigateToStrategyDraft).toHaveBeenCalledWith("strat-screener-momentum-clean"));
		expect(mathRandomSpy).not.toHaveBeenCalled();
		fireEvent.change(screen.getByLabelText("选股观察日"), { target: { value: "2026-12-10" } });
		await waitFor(() => expect(vi.mocked(screenerApi.fetchScreenerDailyChanges).mock.lastCall?.[0]).toBe("2026-12-10"));
		expect(planClocks).toEqual(["2026-12-12 POST_CLOSE", "2026-12-12 PRE_OPEN"]);
		expect(uuidSpy).toHaveBeenCalled();
		expect(convertSpy).toHaveBeenCalledWith(
			expect.objectContaining({
				strategy_id: expect.stringContaining("-aaaaaaaa"),
			}),
		);
	});

	it("keeps a verified empty run distinct from a failed retry without a closing price", async () => {
		vi.spyOn(screenerApi, "listWatchedScreeners").mockResolvedValue([]);
		vi.spyOn(screenerApi, "fetchScreenerDailyChanges").mockResolvedValue({
			observation_date: "2026-12-27",
			status: "waiting_close",
			comparable_screener_count: 1,
			watched_screener_count: 1,
			items: [],
		});
		let failRetry: (() => void) | undefined;
		const retry = new Promise<never>((_, reject) => {
			failRetry = () => reject(new Error("筛选依据不足，请核对行情"));
		});
		vi.spyOn(screenerApi, "runScreener")
			.mockResolvedValueOnce({
				run_id: "verified-zero",
				screener_id: "screener-momentum-clean",
				screener_name: "动量与排雷精选",
				spec_hash: "abc",
				trade_date: "2026-12-27",
				as_of_phase: "PRE_OPEN",
				created_at: "2026-12-27T00:00:00Z",
				temporal_context: {
					observation_date: "2026-12-27",
					basis_close_date: "2026-12-25",
					earliest_executable_date: "2026-12-28",
				},
				candidates: [],
			})
			.mockReturnValueOnce(retry);
		useQueryClockStore.getState().setLiveBoundary("2026-12-27", "PRE_OPEN");
		renderWithQuery(<ScreenerPage initialTab="run" />);
		const run = screen.getByTestId("screener-run-button");
		fireEvent.click(run);
		await screen.findByText("即时运行 (0)");
		expect(screen.getByText(/当前条件下没有匹配标的/)).toBeVisible();
		const banner = screen.getByTestId("screener-dual-temporal-banner");
		expect(banner).toHaveTextContent("最早可执行 2026-12-28 开盘");
		expect(banner).not.toHaveTextContent("待今日收盘");
		fireEvent.click(run);
		await waitFor(() => expect(run).toHaveTextContent("运行中"));
		expect(screen.queryByText("即时运行 (0)")).toBeNull();
		expect(screen.queryByText(/当前条件下没有匹配标的/)).toBeNull();
		expect(screen.queryByText(/verified-zero/)).toBeNull();
		expect(banner).toHaveTextContent("最早执行日待核");
		failRetry?.();
		await screen.findByText(/筛选依据不足/);
		expect(screen.getByText("即时运行 (—)")).toBeVisible();
		expect(screen.queryByText(/当前条件下没有匹配标的/)).toBeNull();
		expect(screen.queryByText(/verified-zero/)).toBeNull();
		expect(screen.getByLabelText("选股观察日")).toHaveValue("2026-12-27");
	});

	it("restores the clicked live run and its rules after a chart visit, never re-running or borrowing another clock", async () => {
		vi.spyOn(screenerApi, "listWatchedScreeners").mockResolvedValue([]);
		vi.spyOn(screenerApi, "fetchScreenerDailyChanges").mockResolvedValue({
			observation_date: "2026-12-12",
			status: "waiting_close",
			comparable_screener_count: 0,
			watched_screener_count: 1,
			items: [],
		});
		vi.spyOn(screenerApi, "runScreener").mockResolvedValue({
			run_id: "scr-run-1",
			screener_id: "screener-momentum-clean",
			screener_name: "动量与排雷精选",
			spec_hash: "abc",
			trade_date: "2026-06-01",
			as_of_phase: "POST_CLOSE",
			created_at: "2026-12-12T16:00:00Z",
			candidates: [
				{
					instrument_id: 510300,
					ticker: "510300.SH",
					name: "沪深300ETF",
					rank: 1,
					score: 0.91,
					hit_value: 0.91,
					threshold: 0.5,
					metric_label: "mom_20d",
					is_tradable: true,
					close: 4.12,
					sparkline_10d: [4.0, 4.05, 4.12],
					stay_days: 1,
				},
			],
		});

		const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
		const first = render(
			<QueryClientProvider client={client}>
				<ScreenerPage
					renderQuickChartSplit={({ children, open, target }) => (
						<>
							{children}
							{open && (
								<button type="button" onClick={target?.onExpand}>
									看完整图
								</button>
							)}
						</>
					)}
				/>
			</QueryClientProvider>,
		);
		await waitFor(() => expect(screen.getByTestId("screener-change-status")).toHaveTextContent("等待收盘数据"));
		fireEvent.change(screen.getByLabelText("选股观察日"), { target: { value: "2026-06-01" } });
		fireEvent.click(screen.getByTestId("screener-rules-drawer-trigger"));
		fireEvent.change(screen.getByLabelText("Top-K 数量"), { target: { value: "12" } });
		fireEvent.change(screen.getByLabelText("过滤阈值"), { target: { value: "0" } });
		fireEvent.click(screen.getByTestId("screener-run-button"));
		await waitFor(() => expect(screen.getByText("510300.SH")).toBeInTheDocument());
		expect(screen.getByTestId("screener-feedback")).toHaveTextContent("scr-run-1");
		fireEvent.keyDown(screen.getByTestId("ditto-table-row"), { key: " " });
		fireEvent.click(screen.getByText("看完整图"));
		const origin = useNavigationTrailStore.getState().frames.at(-1)?.search;
		const visit = origin?.["visit"];
		first.unmount();
		sessionStorage.clear();
		const back = (record = visit) =>
			render(
				<QueryClientProvider client={client}>
					<ScreenerPage
						initialTab="run"
						initialInstrument={510300}
						initialVisit={typeof record === "string" ? record : undefined}
					/>
				</QueryClientProvider>,
			);
		const returned = back();
		expect(screen.getByText("510300.SH")).toBeInTheDocument();
		expect(screen.getByLabelText("选股观察日")).toHaveValue("2026-06-01");
		fireEvent.click(screen.getByTestId("screener-rules-drawer-trigger"));
		expect(screen.getByLabelText("Top-K 数量")).toHaveValue(12);
		expect(screen.getByLabelText("过滤阈值")).toHaveValue(0);
		const originCount = useNavigationTrailStore.getState().frames.length;
		const chart = screen.getByRole("link", { name: "打开图表" });
		expect(chart.getAttribute("href")).toContain(`visit=${visit}`);
		chart.addEventListener("click", (event) => event.preventDefault(), { once: true });
		fireEvent.click(chart, { ctrlKey: true });
		expect(useNavigationTrailStore.getState().frames).toHaveLength(originCount);
		fireEvent.click(chart);
		expect(useNavigationTrailStore.getState().frames).toHaveLength(originCount + 1);
		fireEvent.keyDown(screen.getByTestId("ditto-table-row"), { key: "Enter" });
		expect(useNavigationTrailStore.getState().frames).toHaveLength(originCount + 2);
		const secondVisit = useNavigationTrailStore.getState().frames.at(-1)?.search?.["visit"];
		expect(secondVisit).toBe(visit);
		fireEvent.change(screen.getByLabelText("Top-K 数量"), { target: { value: "11" } });
		expect(screen.queryByText("510300.SH")).toBeNull();
		expect(screen.getByText(/未恢复/)).toBeVisible();
		expect(screenerApi.runScreener).toHaveBeenCalledTimes(1);
		fireEvent.click(screen.getByTestId("screener-run-button"));
		await screen.findByText("510300.SH");
		fireEvent.keyDown(screen.getByTestId("ditto-table-row"), { key: "Enter" });
		const rerun = useNavigationTrailStore.getState().frames.at(-1)?.search?.["visit"];
		expect(rerun).toBeTruthy();
		expect(rerun).not.toEqual(visit);
		returned.unmount();
		await client.invalidateQueries({ queryKey: screenerApi.screenerKeys.all });
		const invalidated = back(rerun);
		expect(screen.queryByText("510300.SH")).toBeNull();
		expect(screen.getByText(/未恢复/)).toBeVisible();
		invalidated.unmount();
		useQueryClockStore.getState().setLiveBoundary("2026-12-13", "PRE_OPEN");
		back();
		expect(screen.queryByText("510300.SH")).toBeNull();
		expect(screen.getByText(/未恢复/)).toBeVisible();
		expect(screen.queryByText("即时运行 (0)")).toBeNull();
		expect(screenerApi.runScreener).toHaveBeenCalledTimes(2);
	});

	it("supports editing Block 1+2 form rules, saving watched screener, switching presets, and handling no_changes/no_comparable_prior", async () => {
		const savedSpec = {
			screener_id: "scr-saved-1",
			name: "我的趋势选股",
			description: "",
			spec_hash: "hash1",
			filter_rules: [{ column: "pe_ttm", operator: "lte" as const, threshold: 30, label: "PE<=30" }],
			universe: {
				asset_class: "stock" as const,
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
				factors: [{ name: "mom_20d", expression: "ts_pct_change(close, 20)", weight: 1, direction: "desc" as const }],
				composite_expression: "ts_pct_change(close, 20)",
				combine_method: "equal_weight" as const,
				holding_period: 5,
				winsorize_mad: 3,
				standardize: "zscore" as const,
				neutralize_industry: false,
				neutralize_size: false,
				top_k: 20,
				filter_rules: [],
			},
		};
		const saveSpy = vi.spyOn(screenerApi, "upsertWatchedScreener").mockResolvedValue(savedSpec);
		vi.spyOn(screenerApi, "listWatchedScreeners").mockResolvedValue([savedSpec]);
		vi.spyOn(screenerApi, "fetchScreenerDailyChanges")
			.mockResolvedValueOnce({
				observation_date: "2026-12-12",
				status: "no_comparable_prior",
				comparable_screener_count: 0,
				watched_screener_count: 1,
				items: [],
			})
			.mockResolvedValueOnce({
				observation_date: "2026-12-11",
				status: "no_changes",
				comparable_screener_count: 1,
				watched_screener_count: 1,
				items: [],
			});

		renderWithQuery(<ScreenerPage />);
		await waitFor(() => expect(screen.getByTestId("screener-change-status")).toHaveTextContent("暂无可比结果"));

		// Change observation date to trigger no_changes state
		fireEvent.change(screen.getByLabelText("选股观察日"), { target: { value: "2026-12-11" } });
		await waitFor(() => expect(screen.getByTestId("screener-change-status")).toHaveTextContent("无新增无退出"));

		// Open V15 collapsed Block 1+2 rules drawer, load saved watched screener preset & edit rules
		fireEvent.click(screen.getByTestId("screener-rules-drawer-trigger"));
		fireEvent.change(screen.getByLabelText("载入已关注筛选器"), { target: { value: "scr-saved-1" } });
		fireEvent.change(screen.getByLabelText("筛选器名称"), { target: { value: "动量排雷 Pro" } });
		fireEvent.change(screen.getByLabelText("资产类别"), { target: { value: "etf" } });
		fireEvent.change(screen.getByLabelText("资产类别"), { target: { value: "stock" } });
		fireEvent.change(screen.getByLabelText("最小上市天数"), { target: { value: "90" } });
		fireEvent.change(screen.getByLabelText("因子打分表达式"), { target: { value: "ts_pct_change(close, 10)" } });
		fireEvent.change(screen.getByLabelText("Top-K 数量"), { target: { value: "15" } });
		fireEvent.change(screen.getByLabelText("排序方向"), { target: { value: "asc" } });
		fireEvent.change(screen.getByLabelText("阈值比较"), { target: { value: "lte" } });
		fireEvent.change(screen.getByLabelText("过滤阈值"), { target: { value: "0.5" } });
		fireEvent.click(screen.getByRole("button", { name: "加入每日跟踪" }));
		await waitFor(() => expect(saveSpy).toHaveBeenCalledTimes(1));

		// Toggle minefields, boards, and view mode tabs
		for (const label of ["排除 ST", "排除停牌", "排除一字板", "排除 30 日解禁", "排除 30 日减持", "排除 30 日预亏"]) {
			const cb = screen.queryByLabelText(label);
			if (cb) fireEvent.click(cb);
		}
		for (const board of ["主板", "创业板", "科创板", "北交所"]) {
			const btn = screen.queryByRole("button", { name: board });
			if (btn) fireEvent.click(btn);
		}
	});

	it("handles Next-Day Plan account binding, 1R inputs, source toggling, rule removal, and API errors", async () => {
		vi.spyOn(screenerApi, "listWatchedScreeners").mockResolvedValue([]);
		vi.spyOn(screenerApi, "fetchScreenerDailyChanges").mockResolvedValue({
			observation_date: "2026-12-12",
			status: "changes_found",
			comparable_screener_count: 2,
			watched_screener_count: 2,
			items: [
				{
					instrument_id: 600519,
					ticker: "600519.SH",
					name: "贵州茅台",
					close: 1520,
					sparkline_10d: [1500, 1510, 1520],
					sources: [
						{
							screener_id: "mom-20",
							screener_name: "动量精选",
							change_kind: "added",
							current_date: "2026-12-12",
							comparison_date: "2026-12-10",
							rank: 1,
							score: 1.5,
							hit_value: 1.5,
							threshold: 1.0,
							metric_label: "mom_20d",
						},
						{
							screener_id: "val-10",
							screener_name: "低估精选",
							change_kind: "exited",
							current_date: "2026-12-12",
							comparison_date: "2026-12-10",
							rank: null,
							score: null,
							hit_value: null,
							threshold: null,
							metric_label: "pe",
						},
					],
				},
			],
		});
		vi.spyOn(screenerApi, "runScreener").mockRejectedValue(new Error("筛选运行超时"));
		vi.spyOn(screenerApi, "upsertWatchedScreener").mockRejectedValue(new Error("保存跟踪失败"));
		vi.spyOn(screenerApi, "convertScreenerToStrategyDraft").mockRejectedValue(new Error("转换草稿失败"));

		const onRecordNextDayPlan = vi.fn().mockRejectedValueOnce(new Error("计划提交失败"));
		renderWithQuery(
			<ScreenerPage
				manualAccounts={[{ accountId: "manual-main", accountName: "实盘主账户" }]}
				onRecordNextDayPlan={onRecordNextDayPlan}
			/>,
		);
		await waitFor(() => expect(screen.getByText("600519.SH")).toBeInTheDocument());

		// Trigger error states cleanly
		fireEvent.click(screen.getByTestId("screener-run-button"));
		await waitFor(() => expect(screen.getByTestId("screener-feedback")).toHaveTextContent("筛选运行超时"));
		fireEvent.click(screen.getByRole("button", { name: "加入每日跟踪" }));
		await waitFor(() => expect(screen.getByTestId("screener-feedback")).toHaveTextContent("保存跟踪失败"));
		fireEvent.click(screen.getByTestId("screener-to-strategy-draft"));
		await waitFor(() => expect(screen.getByTestId("screener-feedback")).toHaveTextContent("转换草稿失败"));

		// Open Next-Day Plan modal, adopt and remove structured condition, toggle source checkboxes, select account, cancel
		fireEvent.keyDown(screen.getByTestId("ditto-table-row"), { key: "Enter" });
		await waitFor(() => expect(screen.getByTestId("screener-expanded-600519")).toBeInTheDocument());
		fireEvent.click(screen.getByTestId("screener-plan-btn-600519-mom-20"));
		fireEvent.change(screen.getByLabelText("次日计划账户归属"), { target: { value: "manual-main" } });
		fireEvent.click(screen.getByTestId("screener-adopt-filter-rule"));
		const clearRuleBtn = screen.queryByRole("button", { name: "移除条件" });
		if (clearRuleBtn) fireEvent.click(clearRuleBtn);
		fireEvent.click(screen.getByTestId("screener-save-plan-submit"));
		await waitFor(() => expect(screen.getByTestId("screener-feedback")).toHaveTextContent("计划提交失败"));
		fireEvent.click(screen.getByRole("button", { name: "取消" }));
		expect(screen.queryByTestId("screener-next-day-plan-modal")).not.toBeInTheDocument();
	});

	it("renders live run candidates tab, sparkline edge cases, quick-chart split, and changes error state", async () => {
		vi.spyOn(screenerApi, "listWatchedScreeners").mockResolvedValue([]);
		vi.spyOn(screenerApi, "fetchScreenerDailyChanges").mockRejectedValueOnce(new Error("变化清单接口异常"));
		vi.spyOn(screenerApi, "runScreener").mockResolvedValue({
			run_id: "scr-run-2",
			screener_id: "screener-momentum-clean",
			screener_name: "动量与排雷精选",
			spec_hash: "def",
			trade_date: "2026-12-12",
			as_of_phase: "POST_CLOSE",
			created_at: "2026-12-12T16:00:00Z",
			candidates: [
				{
					instrument_id: 600519,
					ticker: "600519.SH",
					name: "贵州茅台",
					rank: 1,
					score: 1.8234,
					close: 1520,
					sparkline_10d: [1500, 1510, 1520],
					hit_value: 1.82,
					threshold: 1.0,
					metric_label: "mom_20d",
					is_tradable: true,
					stay_days: 1,
				},
				{
					instrument_id: 300750,
					ticker: "300750.SZ",
					name: "宁德时代",
					rank: 2,
					score: 0.9123,
					close: null,
					sparkline_10d: [210],
					hit_value: null,
					threshold: null,
					metric_label: "mom_20d",
					is_tradable: false,
					stay_days: 1,
				},
			],
		});

		renderWithQuery(
			<ScreenerPage
				renderQuickChartSplit={({ children, open, target, onClose }) => (
					<div data-testid="screener-quick-chart-slot">
						{open && target && (
							<div data-testid="screener-quick-chart-open">
								{target.ticker}
								<button type="button" onClick={onClose}>
									关闭联动图
								</button>
							</div>
						)}
						{children}
					</div>
				)}
			/>,
		);

		expect(await screen.findByRole("alert")).toHaveTextContent("变化清单接口异常");

		// Run live screener and exercise run-candidates tab + quick chart toggle + tab switching
		fireEvent.click(screen.getByTestId("screener-run-button"));
		await waitFor(() => expect(screen.getByText("600519.SH")).toBeInTheDocument());
		expect(screen.getByText("300750.SZ")).toBeInTheDocument();
		expect(screen.getByText("1.8234")).toBeInTheDocument();

		// Sort run table columns and open quick chart via Space key
		fireEvent.click(screen.getByRole("button", { name: /综合得分/ }));
		fireEvent.click(screen.getByRole("button", { name: /收盘价/ }));
		const rows = screen.getAllByTestId("ditto-table-row");
		fireEvent.keyDown(rows[0]!, { key: " " });
		expect(await screen.findByTestId("screener-quick-chart-open")).toBeInTheDocument();
		fireEvent.click(screen.getByRole("button", { name: "关闭联动图" }));

		// Switch back to changes tab and back to run tab
		fireEvent.click(screen.getByTestId("screener-filter-all"));
		fireEvent.click(screen.getByRole("button", { name: /即时运行 \(/ }));
		expect(screen.getByText("300750.SZ")).toBeInTheDocument();
		// All 4 task preset buttons exist on Screener DittoTable while core columns stay visible
		expect(screen.getByRole("button", { name: "基础行情" })).toBeInTheDocument();
		expect(screen.getByRole("button", { name: "小市值排雷" })).toBeInTheDocument();
		expect(screen.getByRole("button", { name: "ETF 动量与资金" })).toBeInTheDocument();
		expect(screen.getByRole("button", { name: "PA 量价强弱" })).toBeInTheDocument();

		// Repeated draft conversions emit distinct strategy_ids (no 409 collision)
		const seenStrategyIds: string[] = [];
		vi.spyOn(screenerApi, "convertScreenerToStrategyDraft").mockImplementation(async (body) => {
			seenStrategyIds.push(body.strategy_id);
			return {
				strategy_id: body.strategy_id,
				name: body.name,
				version: 1,
				state: "draft",
				spec_hash: "sha256:1234",
			} as unknown as Awaited<ReturnType<typeof screenerApi.convertScreenerToStrategyDraft>>;
		});
		fireEvent.click(screen.getByTestId("screener-to-strategy-draft"));
		await waitFor(() => expect(seenStrategyIds).toHaveLength(1));
		fireEvent.click(screen.getByTestId("screener-to-strategy-draft"));
		await waitFor(() => expect(seenStrategyIds).toHaveLength(2));
		expect(seenStrategyIds[0]).not.toBe(seenStrategyIds[1]);
	});

	it("surfaces visible error feedback when deleting a watched screener rejects", async () => {
		vi.spyOn(screenerApi, "listWatchedScreeners").mockResolvedValue([
			{
				screener_id: "watched-del-err",
				name: "待删跟踪器",
				enabled: true,
				universe: {
					asset_class: "stock",
					exclude_st: true,
					exclude_suspended: true,
					exclude_one_word_limit: true,
					exclude_recent_unlock_30d: false,
					exclude_recent_holder_reduce_30d: false,
					min_listing_days: 60,
					min_adv_20d: 1000,
				},
				alpha: {
					top_k: 20,
					factors: [{ name: "mom", expression: "cs_rank(eq.close)", direction: "desc", weight: 1 }],
					filter_rules: [],
				},
			} as unknown as Awaited<ReturnType<typeof screenerApi.listWatchedScreeners>>[number],
		]);
		vi.spyOn(screenerApi, "fetchScreenerDailyChanges").mockResolvedValue({
			observation_date: "2026-12-12",
			status: "no_changes",
			comparable_screener_count: 1,
			watched_screener_count: 1,
			items: [],
		});
		vi.spyOn(screenerApi, "deleteWatchedScreener").mockRejectedValue(new Error("后端拒绝删除"));

		renderWithQuery(<ScreenerPage />);
		const loader = await screen.findByLabelText("载入已关注筛选器");
		fireEvent.change(loader, { target: { value: "watched-del-err" } });
		const delBtn = await screen.findByTestId("screener-delete-watched-btn");
		fireEvent.click(delBtn);
		await waitFor(() => expect(screen.getByTestId("screener-feedback")).toHaveTextContent("后端拒绝删除"));
	});
});
