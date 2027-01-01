import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
	createMemoryHistory,
	createRootRoute,
	createRoute,
	createRouter,
	RouterContextProvider,
	RouterProvider,
} from "@tanstack/react-router";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, onTestFinished, vi } from "vitest";
import { useUIPreferences } from "@/features/shell";
import { systemHandlers } from "@/mocks/handlers/system";
import { server } from "@/test/setup-msw";
import { useUnconfirmedWaveStore, useWaveTargetStore } from "../stores/wave-inspection-store";
import { SystemSettingsPage } from "./settings-page";
import { SystemPage } from "./system-page";

function inspectionRouter() {
	const root = createRootRoute();
	return createRouter({
		routeTree: root.addChildren([
			createRoute({ getParentRoute: () => root, path: "/system/settings", component: () => <SystemSettingsPage /> }),
			createRoute({ getParentRoute: () => root, path: "/system", component: () => <SystemPage /> }),
		]),
		history: createMemoryHistory({ initialEntries: ["/system/settings"] }),
	});
}

function createWrapper() {
	const queryClient = new QueryClient({
		defaultOptions: {
			queries: { retry: false, refetchOnWindowFocus: false },
			mutations: { retry: false },
		},
	});
	const router = inspectionRouter();
	return function Wrapper({ children }: { children: ReactNode }) {
		return (
			<QueryClientProvider client={queryClient}>
				<RouterContextProvider router={router}>{children}</RouterContextProvider>
			</QueryClientProvider>
		);
	};
}

beforeEach(() => {
	useWaveTargetStore.setState(null);
	useUnconfirmedWaveStore.setState([], true);
	window.localStorage.clear();
	document.documentElement.removeAttribute("data-theme");
	document.documentElement.removeAttribute("data-density");
	document.documentElement.removeAttribute("data-market-region");
	server.use(...systemHandlers);
});

describe("SystemPage v2", () => {
	it("keeps a non-first wave across settings and watermarks but never transfers its date to a refetch", async () => {
		let day = "2026-06-30";
		let firstRecovered = false;
		let writes = 0;
		server.use(
			http.get("/api/v1/system/data-health", () =>
				HttpResponse.json({
					data: {
						overall_status: "degraded",
						service_alive: true,
						lake_initialized: true,
						current_clock: { as_of_date: day, phase: "POST_CLOSE" },
						latest_available_date: "2026-06-05",
						use_readiness: [],
						affected_uses: [],
						datasets: [],
						anomalies: [],
						drift_logs: [],
						sqlite_size_bytes: 100,
						sqlite_budget_bytes: 1000,
						sqlite_within_budget: true,
						scheduler: { running: false, alive: true, timezone: "Asia/Shanghai", heartbeat_at: "2026-06-30T12:18:00Z" },
						upstream_sources: [
							{ provider: "fred", role: "secondary", active: false, status: "unconfigured", detail: "凭据未配置" },
						],
						waves: ["wave4", "wave2"].map((wave, i) => ({
							wave,
							label: i ? "资金与情绪" : "盘前参考",
							schedule_time_shanghai: i ? "20:15" : "08:45",
							cron: "15 20 * * 1-5",
							latest_status: !i && firstRecovered ? "success" : "failed",
							last_run_at: "2026-06-29T12:15:00Z",
							next_run_at: "2026-07-01T12:15:00Z",
							ready_datasets: !i && firstRecovered ? 1 : 0,
							total_datasets: 1,
							failed_datasets: !i && firstRecovered ? [] : [i ? "etf_nav_daily" : "eq_bar_daily"],
							cutoff_status: !i && firstRecovered ? "caught_up" : "overdue",
							expected_business_date: i ? day : "2026-06-29",
						})),
					},
				}),
			),
			http.post("/api/v1/system/actions/*", () => {
				writes++;
				return HttpResponse.json({ data: {} });
			}),
		);
		const wrapper = createWrapper();
		const first = render(<SystemPage />, { wrapper });
		fireEvent.click(await screen.findByTestId("system-wave-wave2"));
		const panel = screen.getByTestId("system-wave-inspector");
		expect(panel).toHaveTextContent("调度已停止");
		expect(panel).not.toHaveTextContent("2026-07-01 20:15");
		fireEvent.click(screen.getByRole("button", { name: "核对表水位" }));
		expect(screen.getByText(/20:15 · 目标数据日 2026-06-30/)).toBeVisible();
		expect(screen.getByLabelText("重拉目标日")).toHaveValue("");
		first.unmount();
		// A long inspection may outlive the original query cache.
		const settings = render(<SystemSettingsPage />, { wrapper: createWrapper() });
		expect(await screen.findByText(/20:15 · 目标数据日 2026-06-30/)).toBeVisible();
		const inspection = screen.getByRole("region", { name: "波次核对" });
		expect(inspection).toHaveTextContent("资金与情绪");
		expect(inspection).toHaveTextContent("ETF 净值");
		expect(inspection).toHaveTextContent("etf_nav_daily");
		expect(inspection).toHaveTextContent("调度已停止");
		expect(inspection).toHaveTextContent("最近启动 2026-06-29 20:15");
		expect(inspection).toHaveTextContent("末次心跳 2026-06-30 20:18");
		expect(inspection).not.toHaveTextContent(/fred|2026-07-01 20:15/i);
		fireEvent.click(screen.getByRole("button", { name: /定位 1 项连接异常/ }));
		expect(document.activeElement).toHaveTextContent("fred");
		fireEvent.click(screen.getByTestId("settings-theme-carbon"));
		expect(screen.getByText(/20:15 · 目标数据日 2026-06-30/)).toBeVisible();
		settings.unmount();
		render(<SystemPage />, { wrapper });
		expect(await screen.findByTestId("system-wave-inspector")).toHaveTextContent("资金与情绪");
		firstRecovered = true;
		fireEvent.click(screen.getByTestId("system-refresh"));
		await waitFor(() => expect(screen.getByTestId("system-wave-wave4")).toHaveTextContent("计划时刻后就绪"));
		expect(screen.getByTestId("system-wave-inspector")).toHaveTextContent("失败表 etf_nav");
		day = "2026-07-01";
		fireEvent.click(screen.getByTestId("system-refresh"));
		expect(await screen.findByText(/原目标.*2026-06-30.*已变化/)).toBeVisible();
		expect(screen.queryByTestId("system-wave-inspector")).toBeNull();
		fireEvent.click(screen.getByTestId("system-wave-wave2"));
		expect(screen.getByTestId("system-wave-inspector")).toHaveTextContent("2026-07-01");
		expect(writes).toBe(0);
	});

	it("opens the inspected wave read-only and keeps it when another alert takes priority", async () => {
		let writes = 0;
		let anotherAlert = false;
		let next = "2026-06-30T00:45:00Z";
		let heartbeat = "2026-06-30T00:48:00Z";
		server.use(
			http.get("/api/v1/system/data-health", () =>
				HttpResponse.json({
					data: {
						overall_status: "degraded",
						current_clock: { as_of_date: "2026-06-30", phase: "POST_CLOSE" },
						upstream_sources: [
							{ provider: "fred", role: "secondary", status: "unconfigured", active: false, detail: "凭据未配置" },
						],
						scheduler: anotherAlert
							? { running: true, alive: true, timezone: "Asia/Shanghai", heartbeat_at: heartbeat }
							: null,
						anomalies: [],
						drift_logs: [],
						datasets: [],
						use_readiness: [
							{
								use_key: "market_watch",
								label: "看盘",
								status: "not_initialized",
								missing_datasets: ["macro_cn_indicator_vintages"],
							},
						],
						sqlite_size_bytes: 1,
						sqlite_budget_bytes: 100,
						sqlite_within_budget: true,
						waves: [
							{
								wave: "wave1",
								label: "盘后行情",
								schedule_time_shanghai: "17:30",
								cutoff_status: anotherAlert ? "overdue" : "ready",
								expected_business_date: "2026-06-30",
								latest_status: "idle",
								ready_datasets: 1,
								total_datasets: 2,
								cron: "30 17 * * 1-5",
							},
							{
								wave: "wave4",
								label: "盘前参考",
								schedule_time_shanghai: "08:45",
								next_run_at: next,
								cutoff_status: "overdue",
								expected_business_date: "2026-06-29",
								latest_status: "idle",
								ready_datasets: 0,
								total_datasets: 10,
								cron: "45 8 * * 1-5",
							},
						],
					},
				}),
			),
			http.post("/api/v1/system/actions/*", () => {
				writes++;
				return HttpResponse.json({ data: {} });
			}),
		);
		const scroll = vi.spyOn(window, "scrollTo").mockImplementation(() => undefined);
		onTestFinished(() => scroll.mockRestore());
		const router = inspectionRouter();
		render(
			<QueryClientProvider client={new QueryClient()}>
				<RouterProvider router={router} />
			</QueryClientProvider>,
		);
		const summary = await screen.findByRole("region", { name: "波次核对" });
		expect(summary).toHaveTextContent("盘前参考");
		expect(summary).toHaveTextContent("未列出失败表，原因待核");
		expect(summary).toHaveTextContent("用途另核 · 看盘 截止待核");
		expect(summary).toHaveTextContent("表最后成功 暂无记录");
		expect(summary).toHaveTextContent("未返回调度状态");
		expect(summary).toHaveTextContent("末次心跳 待核");
		expect(summary).toHaveTextContent("未取得下次运行时间");
		expect(summary).not.toHaveTextContent(/fred|下次目标/i);
		expect(screen.getByText(/计划 08:45 · 目标数据日/)).toBeVisible();
		const inspect = screen.getByRole("button", { name: "只读查看波次详情" });
		anotherAlert = true;
		fireEvent.click(inspect);
		const panel = await screen.findByTestId("system-wave-inspector");
		expect(panel).toHaveTextContent("盘前参考");
		expect(panel).toHaveTextContent("未返回调度状态");
		expect(panel).toHaveTextContent("未列出失败表，原因待核");
		fireEvent.click(screen.getByTestId("system-refresh"));
		await waitFor(() => expect(screen.getByTestId("system-wave-wave1")).toHaveTextContent("到期未就绪"));
		expect(panel).toHaveTextContent("目标数据日 2026-06-29");
		expect(panel).toHaveTextContent("末次心跳 2026-06-30 08:48");
		expect(panel).not.toHaveTextContent("下次目标");
		next = "2026-07-01T08:45:00+08:00";
		heartbeat = "2026-06-30";
		fireEvent.click(screen.getByTestId("system-refresh"));
		await waitFor(() => expect(panel).toHaveTextContent("调度心跳待核"));
		expect(panel).not.toHaveTextContent("下次目标");
		heartbeat = "2026-06-30T00:49:00Z";
		fireEvent.click(screen.getByTestId("system-refresh"));
		await waitFor(() => expect(panel).toHaveTextContent("下次目标 2026-07-01 08:45"));
		expect(panel).toHaveTextContent("目标数据日 2026-06-29");
		expect(writes).toBe(0);
	});

	it("shows actual cutoffs and dispatch receipts while all six schedules can be inspected without running", async () => {
		const writes: string[] = [];
		const schedules = ["wave4", "wave1", "wave2", "wave3", "weekly", "monthly"];
		const states = ["pending", "missing", "sent", "recovered_not_sent", "reissued", "unknown"];
		server.use(
			http.get("/api/v1/system/data-health", () =>
				HttpResponse.json({
					data: {
						overall_status: "degraded",
						service_alive: true,
						scheduler: { running: true, alive: true, timezone: "Asia/Shanghai", heartbeat_at: "2026-12-26T00:44:00Z" },
						lake_initialized: true,
						current_clock: { as_of_date: "2026-12-26", phase: "PRE_OPEN" },
						latest_available_date: "2026-12-28",
						recommended_action: "refetch:eq_bar_daily",
						use_readiness: ["看盘", "选股", "研究"].map((label, i) => ({
							label,
							use_key: ["market_watch", "selection", "factor_research"][i],
							status: "degraded",
							latest_available_date: ["2026-12-25", "2026-12-17", "2026-12-26"][i],
							required_datasets: i === 2 ? ["eq_bar_daily", "fin_statement_vintages"] : ["eq_bar_daily"],
							degraded_datasets: ["eq_bar_daily"],
							missing_datasets: i === 2 ? ["fin_statement_vintages"] : [],
							recovery_action: "refetch:eq_bar_daily",
						})),
						affected_uses: [],
						datasets: [],
						anomalies: [],
						drift_logs: [],
						sqlite_size_bytes: 100,
						sqlite_budget_bytes: 1000,
						sqlite_within_budget: true,
						upstream_sources: [],
						waves: schedules.map((wave, i) => ({
							wave,
							label: `调度 ${wave}`,
							schedule_time_shanghai: "20:15",
							cron: "15 20 * * 1-5",
							latest_status: "failed",
							last_run_at: "2026-12-25T15:30:00Z",
							last_dataset_success_at: "2026-12-25T12:33:00Z",
							next_run_at: i === 1 ? null : "2026-12-28T12:15:00Z",
							ready_datasets: 0,
							total_datasets: 2,
							failed_datasets: [],
							cutoff_status: ["pending_window", "overdue", "caught_up", "ready", "unknown", "unknown"][i],
							expected_business_date: "2026-12-25",
						})),
						strategy_gate_decisions: states.map((state, i) => ({
							strategy_id: state,
							strategy_name: `策略${i}`,
							status: "emitted",
							asset_class: "stock",
							blocked_by_datasets: [],
							required_datasets: [],
							degraded_datasets: [],
							dispatch: {
								state,
								scheduled_at: "2026-12-25T12:15:00Z",
								issued_at: i === 2 ? "2026-12-25T12:17:00Z" : i === 4 ? "2026-12-25T14:25:00Z" : null,
								item_count: i === 2 ? 0 : i === 4 ? 2 : null,
								recovered_at: [3, 4].includes(i) ? "2026-12-25T14:20:00Z" : null,
							},
						})),
					},
				}),
			),
			http.post("/api/v1/system/actions/trigger-wave", ({ request }) => {
				writes.push(request.url);
				return HttpResponse.json({ data: {} });
			}),
		);
		render(<SystemPage />, { wrapper: createWrapper() });
		const overview = await screen.findByTestId("system-affected-banner");
		expect(overview).not.toHaveTextContent("2026-12-28");
		expect(screen.getByTestId("system-use-market_watch")).toHaveTextContent(
			"可用至 2026-12-25 · 待复核 A股日线 (eq_bar_daily)",
		);
		expect(screen.getByTestId("system-use-selection")).toHaveTextContent("可用至 2026-12-17");
		const research = screen.getByTestId("system-use-factor_research");
		expect(research).toHaveTextContent("截止待核 · 缺少 财务报表快照 (fin_statement_vintages)");
		expect(screen.getByText(/缺少 财务报表快照 \(fin_statement_vintages\)/)).toHaveClass("w-full", "wrap-anywhere");
		expect(screen.getByTestId("system-recommended-action")).toHaveTextContent("看盘、选股、研究");
		expect(screen.getAllByRole("button", { name: /eq_bar_daily/ })).toHaveLength(1);
		const receipts = screen.getByTestId("system-strategy-gate-decisions");
		for (const s of [
			"未到",
			"应到缺失",
			"空包 · 0 笔",
			"已补未发",
			"补发 · 2 笔",
			"发包待核",
			"原定 2026-12-25 20:15",
			"22:25",
		]) {
			expect(receipts).toHaveTextContent(s);
		}
		expect(screen.getByTestId(`system-wave-${schedules[2]}`)).toHaveTextContent("计划时刻后就绪");
		for (const wave of schedules) {
			const row = screen.getByTestId(`system-wave-${wave}`);
			row.focus();
			expect(row).toHaveFocus();
			fireEvent.keyDown(row, { key: "Enter" });
			const panel = screen.getByTestId("system-wave-inspector");
			expect(panel).toHaveTextContent(`调度 ${wave}`);
			if (wave !== "wave1") expect(panel).toHaveTextContent("下次目标 2026-12-28 20:15");
			expect(panel).toHaveTextContent("表最后成功 2026-12-25 20:33");
			if (wave === "wave4") expect(panel).toHaveTextContent("2026-12-25 的数据尚未到计划时刻");
			if (wave === "wave2") expect(panel).toHaveTextContent("2026-12-25 的数据已补齐");
			if (wave === "wave1") {
				expect(row).toHaveTextContent("目标数据日 2026-12-25 · 到期未就绪");
				expect(panel).toHaveTextContent("2026-12-25 的数据已到期，尚未就绪");
				expect(panel).not.toHaveTextContent("计划时刻已过");
				expect(panel).toHaveTextContent("未取得下次运行时间");
				expect(panel).toHaveTextContent("调度运行中");
				expect(panel).toHaveTextContent("本波次未返回有效安排");
			} else {
				expect(panel).not.toHaveTextContent("已到期，尚未就绪");
			}
		}
		fireEvent.click(screen.getByRole("button", { name: "核对表水位" }));
		expect(await screen.findByTestId("system-tab-watermarks")).toHaveAttribute("aria-pressed", "true");
		expect(writes).toEqual([]);
	});

	it("renders V15 single-screen overview and switches to watermarks, dq_anomalies, and drift log tabs", async () => {
		render(<SystemPage />, { wrapper: createWrapper() });

		expect(await screen.findByTestId("system-affected-banner")).toHaveTextContent("现在能做什么");
		expect(screen.getByTestId("system-affected-banner")).not.toHaveTextContent("service:alive");
		expect(screen.getByTestId("system-use-readiness")).toHaveTextContent("看盘");
		expect(screen.getByTestId("system-use-readiness")).toHaveTextContent("因子研究");
		expect(screen.getByTestId("system-use-next_day_signals")).toHaveTextContent("降级");
		expect(screen.getByTestId("system-waves-timeline")).toHaveTextContent("Wave 1 · 盘后行情");
		expect(screen.getByTestId("system-wave-wave4")).toHaveTextContent("08:45");
		expect(screen.getByTestId("system-scheduler-card")).toHaveTextContent("Asia/Shanghai");
		expect(screen.getByTestId("system-backup-card")).toHaveTextContent("workstation, reference");
		expect(screen.getByTestId("system-databases-card")).toHaveTextContent("workstation v5");
		expect(screen.getByTestId("system-ingestion-telemetry")).toHaveTextContent("并发通道 4/4");
		expect(screen.getByTestId("system-ingestion-telemetry")).toHaveTextContent("通道正常");
		expect(screen.getByTestId("system-strategy-gate-decisions")).toHaveTextContent("价量动量策略 A");
		expect(screen.getByTestId("system-strategy-gate-decisions")).toHaveTextContent("已放行");
		expect(screen.getByTestId("system-strategy-gate-decisions")).toHaveTextContent("待 Wave3 补发");

		fireEvent.click(screen.getByTestId("system-tab-watermarks"));
		const wmTable = await screen.findByTestId("system-watermarks-table");
		expect(wmTable).toHaveTextContent("eq_bar_daily");
		expect(wmTable).toHaveTextContent("C0");
		expect(wmTable).toHaveTextContent("C3");
		expect(wmTable).toHaveTextContent("缺 1 日");
		expect(wmTable).toHaveTextContent("滞后 0d / ≤3d");

		fireEvent.click(screen.getByTestId("system-tab-dq"));
		expect(await screen.findByTestId("system-anomalies-table")).toHaveTextContent("ADJ_SUSPECT_JUMP");

		fireEvent.click(screen.getByTestId("system-tab-drift"));
		expect(await screen.findByTestId("system-drift-panel")).toHaveTextContent("macro_fred_alfred");
	});

	it("shows the failing wave directly from settings without a prior system visit", async () => {
		render(<SystemSettingsPage />, { wrapper: createWrapper() });
		const summary = await screen.findByRole("region", { name: "波次核对" });
		expect(summary).toHaveTextContent("资金与情绪");
		expect(summary).toHaveTextContent("ETF 净值");
		expect(summary).toHaveTextContent("末次心跳");
	});

	it.each(["2026-10-16", null])(
		"never clears an unknown receipt using a new or unknown target (original %s)",
		async (original) => {
			let day = original;
			let writes = 0;
			server.use(
				http.get("/api/v1/system/data-health", () =>
					HttpResponse.json({
						data: {
							overall_status: "degraded",
							service_alive: true,
							lake_initialized: true,
							current_clock: { as_of_date: "2026-10-19", phase: "PRE_OPEN" },
							scheduler: {
								running: true,
								alive: true,
								heartbeat_at: "2026-10-19T00:47:00Z",
								active_wave: null,
								timezone: "Asia/Shanghai",
							},
							waves: [
								{
									wave: "wave4",
									label: "盘前参考",
									schedule_time_shanghai: "08:45",
									expected_business_date: day,
									latest_status: "success",
									failed_datasets: [],
									ready_datasets: 1,
									total_datasets: 1,
								},
							],
							datasets: [],
							use_readiness: [],
							upstream_sources: [],
							anomalies: [],
							drift_logs: [],
							affected_uses: [],
							sqlite_size_bytes: 1,
							sqlite_budget_bytes: 2,
							sqlite_within_budget: true,
						},
					}),
				),
				http.post("/api/v1/system/actions/trigger-wave", async ({ request }) => {
					writes++;
					expect(await request.json()).toEqual({ wave: "wave4" });
					return HttpResponse.json({ detail: "lost" }, { status: 503 });
				}),
			);
			const initial = render(<SystemPage />, { wrapper: createWrapper() });
			fireEvent.click(await screen.findByTestId("system-trigger-wave-wave4"));
			await screen.findByTestId("system-action-receipt");
			initial.unmount();
			if (original) day = "2026-10-19";
			render(<SystemPage />, { wrapper: createWrapper() });
			const start = await screen.findByTestId("system-trigger-wave-wave4");
			fireEvent.click(screen.getByRole("button", { name: "核对 wave4 进度" }));
			await waitFor(() => expect(screen.getByRole("button", { name: "核对 wave4 进度" })).toBeEnabled());
			expect(screen.queryByRole("button", { name: "已核实 wave4 未在执行" })).toBeNull();
			expect(screen.getByText(/回执待核，原目标数据日/)).toHaveTextContent(original ?? "待核");
			expect(start).toBeDisabled();
			expect(writes).toBe(1);
		},
	);

	it.each([
		[403, "无权执行", "确认工作站入口与权限后再试"],
		[408, "结果待核", "核实前不要重复提交"],
		[503, "结果待核", "核实前不要重复提交"],
		[0, "结果待核", "核实前不要重复提交"],
	] as const)("keeps the requested wave and a read-only route on status %i", async (status, outcome, next) => {
		let writes = 0;
		const requestId = "1776d7e6-1383-4ca7-b271-7bb1af6b638b";
		server.use(
			http.post("/api/v1/system/actions/trigger-wave", () => {
				writes += 1;
				return status === 0
					? HttpResponse.error()
					: HttpResponse.json(
							{ detail: "operation diagnostic", request_id: status === 503 ? requestId : "untrusted-id" },
							{ status },
						);
			}),
		);
		render(<SystemPage />, { wrapper: createWrapper() });
		fireEvent.click(await screen.findByTestId("system-trigger-wave-wave3"));
		const receipt = await screen.findByTestId("system-action-receipt");
		expect(receipt).toHaveTextContent("wave3");
		expect(receipt).toHaveTextContent(outcome);
		expect(receipt).toHaveTextContent(next);
		expect(receipt).toHaveTextContent("表水位矩阵");
		expect(receipt).not.toHaveTextContent("读取失败");
		if (status !== 0) {
			expect(receipt).toHaveTextContent(`HTTP ${status}`);
			expect(receipt).toHaveTextContent("operation diagnostic");
			if (status === 503) expect(receipt).toHaveTextContent(requestId);
			expect(receipt).not.toHaveTextContent("untrusted-id");
		}
		const trigger = screen.getByTestId("system-trigger-wave-wave3");
		if (status === 403) {
			expect(trigger).toBeEnabled();
		} else {
			expect(trigger).toBeDisabled();
			fireEvent.click(screen.getByRole("button", { name: "关闭回执" }));
			fireEvent.click(trigger);
			expect(screen.getByTestId("system-trigger-wave-wave2")).toBeEnabled();
			fireEvent.click(screen.getByRole("button", { name: "核对 wave3 进度" }));
			expect(await screen.findByRole("button", { name: "已核实 wave3 未在执行" })).toBeEnabled();
			expect(trigger).toBeDisabled();
			expect(screen.getByTestId("system-wave-inspector")).toHaveTextContent("财务与全球宏观");
			fireEvent.click(screen.getByTestId("system-wave-wave2"));
			expect(screen.queryByRole("button", { name: "已核实 wave3 未在执行" })).toBeNull();
			fireEvent.click(screen.getByTestId("system-wave-wave3"));
			fireEvent.click(screen.getByRole("button", { name: "已核实 wave3 未在执行" }));
			expect(trigger).toBeEnabled();
		}
		fireEvent.click(screen.getByTestId("system-tab-watermarks"));
		expect(await screen.findByTestId("system-watermarks-table")).toHaveTextContent("eq_bar_daily");
		expect(writes).toBe(1);
	});

	it("never sends a prior date while a refetch or bootstrap date is incomplete", async () => {
		render(<SystemPage />, { wrapper: createWrapper() });
		const start = await screen.findByTestId("system-bootstrap-start-date");
		const end = screen.getByTestId("system-bootstrap-end-date");
		const run = screen.getByTestId("system-bootstrap-start-btn");
		await waitFor(() => expect(run).toBeEnabled());
		fireEvent.change(start, { target: { value: "2026-02-" } });
		expect(run).toBeDisabled();
		fireEvent.keyDown(start, { key: "Enter" });
		expect(run).toBeDisabled();
		fireEvent.change(start, { target: { value: "2026-02-13" } });
		expect(run).toBeEnabled();
		fireEvent.change(end, { target: { value: "2026-02-29" } });
		fireEvent.blur(end);
		expect(run).toBeDisabled();
		fireEvent.change(end, { target: { value: "2026-02-12" } });
		expect(run).toBeDisabled();
		fireEvent.change(end, { target: { value: "2026-02-13" } });
		expect(run).toBeEnabled();
		fireEvent.change(end, { target: { value: "" } });
		expect(run).toBeEnabled();
		fireEvent.change(start, { target: { value: "" } });
		expect(run).toBeDisabled();

		fireEvent.click(screen.getByTestId("system-tab-watermarks"));
		const date = screen.getByTestId("system-refetch-date");
		const refetch = screen.getByTestId("system-refetch-eq_bar_daily");
		fireEvent.change(date, { target: { value: "2026-10-15" } });
		expect(refetch).toBeEnabled();
		fireEvent.change(date, { target: { value: "2026-10-1" } });
		expect(refetch).toBeDisabled();
		fireEvent.blur(date);
		expect(refetch).toBeDisabled();
		fireEvent.change(date, { target: { value: "2026-10-32" } });
		fireEvent.keyDown(date, { key: "Enter" });
		expect(refetch).toBeDisabled();
		fireEvent.change(date, { target: { value: "2026-10-16" } });
		expect(refetch).toBeEnabled();
	});

	it("triggers a manual wave run from the 4-wave timeline and displays its receipt", async () => {
		render(<SystemPage />, { wrapper: createWrapper() });
		await screen.findByTestId("system-waves-timeline");

		fireEvent.click(screen.getByTestId("system-trigger-wave-wave3"));
		await waitFor(() => {
			expect(screen.getByTestId("system-action-receipt")).toHaveTextContent("手动触发波次回执 · wave3");
		});
		expect(screen.getByTestId("system-action-receipt")).toHaveTextContent("热备 completed");
	});

	it("executes real backend refetch, doctor, backup-sqlite, and fallback-source actions and displays receipts", async () => {
		render(<SystemPage />, { wrapper: createWrapper() });
		await screen.findByTestId("system-tab-watermarks");
		fireEvent.click(screen.getByTestId("system-tab-watermarks"));
		await screen.findByTestId("system-watermarks-table");

		fireEvent.change(screen.getByTestId("system-refetch-date"), { target: { value: "2026-10-15" } });
		fireEvent.click(screen.getByTestId("system-refetch-eq_bar_daily"));
		await waitFor(() => {
			expect(screen.getByTestId("system-action-receipt")).toHaveTextContent("定点重拉回执 · eq_bar_daily");
		});

		fireEvent.click(screen.getByTestId("system-action-doctor"));
		await waitFor(() => {
			expect(screen.getByTestId("system-action-receipt")).toHaveTextContent("系统体检回执");
		});

		fireEvent.click(screen.getByTestId("system-action-backup"));
		await waitFor(() => {
			expect(screen.getByTestId("system-action-receipt")).toHaveTextContent("本地热备完成");
		});
		// SHA-256 digest uses IdentityText (expandable full identity + copy button instead of manual slice).
		const shaToggle = screen.getByRole("button", { expanded: false });
		fireEvent.click(shaToggle);
		expect(screen.getByRole("button", { name: /复制/ })).toBeInTheDocument();

		// fuyao emergency fallback requires explicit confirmation before firing.
		fireEvent.click(screen.getByTestId("system-action-fallback"));
		expect(screen.getByTestId("system-fallback-confirm")).toBeInTheDocument();
		fireEvent.click(screen.getByTestId("system-fallback-confirm-cancel"));
		expect(screen.queryByTestId("system-fallback-confirm")).not.toBeInTheDocument();

		fireEvent.click(screen.getByTestId("system-action-fallback"));
		fireEvent.click(screen.getByTestId("system-fallback-confirm-submit"));
		await waitFor(() => {
			expect(screen.getByTestId("system-action-receipt")).toHaveTextContent("fuyao 应急切源回执");
		});
	});

	it("disables fallback button on error/loading and locks sibling refetch buttons while a refetch is pending", async () => {
		const pending: { resolve?: (res: Response) => void } = {};
		server.use(
			http.post(
				"/api/v1/system/actions/refetch",
				() =>
					new Promise<Response>((resolve) => {
						pending.resolve = resolve;
					}),
			),
		);
		render(<SystemPage />, { wrapper: createWrapper() });
		await screen.findByTestId("system-tab-watermarks");
		fireEvent.click(screen.getByTestId("system-tab-watermarks"));
		await screen.findByTestId("system-watermarks-table");

		fireEvent.click(screen.getByTestId("system-refetch-eq_bar_daily"));
		await waitFor(() => {
			expect(screen.getByTestId("system-refetch-eq_bar_daily")).toBeDisabled();
			expect(screen.getByTestId("system-refetch-etf_bar_daily")).toBeDisabled();
			expect(pending.resolve).toBeDefined();
		});

		pending.resolve?.(
			HttpResponse.json({
				data: {
					ok: true,
					dataset_key: "eq_bar_daily",
					status: "completed",
					rows_fetched: 100,
					rows_written: 100,
					generation_id: 9,
					duration_ms: 120,
				},
			}),
		);
		await waitFor(() => {
			expect(screen.getByTestId("system-action-receipt")).toHaveTextContent("定点重拉回执 · eq_bar_daily");
		});
	});

	it("renders uninitialized lake state distinctly from service liveness with clickable recovery actions", async () => {
		const triggeredWaves: unknown[] = [];
		const refetchedDatasets: unknown[] = [];
		server.use(
			http.get("/api/v1/system/data-health", () =>
				HttpResponse.json({
					data: {
						overall_status: "degraded",
						service_alive: true,
						lake_initialized: false,
						latest_available_date: null,
						recommended_action: "bootstrap_lake",
						use_readiness: [
							{
								use_key: "market_watch",
								label: "看盘",
								status: "not_initialized",
								latest_available_date: null,
								required_datasets: ["eq_bar_daily"],
								missing_datasets: ["eq_bar_daily"],
								degraded_datasets: [],
								recovery_action: "bootstrap_lake",
							},
							{
								use_key: "selection",
								label: "选股",
								status: "blocked",
								latest_available_date: null,
								required_datasets: ["eq_bar_daily"],
								missing_datasets: ["eq_bar_daily"],
								degraded_datasets: [],
								recovery_action: "refetch:eq_bar_daily",
							},
						],
						affected_uses: ["market_watch", "selection", "trading_calendar_unseeded"],
						current_clock: { as_of_date: "2026-10-16", phase: "POST_CLOSE" },
						waves: [],
						datasets: [
							{
								dataset_key: "eq_bar_daily",
								family: "eq_bar_daily",
								wave: "wave1",
								latest_business_date: null,
								row_count: 0,
								lake_generation_id: 0,
								status: "pending",
								source: "tushare",
								degraded_reason: null,
								optional_skip: false,
								updated_at: null,
							},
						],
						anomalies: [],
						drift_logs: [],
						sqlite_size_bytes: 1_048_576,
						sqlite_budget_bytes: 52_428_800,
						sqlite_within_budget: true,
						upstream_sources: [],
						databases: [
							{
								name: "workstation",
								ok: true,
								user_version: 5,
								size_bytes: 1_048_576,
								detail: "ok (v5)",
							},
							{
								name: "reference",
								ok: true,
								user_version: 1,
								size_bytes: 1_572_864,
								detail: "ok (v1)",
							},
						],
						core_backup_estimated_bytes: 1_048_576_000,
						core_backup_required_free_bytes: 2_097_152_000,
						disk_free_bytes: 1_572_864_000,
					},
				}),
			),
			http.post("/api/v1/system/actions/trigger-wave", async ({ request }) => {
				triggeredWaves.push(await request.json());
				return HttpResponse.json({
					data: {
						ok: true,
						wave: "wave1",
						target_date: "2026-10-16",
						status: "success",
						failed_datasets: [],
						skipped_datasets: [],
						triggered_downstream_signal: false,
						backup_created: false,
						duration_ms: 85,
					},
				});
			}),
			http.post("/api/v1/system/actions/refetch", async ({ request }) => {
				refetchedDatasets.push(await request.json());
				return HttpResponse.json({
					data: {
						ok: true,
						dataset_key: "eq_bar_daily",
						status: "completed",
						rows_fetched: 100,
						rows_written: 100,
						generation_id: 1,
						duration_ms: 90,
					},
				});
			}),
		);
		render(<SystemPage />, { wrapper: createWrapper() });
		expect(await screen.findByTestId("system-affected-banner")).toHaveTextContent("数据湖尚未初始化");
		expect(screen.getByTestId("system-recommended-action")).toHaveTextContent("ditto data bootstrap");
		expect(screen.getByTestId("system-use-market_watch")).toHaveTextContent("未初始化");
		expect(screen.getByText("本地库 1.0 MiB / 50.0 MiB")).toBeInTheDocument();
		const backupOutlook = screen.getByTestId("system-core-backup-outlook");
		expect(backupOutlook).toHaveTextContent("核心热备预估 1000.0 MiB · 需空闲 2000.0 MiB · 磁盘可用 1500.0 MiB");
		expect(backupOutlook).toHaveClass("text-(--status-danger-fg)");

		fireEvent.click(screen.getByTestId("system-tab-watermarks"));
		fireEvent.change(screen.getByTestId("system-refetch-date"), { target: { value: "2026-10-15" } });
		fireEvent.click(screen.getByTestId("system-tab-overview"));
		fireEvent.click(screen.getByTestId("system-recommended-action-btn"));
		await waitFor(() => {
			expect(triggeredWaves).toEqual([{ wave: "wave1" }]);
		});

		fireEvent.click(screen.getByTestId("system-use-recover-selection"));
		await waitFor(() => {
			expect(refetchedDatasets).toEqual([{ dataset_key: "eq_bar_daily", wave: "wave1" }]);
		});

		fireEvent.click(screen.getByTestId("system-tab-watermarks"));
		expect(screen.getByTestId("system-refetch-date")).toHaveValue("2026-10-15");
		const refetch = screen.getByTestId("system-refetch-eq_bar_daily");
		await waitFor(() => expect(refetch).toBeEnabled());
		fireEvent.click(refetch);
		await waitFor(() => {
			expect(refetchedDatasets).toEqual([
				{ dataset_key: "eq_bar_daily", wave: "wave1" },
				{ dataset_key: "eq_bar_daily", wave: "wave1", target_date: "2026-10-15" },
			]);
		});
	});

	it("opens fallback confirmation for restore_primary_source and handles trigger_wave and readonly recovery actions", async () => {
		const triggeredWaves: string[] = [];
		server.use(
			http.get("/api/v1/system/data-health", () =>
				HttpResponse.json({
					data: {
						overall_status: "degraded",
						service_alive: true,
						lake_initialized: true,
						latest_available_date: "2026-10-16",
						recommended_action: "restore_primary_source",
						use_readiness: [
							{
								use_key: "market_watch",
								label: "看盘",
								status: "degraded",
								latest_available_date: "2026-10-16",
								required_datasets: ["eq_bar_daily"],
								missing_datasets: [],
								degraded_datasets: ["eq_bar_daily"],
								recovery_action: "restore_primary_source",
							},
							{
								use_key: "factor_research",
								label: "因子研究",
								status: "not_initialized",
								latest_available_date: null,
								required_datasets: ["fin_metric_vintages"],
								missing_datasets: ["fin_metric_vintages"],
								degraded_datasets: [],
								recovery_action: "trigger_wave:wave2",
							},
							{
								use_key: "review",
								label: "复盘",
								status: "degraded",
								latest_available_date: "2026-10-16",
								required_datasets: ["idx_valuation_daily"],
								missing_datasets: [],
								degraded_datasets: ["idx_valuation_daily"],
								recovery_action: "manual_vendor_check",
							},
						],
						affected_uses: ["emergency_fallback_active", "market_watch"],
						current_clock: { as_of_date: "2026-10-16", phase: "POST_CLOSE" },
						waves: [],
						datasets: [],
						anomalies: [],
						drift_logs: [],
						sqlite_size_bytes: 1_048_576,
						sqlite_budget_bytes: 52_428_800,
						sqlite_within_budget: true,
						upstream_sources: [
							{
								provider: "fuyao_fallback",
								status: "active",
								active: true,
								detail: "emergency fallback enabled",
							},
						],
					},
				}),
			),
			http.post("/api/v1/system/actions/trigger-wave", async ({ request }) => {
				const body = (await request.json()) as { wave: string };
				triggeredWaves.push(body.wave);
				return HttpResponse.json({
					data: {
						ok: true,
						wave: body.wave,
						target_date: "2026-10-16",
						status: "success",
						failed_datasets: [],
						skipped_datasets: [],
						triggered_downstream_signal: false,
						backup_created: false,
						duration_ms: 45,
					},
				});
			}),
		);
		render(<SystemPage />, { wrapper: createWrapper() });
		const restoreBtn = await screen.findByTestId("system-recommended-action-btn");
		expect(restoreBtn).toHaveTextContent("一键切回主源 Tushare");
		fireEvent.click(restoreBtn);
		expect(screen.getByTestId("system-fallback-confirm")).toBeInTheDocument();

		fireEvent.click(screen.getByTestId("system-use-recover-factor_research"));
		await waitFor(() => {
			expect(triggeredWaves).toEqual(["wave2"]);
		});
		expect(screen.getByTestId("system-use-review")).toHaveTextContent("修复：manual_vendor_check");
	});

	it("withdraws unverified counters and a pending switch after a failed refresh, then retries read-only", async () => {
		render(<SystemPage />, { wrapper: createWrapper() });
		await screen.findByTestId("system-business-status-hero");
		const watermarks = screen.getByTestId("system-tab-watermarks");
		const countLabel = watermarks.textContent;
		expect(watermarks).toHaveTextContent(/\d/);
		fireEvent.click(screen.getByTestId("system-action-fallback"));
		expect(screen.getByTestId("system-fallback-confirm")).toBeInTheDocument();
		server.use(
			http.get(
				"/api/v1/system/data-health",
				() => HttpResponse.json({ detail: "health store offline" }, { status: 503 }),
				{ once: true },
			),
		);
		fireEvent.click(screen.getByTestId("system-refresh"));
		expect(await screen.findByRole("alert")).toHaveTextContent("无法加载数据健康状态");
		for (const tab of ["watermarks", "dq", "drift"]) {
			expect(screen.getByTestId(`system-tab-${tab}`)).not.toHaveTextContent(/\d/);
		}
		expect(screen.queryByText(/本地库/)).not.toBeInTheDocument();
		expect(screen.queryByTestId("system-fallback-confirm")).not.toBeInTheDocument();
		expect(screen.getByTestId("system-action-fallback")).toBeDisabled();
		expect(screen.getByText(/已下载的报告/)).toHaveTextContent("表水位矩阵");
		fireEvent.click(screen.getByText("诊断详情"));
		expect(screen.getByText(/HTTP 503/)).toBeVisible();
		fireEvent.click(screen.getByRole("button", { name: "重试" }));
		await screen.findByTestId("system-business-status-hero");
		expect(screen.getByTestId("system-tab-watermarks").textContent).toBe(countLabel);
		expect(screen.queryByTestId("system-fallback-confirm")).not.toBeInTheDocument();
	});

	it("renders fail-closed error state when data-health API fails and keeps fallback disabled", async () => {
		server.use(
			http.get("/api/v1/system/data-health", () =>
				HttpResponse.json({ detail: "health store offline" }, { status: 503 }),
			),
		);
		render(<SystemPage />, { wrapper: createWrapper() });
		expect(await screen.findByRole("alert")).toHaveTextContent("无法加载数据健康状态");
		expect(screen.getByText(/已下载的报告/)).toHaveTextContent("重试只读取状态");
		expect(screen.getByTestId("system-action-fallback")).toBeDisabled();
	});

	it("renders business-first status hero, proportional 08:00-23:00 4-wave clock axis, intraday source/cache telemetry, and prunes intraday cache", async () => {
		render(<SystemPage />, { wrapper: createWrapper() });

		const hero = await screen.findByTestId("system-business-status-hero");
		expect(hero).toHaveTextContent("现在能做什么");

		const clockAxis = screen.getByTestId("system-proportional-clock-axis");
		expect(clockAxis).toHaveTextContent("08:00");
		expect(clockAxis).toHaveTextContent("23:00");

		const intradayPanel = screen.getByTestId("system-intraday-health-panel");
		expect(intradayPanel).toHaveTextContent("eltdx");
		expect(intradayPanel).toHaveTextContent("tencent_ifzq");

		fireEvent.click(screen.getByTestId("system-prune-intraday-cache"));
		await waitFor(() => {
			expect(screen.getByTestId("system-action-receipt")).toHaveTextContent("日内缓存清理完成");
		});
	});

	it("renders offline hero and circuit-open intraday telemetry states", async () => {
		server.use(
			http.get("/api/v1/system/data-health", () =>
				HttpResponse.json({
					data: {
						overall_status: "critical",
						service_alive: false,
						lake_initialized: true,
						latest_available_date: "2026-10-16",
						recommended_action: null,
						use_readiness: [],
						affected_uses: [],
						current_clock: { as_of_date: "2026-10-16", phase: "POST_CLOSE" },
						waves: [
							{
								wave: "wave1",
								label: "Wave 1",
								schedule_time_shanghai: "invalid",
								latest_status: "failed",
								ready_datasets: 0,
								total_datasets: 1,
								last_run_at: null,
								next_run_at: null,
								last_duration_ms: null,
								failed_datasets: ["eq_bar_daily"],
							},
						],
						datasets: [],
						anomalies: [],
						drift_logs: [],
						sqlite_size_bytes: 1_048_576,
						sqlite_budget_bytes: 52_428_800,
						sqlite_within_budget: true,
						upstream_sources: [],
						intraday: {
							freshness_semantics: "degraded_tencent_fallback",
							primary_source: {
								provider: "eltdx",
								enabled: true,
								status: "circuit_open",
								circuit_open: true,
								connected_clients: 0,
								consecutive_failures: 3,
								cooldown_remaining_seconds: 120,
								last_latency_ms: null,
								last_error: "TCP timeout",
							},
							fallback_source: {
								provider: "tencent_ifzq",
								enabled: true,
								status: "degraded",
								circuit_open: false,
								connected_clients: 1,
								consecutive_failures: 1,
								cooldown_remaining_seconds: 0,
								last_latency_ms: 210,
								last_error: null,
							},
							cache: {
								total_bytes: 1_900_000_000,
								max_total_bytes: 2_000_000_000,
								usage_ratio: 0.95,
								bars_file_count: 100,
								ticks_file_count: 20,
								cache_hits: 0,
								cache_misses: 0,
								hit_rate: null,
							},
						},
					},
				}),
			),
		);
		render(<SystemPage />, { wrapper: createWrapper() });
		expect(await screen.findByTestId("system-business-status-hero")).toHaveTextContent("后端服务离线");
		expect(screen.getByTestId("system-intraday-health-panel")).toHaveTextContent("熔断打开");
		expect(screen.getByTestId("system-intraday-health-panel")).toHaveTextContent("TCP timeout");
	});

	it("rechecks cached idle before allowing bootstrap on remount", async () => {
		const wrapper = createWrapper();
		const first = render(<SystemPage />, { wrapper });
		await screen.findByTestId("system-bootstrap-summary");
		first.unmount();
		server.use(
			http.get("/api/v1/system/bootstrap-status", () =>
				HttpResponse.json({ detail: "status unavailable" }, { status: 503 }),
			),
		);
		render(<SystemPage />, { wrapper });
		const start = await screen.findByTestId("system-bootstrap-start-btn");
		expect(start).toBeDisabled();
		expect(await screen.findByRole("button", { name: "重试读取回补进度" })).toBeEnabled();
		expect(screen.queryByTestId("system-bootstrap-summary")).not.toBeInTheDocument();
		expect(start).toBeDisabled();
	});

	it("keeps a pending bootstrap locked across remount and checks a lost receipt", async () => {
		const wrapper = createWrapper();
		const pending: { resolve?: (res: Response) => void } = {};
		let writes = 0;
		server.use(
			http.post("/api/v1/system/actions/bootstrap", () => {
				writes += 1;
				return new Promise<Response>((resolve) => {
					pending.resolve = resolve;
				});
			}),
		);
		const first = render(<SystemPage />, { wrapper });
		await screen.findByTestId("system-bootstrap-summary");
		fireEvent.click(screen.getByTestId("system-bootstrap-start-btn"));
		await waitFor(() => expect(pending.resolve).toBeDefined());
		first.unmount();
		render(<SystemPage />, { wrapper });
		const start = await screen.findByTestId("system-bootstrap-start-btn");
		expect(start).toBeDisabled();
		expect(start).toHaveTextContent("启动中");
		expect(screen.queryByTestId("system-bootstrap-summary")).not.toBeInTheDocument();
		fireEvent.click(start);
		server.use(
			http.get("/api/v1/system/bootstrap-status", () =>
				HttpResponse.json({
					data: {
						job_id: "first-job",
						status: "running",
						total_datasets: 34,
						completed_datasets: 17,
						failed_datasets: 0,
						progress_pct: 50,
						datasets: [],
					},
				}),
			),
		);
		pending.resolve?.(HttpResponse.json({ detail: "lost receipt" }, { status: 503 }));
		expect(await screen.findByTestId("system-bootstrap-summary")).toHaveTextContent("17/34 表完成");
		expect(start).toBeDisabled();
		expect(writes).toBe(1);
	});

	it.each([false, true])(
		"checks a lost bootstrap receipt before restart (first read fails: %s)",
		async (firstReadFails) => {
			let writes = 0;
			let failStatus = false;
			let completed = 0;
			server.use(
				http.get("/api/v1/system/bootstrap-status", () => {
					if (failStatus) return HttpResponse.json({ detail: "status unavailable" }, { status: 503 });
					return HttpResponse.json({
						data: {
							job_id: writes ? "first-job" : null,
							status: writes ? "running" : "idle",
							total_datasets: 34,
							completed_datasets: completed,
							failed_datasets: 0,
							progress_pct: (completed / 34) * 100,
							datasets: [],
						},
					});
				}),
				http.post("/api/v1/system/actions/bootstrap", () => {
					writes += 1;
					completed = 2;
					failStatus = firstReadFails;
					return HttpResponse.json({ detail: "lost receipt" }, { status: 503 });
				}),
			);
			render(<SystemPage />, { wrapper: createWrapper() });
			expect(await screen.findByTestId("system-bootstrap-summary")).toHaveTextContent("0/34 表完成");
			const start = screen.getByTestId("system-bootstrap-start-btn");
			fireEvent.click(start);
			expect(await screen.findByTestId("system-action-receipt")).toHaveTextContent("结果待核");
			if (firstReadFails) expect(screen.queryByTestId("system-bootstrap-summary")).not.toBeInTheDocument();
			expect(start).toBeDisabled();
			fireEvent.click(screen.getByRole("button", { name: "关闭回执" }));
			expect(start).toBeDisabled();
			if (firstReadFails) {
				failStatus = false;
				fireEvent.click(screen.getByRole("button", { name: "重试读取回补进度" }));
			}
			expect(await screen.findByTestId("system-bootstrap-summary")).toHaveTextContent("2/34 表完成");
			expect(screen.getByRole("progressbar", { name: "34 表历史回补进度" })).toBeInTheDocument();
			expect(start).toBeDisabled();
			completed = 3;
			fireEvent.click(screen.getByTestId("system-refresh"));
			await waitFor(() => expect(screen.getByTestId("system-bootstrap-summary")).toHaveTextContent("3/34 表完成"));
			expect(start).toBeDisabled();
			expect(writes).toBe(1);
		},
	);

	it("surfaces Chinese error receipt when bootstrap mutation fails", async () => {
		server.use(
			http.post(
				"/api/v1/system/actions/bootstrap",
				() => HttpResponse.json({ detail: "bootstrap already running" }, { status: 409 }),
				{ once: true },
			),
		);
		render(<SystemPage />, { wrapper: createWrapper() });
		const startBtn = await screen.findByTestId("system-bootstrap-start-btn");
		await waitFor(() => expect(startBtn).toBeEnabled());
		fireEvent.click(startBtn);
		const receipt = await screen.findByTestId("system-action-receipt");
		expect(receipt).toHaveTextContent("历史回补请求被拒绝");
		expect(receipt).toHaveTextContent("bootstrap already running");
		await waitFor(() => expect(startBtn).toBeEnabled());
		fireEvent.click(startBtn);
		await waitFor(() => expect(screen.queryByTestId("system-action-receipt")).not.toBeInTheDocument());
	});
});

describe("SystemSettingsPage v15", () => {
	it("updates V15 Mist/Carbon theme, CN/Intl market colors, 35/42/50px density, home account, and live collapsible Token & De-colorized Corner Inspector", async () => {
		useUIPreferences.setState({ theme: "mist", density: "standard", marketRegion: "cn", defaultHomeAccount: "model" });
		render(
			<SystemSettingsPage
				availableAccounts={[
					{ accountId: "manual-main", name: "手工主账户", kind: "manual" },
					{ accountId: "paper-01", name: "趋势模拟盘", kind: "paper" },
				]}
			/>,
			{ wrapper: createWrapper() },
		);

		await waitFor(() => {
			expect(screen.getByTestId("settings-upstream-sources")).toHaveTextContent("tushare");
		});
		expect(screen.getByTestId("settings-upstream-sources")).toHaveTextContent("fuyao");
		expect(screen.getByTestId("settings-upstream-sources")).not.toHaveTextContent(
			/primary|secondary|emergency_fallback/,
		);
		expect(screen.getByTestId("settings-upstream-sources")).toHaveTextContent("应急备源");
		const locate = screen.getByRole("button", { name: "定位数据连接" });
		fireEvent.click(locate);
		expect(screen.getByTestId("settings-upstream-sources")).toHaveFocus();
		expect(screen.getByTestId("settings-tradingview-link")).toHaveAttribute("href", "https://www.tradingview.com/");
		expect(screen.queryByText("暂不可用")).not.toBeInTheDocument();

		fireEvent.click(screen.getByTestId("settings-theme-carbon"));
		expect(document.documentElement).toHaveAttribute("data-theme", "carbon");

		fireEvent.click(screen.getByTestId("settings-region-intl"));
		expect(document.documentElement).toHaveAttribute("data-market-region", "intl");

		fireEvent.click(screen.getByTestId("settings-density-compact"));
		expect(document.documentElement).toHaveAttribute("data-density", "compact");
		expect(screen.getByTestId("settings-density-compact")).toHaveTextContent("紧凑 (35px)");
		expect(screen.getByTestId("settings-density-standard")).toHaveTextContent("标准 (42px)");
		expect(screen.getByTestId("settings-density-relaxed")).toHaveTextContent("宽松 (50px)");

		expect(screen.getByTestId("settings-home-account-fallback")).toHaveTextContent("手工主账户");
		const accountSelect = screen.getByTestId("settings-home-account-select");
		fireEvent.change(accountSelect, { target: { value: "paper-01" } });
		expect(accountSelect).toHaveValue("paper-01");
		expect(screen.queryByTestId("settings-home-account-fallback")).not.toBeInTheDocument();

		// Developer visual diagnostics & TokenCornerInspector are gated behind explicit toggle
		expect(screen.queryByTestId("settings-token-inspector-toggle")).toBeNull();
		fireEvent.click(screen.getByTestId("settings-dev-diagnostics-toggle"));
		const inspectorToggle = screen.getByTestId("settings-token-inspector-toggle");
		expect(inspectorToggle).toHaveAttribute("aria-expanded", "false");
		fireEvent.click(inspectorToggle);
		expect(inspectorToggle).toHaveAttribute("aria-expanded", "true");

		const canvas = screen.getByTestId("token-inspector-canvas");
		expect(canvas).toHaveTextContent("行情热图");
		expect(canvas).toHaveTextContent("统计发散");
		expect(canvas).toHaveTextContent("纳斯达克 100 ETF");
		expect(canvas.className).not.toContain("grayscale");

		const grayToggle = screen.getByTestId("token-inspector-grayscale-toggle");
		fireEvent.click(grayToggle);
		expect(grayToggle).toHaveAttribute("aria-pressed", "true");
		expect(canvas.className).toContain("grayscale");
	});

	it("renders always-visible V15 live corner preview, persists per-rule macOS/email alert toggles, and sends test notifications", async () => {
		useUIPreferences.setState({ theme: "mist", density: "standard", marketRegion: "cn", defaultHomeAccount: "" });
		const putBodies: Array<Record<string, unknown>> = [];
		const testBodies: Array<Record<string, unknown>> = [];

		server.use(
			http.put("/api/v1/system/alerts/preferences", async ({ request }) => {
				const body = (await request.json()) as Record<string, unknown>;
				putBodies.push(body);
				return HttpResponse.json({
					data: {
						channels: { macos_available: true, macos_enabled: true, email_configured: false },
						rules: [
							{
								rule_key: "wave_failure",
								label: "数据湖波次失败 / 阻断",
								description: "Wave 1/2/3/4 关键表拉取失败或 L1 拒写阻断",
								tier: "P0",
								enabled: false,
								macos_enabled: true,
								email_enabled: true,
								dedup_mode: "cooldown",
								cooldown_minutes: 30,
								updated_at: "2026-10-16T15:20:00+08:00",
							},
						],
					},
				});
			}),
			http.post("/api/v1/system/alerts/test", async ({ request }) => {
				const body = (await request.json()) as Record<string, unknown>;
				testBodies.push(body);
				return HttpResponse.json({
					data: {
						ok: true,
						requested_channel: "both",
						sent_at: "2026-10-16T15:21:00+08:00",
						results: [
							{ channel: "macos", ok: true, status: "sent", reason: null },
							{ channel: "email", ok: false, status: "not_configured", reason: "未配置 SMTP 凭据" },
						],
					},
				});
			}),
		);

		render(<SystemSettingsPage />, { wrapper: createWrapper() });

		// Right-pane V15 live preview is ALWAYS visible in 50/50 split and reacts to theme & density immediately
		const preview = await screen.findByTestId("settings-live-corner-preview");
		expect(preview).toHaveTextContent("¥8,530.00");
		expect(preview).toHaveTextContent("国泰中证全指证券公司交易型开放式指数证券投资基金");
		expect(preview).toHaveTextContent("停牌");
		expect(preview).toHaveTextContent("200 股");
		fireEvent.click(screen.getByTestId("settings-density-relaxed"));
		expect(preview).toHaveTextContent("宽松 (50px)");
		for (const density of ["compact", "ultra-compact", "standard", "relaxed"]) {
			fireEvent.click(screen.getByTestId(`settings-density-${density}`));
			expect(preview).not.toHaveTextContent(/可见 [0-9]+ 行|Carbon|Mist/);
			expect(preview).toHaveTextContent("报价缺测");
			expect(preview).toHaveTextContent("+0.003536%");
			expect(preview).toHaveTextContent("超限");
			expect(preview).toHaveTextContent("停牌");
			const first = screen.getByTestId("preview-name-512880.SH");
			fireEvent.focus(first);
			expect(screen.getByTestId("settings-row-detail")).toHaveTextContent("交易型开放式指数证券投资基金");
		}

		// Per-rule alerts table is collapsed by default, click disclosure to expand & persist toggles
		const alertsPanel = await screen.findByTestId("settings-alerts-panel");
		expect(screen.queryByTestId("alert-rule-enabled-wave_failure")).toBeNull();
		fireEvent.click(screen.getByTestId("settings-alerts-toggle"));
		expect(alertsPanel).toHaveTextContent("P0");
		const ruleToggle = await screen.findByTestId("alert-rule-enabled-wave_failure");
		fireEvent.click(ruleToggle);
		await waitFor(() => expect(putBodies).toHaveLength(1));

		const macosToggle = screen.getByTestId("alert-rule-macos-wave_failure");
		const emailToggle = screen.getByTestId("alert-rule-email-wave_failure");
		expect(macosToggle).toHaveAttribute("aria-disabled", "true");
		expect(emailToggle).toHaveAttribute("aria-disabled", "true");

		// Send test notification and inspect per-channel delivery receipt
		fireEvent.change(screen.getByLabelText("测试通知通道"), { target: { value: "macos" } });
		fireEvent.click(screen.getByTestId("settings-send-test-alert"));
		await waitFor(() => expect(testBodies).toHaveLength(1));
		const receipt = await screen.findByTestId("settings-test-alert-receipt");
		expect(receipt).toHaveTextContent("macos");
		expect(receipt).toHaveTextContent("email");
		expect(receipt).toHaveTextContent("未配置 SMTP");
	});

	it("selects wave rows via Enter/Space on the row itself and ignores nested button keydown events", async () => {
		const triggeredWaves: string[] = [];
		server.use(
			http.post("/api/v1/system/actions/trigger-wave", async ({ request }) => {
				const body = (await request.json()) as { wave: string };
				triggeredWaves.push(body.wave);
				return HttpResponse.json({
					data: {
						ok: true,
						wave: body.wave,
						target_date: "2026-10-16",
						status: "success",
						failed_datasets: [],
						skipped_datasets: [],
						triggered_downstream_signal: false,
						backup_created: false,
						duration_ms: 25,
					},
				});
			}),
		);
		render(<SystemPage />, { wrapper: createWrapper() });

		const waveRow = await screen.findByTestId("system-wave-wave2");
		expect(waveRow).toHaveAttribute("tabindex", "0");
		fireEvent.keyDown(waveRow, { key: "Enter" });
		await waitFor(() => expect(waveRow).toHaveAttribute("data-row-selected", "true"));

		const wave1Row = screen.getByTestId("system-wave-wave1");
		fireEvent.keyDown(wave1Row, { key: " " });
		await waitFor(() => expect(wave1Row).toHaveAttribute("data-row-selected", "true"));

		// Nested button keydown must NOT change row selection (e.target !== e.currentTarget guard)
		const triggerBtn = screen.getByTestId("system-trigger-wave-wave2");
		fireEvent.keyDown(triggerBtn, { key: "Enter" });
		expect(wave1Row).toHaveAttribute("data-row-selected", "true");
		expect(waveRow).not.toHaveAttribute("data-row-selected");
		expect(triggeredWaves).toEqual([]);
	});
});
