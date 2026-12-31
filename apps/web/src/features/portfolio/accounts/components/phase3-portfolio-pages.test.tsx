import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { server } from "@/test/setup-msw";
import { ReviewCockpitPage } from "../../reviews/components/review-cockpit-page";
import { RiskPage } from "../../risk/components/risk-page";
import { SignalsPage } from "../../signals/components/signals-page";
import { manualAccountsQueryOptions, pendingCorporateActionsQueryOptions } from "../queries/accounts-queries";
import { UnifiedAccountsPage } from "./unified-accounts-page";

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
		Link: ({
			to,
			search,
			children,
			...rest
		}: {
			to: string;
			search?: Record<string, string | undefined>;
			children?: ReactNode;
			[key: string]: unknown;
		}) => {
			const qs = search
				? new URLSearchParams(
						Object.entries(search).filter((entry): entry is [string, string] => typeof entry[1] === "string"),
					).toString()
				: "";
			return (
				<a href={qs ? `${to}?${qs}` : to} {...rest}>
					{children}
				</a>
			);
		},
	};
});

function createWrapper(client = new QueryClient({ defaultOptions: { queries: { retry: false } } })) {
	return ({ children }: { children: ReactNode }) => (
		<QueryClientProvider client={client}>{children}</QueryClientProvider>
	);
}

afterEach(() => {
	server.resetHandlers();
	vi.restoreAllMocks();
});

describe("Phase 3 Portfolio Workstation Pages (B2.3 / B2.4 / B2.5 / B2.6)", () => {
	it("SignalsPage renders active strategy signals, minefield badges, 1R calculator, manual fill entry, and veto flow", async () => {
		const postedFills: unknown[] = [];
		const postedVetoes: unknown[] = [];
		server.use(
			http.get("/api/v1/portfolio/signals/today", () =>
				HttpResponse.json({
					data: {
						signal_date: "2026-10-15",
						active_strategy_count: 1,
						veto_count: 0,
						signals: [
							{
								signal_id: "sig-1",
								strategy_id: "strat-v3-1",
								strategy_name: "动量轮动 v3",
								signal_date: "2026-10-15",
								intended_trade_date: "2026-10-16",
								instrument_id: 1000001,
								ticker: "600519.SH",
								name: "贵州茅台",
								industry: "食品饮料",
								direction: "buy",
								rank: 1,
								score: 0.91,
								target_weight: 0.25,
								paper_current_weight: 0.1,
								manual_current_weight: 0.0,
								weight_delta_vs_manual: 0.25,
								reference_price: 1520,
								is_suspended: false,
								is_one_word_limit: true,
								has_recent_unlock_30d: true,
								is_vetoed: false,
								veto_reason_code: null,
							},
						],
					},
				}),
			),
			http.post("/api/v1/portfolio/accounts/:accountId/events", async ({ request }) => {
				const body = (await request.json()) as Record<string, unknown>;
				postedFills.push({ ...body, idempotency_key: request.headers.get("Idempotency-Key") });
				return HttpResponse.json(
					{ data: { account: { account_id: "manual-a" }, event: { event_id: "evt-1" }, status: "created" } },
					{ status: 201 },
				);
			}),
			http.post("/api/v1/portfolio/signals/veto", async ({ request }) => {
				postedVetoes.push(await request.json());
				return HttpResponse.json(
					{
						data: {
							veto_id: "veto-1",
							signal_id: "sig-1",
							strategy_id: "strat-v3-1",
							account_id: "manual-a",
							signal_date: "2026-10-15",
							instrument_id: 1000001,
							ticker: "600519.SH",
							direction: "buy",
							signal_weight: 0.25,
							reference_price: 1520,
							veto_reason_code: "pa_structure_resistance",
							veto_tags: ["PA_结构阻力"],
							note: "上方阻力拒绝追高",
							created_at: "2026-10-15T15:10:00Z",
						},
					},
					{ status: 201 },
				);
			}),
		);

		render(<SignalsPage />, { wrapper: createWrapper() });

		expect((await screen.findAllByText(/600519\.SH/)).length).toBeGreaterThanOrEqual(1);
		expect(screen.getByText("一字板")).toBeInTheDocument();
		expect(screen.getByText("近30日解禁")).toBeInTheDocument();

		// Trigger server 1R sizing and apply to manual fill draft
		fireEvent.change(screen.getByLabelText("结构止损价"), { target: { value: "1500" } });
		fireEvent.click(screen.getByRole("button", { name: "核算行业集中度" }));
		await waitFor(() => expect(screen.getByText(/食品饮料 10.0% → 25.0%/)).toBeInTheDocument());
		const uuidSpy = vi.spyOn(globalThis.crypto, "randomUUID").mockReturnValue("22222222-3333-4444-8555-666666666666");
		fireEvent.click(screen.getByRole("button", { name: /带入实盘录单/ }));
		expect(await screen.findByTestId("signal-manual-fill-panel")).toBeInTheDocument();
		fireEvent.click(screen.getByTestId("signal-fill-submit"));
		await waitFor(() => expect(postedFills).toHaveLength(1));
		expect(uuidSpy).toHaveBeenCalled();
		expect((postedFills[0] as { idempotency_key: string }).idempotency_key).toBe(
			"signal-fill:sig-1:22222222-3333-4444-8555-666666666666",
		);
		uuidSpy.mockRestore();

		// Open inline manual fill drawer directly from row button and edit fields + tags
		fireEvent.click(screen.getByTestId("signal-fill-btn-sig-1"));
		const fillPanel = await screen.findByTestId("signal-manual-fill-panel");
		fireEvent.change(within(fillPanel).getByLabelText("实盘成交股数"), { target: { value: "200" } });
		fireEvent.change(within(fillPanel).getByLabelText("实盘成交价"), { target: { value: "1518" } });
		fireEvent.change(within(fillPanel).getByLabelText("计划入场价"), { target: { value: "1520" } });
		fireEvent.change(within(fillPanel).getByLabelText("结构止损价"), { target: { value: "1490" } });
		fireEvent.change(within(fillPanel).getByLabelText("计划目标价"), { target: { value: "1600" } });
		fireEvent.change(within(fillPanel).getByLabelText("初始风险 1R"), { target: { value: "6000" } });
		const tagBtn = within(fillPanel).getByRole("button", { name: "ICT_FVG" });
		fireEvent.click(tagBtn);
		fireEvent.click(tagBtn);
		fireEvent.click(within(fillPanel).getByRole("button", { name: "取消" }));

		// Open veto panel, change reason, and submit PA/ICT/Wyckoff veto
		fireEvent.click(screen.getByTestId("signal-veto-btn-sig-1"));
		expect(await screen.findByTestId("signal-veto-panel")).toBeInTheDocument();
		fireEvent.change(screen.getByLabelText("否决理由代码"), { target: { value: "wyckoff_utad" } });
		fireEvent.change(screen.getByLabelText("否决备注"), { target: { value: "上方阻力拒绝追高" } });
		fireEvent.click(screen.getByTestId("signal-veto-submit"));
		await waitFor(() => expect(postedVetoes).toHaveLength(1));

		// Change signal date & account filters
		fireEvent.change(screen.getByLabelText("信号日期"), { target: { value: "2026-10-16" } });
		fireEvent.change(screen.getByLabelText("对照 Manual 账户"), { target: { value: "manual-a" } });
	});

	it("isolates a late empty list from the new ledger revision", async () => {
		let release: () => void = () => {};
		const late = new Promise<void>((resolve) => {
			release = resolve;
		});
		let calls = 0;
		server.use(
			http.get("/api/v1/portfolio/accounts/manual-a/pending-corporate-actions", async () => {
				const original = ++calls === 1;
				if (original) await late;
				return HttpResponse.json({
					data: {
						as_of_date: "2026-05-15",
						items: original ? [] : [{ account_id: "manual-a", ledger_hash: "new", action_id: "tax" }],
					},
				});
			}),
		);
		const client = new QueryClient();
		const params = { accountId: "manual-a", asOfDate: "2026-05-15" } as const;
		const old = client.fetchQuery(pendingCorporateActionsQueryOptions(params, "old"));
		await waitFor(() => expect(calls).toBe(1));
		const options = pendingCorporateActionsQueryOptions(params, "new");
		const latest = client.fetchQuery(options);
		try {
			await waitFor(() => expect(calls).toBe(2));
		} finally {
			release();
		}
		await Promise.all([latest, old]);
		expect(client.getQueryData(options.queryKey)?.items).toMatchObject([{ ledger_hash: "new", action_id: "tax" }]);
		client.clear();
	});
	it("treats malformed actions as a read error, not as a successful empty list", async () => {
		server.use(
			http.get("/api/v1/portfolio/accounts/manual-a/pending-corporate-actions", () =>
				HttpResponse.json({ data: { as_of_date: "2026-05-15" } }),
			),
		);
		render(<UnifiedAccountsPage activeTab="manual" initialAccountId="manual-a" />, { wrapper: createWrapper() });
		expect(await screen.findByRole("button", { name: "重试公司行动" })).toBeVisible();
	});
	it("hides stale corporate actions until both reads agree and distinguishes a real empty result", async () => {
		let requests = 0;
		server.use(
			http.get("/api/v1/portfolio/accounts/manual-a/pending-corporate-actions", () =>
				HttpResponse.json({
					data: {
						as_of_date: "2026-05-15",
						items:
							++requests === 1
								? [
										{
											ledger_hash: "obsolete",
											action_id: "manual-ca:divtax:manual-a:101:2026-05-15:ev-1",
											account_id: "manual-a",
											account_name: "主实盘账本",
											action_kind: "dividend_tax_withholding",
											instrument_id: 101,
											ticker: "600519.SH",
											instrument_name: "贵州茅台",
											asset_class: "stock",
											event_date: "2026-05-15",
											suggested_event_type: "tax",
											suggested_quantity: "0",
											suggested_gross_amount: "200.00",
											tax_rate: "0.20",
											holding_period_bucket: "le_1m",
											taxable_base_cny: "1000.00",
											idempotency_key: "manual-ca:divtax:manual-a:101:2026-05-15:ev-1",
											explanation: "卖出触发财税〔2015〕101号 20% 红利税补扣",
										},
									]
								: [],
					},
				}),
			),
		);
		render(<UnifiedAccountsPage activeTab="manual" initialAccountId="manual-a" />, { wrapper: createWrapper() });
		await screen.findByText(/公司行动与账本版本不一致/);
		expect(screen.queryByTestId("pending-corporate-actions-card")).toBeNull();
		fireEvent.click(screen.getByRole("button", { name: "重读账本和公司行动" }));
		await waitFor(() => expect(requests).toBe(2));
		await waitFor(() => expect(screen.queryByText(/公司行动与账本版本不一致/)).toBeNull());
		expect(screen.queryByTestId("pending-corporate-actions-card")).toBeNull();
	});
	it("UnifiedAccountsPage switches tabs zero-refresh and manages Paper Wave 2 auto-follow", async () => {
		const onTabChange = vi.fn();
		server.use(
			http.get("/api/v1/portfolio/paper/accounts", () =>
				HttpResponse.json({
					data: {
						accounts: [
							{
								account_id: "paper-1",
								kind: "paper",
								name: "默认模拟盘",
								currency: "CNY",
								opened_at: "2026-08-01T00:00:00Z",
							},
						],
					},
				}),
			),
		);

		const { rerender } = render(
			<UnifiedAccountsPage
				activeTab="paper"
				initialAccountId="paper-1"
				onTabChange={onTabChange}
				strategyOptions={[{ strategyId: "strat-v3-1", name: "趋势轮动 v3" }]}
			/>,
			{ wrapper: createWrapper() },
		);

		expect(await screen.findByTestId("paper-auto-follow-panel")).toBeInTheDocument();
		fireEvent.change(screen.getByLabelText("绑定策略"), { target: { value: "strat-v3-1" } });
		fireEvent.click(screen.getByTestId("paper-auto-follow-toggle"));
		fireEvent.click(screen.getByRole("button", { name: "保存绑定" }));
		await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("已保存 Paper 自动跟跑配置"));

		fireEvent.click(screen.getByRole("button", { name: "立即按日跟跑" }));
		await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("自动跟跑执行完成"));

		fireEvent.click(screen.getByTestId("accounts-tab-model"));
		expect(onTabChange).toHaveBeenCalledWith("model");

		rerender(<UnifiedAccountsPage activeTab="manual" onTabChange={onTabChange} />);
		expect(screen.getByTestId("accounts-tab-manual")).toHaveAttribute("aria-selected", "true");
	});

	it("ReviewCockpitPage renders signed cash identity (240k+10k-2k=248k), waterfall filter, deviation-first plans, replay drawer, and exports", async () => {
		const createUrlSpy = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:mock");
		const revokeUrlSpy = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
		vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});

		server.use(
			http.get("/api/v1/portfolio/reviews/cockpit", ({ request }) =>
				HttpResponse.json({
					data: {
						account_id: "manual-a",
						account_kind: "manual",
						start_date: new URL(request.url).searchParams.get("start_date"),
						end_date: new URL(request.url).searchParams.get("end_date"),
						cash_identity: {
							opening_equity: 240_000,
							net_external_inflow: 10_000,
							net_pnl_after_fees: -2_000,
							ending_equity: 248_000,
							total_change: 8_000,
							is_zero_change: false,
							reconciles: true,
							discrepancy: 0,
						},
						comparability: {
							is_comparable: true,
							missing_comparators: [],
							model_basis: "rebalanced_signals",
							veto_counterfactual_rule: "fixed_horizon_with_paper_costs",
							veto_evaluated_count: 1,
							veto_total_count: 1,
							veto_coverage_ratio: 1,
						},
						alpha_waterfall: {
							model_return: 0.032,
							paper_return: 0.028,
							manual_return: 0.027,
							delta_friction: -0.004,
							delta_timing: -0.003,
							delta_veto: 0.004,
							delta_override_exit: -0.002,
							delta_unexplained_residual: 0,
							discretionary_return: 0.001,
							early_exit_return: -0.002,
							residual_override_return: -0.001,
							total_gap_return: -0.005,
							identity_error: 0,
							steps: [],
							legs: [
								{
									leg_id: "friction",
									label: "执行摩擦",
									delta_return: -0.004,
									linked_trade_ids: ["trd-1"],
									linked_veto_ids: [],
									detail_note: "实盘滑点损耗",
								},
								{
									leg_id: "timing",
									label: "择时价差",
									delta_return: -0.003,
									linked_trade_ids: ["trd-1"],
									linked_veto_ids: [],
									detail_note: "午盘追高",
								},
								{
									leg_id: "veto",
									label: "否决 Alpha",
									delta_return: 0.004,
									linked_trade_ids: [],
									linked_veto_ids: ["veto-1"],
									detail_note: "回避阻力假突破",
								},
								{
									leg_id: "override_exit",
									label: "覆盖与离场",
									delta_return: -0.002,
									linked_trade_ids: ["trd-1"],
									linked_veto_ids: [],
									detail_note: "提前止盈",
								},
							],
						},
						brinson: {
							benchmark_code: "000300.SH",
							benchmark_caliber: "index_weights",
							benchmark_fallback_reason: null,
							portfolio_return: 0.027,
							benchmark_return: 0.015,
							excess_return: 0.012,
							total_allocation: 0.004,
							total_selection: 0.007,
							total_interaction: 0.001,
							residual_error: 0,
							periods_count: 10,
							buckets: [
								{
									bucket: "食品饮料",
									avg_portfolio_weight: 0.25,
									avg_benchmark_weight: 0.12,
									portfolio_return: 0.04,
									benchmark_return: 0.02,
									allocation_effect: 0.004,
									selection_effect: 0.007,
									interaction_effect: 0.001,
									total_effect: 0.012,
								},
							],
						},
						top_contributors: [
							{
								instrument_id: 1000001,
								ticker: "600519.SH",
								name: "贵州茅台",
								industry: "食品饮料",
								pnl_amount: 3200,
								contribution_return: 0.0133,
								contribution_bps: 133,
							},
						],
						segment_returns: [],
						plan_deviations: [
							{
								plan_id: "plan-dev-1",
								observation_date: "2026-10-14",
								instrument_id: 1000001,
								account_id: "manual-a",
								plan_text: "突破 1520 回踩买入",
								matched_event_ids: ["evt-1"],
								status: "confirmed_deviation",
								status_note: "未等回踩提前追高",
							},
							{
								plan_id: "plan-wait-1",
								observation_date: "2026-10-13",
								instrument_id: 1000002,
								account_id: "manual-a",
								plan_text: "回踩 20 日线买",
								matched_event_ids: ["evt-2"],
								status: "waiting_as_planned",
								status_note: "同标的成交未见违纪标签。执行关系待核",
							},
							{
								plan_id: "plan-unlinked-1",
								observation_date: "2026-10-12",
								instrument_id: 1000003,
								account_id: "manual-a",
								plan_text: "留意成交量",
								matched_event_ids: [],
								status: "unlinked_record",
								status_note: "本期计划日后未见该标的买卖。无法判断是否执行",
							},
						],
						trade_count: 1,
						r_sample_count: 1,
					},
				}),
			),
			http.get("/api/v1/portfolio/reviews/trades", ({ request }) =>
				HttpResponse.json({
					data: {
						account_id: "manual-a",
						start_date: new URL(request.url).searchParams.get("start_date"),
						end_date: new URL(request.url).searchParams.get("end_date"),
						trades: [
							{
								trade_id: "trd-1",
								instrument_id: 1000001,
								ticker: "600519.SH",
								name: "贵州茅台",
								entry_date: "2026-10-08",
								exit_date: "2026-10-14",
								entry_price: 1500,
								exit_price: 1532,
								quantity: 100,
								is_closed: true,
								net_pnl: 3200,
								return_rate: 0.0213,
								mae_rate: -0.012,
								mae_price: 1482,
								mae_r: -0.9,
								mfe_rate: 0.031,
								mfe_price: 1546.5,
								mfe_r: 2.3,
								planned_stop: 1480,
								planned_target: 1560,
								risk_1r: 2000,
								realized_r: 1.6,
								signal_id: "sig-1",
								tags: ["PA_BOS_Retest"],
								attachment_refs: [],
							},
						],
						overlays_by_instrument: [
							{
								instrument_id: 1000001,
								bars: [
									{ trade_date: "2026-10-08", open: 1495, high: 1510, low: 1490, close: 1500, volume: 1000 },
									{ trade_date: "2026-10-09", open: 1500, high: 1520, low: 1482, close: 1512, volume: 1200 },
									{ trade_date: "2026-10-14", open: 1515, high: 1546.5, low: 1510, close: 1532, volume: 1500 },
								],
								swing_points: [
									{ trade_date: "2026-10-09", confirmed_date: "2026-10-14", kind: "swing_low", price: 1482 },
								],
								fvg_zones: [
									{
										start_date: "2026-10-08",
										confirmed_date: "2026-10-14",
										end_date: null,
										direction: "bullish",
										low_price: 1505,
										high_price: 1512,
									},
								],
								relative_volume: [
									{ trade_date: "2026-10-08", volume: 1000, rvol: 1.0 },
									{ trade_date: "2026-10-14", volume: 1500, rvol: 1.5 },
								],
							},
						],
					},
				}),
			),
		);

		render(
			<ReviewCockpitPage initialAccountId="manual-a" initialStartDate="2026-10-01" initialEndDate="2026-10-15" />,
			{ wrapper: createWrapper() },
		);

		// Signed cash identity: 240,000 + 10,000 - 2,000 = 248,000
		const cashCard = await screen.findByTestId("review-cash-identity");
		expect(cashCard).toHaveTextContent("+8,000");
		expect(cashCard).toHaveTextContent("+10,000");
		expect(cashCard).toHaveTextContent("−2,000");
		expect(cashCard).toHaveTextContent("240,000");
		expect(cashCard).toHaveTextContent("248,000");

		// Deviation-first Next-Day Plan: first confirmed_deviation auto-expanded on initial load
		expect(screen.getByTestId("review-plan-plan-dev-1")).toHaveTextContent("未等回踩提前追高");
		expect(screen.getByTestId("review-plan-plan-wait-1")).toHaveTextContent("区间有成交");
		expect(screen.getByTestId("review-plan-plan-unlinked-1")).toHaveTextContent("计划日后未见成交");
		// A same-security fill is context only. It cannot establish intent or execution.
		fireEvent.click(screen.getByTestId("review-plan-plan-wait-1").querySelector("button")!);
		const candidate = screen.getByTestId("review-plan-plan-wait-1");
		expect(candidate).toHaveTextContent("执行关系待核");
		expect(candidate).toHaveTextContent("待核账本分录：evt-2");
		expect(candidate).not.toHaveTextContent(/已确认偏差|按计划等待|未行动理由/);

		// Waterfall click cross-filter
		fireEvent.click(screen.getByTestId("execution-alpha-waterfall-bar-timing"));
		expect(screen.getByRole("button", { name: "清除筛选" })).toBeInTheDocument();
		fireEvent.click(screen.getByRole("button", { name: "清除筛选" }));

		// Calendar day click shows day details
		fireEvent.click(await screen.findByTestId("monthly-pnl-calendar-day-2026-10-14"));
		expect(screen.getByTestId("review-calendar-day-detail")).toHaveTextContent("2026-10-14");

		// Open in-place Trade Replay Drawer + toggle overlays + Bar Replay step [ / ]
		fireEvent.click(screen.getByTestId("review-replay-btn-trd-1"));
		const drawer = await screen.findByTestId("review-trade-replay-drawer");
		expect(drawer).toBeInTheDocument();
		for (const cb of drawer.querySelectorAll('input[type="checkbox"]')) {
			fireEvent.click(cb);
			fireEvent.click(cb);
		}
		fireEvent.click(screen.getByTestId("review-bar-replay-toggle"));
		fireEvent.click(screen.getByRole("button", { name: "上根 [" }));
		fireEvent.click(screen.getByRole("button", { name: "下根 ]" }));
		fireEvent.click(screen.getByRole("button", { name: "关闭回放" }));
		expect(screen.queryByTestId("review-trade-replay-drawer")).not.toBeInTheDocument();

		// Exports trigger download with PIT stamps via V15 consolidated 导出 menu
		fireEvent.click(screen.getByTestId("review-export-menu-trigger"));
		fireEvent.click(await screen.findByTestId("review-export-md"));
		fireEvent.click(screen.getByTestId("review-export-menu-trigger"));
		fireEvent.click(await screen.findByTestId("review-export-csv"));
		expect(createUrlSpy).toHaveBeenCalledTimes(2);
		expect(revokeUrlSpy).toHaveBeenCalledTimes(2);

		// Switch period presets cleanly
		fireEvent.click(screen.getByRole("button", { name: "周" }));
		fireEvent.click(screen.getByRole("button", { name: "月" }));
		fireEvent.click(screen.getByRole("button", { name: "季" }));
		expect(await screen.findByTestId("review-cash-identity")).toBeInTheDocument();
	});

	it.each([true, false])(
		"RiskPage reads the selected account and its factor IC decay lights (outage %s)",
		async (outage) => {
			const reads: string[] = [];

			server.use(
				http.get("/api/v1/portfolio/risk/overview", ({ request }) => {
					reads.push(request.url);
					if (outage && reads.length === 1) return HttpResponse.json({ detail: "SECRET-RISK-RAW" }, { status: 503 });
					return HttpResponse.json({
						data: {
							as_of_date: new URL(request.url).searchParams.get("as_of_date"),
							phase: new URL(request.url).searchParams.get("phase") ?? "POST_CLOSE",
							lake_generation_id: 10,
							account_id: "manual-a",
							account_state: "ready",
							total_equity: 248_000,
							cash_weight: 0.185,
							position_count: 4,
							top1_weight: 0.28,
							top3_weight: 0.68,
							top5_weight: 0.815,
							hhi: 0.22,
							var_95_daily_rate: 0.0185,
							annualized_volatility_rate: 0.174,
							max_drawdown_rate: -0.064,
							realized_account_max_drawdown_rate: -0.042,
							realized_account_observation_days: 60,
							current_holdings_simulated_120d_risk: {
								label: "120d_current_holdings_simulation",
								window_days: 120,
								sample_days: 120,
								max_drawdown_rate: -0.064,
								annualized_volatility_rate: 0.174,
								var_95_daily_rate: 0.0185,
							},
							industry_exposures: [
								{ label: "食品饮料", market_value: 69_440, weight: 0.28, position_count: 1 },
								{ label: "电子", market_value: 59_520, weight: 0.24, position_count: 1 },
							],
							market_cap_exposures: [
								{ label: "大盘 (>500亿)", market_value: 153_760, weight: 0.62, position_count: 2 },
							],
							factor_health: [
								{
									strategy_id: "strat-v3-1",
									factor_name: "20日动量",
									as_of_date: "2026-10-15",
									rolling_ic_20d: 0.055,
									rolling_ic_60d: 0.048,
									rolling_ic_252d: 0.041,
									icir_60d: 1.32,
									decay_ratio_60d_vs_252d: 1.17,
									sample_count: 252,
									valid_days: 252,
									target_window_days: 252,
									status: "healthy",
									evaluation_status: "healthy",
								},
								{
									strategy_id: "strat-v3-1",
									factor_name: "5日反转",
									as_of_date: "2026-10-15",
									rolling_ic_20d: -0.012,
									rolling_ic_60d: 0.011,
									rolling_ic_252d: 0.025,
									icir_60d: 0.28,
									decay_ratio_60d_vs_252d: 0.44,
									sample_count: 252,
									valid_days: 252,
									target_window_days: 252,
									status: "degrading",
									evaluation_status: "warning",
								},
								{
									strategy_id: "strat-v3-2",
									factor_name: "失效估值",
									as_of_date: "2026-10-15",
									rolling_ic_20d: -0.04,
									rolling_ic_60d: -0.03,
									rolling_ic_252d: 0.02,
									icir_60d: -0.5,
									decay_ratio_60d_vs_252d: -1.5,
									sample_count: 252,
									valid_days: 252,
									target_window_days: 252,
									status: "broken",
									evaluation_status: "decay",
								},
								{
									strategy_id: "strat-v3-2",
									factor_name: "新因子",
									as_of_date: "2026-10-15",
									rolling_ic_20d: null,
									rolling_ic_60d: null,
									rolling_ic_252d: null,
									icir_60d: null,
									decay_ratio_60d_vs_252d: null,
									sample_count: 8,
									valid_days: 8,
									target_window_days: 252,
									status: "insufficient_history",
									evaluation_status: "insufficient_sample",
								},
							],
						},
					});
				}),
			);

			render(<RiskPage initialAccountId="manual-a" />, { wrapper: createWrapper() });
			if (outage) {
				const retry = await screen.findByRole("button", { name: "重试风险总览" });
				expect(screen.getByRole("button", { name: "复制风险试算诊断" })).toBeVisible();
				expect(screen.queryByText(/食品饮料/)).toBeNull();
				fireEvent.click(retry);
			}

			expect(await screen.findByTestId("portfolio-risk-v2-page")).toBeInTheDocument();
			expect(await screen.findByText(/食品饮料/)).toBeInTheDocument();
			expect(reads).toHaveLength(outage ? 2 : 1);
			expect(new Set(reads).size).toBe(1);
			expect(reads[0]).toContain("manual-a");
			expect(screen.getByText(/大盘/)).toBeInTheDocument();
			expect(screen.getByText("20日动量")).toBeInTheDocument();
			expect(screen.getByText("5日反转")).toBeInTheDocument();
			expect(screen.getByText("失效估值")).toBeInTheDocument();
			expect(screen.getByText("新因子")).toBeInTheDocument();
		},
	);

	it("ReviewCockpitPage handles zero-change, discrepancy warning, replay overlays, and PNG canvas export", async () => {
		const createUrlSpy = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:png-mock");
		const revokeUrlSpy = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
		vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
		const fillText = vi.fn();
		vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue({
			fillStyle: "",
			font: "",
			fillRect: vi.fn(),
			fillText,
		} as unknown as CanvasRenderingContext2D);
		vi.spyOn(HTMLCanvasElement.prototype, "toBlob").mockImplementation((cb) => {
			cb(new Blob(["png"], { type: "image/png" }));
		});

		server.use(
			http.get("/api/v1/portfolio/reviews/cockpit", () =>
				HttpResponse.json({
					data: {
						account_id: "manual-a",
						account_kind: "manual",
						start_date: "2026-10-01",
						end_date: "2026-10-15",
						cash_identity: {
							opening_equity: 100_000,
							net_external_inflow: 0,
							net_pnl_after_fees: 0,
							ending_equity: 100_120,
							total_change: 0,
							is_zero_change: true,
							reconciles: false,
							discrepancy: 120,
						},
						comparability: {
							is_comparable: false,
							missing_comparators: ["paper_account_id", "strategy_id"],
							model_basis: "unavailable",
							veto_counterfactual_rule: "fixed_horizon_with_paper_costs",
							veto_evaluated_count: 0,
							veto_total_count: 0,
							veto_coverage_ratio: null,
						},
						alpha_waterfall: null,
						brinson: {
							benchmark_code: "000300.SH",
							benchmark_caliber: "equal_weight_fallback",
							benchmark_fallback_reason: "no_index_weights",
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
						top_contributors: [],
						segment_returns: [],
						plan_deviations: [],
						trade_count: 0,
						r_sample_count: 0,
					},
				}),
			),
		);

		render(
			<ReviewCockpitPage initialAccountId="manual-a" initialStartDate="2026-10-01" initialEndDate="2026-10-15" />,
			{ wrapper: createWrapper() },
		);

		const cashCard = await screen.findByTestId("review-cash-identity");
		expect(cashCard).toHaveTextContent("净变化为 0 元");
		expect(screen.getByTestId("review-cash-discrepancy")).toHaveTextContent("120");

		fireEvent.click(screen.getByTestId("review-export-menu-trigger"));
		fireEvent.click(await screen.findByTestId("review-export-png"));
		expect(fillText).toHaveBeenCalledWith(
			expect.stringContaining("最新账本修订"),
			32,
			expect.any(Number),
			expect.any(Number),
		);
		expect(createUrlSpy).toHaveBeenCalledTimes(1);
		expect(revokeUrlSpy).toHaveBeenCalledTimes(1);

		// Change custom dates and account selector
		fireEvent.change(screen.getByLabelText("复盘开始日期"), { target: { value: "2026-09-01" } });
		fireEvent.change(screen.getByLabelText("复盘结束日期"), { target: { value: "2026-10-20" } });
		fireEvent.change(screen.getByLabelText("复盘账户"), { target: { value: "manual-a" } });
	});

	it("SignalsPage renders sell/hold/suspended/vetoed signals and quick-chart split", async () => {
		server.use(
			http.get("/api/v1/portfolio/signals/today", () =>
				HttpResponse.json({
					data: {
						signal_date: "2026-10-15",
						active_strategy_count: 2,
						veto_count: 1,
						signals: [
							{
								signal_id: "sig-sell",
								strategy_id: "strat-v3-1",
								strategy_name: "轮动策略",
								signal_date: "2026-10-15",
								intended_trade_date: "2026-10-16",
								instrument_id: 1000002,
								ticker: "000001.SZ",
								name: "平安银行",
								industry: "银行",
								direction: "sell",
								rank: 5,
								score: -0.2,
								target_weight: 0,
								paper_current_weight: 0.1,
								manual_current_weight: 0.15,
								weight_delta_vs_manual: -0.15,
								reference_price: 11.2,
								is_suspended: true,
								is_one_word_limit: false,
								has_recent_unlock_30d: false,
								is_vetoed: true,
								veto_reason_code: "pa_fake_breakout",
							},
							{
								signal_id: "sig-hold",
								strategy_id: "strat-v3-1",
								strategy_name: "轮动策略",
								signal_date: "2026-10-15",
								intended_trade_date: "2026-10-16",
								instrument_id: 1000003,
								ticker: "510300.SH",
								name: "沪深300ETF",
								industry: "",
								direction: "hold",
								rank: 2,
								score: 0.5,
								target_weight: 0.2,
								paper_current_weight: 0.2,
								manual_current_weight: 0.2,
								weight_delta_vs_manual: 0,
								reference_price: 4.1,
								is_suspended: false,
								is_one_word_limit: false,
								has_recent_unlock_30d: false,
								is_vetoed: false,
								veto_reason_code: null,
							},
						],
					},
				}),
			),
		);

		render(
			<SignalsPage
				renderQuickChartSplit={({ children }) => <div data-testid="quick-chart-split-wrapper">{children}</div>}
			/>,
			{ wrapper: createWrapper() },
		);

		expect(await screen.findByTestId("quick-chart-split-wrapper")).toBeInTheDocument();
		expect(await screen.findByText("卖出")).toBeInTheDocument();
		expect(screen.getByText("持有")).toBeInTheDocument();
		expect(screen.getByText("停牌")).toBeInTheDocument();
		expect(screen.getByText(/已否决 · /)).toBeInTheDocument();
		expect(screen.getByText("未见排雷标记")).toBeInTheDocument();
		// Hold row disables veto button and exposes explicit buy/sell side selector when opened for fill
		expect(screen.getByTestId("signal-veto-btn-sig-hold")).toBeDisabled();
		fireEvent.click(screen.getByTestId("signal-fill-btn-sig-hold"));
		expect(await screen.findByLabelText("持有调仓方向")).toBeInTheDocument();
	});

	it("regression: SignalsPage reuses draft-bound idempotency_key across retries, ReviewCockpit scales mae/mfe by 100x and gates replay PIT, and PaperAutoFollow preserves 0 bps", async () => {
		const seenKeys: string[] = [];
		let failOnce = true;
		server.use(
			http.get("/api/v1/portfolio/signals/today", () =>
				HttpResponse.json({
					data: {
						signal_date: "2026-10-15",
						active_strategy_count: 1,
						veto_count: 0,
						signals: [
							{
								signal_id: "sig-star",
								strategy_id: "strat-v3-1",
								strategy_name: "科创动量",
								signal_date: "2026-10-15",
								intended_trade_date: "2026-10-16",
								instrument_id: 689009,
								ticker: "689009.SH",
								name: "九号公司",
								industry: "电子",
								direction: "buy",
								rank: 1,
								score: 0.9,
								target_weight: 0.2,
								paper_current_weight: 0,
								manual_current_weight: 0,
								weight_delta_vs_manual: 0.2,
								reference_price: 50,
								is_suspended: false,
								is_one_word_limit: false,
								has_recent_unlock_30d: false,
								is_vetoed: false,
								veto_reason_code: null,
							},
						],
					},
				}),
			),
			http.post("/api/v1/portfolio/accounts/:accountId/events", async ({ request }) => {
				const body = (await request.json()) as { idempotency_key: string };
				seenKeys.push(body.idempotency_key);
				if (failOnce) {
					failOnce = false;
					return HttpResponse.json({ detail: "transient timeout" }, { status: 503 });
				}
				return HttpResponse.json(
					{ data: { account: { account_id: "manual-a" }, event: { event_id: "evt-star" }, status: "created" } },
					{ status: 201 },
				);
			}),
		);

		render(<SignalsPage />, { wrapper: createWrapper() });
		fireEvent.click(await screen.findByTestId("signal-fill-btn-sig-star"));
		const panel = await screen.findByTestId("signal-manual-fill-panel");
		// Row click pre-fills STAR (min 200, step 1) quantity & 1R stop/target
		expect(Number((within(panel).getByLabelText("实盘成交股数") as HTMLInputElement).value)).toBeGreaterThanOrEqual(
			200,
		);
		expect((within(panel).getByLabelText("初始风险 1R") as HTMLInputElement).value).not.toBe("");
		// First submit fails (503), immediate retry MUST reuse the exact same draft-bound idempotency_key
		fireEvent.click(screen.getByTestId("signal-fill-submit"));
		await waitFor(() => expect(seenKeys).toHaveLength(1));
		fireEvent.click(screen.getByTestId("signal-fill-submit"));
		await waitFor(() => expect(seenKeys).toHaveLength(2));
		expect(seenKeys[0]).toBe(seenKeys[1]);

		// PaperAutoFollowCard preserves 0 bps slippage and renders return-to-review banner
		let savedSlippage: number | null = null;
		server.use(
			http.get("/api/v1/portfolio/paper/accounts", () =>
				HttpResponse.json({
					data: {
						accounts: [
							{
								account_id: "paper-1",
								kind: "paper",
								name: "模拟主账户",
								currency: "CNY",
								opened_at: "2026-08-01T00:00:00Z",
							},
						],
					},
				}),
			),
			http.put("/api/v1/portfolio/paper/accounts/:accountId/auto-follow", async ({ request }) => {
				const body = (await request.json()) as {
					strategy_id: string;
					auto_follow: boolean;
					price_mode: "next_open" | "next_vwap";
					slippage_bps: number;
				};
				savedSlippage = body.slippage_bps;
				return HttpResponse.json({
					data: {
						account_id: "paper-1",
						strategy_id: body.strategy_id,
						auto_follow: body.auto_follow,
						price_mode: body.price_mode,
						slippage_bps: body.slippage_bps,
						updated_at: "2026-10-15T15:30:00Z",
					},
				});
			}),
		);
		render(
			<UnifiedAccountsPage
				activeTab="paper"
				initialAccountId="paper-1"
				returnToReview={{
					accountId: "manual-a",
					accountKind: "manual",
					startDate: "2026-10-01",
					endDate: "2026-10-15",
				}}
				strategyOptions={[{ strategyId: "strat-v3-1", name: "趋势轮动 v3" }]}
			/>,
			{ wrapper: createWrapper() },
		);
		expect(await screen.findByTestId("accounts-return-to-review-banner")).toBeInTheDocument();
		fireEvent.change(screen.getByLabelText("绑定策略"), { target: { value: "strat-v3-1" } });
		fireEvent.change(screen.getByLabelText("自动跟跑滑点"), { target: { value: "0" } });
		fireEvent.click(screen.getByRole("button", { name: "保存绑定" }));
		await waitFor(() => expect(savedSlippage).toBe(0));

		// ReviewCockpitPage scales fractional mae_rate (-0.012 -> −1.20%) & mfe_rate (0.031 -> +3.10%) and defaults replay overlays OFF
		server.use(
			http.get("/api/v1/portfolio/reviews/trades", () =>
				HttpResponse.json({
					data: {
						account_id: "manual-a",
						start_date: "2026-10-01",
						end_date: "2026-10-15",
						trades: [
							{
								trade_id: "trd-scale-1",
								instrument_id: 1000001,
								ticker: "600519.SH",
								name: "贵州茅台",
								entry_date: "2026-10-08",
								exit_date: "2026-10-14",
								entry_price: 1500,
								exit_price: 1532,
								quantity: 100,
								is_closed: true,
								net_pnl: 3200,
								return_rate: 0.0213,
								mae_rate: -0.05,
								mae_price: 1425,
								mae_r: -0.9,
								mfe_rate: 0.2,
								mfe_price: 1800,
								mfe_r: 2.3,
								planned_stop: 1480,
								planned_target: 1560,
								risk_1r: 2000,
								realized_r: 1.6,
								signal_id: "sig-20261015-600519",
								tags: ["PA_BOS_Retest"],
								attachment_refs: [],
							},
						],
						overlays_by_instrument: [
							{
								instrument_id: 1000001,
								bars: [
									{ trade_date: "2026-10-08", open: 1500, high: 1510, low: 1495, close: 1505, volume: 1000 },
									{ trade_date: "2026-10-09", open: 1505, high: 1520, low: 1425, close: 1515, volume: 1200 },
									{ trade_date: "2026-10-14", open: 1520, high: 1800, low: 1515, close: 1532, volume: 1400 },
								],
								swing_points: [],
								fvg_zones: [],
								relative_volume: [],
							},
						],
					},
				}),
			),
		);
		render(
			<ReviewCockpitPage initialAccountId="manual-a" initialStartDate="2026-10-01" initialEndDate="2026-10-15" />,
			{ wrapper: createWrapper() },
		);
		const replay = await screen.findByTestId("review-replay-btn-trd-scale-1");
		expect(replay.closest("tr")).toHaveTextContent("MAE −5.00%");
		expect(replay.closest("tr")).toHaveTextContent("MFE +20.00%");
		fireEvent.click(screen.getByTestId("review-replay-btn-trd-scale-1"));
		const drawer = await screen.findByTestId("review-trade-replay-drawer");
		expect(within(drawer).getByLabelText("Swing H/L")).not.toBeChecked();
		expect(within(drawer).getByLabelText("ICT FVG")).not.toBeChecked();
		expect(within(drawer).getByLabelText("相对量 RVOL")).not.toBeChecked();
		expect(within(drawer).getByLabelText("主力资金流")).not.toBeChecked();
		fireEvent.click(within(drawer).getByTestId("review-bar-replay-toggle"));
		expect(within(drawer).getByTestId("review-replay-header-metrics")).toHaveTextContent("未来离场与终态 R 已隐匿");
	});
});

describe("账户目录未知与确认为空", () => {
	const fail = () => HttpResponse.json({ detail: "ledger-secret" }, { status: 503 });
	const empty = () => HttpResponse.json({ data: { accounts: [] } });
	it("不因实盘目录失败自动打开另一个账户或引导新建", async () => {
		server.use(
			http.get("/api/v1/portfolio/accounts", fail),
			http.get("/api/v1/portfolio/paper/accounts", () =>
				HttpResponse.json({
					data: {
						accounts: [
							{
								account_id: "paper-1",
								kind: "paper",
								name: "模拟主账户",
								currency: "CNY",
								opened_at: "2026-08-01T00:00:00Z",
							},
						],
					},
				}),
			),
		);
		render(<UnifiedAccountsPage />, { wrapper: createWrapper() });
		expect(await screen.findByText(/实盘目录暂不可用/)).toBeInTheDocument();
		expect(screen.getByRole("tabpanel", { name: "manual 账户面板" })).toBeInTheDocument();
		expect(screen.queryByText(/已建 0|还没有 MANUAL/)).toBeNull();
		expect(screen.queryByTestId("paper-auto-follow-panel")).toBeNull();
		expect(screen.getByRole("button", { name: "创建 MANUAL 账户并入账" })).toBeDisabled();
		expect(screen.getByTestId("toggle-day0-onboarding-wizard")).toBeDisabled();
		expect(screen.queryByText(/ledger-secret/)).toBeNull();
	});
	it("刷新失败保留已有输入，恢复空目录只重读并允许继续创建", async () => {
		let down = false;
		let manualReads = 0;
		let paperReads = 0;
		const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
		server.use(
			http.get("/api/v1/portfolio/accounts", () => {
				manualReads++;
				return down ? fail() : empty();
			}),
			http.get("/api/v1/portfolio/paper/accounts", () => {
				paperReads++;
				return empty();
			}),
		);
		render(<UnifiedAccountsPage activeTab="manual" />, { wrapper: createWrapper(client) });
		await screen.findByText(/还没有 MANUAL/);
		const name = screen.getByLabelText("账户名称");
		fireEvent.change(name, { target: { value: "临时输入" } });
		const before = paperReads;
		down = true;
		await act(() => client.invalidateQueries({ queryKey: manualAccountsQueryOptions().queryKey }));
		const retry = await screen.findByRole("button", { name: "重试读取实盘目录" });
		expect(screen.queryByText(/已建 0|还没有 MANUAL/)).toBeNull();
		expect(screen.getByRole("button", { name: "创建 MANUAL 账户并入账" })).toBeDisabled();
		const total = manualReads;
		down = false;
		fireEvent.click(retry);
		expect(await screen.findByText(/还没有 MANUAL/)).toBeInTheDocument();
		expect(name).toHaveValue("临时输入");
		expect(screen.getByRole("button", { name: "创建 MANUAL 账户并入账" })).toBeEnabled();
		expect(manualReads).toBe(total + 1);
		expect(paperReads).toBe(before);
	});
	it("模拟目录失败时既不报零户也不能新建会话", async () => {
		server.use(http.get("/api/v1/portfolio/accounts", empty), http.get("/api/v1/portfolio/paper/accounts", fail));
		render(<UnifiedAccountsPage activeTab="paper" />, { wrapper: createWrapper() });
		expect(await screen.findByText(/模拟目录暂不可用/)).toBeInTheDocument();
		expect(screen.queryByText(/已建 0|ledger-secret/)).toBeNull();
		fireEvent.change(await screen.findByLabelText("Paper 账户名称"), { target: { value: "明日模拟" } });
		expect(screen.getByRole("button", { name: "创建 PAPER 账户并启动会话" })).toBeDisabled();
	});
	it("比较表任一目录不可用时隐藏总户数", async () => {
		server.use(http.get("/api/v1/portfolio/accounts", empty), http.get("/api/v1/portfolio/paper/accounts", fail));
		render(<UnifiedAccountsPage activeTab="model" />, { wrapper: createWrapper() });
		expect(await screen.findByText(/模拟目录暂不可用/)).toBeInTheDocument();
		expect(screen.queryByText("0 账户")).toBeNull();
	});
});
