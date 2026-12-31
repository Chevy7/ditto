import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { LotDiscretizationStrip } from "@/components/data";
import { bookSignalPlanLeg, confirmSignalPlanLeg, upsertSignalPlan } from "@/entities/account";
import { useQueryClockStore } from "@/features/shell";
import { server } from "@/test/setup-msw";
import { adaptLotDiagnosticsToViewModel } from "../../api/signals";
import { isAuctionAnomaly } from "../model/signals-view-model";
import { SignalsPage } from "./signals-page";

function createWrapper(client = new QueryClient({ defaultOptions: { queries: { retry: false } } })) {
	return ({ children }: { children: ReactNode }) => (
		<QueryClientProvider client={client}>{children}</QueryClientProvider>
	);
}

const SAMPLE_SIGNAL_ROW = {
	signal_id: "sig-preopen-1",
	strategy_id: "strat-v3-1",
	strategy_name: "核心动量 v3",
	signal_date: "2026-10-15",
	intended_trade_date: "2026-10-15",
	instrument_id: 1000001,
	ticker: "600519.SH",
	name: "贵州茅台",
	industry: "食品饮料",
	direction: "buy" as const,
	rank: 1,
	score: 0.95,
	target_weight: 0.2,
	paper_current_weight: 0,
	manual_current_weight: 0,
	weight_delta_vs_manual: 0.2,
	reference_price: 1500.0,
	is_suspended: false,
	is_one_word_limit: false,
	has_recent_unlock_30d: false,
	is_vetoed: false,
	veto_reason_code: null,
};

afterEach(() => {
	vi.restoreAllMocks();
	server.resetHandlers();
	useQueryClockStore.getState().reset();
});

describe("LotDiscretizationStrip & mapper", () => {
	it("maps DTO fields and renders healthy vs warning (> 15% L1) states", () => {
		const warnVm = adaptLotDiagnosticsToViewModel({
			account_nav_cny: 100_000,
			max_single_weight: 0.25,
			target_count: 5,
			realized_count: 2,
			excluded_over_cap_count: 2,
			truncated_to_zero_count: 3,
			target_weight_sum: 1.0,
			realized_weight_sum: 0.4,
			l1_truncation_error_rate: 0.6,
			idle_cash_drag_rate: 0.6,
			is_adjustment_recommended: true,
			recommended_max_positions: 3,
			recommended_etf_tickers: ["510300.SH", "510500.SH"],
			advice_summary: "当前净值 ¥100,000 下 L1 截断误差 60.0% > 15%，建议缩减至 3 只或替换 ETF。",
			items: [],
		});

		const { rerender } = render(<LotDiscretizationStrip diagnostics={warnVm} testId="lot-strip" />);
		expect(screen.getByTestId("lot-strip")).toBeInTheDocument();
		expect(screen.getByTestId("lot-strip-excluded")).toHaveTextContent("2");
		expect(screen.getByTestId("lot-strip-l1")).toHaveTextContent("60.0%");
		expect(screen.getByTestId("lot-strip-drag")).toHaveTextContent("60.0%");
		expect(screen.getByTestId("lot-strip-status")).toHaveTextContent("> 15%");
		expect(screen.getByTestId("lot-strip-advice")).toHaveTextContent("建议缩减至 3 只");

		rerender(
			<LotDiscretizationStrip
				diagnostics={{
					...warnVm,
					excludedOverCapCount: 0,
					l1TruncationErrorRate: 0.03,
					idleCashDragRate: 0.04,
					isAdjustmentRecommended: false,
					adviceSummary: null,
				}}
				testId="lot-strip"
			/>,
		);
		expect(screen.getByTestId("lot-strip-status")).toHaveTextContent("仅核对整手容量，现金与风险另验");
		expect(screen.queryByTestId("lot-strip-advice")).toBeNull();

		rerender(<LotDiscretizationStrip diagnostics={{ ...warnVm, targetCount: 0 }} testId="lot-strip" />);
		expect(screen.queryByTestId("lot-strip")).toBeNull();
	});
});

describe("SignalsPage 09:20 pre-open diff & lot discretization diagnostics", () => {
	async function savedSell(direction: "hold" | "sell", stopPrice: number | null) {
		const signal = { ...SAMPLE_SIGNAL_ROW, direction, reference_price: 106.9 };
		useQueryClockStore.getState().setLiveBoundary(signal.signal_date, "POST_CLOSE");
		const plan = await upsertSignalPlan({
			account_id: "manual-a",
			signal_id: signal.signal_id,
			signal_date: signal.signal_date,
			basis_close_date: "2026-10-14",
			earliest_executable_date: signal.signal_date,
			instrument_id: signal.instrument_id,
			side: "sell",
			planned_shares: 700,
			plan_price: 106.9,
			stop_price: stopPrice,
		});
		const checks: unknown[] = [];
		const depth: unknown[] = [];
		server.use(
			http.get("/api/v1/portfolio/signals/today", () =>
				HttpResponse.json({
					data: { signals: [signal], signal_date: signal.signal_date, active_strategy_count: 1, veto_count: 0 },
				}),
			),
			http.post("/api/v1/portfolio/signals/pre-open-check", async ({ request }) => {
				checks.push(await request.clone().json());
			}),
			http.post("/api/v1/markets/live/microstructure", async ({ request }) => {
				depth.push(await request.clone().json());
			}),
		);
		return { checks, depth, plan };
	}

	it("keeps pre-open checks and live depth tied to the saved sell when editing the independent calculator", async () => {
		vi.spyOn(Date, "now").mockReturnValue(Date.parse("2026-10-15T09:21:00+08:00"));
		const { checks, depth } = await savedSell("sell", 106.89);
		render(<SignalsPage />, { wrapper: createWrapper() });
		fireEvent.click(await screen.findByText("展开 1R 头寸试算器"));
		expect(screen.getByText(/独立买入试算/)).toBeVisible();
		fireEvent.click(await screen.findByRole("button", { name: /竞价与盘口五档/ }));
		const ladder = await screen.findByTestId("order-book-depth-ladder");
		const expectedDepth = {
			side_by_id: { "1000001": "sell" },
			planned_order_cny_by_id: { "1000001": 74_830 },
		};
		expect(depth.at(-1)).toMatchObject(expectedDepth);
		const check = screen.getByTestId("signals-pre-open-check-btn");
		const verify = async (count: number) => {
			const before = depth.length;
			fireEvent.click(check);
			await waitFor(() => expect(checks).toHaveLength(count));
			await waitFor(() => expect(check).toBeEnabled());
			expect(checks.at(-1)).toMatchObject({
				items: [{ instrument_id: 1000001, side: "sell", planned_order_cny: 74_830, stop_loss_price: 106.89 }],
			});
			expect(depth.length).toBeGreaterThan(before);
			expect(depth.at(-1)).toMatchObject(expectedDepth);
			expect(ladder).toHaveTextContent("买5深度");
			expect(ladder).toHaveTextContent("订单占比 3.1%");
			expect(ladder).toHaveTextContent("下单金额 ¥7.5万");
			expect(ladder).not.toHaveTextContent("1R");
		};
		await verify(1);
		fireEvent.change(screen.getByLabelText("计划入场价"), { target: { value: "80" } });
		fireEvent.change(screen.getByLabelText("结构止损价"), { target: { value: "79" } });
		expect(screen.getByLabelText("结构止损价")).toHaveValue(79);
		await verify(2);
	});

	it("checks only the executable remainder with no invented stop and drops the prior ratio when stopped", async () => {
		vi.spyOn(Date, "now").mockReturnValue(Date.parse("2026-10-15T16:00:00+08:00"));
		const { checks, depth, plan } = await savedSell("hold", null);
		await confirmSignalPlanLeg(plan.plan_id, { shares: 300, price: 105, executed_at: "10:15:00" });
		const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
		render(<SignalsPage />, { wrapper: createWrapper(client) });
		await screen.findByText("核对原计划");
		const check = screen.getByTestId("signals-pre-open-check-btn");
		fireEvent.click(check);
		fireEvent.click(await screen.findByRole("button", { name: /竞价与盘口五档/ }));
		const ladder = await screen.findByTestId("order-book-depth-ladder");
		expect(checks[0]).toHaveProperty("items", [{ instrument_id: 1000001, side: "sell", planned_order_cny: 42_760 }]);
		expect(depth[0]).toMatchObject({
			side_by_id: { "1000001": "sell" },
			planned_order_cny_by_id: { "1000001": 42_760 },
		});
		expect(ladder).toHaveTextContent("订单占比 1.8%");

		const { plan: booked } = await bookSignalPlanLeg(plan.plan_id);
		const stopped = {
			...booked,
			plan_version: booked.plan_version + 1,
			stopped_remaining_shares: 400,
			stopped_remaining_reason: "收盘停止余量",
			stopped_at: "2026-10-15T16:00:00+08:00",
			progress: { ...booked.progress, stopped_remaining_shares: 400, actionable_remaining_shares: 0 },
		};
		server.use(
			http.get("/api/v1/portfolio/signal-plans", () =>
				HttpResponse.json({ data: { plans: [stopped], ledger_hash: "account-ledger:sha256:189c7d3e5f284f55" } }),
			),
		);
		await act(() => client.refetchQueries({ type: "active" }));
		await waitFor(() => expect(screen.queryByTestId("order-book-depth-ladder")).toBeNull());
		fireEvent.click(check);
		await waitFor(() => expect(depth).toHaveLength(2));
		expect(checks[1]).toHaveProperty("items", [{ instrument_id: 1000001, side: "sell" }]);
		expect(depth[1]).not.toHaveProperty("planned_order_cny_by_id");
		const updated = await screen.findByTestId("order-book-depth-ladder");
		expect(updated).not.toHaveTextContent("下单金额");
		expect(updated).not.toHaveTextContent("订单占比");
	});

	it("shows fail-closed amber Wave 4 pending badge and lot discretization warning strip", async () => {
		useQueryClockStore.getState().setLiveBoundary("2026-10-15", "POST_CLOSE");
		const capturedPreOpenBodies: Array<{
			readonly as_of_date?: string;
			readonly strategy_id?: string | null;
			readonly items?: ReadonlyArray<{ readonly stop_loss_price?: number | null }>;
		}> = [];
		const capturedLotBodies: Array<{
			readonly phase?: string;
			readonly items?: ReadonlyArray<Record<string, unknown>>;
		}> = [];

		server.use(
			http.get("/api/v1/portfolio/signals/today", () =>
				HttpResponse.json({
					data: {
						signal_date: "2026-10-15",
						active_strategy_count: 1,
						veto_count: 0,
						signals: [SAMPLE_SIGNAL_ROW],
					},
				}),
			),
			http.post("/api/v1/portfolio/signals/lot-diagnostics", async ({ request }) => {
				capturedLotBodies.push(
					(await request.json()) as {
						readonly phase?: string;
						readonly items?: ReadonlyArray<Record<string, unknown>>;
					},
				);
				return HttpResponse.json({
					data: {
						account_nav_cny: 100_000,
						max_single_weight: 0.25,
						target_count: 1,
						realized_count: 0,
						excluded_over_cap_count: 1,
						truncated_to_zero_count: 1,
						target_weight_sum: 0.2,
						realized_weight_sum: 0,
						l1_truncation_error_rate: 0.2,
						idle_cash_drag_rate: 0.2,
						is_adjustment_recommended: true,
						recommended_max_positions: 2,
						recommended_etf_tickers: ["510300.SH"],
						advice_summary: "1手贵州茅台需 ¥150,000 超出 25% 单票上限，建议改配宽基 ETF。",
						items: [],
					},
				});
			}),
			http.post("/api/v1/portfolio/signals/pre-open-check", async ({ request }) => {
				capturedPreOpenBodies.push(
					(await request.json()) as {
						readonly as_of_date?: string;
						readonly strategy_id?: string | null;
						readonly items?: ReadonlyArray<{ readonly stop_loss_price?: number | null }>;
					},
				);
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
						wave4_pending_datasets: ["fin_earnings_events", "corp_insider_trade_events"],
						signal_package_date: "2026-10-14",
						signal_package_lake_generation_id: 10,
						current_lake_generation_id: 11,
						cross_market_overnight_alerts: [],
						items: [
							{
								instrument_id: 1000001,
								ticker: "600519.SH",
								side: "buy",
								verdict: "executable",
								pre_close: 1500,
								auction_price: 1505,
								gap_rate: 0.0033,
								gap_atr: 0.12,
								atr_20: 40,
								auction_volume_shares: 50000,
								adv_20_shares: 1000000,
								auction_vol_ratio: 0.05,
								auction_trend_0920_0925: "rising",
								auction_price_change_0920_0925_rate: 0.002,
								auction_unmatched_bias: "buy_imbalance",
								bid_depth_5_cny: 3_000_000,
								ask_depth_5_cny: 3_000_000,
								same_side_depth_5_cny: 3_000_000,
								planned_order_cny: 50_000,
								order_to_depth_ratio: 0.016,
								spread_bps: 2.0,
								is_suspended: false,
								is_st: false,
								is_one_word_limit: false,
								is_limit_up_blocked: false,
								is_limit_down_blocked: false,
								has_near_up_limit_warning: false,
								etf_nav_premium_rate: null,
								has_etf_nav_premium_warning: false,
								has_gap_below_stop_loss_warning: false,
								overnight_minefields: [],
								reasons: [],
							},
						],
					},
				});
			}),
		);

		render(<SignalsPage />, { wrapper: createWrapper() });

		expect(await screen.findByTestId("portfolio-signals-page")).toBeInTheDocument();
		expect(screen.queryByTestId("signals-lot-diagnostics-strip")).not.toBeInTheDocument();
		fireEvent.click(screen.getByRole("button", { name: "批量" }));
		const lotStrip = await screen.findByTestId("signals-lot-diagnostics-strip");
		expect(lotStrip).toHaveTextContent("20.0%");
		expect(screen.getByTestId("signals-lot-diagnostics-strip-advice")).toHaveTextContent("宽基 ETF");
		// Verify strict LotBasketItemRequest schema (no forbidden ticker/name/reference_price keys)
		await waitFor(() => expect(capturedLotBodies.length).toBeGreaterThan(0));
		const lotItemKeys = Object.keys(capturedLotBodies[0]?.items?.[0] ?? {}).sort();
		expect(lotItemKeys).toEqual(["instrument_id", "price", "target_weight"]);
		expect(capturedLotBodies[0]?.phase).toBe("POST_CLOSE");

		const preOpenBtn = screen.getByTestId("signals-pre-open-check-btn");
		fireEvent.click(preOpenBtn);

		const pendingBadge = await screen.findByTestId("signals-wave4-pending-badge");
		expect(pendingBadge).toHaveTextContent("隔夜公告补拉中（未知）");
		expect(pendingBadge).toHaveTextContent("fin_earnings_events");
		expect(screen.queryByTestId("signals-wave4-ready-badge")).toBeNull();
		await waitFor(() => expect(capturedPreOpenBodies.length).toBeGreaterThan(0));
		const captured = capturedPreOpenBodies[0];
		expect(captured?.strategy_id).toBe("strat-v3-1");
		expect(captured?.as_of_date).not.toBe("2026-10-15"); // Uses live CST today, not stale D-1 signalDate
		const postedItems = captured?.items ?? [];
		expect(Number(postedItems[0]?.stop_loss_price)).toBeGreaterThan(0);
	});

	it("renders Wave 4 ready warnings, overnight minefield badges, and cross-market alerts", async () => {
		useQueryClockStore.getState().setLiveBoundary("2026-10-15", "POST_CLOSE");

		const precheckItem = {
			instrument_id: 1000001,
			ticker: "600519.SH",
			name: "贵州茅台",
			side: "buy" as const,
			verdict: "chase_warning" as const,
			pre_close: 1500,
			auction_price: 1646,
			gap_rate: 0.097,
			gap_atr: 2.1,
			atr_20: 40,
			auction_volume_shares: 50000,
			adv_20_shares: 1000000,
			auction_vol_ratio: 0.05,
			auction_trend_0920_0925: "rising" as const,
			auction_price_change_0920_0925_rate: 0.005,
			auction_unmatched_bias: "buy_imbalance" as const,
			bid_depth_5_cny: 3_000_000,
			ask_depth_5_cny: 3_000_000,
			same_side_depth_5_cny: 3_000_000,
			planned_order_cny: 50_000,
			order_to_depth_ratio: 0.016,
			spread_bps: 2.0,
			is_suspended: false,
			is_st: false,
			is_one_word_limit: false,
			is_limit_up_blocked: false,
			is_limit_down_blocked: false,
			has_near_up_limit_warning: true,
			etf_nav_premium_rate: 0.024,
			has_etf_nav_premium_warning: true,
			has_gap_below_stop_loss_warning: true,
			overnight_minefields: [
				{
					instrument_id: 1000001,
					category: "earnings_warning" as const,
					dataset_key: "fin_earnings_events",
					available_date: "2026-10-15",
					summary: "隔夜业绩预亏公告",
				},
				{
					instrument_id: 1000001,
					category: "insider_reduction" as const,
					dataset_key: "corp_insider_trade_events",
					available_date: "2026-10-15",
					summary: "隔夜股东减持公告",
				},
				{
					instrument_id: 1000001,
					category: "share_unlock" as const,
					dataset_key: "corp_share_unlock_events",
					available_date: "2026-10-15",
					summary: "近30日限售解禁",
				},
			],
			reasons: ["集合竞价逼近涨停"],
		};

		expect(isAuctionAnomaly(SAMPLE_SIGNAL_ROW, precheckItem)).toBe(true);

		server.use(
			http.get("/api/v1/portfolio/signals/today", () =>
				HttpResponse.json({
					data: {
						signal_date: "2026-10-15",
						active_strategy_count: 1,
						veto_count: 0,
						signals: [SAMPLE_SIGNAL_ROW],
					},
				}),
			),
			http.post("/api/v1/portfolio/signals/pre-open-check", () =>
				HttpResponse.json({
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
						wave4_ready_datasets: ["fin_earnings_events", "corp_insider_trade_events", "etf_nav_daily"],
						wave4_pending_datasets: [],
						signal_package_date: "2026-10-14",
						signal_package_lake_generation_id: 10,
						current_lake_generation_id: 11,
						cross_market_overnight_alerts: [
							{
								dataset_key: "idx_global_bar_daily",
								instrument_id: 9001,
								ticker: "NDX.GI",
								name: "纳斯达克100",
								trade_date: "2026-10-14",
								available_date: "2026-10-15",
								change_rate: -0.028,
								summary: "纳斯达克100 隔夜 -2.8%",
							},
						],
						items: [precheckItem],
					},
				}),
			),
		);

		render(<SignalsPage />, { wrapper: createWrapper() });

		await screen.findByTestId("signal-open-chart-1000001");
		const preOpenBtn = screen.getByTestId("signals-pre-open-check-btn");
		await waitFor(() => expect(preOpenBtn).not.toBeDisabled());
		fireEvent.click(preOpenBtn);

		expect(await screen.findByTestId("signals-wave4-ready-badge")).toHaveTextContent("3 表");
		expect(screen.getByTestId("signals-cross-market-alerts")).toHaveTextContent("纳斯达克100 隔夜 -2.8%");
		expect(screen.getByTestId("signal-near-up-limit-1000001")).toBeInTheDocument();
		expect(screen.getByTestId("signal-etf-premium-1000001")).toHaveTextContent("2.4%");
		expect(screen.getByTestId("signal-gap-stop-1000001")).toBeInTheDocument();
		expect(screen.getByTestId("signal-overnight-mf-1000001-earnings_warning")).toHaveTextContent("隔夜业绩预警");
		expect(screen.getByTestId("signal-overnight-mf-1000001-insider_reduction")).toHaveTextContent("隔夜减持披露");
		expect(screen.getByTestId("signal-overnight-mf-1000001-share_unlock")).toHaveTextContent("隔夜解禁披露");
	});
});
