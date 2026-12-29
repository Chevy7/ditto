import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { signalPlanKeys, signalsKeys, upsertSignalPlan } from "@/entities/account";
import { useNavigationTrailStore } from "@/features/navigation";
import { useQueryClockStore, useUIPreferences } from "@/features/shell";
import { saveRecentResearchSnapshot } from "@/lib/recent-research";
import { todaySummaryHandler } from "@/mocks/handlers/home";
import { server } from "@/test/setup-msw";
import { todaySummaryKeys } from "../queries/today-queries";
import { HomePage } from "./home-page";

const mockNavigate = vi.fn();

vi.mock("@tanstack/react-router", async (importOriginal) => ({
	...(await importOriginal<typeof import("@tanstack/react-router")>()),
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
		search?: Record<string, string>;
		children?: ReactNode;
		[key: string]: unknown;
	}) => {
		let href = to;
		if (params) {
			for (const [k, v] of Object.entries(params)) {
				href = href.replace(`$${k}`, v);
			}
		}
		if (search && Object.keys(search).length > 0) {
			const qs = new URLSearchParams(search).toString();
			href = `${href}?${qs}`;
		}
		return (
			<a href={href} {...rest}>
				{children}
			</a>
		);
	},
}));

function createWrapper() {
	const qc = new QueryClient({
		defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false } },
	});
	return ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>;
}

describe("Today v2 (HomePage)", () => {
	beforeEach(() => {
		mockNavigate.mockReset();
		window.localStorage.clear();
		useQueryClockStore.getState().reset();
		useUIPreferences.setState({ defaultHomeAccount: "manual-main" });
		server.use(todaySummaryHandler);
	});

	it("摘要刷新失败保留同一时点读数，恢复只读摘要", async () => {
		useQueryClockStore.getState().setLiveBoundary("2026-12-26", "PRE_OPEN");
		const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
		render(
			<QueryClientProvider client={qc}>
				<HomePage />
			</QueryClientProvider>,
		);
		const band = await screen.findByTestId("today-hero-band");
		const today = screen.getByTestId("today-dateline").textContent;
		expect(await screen.findByTestId("today-signal-badge")).toBeVisible();
		let writes = 0;
		server.use(
			http.get("*/api/v1/today/summary", () => HttpResponse.json({ detail: "secret-phrase" }, { status: 503 })),
			http.post("*/api/v1/portfolio/accounts/:id/events", () => {
				writes++;
				return HttpResponse.error();
			}),
		);
		await act(() => qc.invalidateQueries({ queryKey: todaySummaryKeys.all }));
		expect(await screen.findByText(/摘要刷新失败/)).toBeInTheDocument();
		expect(band).toBeInTheDocument();
		expect(screen.getByTestId("today-dateline").textContent).toEqual(today);
		expect(screen.queryByTestId("today-signal-badge")).toBeNull();
		expect(screen.queryByTestId("today-primary-signals")).toBeNull();
		expect(band).toHaveTextContent("账户估值待核");
		expect(screen.getByTestId("today-alerts-count")).toHaveTextContent("—");
		expect(screen.queryByText(/数据湖就绪|无越线或排雷告警|secret-phrase/)).toBeNull();
		server.use(todaySummaryHandler);
		fireEvent.click(screen.getByRole("button", { name: "重试今日摘要" }));
		await waitFor(() => expect(screen.queryByText(/摘要刷新失败/)).toBeNull());
		expect(band).toBeInTheDocument();
		expect(await screen.findByTestId("today-signal-badge")).toBeVisible();
		expect(writes).toBe(0);
	});
	it("无包时区分未启用与状态未知，分列业务钟、摘要日和账户估值日", async () => {
		const date = "2026-12-26";
		useQueryClockStore.getState().setLiveBoundary(date, "PRE_OPEN");
		server.use(
			http.get("/api/v1/portfolio/signals/today", () =>
				HttpResponse.json({
					data: { signal_date: date, active_strategy_count: 0, signals: [], has_package: false, veto_count: 0 },
				}),
			),
		);
		const view = render(<HomePage signalHealth={{ current_clock: { as_of_date: date, phase: "PRE_OPEN" } }} />, {
			wrapper: createWrapper(),
		});
		expect(await screen.findByRole("link", { name: "前往策略库激活策略" })).toHaveAttribute(
			"href",
			"/research/strategies",
		);
		expect(screen.getByRole("link", { name: "查看用途截止" })).toHaveAttribute("href", "/system");
		expect(screen.getByTestId("today-hero-band")).toHaveTextContent("估值日 2026-12-11");
		expect(screen.getByText(/业务钟 2026-12-26 盘前/)).toHaveTextContent(/摘要 2026-12-11 盘后/);
		view.rerender(<HomePage />);
		expect(screen.queryByRole("link", { name: /激活策略/ })).toBeNull();
		expect(screen.getByTestId("today-hero-band")).toHaveTextContent("原因待核");
	});
	it("次日才否决的未建计划信号仍在历史待办，返回实时再按当前否决移除", async () => {
		const date = "2026-10-15";
		useQueryClockStore.getState().setLiveBoundary("2026-10-16", "POST_CLOSE");
		useQueryClockStore.getState().enterHistorical(date, "POST_CLOSE");
		server.use(
			http.get("/api/v1/portfolio/accounts/:id/ledger", ({ params }) =>
				HttpResponse.json({
					data: { snapshot: { account_id: params["id"], account_kind: "manual", as_of: date, ledger_hash: "d" } },
				}),
			),
			http.get("/api/v1/portfolio/signal-plans", () => HttpResponse.json({ data: { plans: [], ledger_hash: "d" } })),
			http.get("/api/v1/portfolio/signals/today", () =>
				HttpResponse.json({
					data: {
						signal_date: date,
						has_package: true,
						active_strategy_count: 1,
						veto_count: 1,
						signals: [
							{
								signal_date: date,
								signal_id: "unplanned",
								instrument_id: 1000001,
								direction: "buy",
								name: "贵州茅台",
								is_vetoed: true,
								veto_reason_code: "Minefield_Event",
							},
						],
					},
				}),
			),
		);
		render(<HomePage />, { wrapper: createWrapper() });
		const badge = await screen.findByTestId("today-signal-badge");
		expect(badge).toHaveTextContent("1 笔待核对");
		expect(badge).toHaveTextContent("历史独立否决未核");
		expect(badge).toHaveAttribute("href", expect.stringContaining("signal_id=unplanned"));
		act(() => useQueryClockStore.getState().returnToLive());
		expect(await screen.findByText(/1 笔已处理/)).toBeVisible();
		expect(screen.queryByTestId("today-signal-badge")).toBeNull();
	});
	it("不把补录后的计划进度带入同一时相的历史待办", async () => {
		const date = "2026-10-15";
		useQueryClockStore.getState().setLiveBoundary(date, "POST_CLOSE");
		const checks: string[] = [];
		server.use(
			http.get("/api/v1/portfolio/accounts/:id/ledger", ({ request, params }) => {
				const q = new URL(request.url).searchParams;
				checks.push([params["id"], q.get("as_of_date"), q.get("phase"), q.get("ledger_view")].join("/"));
				return HttpResponse.json({
					data: { snapshot: { account_id: params["id"], account_kind: "manual", as_of: date, ledger_hash: "before" } },
				});
			}),
			http.get("/api/v1/portfolio/signal-plans", () =>
				HttpResponse.json({ data: { plans: [], ledger_hash: "after" } }),
			),
		);
		render(<HomePage />, { wrapper: createWrapper() });
		expect(await screen.findByTestId("today-signal-badge")).toBeVisible();
		expect(checks).toEqual([]);
		act(() => useQueryClockStore.getState().enterHistorical(date, "POST_CLOSE"));
		await waitFor(() => expect(checks).toEqual(["manual-main/2026-10-15/POST_CLOSE/historical"]));
		expect(await screen.findByText(/历史计划与账本未核对/)).toBeVisible();
		expect(screen.queryByTestId("today-signal-badge")).toBeNull();
		act(() => useQueryClockStore.getState().returnToLive());
		expect(await screen.findByTestId("today-signal-badge")).toBeVisible();
	});
	it("rereads the live day package after returning through a warm history cache", async () => {
		server.use(
			http.get("/api/v1/portfolio/accounts/manual-main/ledger", () =>
				HttpResponse.json({
					data: {
						snapshot: {
							account_id: "manual-main",
							account_kind: "manual",
							as_of: "2026-10-15",
							ledger_hash: "account-ledger:sha256:189c7d3e5f284f55",
						},
					},
				}),
			),
		);
		const client = new QueryClient({ defaultOptions: { queries: { staleTime: 60_000, retry: false } } });
		const date = "2026-12-26";
		useQueryClockStore.getState().setLiveBoundary(date, "PRE_OPEN");
		render(
			<QueryClientProvider client={client}>
				<HomePage />
			</QueryClientProvider>,
		);
		await screen.findByTestId("today-signal-badge");
		act(() => useQueryClockStore.getState().enterHistorical("2026-10-15", "POST_CLOSE"));
		await waitFor(() =>
			expect(screen.getByTestId("today-signal-badge").getAttribute("href")).toContain("historical=1"),
		);
		server.use(
			http.get("/api/v1/portfolio/signals/today", () =>
				HttpResponse.json({
					data: { signal_date: date, has_package: true, active_strategy_count: 1, signals: [], veto_count: 0 },
				}),
			),
		);
		act(() => useQueryClockStore.getState().returnToLive());
		await waitFor(() => expect(client.isFetching()).toBe(0));
		await waitFor(() => expect(screen.getByTestId("today-hero-band")).toHaveTextContent("0 笔信号"));
		expect(screen.queryByTestId("today-signal-badge")).toBeNull();
	});
	it("自选失败不影响账户独立读数，也不报零提醒", async () => {
		server.use(http.get("*/api/v1/markets/watchlist/items", () => HttpResponse.json({}, { status: 503 })));
		render(<HomePage />, { wrapper: createWrapper() });
		expect(await screen.findByRole("button", { name: "重试读取自选" })).toBeInTheDocument();
		expect(await screen.findByTestId("today-account-section")).toBeInTheDocument();
		expect(screen.getByTestId("today-alerts-count")).toHaveTextContent("—");
		expect(screen.queryByText(/无越线或排雷告警/)).toBeNull();
		server.resetHandlers();
		fireEvent.click(screen.getByRole("button", { name: "重试读取自选" }));
		await waitFor(() => expect(screen.queryByRole("button", { name: "重试读取自选" })).toBeNull());
	});
	it("renders Today A continuous canvas with dual 24px readouts, macro pulse strip, and zero legacy clutter", async () => {
		render(
			<HomePage
				availableAccounts={[
					{ accountId: "manual-main", name: "主手工实盘", kind: "manual" },
					{ accountId: "paper-main", name: "模拟趋势账户", kind: "paper" },
				]}
			/>,
			{ wrapper: createWrapper() },
		);

		// Market breadth primary readout (60.0%) & core indices
		expect(await screen.findByTestId("today-breadth-primary")).toHaveTextContent("60.0%");
		expect(screen.getByTestId("today-canvas")).toHaveClass("day-sheet");
		expect(screen.getByText("沪深300")).toBeInTheDocument();

		// Global macro & sentiment pulse strip links to /markets?view=macro
		const macroStrip = screen.getByTestId("today-macro-pulse-strip");
		expect(macroStrip).toHaveTextContent("中债10Y");
		expect(macroStrip).toHaveTextContent("美债10Y");
		expect(macroStrip).toHaveTextContent("CSI300 ERP");
		expect(macroStrip).toHaveTextContent("中债10Y · 降级");
		const evidence = screen.getByTestId("today-macro-evidence");
		expect(evidence).toHaveTextContent(/ERP 估值日 2026-.*利率日 2026-/);
		expect(evidence).toHaveTextContent(/中债.*1 个观测.*源代际 1324/);
		expect(evidence).toHaveTextContent(/美债.*源代际 1325/);
		expect(macroStrip).toHaveTextContent("美联储净流动性");
		expect(macroStrip).toHaveTextContent("A股成交额");
		expect(macroStrip).toHaveTextContent("涨跌停比");
		expect(macroStrip).toHaveAttribute("href", "/markets?view=macro");

		// Home default account daily holding P&L primary readout (+390.00 元)
		expect(screen.getByTestId("today-account-pnl-primary")).toHaveTextContent("+390.00");
		expect(screen.getByTestId("today-account-pnl-primary")).toHaveTextContent("元");
		expect(screen.getByTestId("today-account-section")).toHaveTextContent("主手工实盘");

		// Directional contribution bars (positive right Market Up, negative left Market Down)
		const bars = screen.getAllByTestId("contribution-bar-fill");
		expect(bars.some((b) => b.getAttribute("data-direction") === "positive")).toBe(true);
		expect(bars.some((b) => b.getAttribute("data-direction") === "negative")).toBe(true);

		// Default account switching lives in /system/settings (no inline scope-creep dropdown)
		expect(screen.queryByTestId("today-default-account-select")).toBeNull();
		expect(screen.getByRole("link", { name: "偏好设置切换首页默认账户" })).toHaveAttribute("href", "/system/settings");

		// Zero legacy Agent Brief, fake Northbound, or opacity-10 buttons
		expect(screen.queryByText(/Agent 洞察/)).toBeNull();
		expect(screen.queryByText(/北向资金/)).toBeNull();
		expect(screen.queryByRole("button", { name: "决策证据" })).toBeNull();
	});

	it("expands inline reconciliation separating +390 holding P&L from +1,390 equity change", async () => {
		render(<HomePage />, { wrapper: createWrapper() });

		const toggleBtn = await screen.findByTestId("today-reconciliation-toggle");
		expect(screen.queryByTestId("today-reconciliation-detail")).toBeNull();

		fireEvent.click(toggleBtn);
		const detail = screen.getByTestId("today-reconciliation-detail");
		expect(detail).toHaveTextContent("+300.00");
		expect(detail).toHaveTextContent("+100.00");
		expect(detail).toHaveTextContent("−10.00");
		expect(detail).toHaveTextContent("+390.00");
		expect(detail).toHaveTextContent("+1,000.00");
		expect(detail).toHaveTextContent("+1,390.00");
		expect(detail).toHaveTextContent("恒等式核对一致");
	});

	it.each([
		["signal-plans", signalPlanKeys.all],
		["signals/today", signalsKeys.all],
	] as const)("withdraws the cached day queue while %s is unavailable and recovers with a read", async (path, key) => {
		useQueryClockStore.getState().setLiveBoundary("2026-12-26", "PRE_OPEN");
		const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
		server.use(
			http.get("/api/v1/portfolio/signal-plans", () =>
				HttpResponse.json({
					data: {
						plans: [
							{
								plan_id: "test",
								plan_version: 1,
								account_id: "manual-main",
								instrument_id: 1000001,
								signal_id: "sig-20261015-600519",
								signal_date: "2026-10-15",
								side: "buy",
								status: "pending",
								progress: { remaining_shares: 100, confirmed_pending_shares: 0, planned_shares: 100, booked_shares: 0 },
							},
						],
					},
				}),
			),
		);
		render(
			<QueryClientProvider client={client}>
				<HomePage />
			</QueryClientProvider>,
		);
		await screen.findByTestId("today-signal-badge");
		expect(screen.getByTestId("today-execution-plans-strip")).toBeInTheDocument();
		server.use(http.get(`/api/v1/portfolio/${path}`, () => new HttpResponse(null, { status: 503 }), { once: true }));
		await act(() => client.invalidateQueries({ queryKey: key }));
		const retry = await screen.findByRole("button", { name: "重读" });
		expect(screen.queryByTestId("today-signal-badge")).toBeNull();
		expect(screen.queryByTestId("today-execution-plans-strip")).toBeNull();
		fireEvent.click(retry);
		expect(await screen.findByTestId("today-signal-badge")).toBeVisible();
	});

	it.each(["unique", "unrelated", "ambiguous"] as const)(
		"keeps the plan strip tied to a unique signal for %s",
		async (kind) => {
			useQueryClockStore.getState().setLiveBoundary("2026-12-26", "PRE_OPEN");
			const row = {
				signal_id: "row-one",
				strategy_id: "alpha",
				instrument_id: 1000001,
				signal_date: "2026-10-15",
				name: "贵州茅台",
				ticker: "600519.SH",
				direction: "buy",
				is_vetoed: false,
			};
			server.use(
				http.get("/api/v1/portfolio/signals/today", () =>
					HttpResponse.json({
						data: {
							signal_date: row.signal_date,
							has_package: true,
							active_strategy_count: 2,
							lake_generation_id: 18,
							signals: kind === "ambiguous" ? [row, { ...row, strategy_id: "beta", signal_id: "row-two" }] : [row],
						},
					}),
				),
			);
			await upsertSignalPlan({
				plan_id: "loose-1",
				account_id: "manual-main",
				signal_date: row.signal_date,
				basis_close_date: "2026-10-14",
				earliest_executable_date: row.signal_date,
				instrument_id: kind === "unrelated" ? 1000002 : row.instrument_id,
				side: "buy",
				planned_shares: 700,
				plan_price: 60,
				stop_price: 55,
				status: "pending",
			});
			render(<HomePage />, { wrapper: createWrapper() });
			const link = await screen.findByTestId("today-plan-progress-loose-1");
			const badge = await screen.findByTestId("today-signal-badge");
			if (kind === "unique") {
				const href = link.getAttribute("href") ?? "";
				for (const part of [
					"plan_id=loose-1",
					"plan_version=1",
					"signal_id=row-one",
					"signal_date=2026-10-15",
					"account_id=manual-main",
					"as_of_date=2026-12-26",
					"phase=PRE_OPEN",
					"lake_generation_id=18",
				])
					expect(href).toContain(part);
			} else {
				expect(link.closest("a")).toBeNull();
				expect(link).toHaveTextContent("未能唯一匹配原信号");
				expect(link).toHaveTextContent(kind === "unrelated" ? "宁德时代 300750.SZ" : "贵州茅台 600519.SH");
				expect(badge.getAttribute("href")).not.toContain("plan_id=");
			}
		},
	);

	it("separates alert count from strategy runs, links the queue without duplicating the rail, and supports J/K/Space quick-chart navigation", async () => {
		useQueryClockStore.setState({ mode: "live", liveDate: "2026-12-26", livePhase: "PRE_OPEN", phase: "PRE_OPEN" });
		const onSelectQuickChart = vi.fn();
		render(
			<HomePage
				renderQuickChartSplit={({ children, open, target, onClose }) => {
					if (open && target) onSelectQuickChart(target);
					return (
						<div>
							{children}
							{open && target && (
								<div data-testid="mock-quick-chart">
									<span>{target.name}</span>
									<button type="button" onClick={onClose}>
										关闭分屏
									</button>
								</div>
							)}
						</div>
					);
				}}
			/>,
			{ wrapper: createWrapper() },
		);

		expect(await screen.findByTestId("today-alerts-count")).toHaveTextContent("1");
		expect(screen.getByTestId("today-hero-band")).toHaveTextContent("自选提醒");
		expect(screen.getByTestId("today-hero-band")).toHaveTextContent("组合待办");
		expect(screen.getByTestId("today-hero-band")).not.toHaveTextContent("风险告警与待办");
		const badge = await screen.findByTestId("today-signal-badge");
		expect(badge).toHaveTextContent("历史 2026-10-15");
		const href = badge.getAttribute("href");
		expect(href).toContain("signal_id=sig-20261015-600519");
		expect(href).toContain("account_id=manual-main");
		expect(href).toContain("signal_date=2026-10-15");
		expect(href).toContain("as_of_date=2026-12-26");
		expect(href).toContain("phase=PRE_OPEN");
		expect(screen.queryByTestId("today-signals-body")).not.toBeInTheDocument();
		expect(screen.getByTestId("today-primary-signals")).toHaveAttribute("href", href);
		for (const entry of ["today-signal-badge", "today-primary-signals"]) {
			const link = screen.getByTestId(entry);
			link.addEventListener("click", (event) => event.preventDefault(), { once: true });
			fireEvent.click(link);
			expect(useNavigationTrailStore.getState().frames.at(-1)).toMatchObject({
				route: "/",
				destination: "/portfolio/signals",
				selectionKey: entry,
				focusSelector: `[data-testid="${entry}"]`,
			});
			useNavigationTrailStore.getState().clearTrail();
		}

		expect(screen.queryByText("ETF 斜率动量轮动")).not.toBeInTheDocument();

		// Click contribution row & open via row Spacebar
		const contribRow = screen.getByTestId("today-contribution-row-1000001");
		fireEvent.click(contribRow);
		fireEvent.keyDown(contribRow, { key: " " });
		expect(screen.getByTestId("mock-quick-chart")).toHaveTextContent("贵州茅台");

		// Global J advances to next navigable instrument and updates quick chart live
		fireEvent.keyDown(window, { key: "j" });
		expect(screen.getByTestId("mock-quick-chart")).toHaveTextContent("宁德时代");

		// Global K steps back to previous instrument
		fireEvent.keyDown(window, { key: "k" });
		expect(screen.getByTestId("mock-quick-chart")).toHaveTextContent("贵州茅台");

		// Global Space on same target toggles quick-chart split closed, then Space reopens
		fireEvent.keyDown(window, { key: " " });
		expect(screen.queryByTestId("mock-quick-chart")).toBeNull();
		fireEvent.keyDown(window, { key: " " });
		expect(screen.getByTestId("mock-quick-chart")).toHaveTextContent("贵州茅台");

		// Press Enter on active contribution row navigates directly to Instrument Hub
		fireEvent.keyDown(contribRow, { key: "Enter" });
		expect(mockNavigate).toHaveBeenCalledWith(
			expect.objectContaining({
				to: "/instruments/$id",
				params: { id: "1000001" },
			}),
		);

		// Close via slot callback, then trigger alert row Spacebar
		fireEvent.click(screen.getByRole("button", { name: "关闭分屏" }));
		const alertRow = screen.getByTestId("today-alert-row-1000001");
		fireEvent.click(alertRow);
		fireEvent.keyDown(alertRow, { key: " " });
		expect(onSelectQuickChart).toHaveBeenCalledWith(
			expect.objectContaining({ instrumentId: 1000001, ticker: "600519.SH" }),
		);
	});

	it("renders positive fee reversal, net_security_transfers, valuation_complete=false warning, accountsDegraded, and backend alert enums", async () => {
		server.use(
			http.get("*/api/v1/today/summary", () =>
				HttpResponse.json({
					success: true,
					data: {
						clock: { as_of_date: "2026-12-11", phase: "POST_CLOSE", is_historical: false },
						data_available: true,
						macro_pulse: {
							cn_10y_yield: 0.018,
							us_10y_yield: 0.042,
							csi300_erp: 0.06,
							fed_net_liquidity_bn_usd: 5800,
							a_share_turnover_cny: 1.2e12,
							limit_up_count: 10,
							limit_down_count: 2,
						},
						market_breadth: {
							trade_date: "2026-12-11",
							up_count: 100,
							down_count: 50,
							flat_count: 10,
							valid_count: 160,
							suspended_count: 0,
							limit_up_count: 10,
							limit_down_count: 2,
							broken_limit_count: 1,
							up_ratio: 0.625,
							core_indices: [],
						},
						account_pnl: {
							account_id: "manual-main",
							account_name: "主手工实盘",
							account_kind: "manual",
							as_of: "2026-12-11",
							prev_as_of: "2026-12-10",
							prev_equity: "100000.00",
							curr_equity: "100660.00",
							equity_change: "660.00",
							daily_holding_pnl_after_fees: "410.00",
							gross_holding_pnl: "400.00",
							fees_and_taxes: "10.00",
							net_external_flow: "0.00",
							net_security_transfers: "250.00",
							cash_income: "0.00",
							valuation_complete: false,
							missing_price_instruments: [1000099],
							reconciles: true,
							contributions: [],
						},
						watchlist_alerts: [
							{
								instrument_id: 1000005,
								ticker: "600005.SH",
								name: "排雷枚举测试股",
								close: 12.0,
								change_rate: -0.02,
								alert_flags: ["SHARE_UNLOCK", "INSIDER_REDUCTION", "NO_QUOTE"],
								summary: "测试后端枚举标签",
							},
						],
						active_strategy_signals: [],
					},
				}),
			),
		);

		render(<HomePage accountsDegraded />, { wrapper: createWrapper() });

		expect(await screen.findByTestId("today-accounts-degraded")).toBeInTheDocument();
		expect(screen.getByTestId("today-valuation-incomplete")).toHaveTextContent("1000099");

		// Expand reconciliation: fee reversal must stay positive "+10.00 元" and net_security_transfers must render
		fireEvent.click(screen.getByTestId("today-reconciliation-toggle"));
		const detail = screen.getByTestId("today-reconciliation-detail");
		expect(detail).toHaveTextContent("+10.00 元");
		expect(detail).toHaveTextContent("净证券转入/转出");
		expect(detail).toHaveTextContent("+250.00 元");
		expect(detail).toHaveTextContent("估值缺失");

		// Backend enum keys map cleanly to Chinese alert labels
		const alertRow = screen.getByTestId("today-alert-row-1000005");
		expect(alertRow).toHaveTextContent("近30日解禁");
		expect(alertRow).toHaveTextContent("大股东减持");
		expect(alertRow).toHaveTextContent("行情缺值");
	});

	it("renders empty/degraded states, PRE_OPEN phase, cash income, unreconciled warning, and error retry cleanly", async () => {
		server.use(
			http.get("*/api/v1/today/summary", () =>
				HttpResponse.json({
					success: true,
					data: {
						clock: { as_of_date: "2026-12-10", phase: "PRE_OPEN", is_historical: false },
						data_available: false,
						macro_pulse: {
							cn_10y_yield: null,
							us_10y_yield: null,
							csi300_erp: null,
							fed_net_liquidity_bn_usd: null,
							a_share_turnover_cny: null,
							limit_up_count: 0,
							limit_down_count: 0,
						},
						market_breadth: {
							trade_date: null,
							up_count: 0,
							down_count: 0,
							flat_count: 0,
							valid_count: 0,
							suspended_count: 0,
							limit_up_count: 0,
							limit_down_count: 0,
							broken_limit_count: 0,
							up_ratio: null,
							core_indices: [{ index_code: "000300.SH", name: "沪深300", close: null, change_rate: 0 }],
						},
						account_pnl: {
							account_id: "paper-main",
							account_name: "模拟趋势账户",
							account_kind: "paper",
							as_of: "2026-12-10",
							prev_as_of: null,
							prev_equity: "100000.00",
							curr_equity: "100050.00",
							equity_change: "50.00",
							daily_holding_pnl_after_fees: "0.00",
							gross_holding_pnl: "0.00",
							fees_and_taxes: "0.00",
							net_external_flow: "0.00",
							cash_income: "50.00",
							reconciles: false,
							contributions: [],
						},
						watchlist_alerts: [],
						active_strategy_signals: [],
					},
				}),
			),
		);

		render(<HomePage />, { wrapper: createWrapper() });

		expect(await screen.findByTestId("today-data-unavailable")).toBeInTheDocument();
		expect(screen.getByTestId("today-dateline")).toHaveTextContent("盘前 · 较前收");
		expect(screen.getByText("当日该账户无持仓或成交贡献记录。")).toBeInTheDocument();
		expect(screen.queryByText(/无越线或排雷告警/)).toBeNull();
		expect(screen.getByTestId("today-alerts-count")).toHaveTextContent("—");
		expect(screen.getAllByText(/模拟账户 · 切换到手工账户核对信号/).length).toBeGreaterThan(0);
		expect(screen.queryByTestId("today-primary-signals")).toBeNull();

		fireEvent.click(screen.getByTestId("today-reconciliation-toggle"));
		expect(screen.getByTestId("today-reconciliation-detail")).toHaveTextContent("存在估值缺口");
		expect(screen.getByTestId("today-reconciliation-detail")).toHaveTextContent("股息与现金收益");
	});

	it("renders null account fallback and error retry state cleanly", async () => {
		let failFirst = true;
		server.use(
			http.get("*/api/v1/today/summary", () => {
				if (failFirst) {
					failFirst = false;
					return HttpResponse.json({ detail: "backend unavailable" }, { status: 500 });
				}
				return HttpResponse.json({
					success: true,
					data: {
						clock: null,
						data_available: true,
						macro_pulse: {
							cn_10y_yield: 0.018,
							us_10y_yield: 0.042,
							csi300_erp: 0.06,
							fed_net_liquidity_bn_usd: 5800,
							a_share_turnover_cny: 1.2e12,
							limit_up_count: 10,
							limit_down_count: 2,
						},
						market_breadth: {
							trade_date: "2026-12-10",
							up_count: 100,
							down_count: 50,
							flat_count: 10,
							valid_count: 160,
							suspended_count: 0,
							limit_up_count: 10,
							limit_down_count: 2,
							broken_limit_count: 1,
							up_ratio: 0.625,
							core_indices: [],
						},
						account_pnl: null,
						watchlist_alerts: [],
						active_strategy_signals: [],
					},
				});
			}),
		);

		const view = render(<HomePage />, { wrapper: createWrapper() });

		expect(await screen.findByText("今日驾驶舱数据加载失败")).toBeInTheDocument();
		expect(screen.queryByText(/数据湖就绪|无越线或排雷告警/)).toBeNull();
		expect(screen.getByText("今日摘要待核实")).toBeInTheDocument();
		expect(screen.getByRole("button", { name: "复制今日摘要诊断" })).toBeInTheDocument();
		fireEvent.click(screen.getByRole("button", { name: /重试/ }));
		const band = await screen.findByTestId("today-hero-band");
		expect(band).toHaveTextContent("待建账");
		const first = screen.getByRole("link", { name: "建立手工账户" });
		expect(first.getAttribute("href")).toContain("/portfolio/accounts?");
		expect(first.getAttribute("href")).toContain("onboarding=1");
		expect(band).not.toHaveTextContent(/0 (项|笔)|资金核对|默认账户/);
		expect(screen.queryByTestId("today-account-section")).toBeNull();
		view.rerender(<HomePage accountsLoading />);
		expect(band).toHaveTextContent("核对账户中");
		expect(screen.queryByText("建立手工账户")).toBeNull();
		view.rerender(<HomePage accountsDegraded />);
		expect(band).toHaveTextContent("账户清单待核");
		expect(screen.queryByText("建立手工账户")).toBeNull();
		view.rerender(<HomePage availableAccounts={[{ accountId: "live", kind: "manual", name: "主账户" }]} />);
		expect(await screen.findByTestId("today-hero-band")).toHaveTextContent("账户估值待核");
		expect(screen.queryByText(/待建账|建立手工账户/)).toBeNull();
	});

	it("shows continue-last-research rail with saved dual-curve preview or corrupt localStorage cold-start fallback", async () => {
		saveRecentResearchSnapshot({
			title: "ETF 动量 20D vs 60D 对比",
			kind: "factor",
			href: "/research/backtests/bt-001?compare=1",
			dateRange: "2024-01-02 → 2026-12-10",
			pinnedDate: "2026-10-15",
			baselineLabel: "基准 沪深300",
			variantLabel: "动量 20D",
			dates: ["2026-09-01", "2026-10-15", "2026-12-10"],
			baselineValues: [1.0, 1.04, 1.08],
			variantValues: [1.0, 1.11, 1.22],
		});

		const { unmount } = render(<HomePage />, { wrapper: createWrapper() });
		const rail = await screen.findByTestId("today-continue-rail");
		expect(rail).toHaveTextContent("继续上次研究");
		expect(rail).toHaveTextContent("因子");
		expect(rail).toHaveTextContent("ETF 动量 20D vs 60D 对比");
		expect(screen.getByRole("link", { name: /一键续研/ })).toHaveAttribute("href", "/research/backtests/bt-001");
		act(() => useQueryClockStore.setState({ mode: "historical", asOfDate: "2025-06-01", phase: "PRE_OPEN" }));
		await waitFor(() => expect(rail).not.toHaveTextContent("ETF 动量 20D vs 60D 对比"));
		expect(rail).toHaveTextContent("返回实时");
		expect(screen.queryByRole("link", { name: /一键续研/ })).toBeNull();
		act(() => useQueryClockStore.getState().returnToLive());
		await waitFor(() => expect(rail).toHaveTextContent("ETF 动量 20D vs 60D 对比"));
		unmount();

		// Corrupt JSON in localStorage falls back cleanly to cold-start links
		window.localStorage.setItem("ditto.recent-research.v1", "{bad-json");
		render(<HomePage />, { wrapper: createWrapper() });
		expect(await screen.findByText("因子实验室")).toBeInTheDocument();
	});

	it("renders Manual pending dividend/tax strip on Today and books one-click with idempotency key", async () => {
		const postedKeys: string[] = [];
		const revisions: string[] = [];
		server.use(
			http.get("*/api/v1/today/summary", () =>
				HttpResponse.json({
					success: true,
					data: {
						clock: { as_of_date: "2026-05-08", phase: "POST_CLOSE", is_historical: false },
						data_available: true,
						macro_pulse: {
							cn_10y_yield: null,
							us_10y_yield: null,
							csi300_erp: null,
							fed_net_liquidity_bn_usd: null,
							a_share_turnover_cny: null,
							limit_up_count: 0,
							limit_down_count: 0,
						},
						market_breadth: {
							trade_date: "2026-05-08",
							up_count: 100,
							down_count: 50,
							flat_count: 10,
							valid_count: 160,
							suspended_count: 0,
							limit_up_count: 2,
							limit_down_count: 0,
							broken_limit_count: 0,
							up_ratio: 0.625,
							core_indices: [],
						},
						account_pnl: null,
						watchlist_alerts: [],
						active_strategy_signals: [],
						pending_corporate_actions: [
							{
								ledger_hash: "revision-2026",
								action_id: "manual-ca:div:manual-1:101:2026-05-08",
								account_id: "manual-1",
								account_name: "主实盘账本",
								action_kind: "cash_dividend",
								instrument_id: 101,
								ticker: "600519.SH",
								instrument_name: "贵州茅台",
								asset_class: "stock",
								event_date: "2026-05-08",
								suggested_event_type: "dividend",
								suggested_quantity: "0",
								suggested_gross_amount: "1000.00",
								tax_rate: null,
								holding_period_bucket: null,
								taxable_base_cny: "1000.00",
								idempotency_key: "manual-ca:div:manual-1:101:2026-05-08",
								explanation: "除权日 100% 税前派息入账",
							},
						],
					},
				}),
			),
			http.post("*/api/v1/portfolio/accounts/:accountId/events", async ({ request }) => {
				const payload = await request.json();
				revisions.push(
					payload && typeof payload === "object" && "expected_ledger_hash" in payload
						? String(payload["expected_ledger_hash"])
						: "",
				);
				postedKeys.push(request.headers.get("Idempotency-Key") ?? "");
				if (postedKeys.length > 1) {
					return HttpResponse.json({ detail: "ledger locked" }, { status: 422 });
				}
				return HttpResponse.json(
					{
						data: {
							account: { account_id: "manual-1" },
							event: {
								event_id: "ev-div-1",
								event_hash: "hash",
								account_id: "manual-1",
								event_type: "dividend",
								idempotency_key: request.headers.get("Idempotency-Key"),
							},
							status: "created",
						},
					},
					{ status: 201 },
				);
			}),
		);

		render(<HomePage />, { wrapper: createWrapper() });

		const strip = await screen.findByTestId("today-pending-ca-strip");
		expect(strip).toHaveTextContent("600519.SH 贵州茅台");
		const bookBtn = screen.getByTestId("today-pending-ca-book-manual-ca:div:manual-1:101:2026-05-08");
		fireEvent.click(bookBtn);
		await waitFor(() => expect(postedKeys).toEqual(["manual-ca:div:manual-1:101:2026-05-08"]));

		fireEvent.click(bookBtn);
		expect(await screen.findByTestId("today-pending-ca-error")).toBeInTheDocument();
		expect(revisions).toEqual(["revision-2026", "revision-2026"]);
		act(() => useQueryClockStore.getState().enterHistorical("2026-05-08", "POST_CLOSE"));
		await screen.findByTestId("today-pending-ca-strip");
		expect(screen.queryByRole("button", { name: "一键入账" })).toBeNull();
		expect(postedKeys).toHaveLength(2);
	});

	it.each([
		["同日换相", "2026-12-11", "POST_CLOSE"],
		["实时跨日", "2026-12-14", "PRE_OPEN"],
	] as const)("盘前复核在%s后不沿用原结论", async (_, date, phase) => {
		useQueryClockStore.getState().setLiveBoundary("2026-12-11", "PRE_OPEN");
		render(<HomePage />, { wrapper: createWrapper() });
		fireEvent.click(await screen.findByTestId("today-preopen-check-btn"));
		expect(await screen.findByTestId("today-preopen-summary-strip")).toHaveTextContent("可执行 1");
		act(() => useQueryClockStore.getState().setLiveBoundary(date, phase));
		await screen.findByTestId("today-account-section");
		expect(screen.queryByTestId("today-preopen-summary-strip")).toBeNull();
	});

	it("盘前复核使用业务日，时钟失联后重新核实才可继续", async () => {
		useQueryClockStore.getState().setLiveBoundary("2026-12-11", "PRE_OPEN");
		const requests: unknown[] = [];
		server.use(
			http.post("/api/v1/portfolio/signals/pre-open-check", async ({ request }) => {
				requests.push(await request.clone().json());
				return undefined;
			}),
		);
		const view = render(<HomePage />, { wrapper: createWrapper() });
		fireEvent.click(await screen.findByTestId("today-preopen-check-btn"));
		expect(await screen.findByTestId("today-preopen-summary-strip")).toHaveTextContent("可执行 1");
		expect(requests).toEqual([expect.objectContaining({ as_of_date: "2026-12-11", account_id: "manual-main" })]);
		view.rerender(<HomePage clockCheck={{ error: new Error(), retry: vi.fn(), retrying: false }} />);
		expect(screen.getByTestId("today-preopen-check-btn")).toBeDisabled();
		expect(screen.queryByTestId("today-preopen-summary-strip")).toBeNull();
		view.rerender(<HomePage />);
		expect(screen.getByTestId("today-preopen-check-btn")).toBeEnabled();
		expect(screen.queryByTestId("today-preopen-summary-strip")).toBeNull();
		expect(requests).toHaveLength(1);
	});

	it("盘前复核故障留在本账户，换户后只展示新请求", async () => {
		useQueryClockStore.getState().setLiveBoundary("2026-12-11", "PRE_OPEN");
		const requests: unknown[] = [];
		server.use(
			http.post("/api/v1/portfolio/signals/pre-open-check", async ({ request }) => {
				requests.push(await request.clone().json());
				if (requests.length === 1) return HttpResponse.json({ detail: "private details" }, { status: 503 });
				return undefined;
			}),
		);
		render(<HomePage />, { wrapper: createWrapper() });
		fireEvent.click(await screen.findByTestId("today-preopen-check-btn"));
		const failure = await screen.findByTestId("today-preopen-summary-strip");
		expect(failure).toHaveTextContent(/503/);
		expect(failure).not.toHaveTextContent("private details");
		expect(screen.getByRole("button", { name: "复制今日摘要诊断" })).toBeEnabled();
		act(() => useUIPreferences.setState({ defaultHomeAccount: "paper-main" }));
		const button = await screen.findByTestId("today-preopen-check-btn");
		expect(screen.queryByTestId("today-preopen-summary-strip")).toBeNull();
		fireEvent.click(button);
		expect(await screen.findByTestId("today-preopen-summary-strip")).toHaveTextContent("可执行 1");
		expect(requests).toEqual([
			expect.objectContaining({ account_id: "manual-main" }),
			expect.objectContaining({ account_id: "paper-main" }),
		]);
	});

	it("盘前复核迟到的 503 不进入下一交易日", async () => {
		useQueryClockStore.getState().setLiveBoundary("2026-12-11", "PRE_OPEN");
		let release = () => {};
		const pending = new Promise<void>((resolve) => {
			release = resolve;
		});
		let checks = 0;
		server.use(
			http.post("/api/v1/portfolio/signals/pre-open-check", async () => {
				checks++;
				await pending;
				return HttpResponse.json({ detail: "late error" }, { status: 503 });
			}),
		);
		const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
		render(
			<QueryClientProvider client={client}>
				<HomePage />
			</QueryClientProvider>,
		);
		try {
			fireEvent.click(await screen.findByTestId("today-preopen-check-btn"));
			await waitFor(() => expect(checks).toBe(1));
			act(() => useQueryClockStore.getState().setLiveBoundary("2026-12-14", "PRE_OPEN"));
			await screen.findByTestId("today-account-section");
		} finally {
			release();
		}
		await waitFor(() => expect(client.isMutating()).toBe(0));
		expect(screen.getByTestId("today-preopen-check-btn")).toBeEnabled();
		expect(screen.queryByTestId("today-preopen-summary-strip")).toBeNull();
	});

	it("盘前复核不能把摘要中的行情日当作未核实的实时时钟", async () => {
		render(<HomePage />, { wrapper: createWrapper() });
		expect(await screen.findByTestId("today-preopen-check-btn")).toBeDisabled();
		act(() => useQueryClockStore.getState().setLiveBoundary("2026-12-11", "PRE_OPEN"));
		expect(await screen.findByTestId("today-preopen-check-btn")).toBeEnabled();
	});

	it("runs 09:20 pre-open check on Today and renders amber Wave 4 pending badge and ready warnings", async () => {
		useQueryClockStore.getState().setLiveBoundary("2026-10-15", "PRE_OPEN");
		let callCount = 0;
		server.use(
			http.post("/api/v1/portfolio/signals/pre-open-check", () => {
				callCount += 1;
				if (callCount === 1) {
					return HttpResponse.json({
						data: {
							as_of_date: "2026-10-15",
							account_id: "manual-main",
							market_session: "AUCTION",
							freshness_semantics: "live_eltdx",
							short_circuited: false,
							short_circuit_reason: null,
							degraded_reason: null,
							fetched_at: "2026-10-15T09:21:00+08:00",
							executable_count: 1,
							chase_warning_count: 0,
							tight_liquidity_count: 0,
							blocked_count: 0,
							wave4_status: "pending",
							wave4_ready_datasets: [],
							wave4_pending_datasets: ["fin_earnings_events"],
							cross_market_overnight_alerts: [],
							items: [],
						},
					});
				}
				return HttpResponse.json({
					data: {
						as_of_date: "2026-10-15",
						account_id: "manual-main",
						market_session: "AUCTION",
						freshness_semantics: "live_eltdx",
						short_circuited: false,
						short_circuit_reason: null,
						degraded_reason: null,
						fetched_at: "2026-10-15T09:22:00+08:00",
						executable_count: 0,
						chase_warning_count: 1,
						tight_liquidity_count: 0,
						blocked_count: 0,
						wave4_status: "ready",
						wave4_ready_datasets: ["fin_earnings_events"],
						wave4_pending_datasets: [],
						cross_market_overnight_alerts: [
							{
								dataset_key: "fx_bar_daily",
								instrument_id: 9002,
								ticker: "USDCNH.FX",
								name: "离岸人民币",
								trade_date: "2026-10-14",
								available_date: "2026-10-15",
								change_rate: 0.008,
								summary: "离岸人民币 +0.8%",
							},
						],
						items: [
							{
								instrument_id: 1,
								ticker: "600519.SH",
								side: "buy",
								verdict: "chase_warning",
								auction_trend_0920_0925: "rising",
								auction_unmatched_bias: "buy_imbalance",
								bid_depth_5_cny: 1_000_000,
								ask_depth_5_cny: 1_000_000,
								same_side_depth_5_cny: 1_000_000,
								is_suspended: false,
								is_st: false,
								is_one_word_limit: false,
								is_limit_up_blocked: false,
								is_limit_down_blocked: false,
								has_near_up_limit_warning: true,
								etf_nav_premium_rate: 0.02,
								has_etf_nav_premium_warning: true,
								has_gap_below_stop_loss_warning: true,
								overnight_minefields: [
									{
										instrument_id: 1,
										category: "earnings_warning",
										dataset_key: "fin_earnings_events",
										available_date: "2026-10-15",
										summary: "业绩预亏",
									},
								],
								reasons: [],
							},
						],
					},
				});
			}),
		);

		render(<HomePage availableAccounts={[{ accountId: "manual-main", name: "主手工实盘", kind: "manual" }]} />, {
			wrapper: createWrapper(),
		});

		const checkBtn = await screen.findByTestId("today-preopen-check-btn");
		fireEvent.click(checkBtn);
		expect(await screen.findByTestId("today-wave4-pending-badge")).toHaveTextContent("隔夜公告补拉中（未知）");

		fireEvent.click(checkBtn);
		expect(await screen.findByTestId("today-wave4-ready-badge")).toBeInTheDocument();
		expect(screen.getByTestId("today-cross-market-count")).toHaveTextContent("1 项");
		const strip = screen.getByTestId("today-preopen-summary-strip");
		expect(strip).toHaveTextContent("逼近涨停 1");
		expect(strip).toHaveTextContent("ETF溢价 1");
		expect(strip).toHaveTextContent("破1R止损 1");
		expect(strip).toHaveTextContent("隔夜排雷 1");

		// Switching QueryClock to historical mode must immediately clear live pre-open strip
		useQueryClockStore.setState({ mode: "historical", asOfDate: "2025-06-01", phase: "POST_CLOSE" });
		await waitFor(() => expect(screen.queryByTestId("today-preopen-summary-strip")).toBeNull());
	});
});
