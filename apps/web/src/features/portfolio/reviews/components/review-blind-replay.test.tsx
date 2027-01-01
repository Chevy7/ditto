import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useBlindReplayCanvasStore, useQueryClockStore, WorkspaceShell } from "@/features/shell";
import { attachGlobalShortcuts } from "@/lib/keyboard-registry";
import { getStatusHint } from "@/lib/status-hint-bus";
import { server } from "@/test/setup-msw";
import { manualAccountsQueryOptions } from "../../accounts/queries/accounts-queries";
import * as replayApi from "../../api/blind-replay";
import type { TradeIntradayTcaResponse, TradeReplayMetricsResponse } from "../../api/review-cockpit";
import { selectReplayTrade } from "../model/review-view-model";
import { ReviewCockpitPage } from "./review-cockpit-page";

vi.mock("@/components/chart", async (importOriginal) => ({
	...(await importOriginal<typeof import("@/components/chart")>()),
	ChartCockpit: () => <section aria-label="回放图表" />,
}));

vi.mock("@tanstack/react-router", async () => {
	const actual = await vi.importActual<typeof import("@tanstack/react-router")>("@tanstack/react-router");
	return {
		...actual,
		useLocation: () => ({ pathname: "/portfolio/review" }),
		useMatches: () => [],
		useRouter: () => ({ routesById: {} }),
		Link: ({ children, to, ...props }: { children?: ReactNode; to: string; [key: string]: unknown }) => (
			<a href={to} {...props}>
				{children}
			</a>
		),
	};
});

const replayTrade: TradeReplayMetricsResponse = {
	trade_id: "trd-1",
	instrument_id: 1000001,
	ticker: "600519.SH",
	name: "贵州茅台",
	entry_date: "2026-10-08",
	entry_price: 1500,
	quantity: 100,
	return_rate: 0,
	net_pnl: 0,
	signal_id: null,
	realized_r: null,
	mae_price: null,
	mfe_price: null,
	planned_stop: null,
	planned_target: null,
	risk_1r: null,
	mae_r: null,
	mfe_r: null,
	mae_rate: null,
	mfe_rate: null,
	exit_price: 1532,
	is_closed: false,
	exit_date: null,
	mtm_valuation_complete: true,
	tags: [],
	attachment_refs: [],
	note: "",
};

function renderWithQuery(ui: ReactNode) {
	const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
	return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

describe("Stage N3C Review Single-Stop Keyboard Waterfall, Tags<->TCA Link & Full-Canvas Anti-Peeking Blind Replay", () => {
	beforeEach(() => {
		useQueryClockStore.getState().reset();
		useBlindReplayCanvasStore.getState().reset();
	});

	it("navigates 8-step waterfall via single-stop slider synced with right evidence rail and restores focus on Esc from trade replay", async () => {
		const user = userEvent.setup();
		useQueryClockStore.getState().setLiveBoundary("2026-10-20", "POST_CLOSE");
		useQueryClockStore.getState().enterHistorical("2026-10-15", "POST_CLOSE");

		renderWithQuery(
			<ReviewCockpitPage initialAccountId="manual-a" initialStartDate="2026-10-01" initialEndDate="2026-10-15" />,
		);

		// Historical independent banner appears in historical mode
		expect(screen.getByTestId("historical-independent-banner")).toHaveTextContent("独立时段 · 账本与计划只读");

		const slider = await screen.findByTestId("execution-alpha-waterfall-kbd-track");
		expect(slider).toHaveAttribute("role", "slider");
		expect(slider).toHaveAttribute("tabindex", "0");

		act(() => slider.focus());
		expect(getStatusHint()).toContain("步进");
		const blind = screen.getByRole("button", { name: "独立样本盲测" });
		await waitFor(() => expect(blind).toBeEnabled());
		act(() => blind.focus());
		expect(blind).toHaveFocus();
		expect(getStatusHint()).toBeNull();
		act(() => slider.focus());
		// Step through waterfall steps via ArrowRight until reaching timing leg (which has linked trades)
		fireEvent.keyDown(slider, { key: "ArrowRight" }); // friction
		fireEvent.keyDown(slider, { key: "ArrowRight" }); // paper
		fireEvent.keyDown(slider, { key: "ArrowRight" }); // timing

		const evidenceRail = screen.getByTestId("review-waterfall-evidence-rail");
		expect(evidenceRail).toBeInTheDocument();

		await user.tab();
		expect(document.activeElement).toHaveTextContent(/\d+ 股 · 买价 ¥\d+.*回放/);
		expect(document.activeElement).toHaveAttribute("data-testid", "waterfall-evidence-case-trd-1");
		expect(getStatusHint()).toContain("回放成交");
		expect(evidenceRail).toHaveTextContent("买价 ¥1500");
		expect(evidenceRail).toHaveTextContent("卖价 ¥1532");
		await user.tab({ shift: true });
		expect(slider).toHaveFocus();
		await user.keyboard("{ArrowRight}");
		expect(slider).toHaveAttribute("aria-valuenow", "4");
		expect(evidenceRail).toHaveTextContent("+0.40 个百分点");
		expect(evidenceRail).toHaveTextContent("等待公告落地");
		expect(evidenceRail).not.toHaveTextContent("无关记录");
		expect(evidenceRail.querySelector('[data-testid^="waterfall-evidence-case-"]')).toBeNull();
		await user.tab();
		expect(document.activeElement).toHaveTextContent("贵州茅台");
		expect(document.activeElement).toHaveTextContent("等待公告落地");
		expect(getStatusHint()).toContain("展开否决依据");
		expect(getStatusHint()).not.toContain("回放");
		await user.keyboard("{Enter}");
		expect(screen.getByLabelText("逐笔否决测算")).toHaveTextContent("回避阻力位假突破");
		expect(evidenceRail).toHaveTextContent("sig-1");
		await user.keyboard("{Escape}");
		expect(slider).toHaveFocus();
		expect(slider).toHaveAttribute("aria-valuenow", "4");
		expect(screen.queryByLabelText("逐笔否决测算")).toBeNull();
		expect(evidenceRail).not.toHaveTextContent("sig-1");
		await user.keyboard("{ArrowLeft}");
		await user.tab();
		const caseLink = screen.getByTestId("waterfall-evidence-case-trd-1");
		expect(caseLink).toHaveFocus();
		await user.keyboard("{Enter}");
		const drawer = await screen.findByTestId("review-trade-replay-drawer");
		await waitFor(() => expect(drawer).toHaveFocus());
		expect(getStatusHint()).toBeNull();
		await user.keyboard("{Escape}");
		expect(drawer).not.toBeInTheDocument();
		expect(caseLink).toHaveFocus();
		expect(getStatusHint()).toContain("个案中 Esc");
		await user.keyboard("{Escape}");
		expect(slider).toHaveFocus();
		expect(slider).toHaveAttribute("aria-valuenow", "3");
	});

	it("第六步清除筛选后，↓ 定位同股逐笔行，回放和原柱各用一次 Esc", async () => {
		const user = userEvent.setup();
		const range = { account_id: "manual-a", start_date: "2026-10-01", end_date: "2026-10-15" };
		const trades = [{ ...replayTrade, trade_id: "second", quantity: 300 }, replayTrade];
		server.use(
			http.get("/api/v1/portfolio/reviews/trades", () =>
				HttpResponse.json({ data: { ...range, trades, overlays_by_instrument: [] } }),
			),
		);
		renderWithQuery(
			<ReviewCockpitPage
				initialAccountId={range.account_id}
				initialStartDate={range.start_date}
				initialEndDate={range.end_date}
			/>,
		);
		const slider = await screen.findByTestId("execution-alpha-waterfall-kbd-track");
		act(() => slider.focus());
		for (let i = 0; i < 5; i++) fireEvent.keyDown(slider, { key: "ArrowRight" });
		const item = await screen.findByTestId("waterfall-evidence-case-trd-1");
		const section = screen.getByRole("region", { name: "周期逐笔交易复盘表" });
		fireEvent.click(within(section).getByRole("button", { name: /清除/ }));
		act(() => slider.focus());
		await user.tab();
		expect(item).toHaveFocus();
		expect(item).toHaveAttribute("aria-keyshortcuts", "ArrowUp ArrowDown");
		expect(screen.getByTestId("review-waterfall-evidence-rail")).toHaveTextContent("↓ 逐笔定位");
		expect(getStatusHint()).toContain("↑↓ 切换个案 / 定位逐笔表");
		expect(fireEvent.keyDown(item, { key: "ArrowDown", isComposing: true })).toBe(true);
		expect(fireEvent.keyDown(item, { key: "ArrowDown", altKey: true })).toBe(true);
		expect(item).toHaveFocus();
		const second = screen.getByTestId("review-replay-btn-trd-1").closest("tr");
		const first = screen.getByTestId("review-replay-btn-second").closest("tr");
		if (!first) throw new Error("第一笔回放按钮缺少对应的逐笔行");
		await user.keyboard("{ArrowDown}");
		await waitFor(() => expect(second).toHaveFocus());
		expect(second).toHaveAttribute("tabindex", "0");
		await user.keyboard("{ArrowUp}");
		await waitFor(() => expect(first).toHaveFocus());
		await user.keyboard("{Enter}");
		const replay = await screen.findByTestId("review-trade-replay-drawer");
		await waitFor(() => expect(replay).toHaveFocus());
		expect(replay).toHaveAttribute("data-trade-id", "second");
		await user.keyboard("{Escape}");
		expect(first).toHaveFocus();
		const back = vi.fn(() => true);
		const detach = attachGlobalShortcuts({ priority: "fallback", onEscape: back });
		try {
			fireEvent.keyDown(first, { key: "Escape", repeat: true });
			fireEvent.keyDown(first, { key: "Escape", isComposing: true });
			fireEvent.keyDown(first, { key: "Escape", keyCode: 229 });
			expect(first).toHaveFocus();
			const rowHint = getStatusHint();
			const closeModal = vi.fn(() => true);
			const detachModal = attachGlobalShortcuts({ priority: "modal", onEscape: closeModal });
			try {
				await user.keyboard("{Escape}");
				expect(closeModal).toHaveBeenCalledOnce();
				expect(first).toHaveFocus();
			} finally {
				detachModal();
			}
			await user.keyboard("{Escape}");
			expect(slider).toHaveFocus();
			expect(rowHint).toContain("Esc 回图");
			expect(slider).toHaveAttribute("aria-valuenow", "5");
			expect(within(section).queryByRole("button", { name: /清除/ })).toBeNull();
			expect(back).not.toHaveBeenCalled();
			await user.keyboard("{ArrowLeft}");
			expect(slider).toHaveAttribute("aria-valuenow", "4");
			await user.keyboard("{Escape}");
			expect(back).toHaveBeenCalledTimes(1);
		} finally {
			detach();
		}
	});

	it("逐笔表方向键切换同股两笔，Enter 回放当前行，Esc 分别回原行和原按钮", async () => {
		const user = userEvent.setup();
		const range = { account_id: "manual-a", start_date: "2026-10-01", end_date: "2026-10-15" };
		const trades = [replayTrade, { ...replayTrade, trade_id: "second", quantity: 300 }];
		server.use(
			http.get("/api/v1/portfolio/reviews/trades", () =>
				HttpResponse.json({ data: { ...range, trades, overlays_by_instrument: [] } }),
			),
		);
		renderWithQuery(
			<ReviewCockpitPage
				initialAccountId="manual-a"
				initialStartDate={range.start_date}
				initialEndDate={range.end_date}
			/>,
		);
		const table = within(await screen.findByRole("table", { name: "周期逐笔交易复盘表" }));
		const first = await table.findByRole("row", { name: /100 股/ });
		const second = table.getByRole("row", { name: /300 股/ });
		act(() => first.focus());
		await user.keyboard("{ArrowDown}");
		await waitFor(() => expect(second).toHaveFocus());
		expect(getStatusHint()).toContain("Enter 回放");
		expect(getStatusHint()).not.toContain("个案中 Esc");
		expect(second).toHaveAttribute("aria-keyshortcuts", "Enter Escape");
		expect(fireEvent.keyDown(second, { key: "Enter", isComposing: true })).toBe(true);
		expect(fireEvent.keyDown(second, { key: "Enter", keyCode: 229 })).toBe(true);
		expect(fireEvent.keyDown(second, { key: "Enter", ctrlKey: true })).toBe(true);
		expect(screen.queryByTestId("review-trade-replay-drawer")).toBeNull();
		await user.keyboard("{Enter}");
		const drawer = await screen.findByTestId("review-trade-replay-drawer");
		expect(drawer).toHaveAttribute("data-trade-id", "second");
		expect(within(drawer).getByTestId("review-replay-header-metrics")).toHaveTextContent("300 股");
		await waitFor(() => expect(drawer).toHaveFocus());
		expect(getStatusHint()).toBeNull();
		await user.keyboard("{Escape}");
		expect(second).toHaveFocus();
		expect(getStatusHint()).toContain("Enter 回放");
		await user.keyboard("{ArrowUp}");
		await waitFor(() => expect(first).toHaveFocus());
		await user.tab();
		const play = within(first).getByRole("button", { name: /K 线回放/ });
		expect(play).toHaveFocus();
		expect(play).toHaveAccessibleName(/2026-10-08.*100 股/);
		expect(within(second).getByRole("button", { name: /K 线回放/ })).toHaveAccessibleName(/2026-10-08.*300 股/);
		await user.keyboard("{Enter}");
		const previous = await screen.findByTestId("review-trade-replay-drawer");
		expect(previous).toHaveAttribute("data-trade-id", "trd-1");
		expect(within(previous).getByTestId("review-replay-header-metrics")).toHaveTextContent("100 股");
		await waitFor(() => expect(previous).toHaveFocus());
		await user.keyboard("{Escape}");
		expect(play).toHaveFocus();
		await user.keyboard("{Escape}");
		expect(screen.getByRole("slider", { name: /归因瀑布/ })).toHaveFocus();
	});

	it.each(["exact", "other", "sell", "closed", "repriced", "day", "instrument", "historical"] as const)(
		"keeps only verified buy evidence from the daily entry (%s)",
		async (scenario) => {
			const trade = scenario === "closed" ? { ...replayTrade, is_closed: true, exit_date: "2026-10-12" } : replayTrade;
			const fill: TradeIntradayTcaResponse = {
				trade_id: scenario === "other" ? "sibling" : trade.trade_id,
				trade_date: scenario === "day" ? "2026-10-09" : trade.entry_date,
				instrument_id: scenario === "instrument" ? 1000002 : trade.instrument_id,
				ticker: trade.ticker,
				name: trade.name,
				quantity: 100,
				fees_cny: 0,
				notional_cny: 150000,
				session_bucket: "morning",
				fill_va_position: "unavailable",
				vwap_caliber: "bar_5m_typical",
				fill_price: scenario === "repriced" ? 1490 : 1500,
				day_vwap: 1200,
				executed_at: "10:15:20",
				has_exact_timestamp: true,
				side: scenario === "sell" ? "sell" : "buy",
			};
			const historical = scenario === "historical";
			expect(
				selectReplayTrade({ id: trade.trade_id, period: "daily", trades: [trade], fills: [fill], historical })
					.activeTradeTca,
			).toEqual(scenario === "exact" ? fill : null);
			if (historical) {
				useQueryClockStore.getState().setLiveBoundary("2026-10-19", "POST_CLOSE");
				useQueryClockStore.getState().enterHistorical("2026-10-16", "PRE_OPEN");
			}
			const range = { account_id: "manual-a", start_date: "2026-10-01", end_date: "2026-10-15" };
			server.use(
				http.get("/api/v1/portfolio/reviews/trades", () =>
					HttpResponse.json({ data: { ...range, trades: [trade], overlays_by_instrument: [] } }),
				),
				http.get("/api/v1/portfolio/reviews/intraday-tca", () =>
					HttpResponse.json({
						data: {
							...range,
							as_of_date: historical ? "2026-10-15" : null,
							total_trades: 1,
							with_executed_at_count: 1,
							missing_executed_at_count: 0,
							total_fees_cny: 0,
							total_price_diff_cny: 0,
							total_net_excess_cny: 0,
							time_buckets: [],
							orthogonality_note: "样本",
							trades: [fill],
						},
					}),
				),
			);
			renderWithQuery(
				<ReviewCockpitPage
					initialAccountId="manual-a"
					initialStartDate={range.start_date}
					initialEndDate={range.end_date}
				/>,
			);
			const slider = await screen.findByTestId("execution-alpha-waterfall-kbd-track");
			for (let i = 0; i < 3; i++) fireEvent.keyDown(slider, { key: "ArrowRight" });
			fireEvent.click(await screen.findByTestId("waterfall-evidence-case-trd-1"));
			fireEvent.click(await screen.findByTestId("review-replay-period-5m"));
			if (scenario === "exact") {
				expect(await screen.findByTestId("review-replay-executed-at")).toHaveTextContent("10:15:20");
			} else {
				expect(screen.queryByTestId("review-replay-executed-at")).not.toBeInTheDocument();
			}
		},
	);
	it("never replaces historical TCA with the latest daily trade, including its five-minute replay", async () => {
		const user = userEvent.setup();
		useQueryClockStore.getState().setLiveBoundary("2026-10-19", "POST_CLOSE");
		useQueryClockStore.getState().enterHistorical("2026-10-16", "PRE_OPEN");
		const seen: string[] = [];
		server.use(
			http.get("/api/v1/portfolio/reviews/intraday-tca", ({ request }) => {
				const query = new URL(request.url).searchParams;
				const morning = query.get("phase") === "PRE_OPEN";
				seen.push(query.get("phase") ?? "");
				const trades = morning
					? []
					: [
							{
								trade_id: "trd-1",
								instrument_id: 1000001,
								trade_date: "2026-10-08",
								ticker: "600519.SH",
								name: "测试成交",
								executed_at: "10:01:00",
								has_exact_timestamp: true,
								side: "sell",
								quantity: 100,
								fill_price: 1540,
								day_vwap: null,
								vwap_caliber: "unavailable",
								fees_cny: 0,
								t0_lockin_mae_rate: -0.01,
								t0_lockin_mfe_rate: 0.02,
							},
						];
				return HttpResponse.json({
					data: {
						account_id: "manual-a",
						start_date: "2026-10-01",
						end_date: query.get("end_date"),
						as_of_date: morning ? "2026-10-15" : "2026-10-16",
						total_trades: trades.length,
						with_executed_at_count: trades.length,
						missing_executed_at_count: 0,
						vwap_sample_count: 0,
						trades,
						total_fees_cny: 0,
						total_price_diff_cny: 0,
						total_net_excess_cny: 0,
						time_buckets: [],
						orthogonality_note: "历史成交样本",
					},
				});
			}),
		);
		renderWithQuery(
			<ReviewCockpitPage
				initialTab="tca"
				initialAccountId="manual-a"
				initialStartDate="2026-10-01"
				initialEndDate="2026-10-12"
			/>,
		);
		await screen.findByText(/VWAP 样本 0\/0/);
		expect(screen.queryByTestId("mae-mfe-scatter")).not.toBeInTheDocument();
		expect(screen.getByText(/交易日截至 2026-10-12/)).toBeInTheDocument();
		act(() => useQueryClockStore.getState().setPhase("POST_CLOSE"));
		const trade = await screen.findByTestId("tca-trade-row-trd-1");
		expect(trade).toHaveTextContent("2026-10-08 10:01:00");
		expect(screen.getByTestId("mae-mfe-scatter")).toBeInTheDocument();
		const ranking = screen.getByRole("region", { name: "极端滑点与追高个案" });
		expect(ranking).toHaveTextContent(/缺少.*VWAP.*无法排序/);
		expect(within(ranking).queryByRole("button")).toBeNull();
		await user.click(within(trade).getByRole("button", { name: "600519.SH 测试成交" }));
		await screen.findByTestId("review-trade-replay-drawer");
		const meta = screen.getByTestId("review-replay-header-metrics");
		expect(meta).toHaveTextContent("卖出 2026-10-08 1540.00 元/股");
		expect(meta).not.toHaveTextContent(/入场|持仓中|未记录理由/u);
		act(() => useQueryClockStore.getState().setPhase("PRE_OPEN"));
		await screen.findByText(/VWAP 样本 0\/0/);
		expect(screen.queryByTestId("review-trade-replay-drawer")).not.toBeInTheDocument();
		expect(screen.queryByTestId("mae-mfe-scatter")).not.toBeInTheDocument();
		expect(seen).toContain("POST_CLOSE");
	});

	it("keeps a failed historical TCA out of the five-minute scatter", async () => {
		useQueryClockStore.getState().setLiveBoundary("2026-10-19", "POST_CLOSE");
		useQueryClockStore.getState().enterHistorical("2026-10-16", "PRE_OPEN");
		const phases: string[] = [];
		server.use(
			http.get("/api/v1/portfolio/reviews/intraday-tca", ({ request }) => {
				phases.push(new URL(request.url).searchParams.get("phase") ?? "");
				if (phases.length === 1) return HttpResponse.json({ error_code: "UNAVAILABLE" }, { status: 503 });
				return HttpResponse.json({
					data: {
						account_id: "manual-a",
						start_date: "2026-10-01",
						end_date: "2026-10-12",
						as_of_date: "2026-10-15",
						total_trades: 0,
						trades: [],
						with_executed_at_count: 0,
						missing_executed_at_count: 0,
						vwap_sample_count: 0,
						total_fees_cny: 0,
						total_price_diff_cny: 0,
						total_net_excess_cny: 0,
					},
				});
			}),
		);
		renderWithQuery(
			<ReviewCockpitPage
				initialTab="tca"
				initialAccountId="manual-a"
				initialStartDate="2026-10-01"
				initialEndDate="2026-10-12"
			/>,
		);
		await screen.findByText(/日内成交分析读取失败/);
		expect(screen.queryByTestId("mae-mfe-scatter")).not.toBeInTheDocument();
		await userEvent.click(screen.getByRole("button", { name: "重试日内成交分析" }));
		await screen.findByText(/VWAP 样本 0\/0/u);
		expect(phases).toEqual(["PRE_OPEN", "PRE_OPEN"]);
	});

	it("links Discipline Tags <-> Intraday TCA bidirectionally while remembering last-read row", async () => {
		const user = userEvent.setup();
		renderWithQuery(
			<ReviewCockpitPage initialAccountId="manual-a" initialStartDate="2026-10-01" initialEndDate="2026-10-15" />,
		);

		// Switch to V15 纪律标签 Tab, then jump to 日内成本 TCA Tab and back
		await user.click(await screen.findByTestId("review-tab-tags"));
		const tagJumpButtons = await screen.findAllByTestId(/^review-tag-jump-tca-/);
		expect(tagJumpButtons.length).toBeGreaterThan(0);
		const firstTagBtn = tagJumpButtons[0]!;
		const tagName = firstTagBtn.getAttribute("data-tag-name") ?? "";

		await user.click(firstTagBtn);
		expect(await screen.findByTestId("intraday-tca-active-tag-pill")).toHaveTextContent(tagName);
		expect(screen.getByText(/分时行情取自现有缓存/)).toBeInTheDocument();

		// The expense feed has no tag record for trade-600519-1.
		expect(screen.queryByTestId("tca-trade-row-trade-600519-1")).not.toBeInTheDocument();
		const backToTagBtn = await screen.findByTestId("tca-return-to-discipline-tag");
		await user.click(backToTagBtn);
		const badge = screen.getByTestId("review-last-read-tag-badge");
		expect(badge).toHaveTextContent(tagName);
		expect(badge).not.toHaveTextContent("关联 TCA 成交");
		expect(await screen.findByTestId(`review-tag-jump-tca-${tagName}`)).toHaveFocus();
	});

	it.each(["empty", "error", "other", "other-period"])("不为缺失或错户成交创建盲测会话 (%s)", async (scenario) => {
		const user = userEvent.setup();
		useQueryClockStore.getState().setLiveBoundary("2026-10-15", "POST_CLOSE");
		const started = vi.fn();
		server.use(
			http.get("/api/v1/portfolio/reviews/trades", () =>
				scenario === "error"
					? new HttpResponse(null, { status: 503 })
					: HttpResponse.json({
							data: {
								account_id: scenario === "other" ? "manual-b" : "manual-a",
								start_date: "2026-10-01",
								end_date: scenario === "other-period" ? "2026-10-14" : "2026-10-15",
								trades: scenario === "empty" ? [] : [replayTrade],
								overlays_by_instrument: [],
							},
						}),
			),
			http.post("/api/v1/portfolio/reviews/blind-replay/sessions", () => {
				started();
				return new HttpResponse(null, { status: 400 });
			}),
		);
		renderWithQuery(
			<ReviewCockpitPage initialAccountId="manual-a" initialStartDate="2026-10-01" initialEndDate="2026-10-15" />,
		);
		await screen.findByTestId("execution-alpha-waterfall-kbd-track");
		const open = screen.getByTestId("review-open-blind-replay");
		expect(open).toBeDisabled();
		expect(screen.getByRole("button", { name: "独立样本盲测" })).toBeDisabled();
		if (scenario === "empty") {
			expect(await screen.findByText("逐笔交易复盘（0 笔）")).toBeVisible();
		} else {
			expect(await screen.findByRole("button", { name: "重试成交明细" })).toBeEnabled();
			expect(screen.queryByText("逐笔交易复盘（0 笔）")).not.toBeInTheDocument();
		}
		await user.click(screen.getByTestId("review-export-menu-trigger"));
		await screen.findByTestId("review-export-md");
		expect(Boolean(screen.queryByTestId("review-export-csv"))).toBe(scenario === "empty");
		await user.keyboard("{Escape}");
		await user.click(screen.getByTestId("review-tab-blind"));
		const tabAction = await screen.findByRole("button", { name: "启动全画布反偷看盲测" });
		expect(tabAction).toBeDisabled();
		await user.click(tabAction);
		if (scenario !== "empty") {
			server.use(
				http.get("/api/v1/portfolio/reviews/trades", () =>
					HttpResponse.json({
						data: {
							account_id: "manual-a",
							start_date: "2026-10-01",
							end_date: "2026-10-15",
							trades: [replayTrade],
							overlays_by_instrument: [],
						},
					}),
				),
			);
			await user.click(screen.getByRole("button", { name: "重试成交明细" }));
			await waitFor(() => expect(tabAction).toBeEnabled());
			expect(screen.getByText(/当前周期可抽样成交 1 笔/)).toBeVisible();
		}
		expect(started).not.toHaveBeenCalled();
	});

	it.each(["2026-10-01", "2026-10-17"])("首开及回退历史时所有复盘读取都遵守截止日，链接起日 %s", async (from) => {
		const seen: string[] = [];
		useQueryClockStore.getState().setLiveBoundary("2026-10-31", "POST_CLOSE");
		useQueryClockStore.getState().enterHistorical("2026-10-15", "POST_CLOSE");
		server.use(
			http.get("/api/v1/portfolio/reviews/trades", ({ request }) => {
				const params = new URL(request.url).searchParams;
				const end_date = params.get("end_date");
				const start_date = params.get("start_date");
				seen.push([start_date, end_date].join("/"));
				return HttpResponse.json({
					data: { account_id: "manual-a", start_date, end_date, trades: [], overlays_by_instrument: [] },
				});
			}),
		);
		renderWithQuery(
			<ReviewCockpitPage initialAccountId="manual-a" initialStartDate={from} initialEndDate="2026-10-30" />,
		);
		await screen.findByText("逐笔交易复盘（0 笔）");
		expect(seen).toEqual([`${from === "2026-10-01" ? from : "2026-10-08"}/2026-10-15`]);
		act(() => useQueryClockStore.getState().enterHistorical("2026-10-06", "POST_CLOSE"));
		await waitFor(() => expect(seen.at(-1)).toMatch(/2026-10-06$/));
		expect(seen.slice(1).every((pair) => pair.endsWith("/2026-10-06"))).toBe(true);
	});
	it("不把盘前当日的成交送入盲测", async () => {
		useQueryClockStore.getState().setLiveBoundary("2026-10-31", "POST_CLOSE");
		useQueryClockStore.getState().enterHistorical("2026-10-08", "PRE_OPEN");
		renderWithQuery(
			<ReviewCockpitPage initialAccountId="manual-a" initialStartDate="2026-10-01" initialEndDate="2026-10-08" />,
		);
		await screen.findByTestId("review-replay-btn-trd-1");
		expect(screen.getByTestId("review-open-blind-replay")).toBeDisabled();
		fireEvent.click(screen.getByTestId("review-tab-blind"));
		expect(await screen.findByText(/当前周期可抽样成交 0 笔/)).toBeVisible();
	});
	it("等到业务钟确认后才发起盲测，盘前只用前一天及以前的行情", async () => {
		const user = userEvent.setup();
		const create = vi.spyOn(replayApi, "createBlindReplaySession");
		try {
			renderWithQuery(
				<ReviewCockpitPage initialAccountId="manual-a" initialStartDate="2026-10-01" initialEndDate="2026-10-15" />,
			);
			await screen.findByTestId("review-replay-btn-trd-1");
			const open = screen.getByTestId("review-open-blind-replay");
			expect(open).toBeDisabled();
			expect(screen.getByText(/盲测行情截止待核/)).toBeVisible();
			await user.click(open);
			await user.click(screen.getByTestId("review-tab-blind"));
			expect(screen.queryByText(/当前周期可抽样成交 0 笔/)).toBeNull();
			expect(create).not.toHaveBeenCalled();
			act(() => useQueryClockStore.getState().setLiveBoundary("2026-10-15", "PRE_OPEN"));
			await user.click(open);
			await waitFor(() =>
				expect(create).toHaveBeenCalledWith(
					expect.objectContaining({ end_date: "2026-10-14", as_of_date: "2026-10-14" }),
				),
			);
			await screen.findByTestId("blind-replay-visible-bars");
			act(() => useQueryClockStore.getState().setLiveBoundary("2026-10-15", "POST_CLOSE"));
			expect(screen.queryByTestId("blind-replay-workspace")).toBeNull();
			await user.click(screen.getByTestId("review-open-blind-replay"));
			await waitFor(() =>
				expect(create).toHaveBeenLastCalledWith(
					expect.objectContaining({ end_date: "2026-10-15", as_of_date: "2026-10-15" }),
				),
			);
		} finally {
			create.mockRestore();
		}
	});
	it("时钟失联遮住行情并暂停快捷键，同一成交恢复原柱和未提交的笔记，不再开一局", async () => {
		const user = userEvent.setup();
		const clock = useQueryClockStore.getState();
		clock.setLiveBoundary("2026-10-15", "POST_CLOSE");
		const create = vi.spyOn(replayApi, "createBlindReplaySession");
		const step = vi.spyOn(replayApi, "stepBlindReplaySession");
		try {
			renderWithQuery(
				<ReviewCockpitPage initialAccountId="manual-a" initialStartDate="2026-10-01" initialEndDate="2026-10-15" />,
			);
			const open = await screen.findByTestId("review-open-blind-replay");
			await waitFor(() => expect(open).toBeEnabled());
			await user.click(open);
			await screen.findByTestId("blind-replay-visible-bars");
			const editor = screen.getByTestId<HTMLTextAreaElement>("blind-replay-draft-note");
			await user.type(editor, "未发出的判断");
			editor.setSelectionRange(1, 3, "backward");
			const failure = { targetDate: "2026-10-15", targetPhase: "POST_CLOSE", failedCount: 1, message: "离线" } as const;
			act(() => clock.setLiveRefreshError(failure));
			expect(screen.getByText(/盲测已暂停/)).toBeVisible();
			expect(screen.queryByTestId("blind-replay-visible-bars")).toBeNull();
			expect(screen.queryByTestId("blind-replay-lock-btn")).toBeNull();
			fireEvent.keyDown(window, { key: "]" });
			act(() => clock.setLiveRefreshError(null));
			const resumed = await screen.findByTestId<HTMLTextAreaElement>("blind-replay-draft-note");
			expect(resumed).toHaveValue("未发出的判断");
			expect(resumed).toHaveFocus();
			expect([resumed.selectionStart, resumed.selectionEnd, resumed.selectionDirection]).toEqual([1, 3, "backward"]);
			await user.keyboard("]");
			expect(resumed).toHaveValue("未]的判断");
			expect(screen.getByTestId("blind-replay-visible-bars")).toHaveAttribute("data-visible-count", "3");
			expect(create).toHaveBeenCalledTimes(1);
			expect(step).not.toHaveBeenCalled();
			act(() => clock.setLiveRefreshError(failure));
			act(() => clock.setLiveBoundary("2026-10-15", "PRE_OPEN"));
			act(() => clock.setLiveRefreshError(null));
			expect(screen.queryByTestId("blind-replay-workspace")).toBeNull();
			await waitFor(() => expect(screen.getByTestId("review-open-blind-replay")).toBeEnabled());
		} finally {
			create.mockRestore();
			step.mockRestore();
		}
	});
	it.each([
		{ trade_id: "replacement" },
		{ entry_price: 1501 },
		{ quantity: 50 },
		{ exit_price: 1530 },
		{ signal_id: "other" },
	])("同钟恢复应重读原成交，撤销或重配 %o 不能继承草稿", async (change) => {
		const user = userEvent.setup();
		const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
		const page = (failed: boolean) => (
			<QueryClientProvider client={qc}>
				<ReviewCockpitPage
					clockSyncFailed={failed}
					initialAccountId="manual-a"
					initialStartDate="2026-10-01"
					initialEndDate="2026-10-15"
				/>
			</QueryClientProvider>
		);
		useQueryClockStore.getState().setLiveBoundary("2026-10-15", "POST_CLOSE");
		const view = render(page(false));
		const open = await screen.findByTestId("review-open-blind-replay");
		await waitFor(() => expect(open).toBeEnabled());
		await user.click(open);
		await screen.findByTestId("blind-replay-visible-bars");
		view.rerender(page(true));
		await user.click(screen.getByRole("button", { name: /退出盲测并放弃/ }));
		expect(screen.getByTestId("review-open-blind-replay")).toBeDisabled();
		view.rerender(page(false));
		await waitFor(() => expect(screen.getByTestId("review-open-blind-replay")).toBeEnabled());
		await user.click(screen.getByTestId("review-open-blind-replay"));
		await screen.findByTestId("blind-replay-visible-bars");
		view.rerender(page(true));
		server.use(
			http.get("/api/v1/portfolio/reviews/trades", () =>
				HttpResponse.json({
					data: {
						account_id: "manual-a",
						start_date: "2026-10-01",
						end_date: "2026-10-15",
						trades: [
							{ ...replayTrade, signal_id: "sig-20261015-600519", is_closed: true, exit_date: "2026-10-14", ...change },
						],
						overlays_by_instrument: [],
					},
				}),
			),
		);
		view.rerender(page(false));
		expect(screen.queryByTestId("blind-replay-lock-btn")).toBeNull();
		expect(await screen.findByText(/原成交或复盘范围已变化/)).toBeVisible();
		expect(screen.queryByTestId("blind-replay-workspace")).toBeNull();
		expect(screen.getByTestId("review-open-blind-replay")).toBeEnabled();
	});
	it("仅账户目录失联时，重试后也要重新核对账本中的原成交", async () => {
		const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: 60000 } } });
		const user = userEvent.setup();
		useQueryClockStore.getState().setLiveBoundary("2026-10-15", "POST_CLOSE");
		render(
			<QueryClientProvider client={qc}>
				<ReviewCockpitPage initialAccountId="manual-a" initialStartDate="2026-10-01" initialEndDate="2026-10-15" />
			</QueryClientProvider>,
		);
		await waitFor(() => expect(screen.getByTestId("review-open-blind-replay")).toBeEnabled());
		await user.click(screen.getByTestId("review-open-blind-replay"));
		await screen.findByTestId("blind-replay-visible-bars");
		server.use(http.get("/api/v1/portfolio/accounts", () => new HttpResponse(null, { status: 503 }), { once: true }));
		await act(async () => {
			await qc.refetchQueries({ queryKey: manualAccountsQueryOptions().queryKey, exact: true });
		});
		const retry = await screen.findByRole("button", { name: "重新核对原成交" });
		server.use(
			http.get("/api/v1/portfolio/reviews/trades", () =>
				HttpResponse.json({
					data: {
						account_id: "manual-a",
						start_date: "2026-10-01",
						end_date: "2026-10-15",
						trades: [],
						overlays_by_instrument: [],
					},
				}),
			),
		);
		await user.click(retry);
		expect(await screen.findByText(/原成交或复盘范围已变化/)).toBeVisible();
		expect(screen.queryByTestId("blind-replay-visible-bars")).toBeNull();
	});
	it.each(["trades", "cockpit", "错户", "错期"])("重读 %s 失败保留判断，原笔核实成功才恢复", async (api) => {
		const user = userEvent.setup();
		const clock = useQueryClockStore.getState();
		clock.setLiveBoundary("2026-10-15", "POST_CLOSE");
		renderWithQuery(
			<ReviewCockpitPage initialAccountId="manual-a" initialStartDate="2026-10-01" initialEndDate="2026-10-15" />,
		);
		await waitFor(() => expect(screen.getByTestId("review-open-blind-replay")).toBeEnabled());
		await user.click(screen.getByTestId("review-open-blind-replay"));
		await user.type(await screen.findByTestId("blind-replay-draft-note"), "保留这笔");
		act(() =>
			clock.setLiveRefreshError({
				targetDate: "2026-10-15",
				targetPhase: "POST_CLOSE",
				failedCount: 1,
				message: "离线",
			}),
		);
		server.use(
			api === "错户" || api === "错期"
				? http.get(
						"/api/v1/portfolio/reviews/trades",
						() =>
							HttpResponse.json({
								data: {
									account_id: api === "错户" ? "manual-b" : "manual-a",
									start_date: api === "错期" ? "2026-10-03" : "2026-10-01",
									end_date: "2026-10-15",
									trades: [],
									overlays_by_instrument: [],
								},
							}),
						{ once: true },
					)
				: http.get(`/api/v1/portfolio/reviews/${api}`, () => new HttpResponse(null, { status: 503 }), { once: true }),
		);
		act(() => clock.setLiveRefreshError(null));
		const retry = await screen.findByRole("button", { name: "重新核对原成交" });
		expect(screen.queryByTestId("blind-replay-lock-btn")).toBeNull();
		await user.click(retry);
		expect(await screen.findByTestId("blind-replay-draft-note")).toHaveValue("保留这笔");
	});
	it("opens full-canvas anti-peeking Blind Replay hiding shell clock/chrome & future calendar, supports [/] stepping with per-step drafts, rewind badge, lock & retry", async () => {
		const user = userEvent.setup();
		useQueryClockStore.getState().setLiveBoundary("2026-10-15", "POST_CLOSE");

		renderWithQuery(
			<WorkspaceShell statusSlot={<div data-testid="shell-clock-pill">CLOCK</div>}>
				<ReviewCockpitPage initialAccountId="manual-a" initialStartDate="2026-10-01" initialEndDate="2026-10-15" />
			</WorkspaceShell>,
		);

		expect(screen.getByTestId("shell-clock-pill")).toBeInTheDocument();
		const create = vi.spyOn(replayApi, "createBlindReplaySession");
		const openBtn = await screen.findByTestId("review-open-blind-replay");
		await waitFor(() => expect(openBtn).toBeEnabled());
		await user.click(openBtn);
		await waitFor(() =>
			expect(create).toHaveBeenCalledWith({
				account_id: "manual-a",
				trade_ref: "trd-1",
				instrument_id: 1000001,
				start_date: "2026-10-08",
				end_date: "2026-10-15",
				as_of_date: "2026-10-15",
				entry_bar_index: 0,
			}),
		);
		create.mockRestore();

		// Full-canvas mode hides global QueryClock pill, shell header, and review future calendar!
		expect(await screen.findByTestId("blind-replay-workspace")).toBeInTheDocument();
		await waitFor(() => {
			expect(useBlindReplayCanvasStore.getState().active).toBe(true);
		});
		expect(screen.queryByTestId("shell-clock-pill")).not.toBeInTheDocument();
		expect(screen.queryByTestId("review-cash-identity")).not.toBeInTheDocument();

		// Initial bar index = 2 (3 visible bars: 0, 1, 2; strictly ZERO future bars > 2)
		expect(await screen.findByTestId("blind-replay-caliber-badge")).toHaveTextContent("首次盲测");
		expect(screen.getByTestId("blind-replay-visible-bars")).toHaveAttribute("data-visible-count", "3");
		expect(screen.queryByTestId("blind-replay-outcome-panel")).not.toBeInTheDocument();

		// Write independent draft on step 2 (select trim_half + note)
		await user.click(screen.getByTestId("blind-replay-action-trim_half"));
		await user.type(screen.getByTestId("blind-replay-draft-note"), "第2柱减仓草稿");

		// Press ']' to step forward to step 3 -> reveals 4th bar & fresh empty note for step 3
		fireEvent.keyDown(window, { key: "]" });
		await waitFor(() => {
			expect(screen.getByTestId("blind-replay-visible-bars")).toHaveAttribute("data-visible-count", "4");
		});
		expect(screen.getByTestId("blind-replay-draft-note")).toHaveValue("");
		await user.type(screen.getByTestId("blind-replay-draft-note"), "第3柱观察草稿");

		// Press '[' to rewind back to step 2 -> caliber honestly switches to 回看, step 2 draft restored!
		fireEvent.keyDown(window, { key: "[" });
		await waitFor(() => {
			expect(screen.getByTestId("blind-replay-caliber-badge")).toHaveTextContent("回看");
		});
		expect(screen.getByTestId("blind-replay-draft-note")).toHaveValue("第2柱减仓草稿");

		// Lock decision -> reveals outcome and honest 回看 caliber
		await user.click(screen.getByTestId("blind-replay-lock-btn"));
		expect(await screen.findByTestId("blind-replay-outcome-panel")).toBeInTheDocument();
		expect(screen.getByTestId("blind-replay-caliber-badge")).toHaveTextContent("回看");

		// Retry practice -> unlocks with honest 再次练习 badge
		await user.click(screen.getByTestId("blind-replay-retry-btn"));
		await waitFor(() => {
			expect(screen.getByTestId("blind-replay-caliber-badge")).toHaveTextContent("再次练习");
		});
		expect(screen.queryByTestId("blind-replay-outcome-panel")).not.toBeInTheDocument();

		// Exercise explicit prev/next buttons & exit_all radio on retry attempt
		await user.click(screen.getByTestId("blind-replay-step-next"));
		await waitFor(() => {
			expect(screen.getByTestId("blind-replay-visible-bars")).toHaveAttribute("data-visible-count", "4");
		});
		await user.click(screen.getByTestId("blind-replay-step-prev"));
		await waitFor(() => {
			expect(screen.getByTestId("blind-replay-visible-bars")).toHaveAttribute("data-visible-count", "3");
		});
		await user.click(screen.getByTestId("blind-replay-action-exit_all"));
		await user.click(screen.getByTestId("blind-replay-lock-btn"));
		expect(await screen.findByTestId("blind-replay-outcome-panel")).toBeInTheDocument();

		// Exit Blind Replay restores shell chrome
		await user.click(screen.getByTestId("blind-replay-exit-btn"));
		await waitFor(() => {
			expect(useBlindReplayCanvasStore.getState().active).toBe(false);
		});
		expect(screen.getByTestId("shell-clock-pill")).toBeInTheDocument();
	});
});
