import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { selectQueryClockKey, useQueryClockStore } from "@/features/shell";
import { marketsHandlers } from "@/mocks/handlers/markets";
import { server } from "@/test/setup-msw";
import { marketsQueries } from "../queries/markets-queries";
import { MarketsETFView } from "./markets-etf-view";
import { MarketsIndustryView } from "./markets-industry-view";
import { MarketsMacroView } from "./markets-macro-view";
import { MarketsOverviewView } from "./markets-overview-view";

const mockNavigate = vi.fn();

vi.mock("@tanstack/react-router", () => ({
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
			for (const [k, v] of Object.entries(params)) href = href.replace(`$${k}`, v);
		}
		if (search && Object.keys(search).length > 0) href = `${href}?${new URLSearchParams(search).toString()}`;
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

describe("Markets v2 three views", () => {
	beforeEach(() => {
		mockNavigate.mockReset();
		window.localStorage.clear();
		window.sessionStorage.clear();
		useQueryClockStore.getState().reset();
		useQueryClockStore.getState().setLiveBoundary("2026-12-23", "POST_CLOSE");
		server.use(...marketsHandlers);
	});

	it("distinguishes a pending business clock from a successful but empty response", async () => {
		useQueryClockStore.getState().reset();
		render(
			<>
				<MarketsOverviewView onSelectView={vi.fn()} />
				<MarketsMacroView />
				<MarketsIndustryView />
			</>,
			{ wrapper: createWrapper() },
		);
		expect(screen.getAllByText(/等待业务时钟/)).toHaveLength(3);
		expect(screen.queryByText(/暂无可比走势|暂无申万|暂无 ETF/)).toBeNull();
		act(() => useQueryClockStore.getState().setLiveBoundary("2026-12-23", "POST_CLOSE"));
		await screen.findByTestId("macro-quadrant-erp");
		expect(screen.queryByText(/等待业务时钟/)).toBeNull();
	});

	it("withholds the headline on a cached macro 503 and restores it on a read-only retry", async () => {
		const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
		render(
			<QueryClientProvider client={client}>
				<MarketsOverviewView onSelectView={vi.fn()} />
			</QueryClientProvider>,
		);
		await screen.findByText(/权益风险溢价.*2026-12-23/);
		server.use(
			http.get("/api/v1/markets/macro-quadrants", () => HttpResponse.json({ detail: "服务暂停" }, { status: 503 }), {
				once: true,
			}),
		);
		await act(async () => {
			const clock = selectQueryClockKey(useQueryClockStore.getState());
			await client.invalidateQueries({ queryKey: marketsQueries.macroOverview(10, clock).queryKey, exact: true });
		});
		expect(await screen.findByText(/宏观总览刷新失败，保留上次结果/)).toBeVisible();
		expect(screen.queryByText(/权益风险溢价.*2026-12-23/)).toBeNull();
		expect(screen.getByText(/权益风险溢价.*暂不可用/)).toBeVisible();
		fireEvent.click(screen.getByRole("button", { name: "重试宏观总览" }));
		expect(await screen.findByText(/权益风险溢价.*2026-12-23/)).toBeVisible();
	});

	it("names the exact joint base and sample range on the three-year chart", async () => {
		render(<MarketsOverviewView onSelectView={vi.fn()} />, { wrapper: createWrapper() });
		expect(await screen.findByText(/近 3 年.*2025-06-02.*2026-12-23.*基准日.*2025-06-02/)).toBeVisible();
	});

	it("renders all 4 macro quadrants, Q3 separated liquidity/TIPS + Gold/Nasdaq rebased, Q4 IH + sentiment, and responds to QueryClock", async () => {
		render(<MarketsMacroView />, { wrapper: createWrapper() });

		expect(await screen.findByTestId("macro-quadrant-erp")).toHaveTextContent("6.18%");
		expect(screen.getByTestId("macro-quadrant-erp")).toHaveTextContent(
			/估值日 2026-12-23.*中债 2026-12-22.*当前源降级.*源代际 1324/,
		);
		expect(screen.getByTestId("macro-quadrant-erp")).toHaveTextContent("有效样本 3/4");
		expect(screen.getByTestId("macro-quadrant-spread")).toHaveTextContent("7.215");
		const q3 = screen.getByTestId("macro-quadrant-liquidity");
		expect(q3).toHaveTextContent("5,840.2");
		expect(q3).toHaveTextContent("黄金 / 纳指相对走势（起点 = 100）");
		expect(q3).toHaveTextContent("纳指 19650.2");
		const q4 = screen.getByTestId("macro-quadrant-sentiment");
		expect(q4).toHaveTextContent("IM");
		expect(q4).toHaveTextContent("IH");
		expect(q4).toHaveTextContent("小盘成交占比与涨跌停温度");
		expect(screen.getByTestId("macro-alfred-vintages")).toHaveTextContent("PAYEMS");
		expect(screen.getByTestId("macro-alfred-vintages")).toHaveTextContent("−45");

		// Switch lookback window 10Y -> 3Y -> 5Y
		fireEvent.click(screen.getByTestId("macro-lookback-3y"));
		expect(await screen.findByTestId("macro-lookback-3y")).toHaveAttribute("aria-pressed", "true");
		fireEvent.click(screen.getByTestId("macro-lookback-5y"));
		expect(await screen.findByTestId("macro-lookback-5y")).toHaveAttribute("aria-pressed", "true");

		// Switch global QueryClock into historical PIT date -> refetches initial ALFRED value
		act(() => {
			useQueryClockStore.getState().enterHistorical("2026-09-15", "POST_CLOSE");
		});
		expect(await screen.findByText("5.62%")).toBeInTheDocument();
		const spread = screen.getByTestId("macro-quadrant-spread");
		expect(spread).toHaveTextContent(/宏观利率.*2026-09-15.*源代际 1324/);
		expect(spread).not.toHaveTextContent("中债10Y");
		expect(spread).toHaveTextContent("美债");
		expect(screen.getByTestId("macro-quadrant-erp")).toHaveTextContent(/宏观利率 2026-09-15/);

		// Spec A7: historical mode separates non-same-window stage strip ("独立示例") outside chart time axis
		// and moves single-point copper-gold ratio into the raw reading zone
		const stageStrip = screen.getByTestId("macro-historical-stage-strip");
		expect(stageStrip).toHaveTextContent("独立示例");
		expect(stageStrip.closest("svg")).toBeNull();

		const copperGoldRaw = within(screen.getByTestId("macro-quadrant-liquidity")).getByTestId(
			"macro-copper-gold-raw-reading",
		);
		expect(copperGoldRaw).toHaveTextContent("铜金比");
		expect(copperGoldRaw).toHaveTextContent("原始读数");
		expect(copperGoldRaw.closest("svg")).toBeNull();
	});

	it("handles macro error retry and empty data_available=false fallback cleanly", async () => {
		let failFirst = true;
		server.use(
			http.get("*/api/v1/markets/macro-quadrants", () => {
				if (failFirst) {
					failFirst = false;
					return HttpResponse.json({ detail: "macro unavailable" }, { status: 500 });
				}
				return HttpResponse.json({
					success: true,
					data: {
						clock: null,
						lookback_years: 10,
						data_available: false,
						q1_erp_bands: {
							index_code: "000300.SH",
							latest_erp: null,
							latest_pe_ttm: null,
							latest_cn_10y_yield: null,
							p20: null,
							p50: null,
							p80: null,
							current_percentile_rank: null,
							points: [],
						},
						q2_cn_us_spread: {
							latest_cn_10y: null,
							latest_us_10y: null,
							latest_spread: null,
							latest_usdcny: null,
							fx_symbol: "USDCNY",
							points: [],
						},
						q3_fed_liquidity: {
							latest_fed_net_liquidity_bn_usd: null,
							latest_real_yield_10y: null,
							latest_gold_close: null,
							latest_nasdaq_close: null,
							points: [],
						},
						q4_futures_sentiment: {
							latest_basis: [{ product: "IM", annualized_basis_rate: null }],
							latest_small_cap_turnover_share: null,
							latest_limit_up_count: 0,
							latest_limit_down_count: 0,
							latest_broken_limit_count: 0,
							basis_series: [],
							alfred_vintages: [],
						},
					},
				});
			}),
		);

		render(<MarketsMacroView />, { wrapper: createWrapper() });
		expect(await screen.findByText("宏观四象限数据加载失败")).toBeInTheDocument();
		fireEvent.click(screen.getByRole("button", { name: /重试/ }));
		expect(await screen.findByText(/零伪造填补/)).toBeInTheDocument();
		expect(screen.getByText(/暂无新增 ALFRED 宏观修订记录/)).toBeInTheDocument();
	});

	it("switches SW L1 industry heatmap modes, drills down via canvas & buttons, sorts columns, and restores state across remount", async () => {
		const onToggleQuickChart = vi.fn();
		const onActiveInstrumentChange = vi.fn();
		const { unmount } = render(
			<MarketsIndustryView
				onToggleQuickChart={onToggleQuickChart}
				onActiveInstrumentChange={onActiveInstrumentChange}
			/>,
			{ wrapper: createWrapper() },
		);

		// Wait for treemap canvas & industry table
		const canvas = await screen.findByTestId("industry-treemap-canvas");
		expect(screen.getByTestId("industry-area-amount")).toHaveAttribute("aria-pressed", "true");

		// Toggle area mode to 流通市值 (circ_mv) & color mode to 行业主力净流
		fireEvent.click(screen.getByTestId("industry-area-circ_mv"));
		expect(screen.getByTestId("industry-area-circ_mv")).toHaveAttribute("aria-pressed", "true");
		fireEvent.click(screen.getByTestId("industry-color-industry_net_flow"));
		expect(screen.getByTestId("industry-color-industry_net_flow")).toHaveAttribute("aria-pressed", "true");

		// Click canvas node drills into top industry, then click back to verify canvas-click path too
		fireEvent.click(canvas, { clientX: 20, clientY: 20 });
		expect(screen.getByTestId("industry-drilldown-header")).toBeInTheDocument();
		fireEvent.click(screen.getByTestId("industry-drilldown-back"));

		// Drill into 电子 industry via keyboard-accessible button
		fireEvent.click(screen.getByTestId("industry-drill-801080.SI"));
		const breadthHeader = screen.getByTestId("industry-drilldown-header");
		expect(breadthHeader).toHaveTextContent("电子");
		expect(breadthHeader).toHaveTextContent("涨 320");
		expect(breadthHeader).toHaveTextContent("龙头集中度");

		// Constituent DittoTable renders distinct badges for flat_zero, suspended, missing_quote
		const table = screen.getByRole("table", { name: /电子 成分股/ });
		expect(within(table).getByText("宁德时代")).toBeInTheDocument();
		expect(within(table).getByText("0.00% 平盘")).toBeInTheDocument();
		expect(within(table).getByText("停牌")).toBeInTheDocument();
		expect(within(table).getByText("缺值")).toBeInTheDocument();

		// Sort constituent columns to verify numeric & status accessors
		fireEvent.click(within(table).getByRole("button", { name: "收盘价" }));
		fireEvent.click(within(table).getByRole("button", { name: "涨跌幅" }));
		fireEvent.click(within(table).getByRole("button", { name: "成交额" }));

		// Click constituent node on canvas in drilled mode -> toggles quick chart
		fireEvent.click(screen.getByTestId("industry-treemap-canvas"), { clientX: 20, clientY: 20 });
		expect(onToggleQuickChart).toHaveBeenCalled();

		// Press Space on active constituent row triggers linked quick-chart split, J notifies active instrument, Enter navigates
		const rows = screen.getAllByTestId("ditto-table-row");
		fireEvent.keyDown(rows[0]!, { key: " " });
		expect(onToggleQuickChart).toHaveBeenCalledTimes(2);
		fireEvent.keyDown(rows[0]!, { key: "j" });
		expect(onActiveInstrumentChange).toHaveBeenCalled();
		fireEvent.keyDown(rows[1]!, { key: "Enter" });
		expect(mockNavigate).toHaveBeenCalledWith(expect.objectContaining({ to: "/instruments/$id" }));

		// Unmount & remount restores drilled industry + circ_mv + industry_net_flow via sessionStorage
		unmount();
		render(
			<MarketsIndustryView
				onToggleQuickChart={onToggleQuickChart}
				onActiveInstrumentChange={onActiveInstrumentChange}
			/>,
			{ wrapper: createWrapper() },
		);
		expect(await screen.findByTestId("industry-drilldown-header")).toHaveTextContent("电子");

		// Click Back -> strictly preserves area mode (circ_mv), color mode (industry_net_flow), and selected industry highlight
		fireEvent.click(screen.getByTestId("industry-drilldown-back"));
		expect(screen.getByTestId("industry-area-circ_mv")).toHaveAttribute("aria-pressed", "true");
		expect(screen.getByTestId("industry-color-industry_net_flow")).toHaveAttribute("aria-pressed", "true");
		expect(screen.getByTestId("industry-selected-badge")).toHaveTextContent("电子");
	});

	it("handles industry heatmap error retry and unclassified/suspect-jump statuses", async () => {
		let failFirst = true;
		server.use(
			http.get("*/api/v1/markets/industry-heatmap", () => {
				if (failFirst) {
					failFirst = false;
					return HttpResponse.json({ detail: "heatmap fail" }, { status: 500 });
				}
				return HttpResponse.json({
					success: true,
					data: {
						projection: "full",
						formal_industry_count: 0,
						trade_date: "2026-12-10",
						data_available: true,
						industries: [
							{
								industry_code: "UNCLASSIFIED",
								industry_name: "未归类",
								total_amount: 1.5e12,
								total_circ_mv: 50000,
								weighted_change_rate: null,
								industry_net_flow: -2500,
								up_count: 0,
								down_count: 1,
								flat_count: 0,
								suspended_count: 0,
								missing_quote_count: 0,
								leader_concentration: null,
								constituents: [
									{
										instrument_id: 9001,
										ticker: "900001.BJ",
										name: "异常样本股",
										status: "unclassified",
										close: 12.3,
										change_rate: -0.02,
										amount: 15000,
										circ_mv: 50000,
										industry_net_flow: -2500,
										adj_status: "SUSPECT_JUMP",
									},
								],
							},
						],
					},
				});
			}),
		);

		render(<MarketsIndustryView />, { wrapper: createWrapper() });
		expect(await screen.findByText("申万行业热力图加载失败")).toBeInTheDocument();
		fireEvent.click(screen.getByRole("button", { name: /重试/ }));
		expect(await screen.findByText("异常样本股")).toBeInTheDocument();
		// Expand columns via preset or customizer to verify adj_status & industry_net_flow
		fireEvent.click(screen.getByTestId("ditto-table-customize-columns"));
		fireEvent.click(screen.getByLabelText("行业主力净流"));
		fireEvent.click(screen.getByLabelText("复权状态"));
		expect(screen.getByText("复权隔离")).toBeInTheDocument();
	});

	it("renders 6-bucket ETF rotation matrix, formats unsigned amount cleanly, exercises sorts, and syncs J/Space/Enter", async () => {
		const onToggleQuickChart = vi.fn();
		const onActiveInstrumentChange = vi.fn();
		render(
			<MarketsETFView onToggleQuickChart={onToggleQuickChart} onActiveInstrumentChange={onActiveInstrumentChange} />,
			{ wrapper: createWrapper() },
		);

		expect(await screen.findByTestId("etf-bucket-all")).toBeInTheDocument();
		expect(screen.getByTestId("etf-bucket-cross_border_qdii")).toHaveTextContent("跨境 QDII");
		expect(screen.getByText("沪深300ETF")).toBeInTheDocument();
		expect(screen.getByText("纳指ETF")).toBeInTheDocument();
		expect(screen.getByTestId("etf-qdii-lag-1000040")).toHaveTextContent("T-2");
		expect(screen.getByText("T-0")).toBeInTheDocument();

		// Exercise column sorts across ETF momentum preset columns
		for (const colName of ["ETF", "当日", "5D", "20D", "60D", "斜率 R²", "近5日净申赎", "折溢价", "QDII 净值滞后"]) {
			fireEvent.click(screen.getByRole("button", { name: colName }));
		}

		// Open column customizer and ensure all remaining columns are checked
		fireEvent.click(screen.getByTestId("ditto-table-customize-columns"));
		for (const label of ["资产大类", "最新价", "YTD", "20D 波动率", "交收", "成交额"]) {
			const box = screen.getByLabelText(label);
			const isChecked = box.getAttribute("aria-checked") === "true" || (box as HTMLInputElement).checked === true;
			if (!isChecked) fireEvent.click(box);
		}
		fireEvent.click(screen.getByRole("button", { name: "资产大类" }));
		fireEvent.click(screen.getByRole("button", { name: "最新价" }));
		fireEvent.click(screen.getByRole("button", { name: "YTD" }));
		fireEvent.click(screen.getByRole("button", { name: "20D 波动率" }));
		fireEvent.click(screen.getByRole("button", { name: "交收" }));
		fireEvent.click(screen.getByRole("button", { name: "成交额" }));

		// Unsigned turnover amount must not carry a leading "+" sign
		const allRowsBeforeFilter = screen.getAllByTestId("ditto-table-row");
		expect(allRowsBeforeFilter[0]?.textContent).not.toContain("+25.00亿");
		// Moving with J notifies active instrument change for linked quick chart sync
		fireEvent.keyDown(allRowsBeforeFilter[0]!, { key: "j" });
		expect(onActiveInstrumentChange).toHaveBeenCalled();

		// Filter to 跨境 QDII bucket
		fireEvent.click(screen.getByTestId("etf-bucket-cross_border_qdii"));
		expect(screen.queryByText("沪深300ETF")).toBeNull();
		expect(screen.getByText("纳指ETF")).toBeInTheDocument();

		// Space triggers quick chart & Enter navigates to Instrument Hub
		const rows = screen.getAllByTestId("ditto-table-row");
		fireEvent.keyDown(rows[0]!, { key: " " });
		expect(onToggleQuickChart.mock.calls[0]?.[0]?.observeDate).toBeUndefined();
		expect(onToggleQuickChart).toHaveBeenCalledWith(
			expect.objectContaining({ instrumentId: 1000040, ticker: "513100.SH" }),
			expect.anything(),
		);
		fireEvent.keyDown(rows[0]!, { key: "Enter" });
		expect(mockNavigate).toHaveBeenCalledWith(
			expect.objectContaining({ to: "/instruments/$id", params: { id: "1000040" } }),
		);
	});

	it("carries the business clock to ETF rotation even when the last bar closed yesterday", async () => {
		useQueryClockStore.getState().reset();
		const pairs: string[] = [];
		server.use(
			http.get("*/api/v1/markets/etf-rotation", ({ request }) => {
				const q = new URL(request.url).searchParams;
				pairs.push(`${q.get("as_of_date")} ${q.get("phase")}`);
			}),
		);
		render(<MarketsETFView />, { wrapper: createWrapper() });
		await screen.findByText(/等待业务时钟/);
		expect(pairs).toEqual([]);
		act(() => useQueryClockStore.getState().setLiveBoundary("2026-12-23", "PRE_OPEN"));
		await screen.findByText("沪深300ETF");
		expect(pairs).toEqual(["2026-12-23 PRE_OPEN"]);
	});

	it("keeps the raw slope order, near-zero digits, zero and a missing observation distinct", async () => {
		const items = [0.003475, 0, 0.003536, null].map((slope_r2_20d, i) => ({
			instrument_id: 1100000 + i,
			ticker: `51000${i}.SH`,
			name: `精度${i}`,
			asset_class_group: "broad_index",
			trade_date: "2026-12-25",
			close: 4,
			change_rate: 0,
			amount: 0,
			return_5d: 0,
			return_20d: i / 10,
			return_60d: 0,
			return_ytd: 0,
			slope_r2_20d,
			vol_20d: 0,
			net_flow_5d_cny: 0,
			share_change_5d: 0,
			nav_premium_rate: null,
			lagged_premium_rate: null,
			nav_lag_days: 0,
			nav_as_of_date: null,
			settlement_cycle: 1,
			limit_rate: 0.1,
			adj_status: "OK",
			raw_etf_category: "宽基",
		}));
		server.use(
			http.get("*/api/v1/markets/etf-rotation", () =>
				HttpResponse.json({
					success: true,
					data: {
						projection: "full",
						clock: { as_of_date: "2026-12-25", phase: "close" },
						trade_date: "2026-12-25",
						data_available: true,
						current_quote_count: items.length,
						groups: [{ asset_class_group: "broad_index", count: items.length, items }],
					},
				}),
			),
		);
		render(<MarketsETFView />, { wrapper: createWrapper() });
		const sort = await screen.findByRole("button", { name: "斜率 R²" });
		const column = screen.getAllByRole("columnheader").findIndex((c) => c.contains(sort));
		expect(column).toBeGreaterThan(0);
		const values = () =>
			screen
				.getAllByRole("row")
				.filter((row) => row.textContent?.includes("精度"))
				.map((row) => within(row).getAllByRole("cell")[column]?.textContent);
		fireEvent.click(sort);
		const first = values();
		fireEvent.click(sort);
		const second = values();
		const ascending = ["0", "+0.003475", "+0.003536"];
		expect([first, second]).toEqual(
			expect.arrayContaining([
				[...ascending, "—"],
				[...ascending.reverse(), "—"],
			]),
		);
	});

	it("handles ETF rotation error retry cleanly", async () => {
		let failFirst = true;
		server.use(
			http.get("*/api/v1/markets/etf-rotation", () => {
				if (failFirst) {
					failFirst = false;
					return HttpResponse.json({ detail: "etf fail" }, { status: 500 });
				}
				return HttpResponse.json({
					success: true,
					data: {
						projection: "full",
						trade_date: "2026-12-10",
						data_available: false,
						current_quote_count: 0,
						groups: [],
					},
				});
			}),
		);
		render(<MarketsETFView />, { wrapper: createWrapper() });
		expect(await screen.findByText("ETF 轮动矩阵加载失败")).toBeInTheDocument();
		fireEvent.click(screen.getByRole("button", { name: /重试/ }));
		expect(await screen.findByText("当前资产大类下暂无 ETF 行情数据")).toBeInTheDocument();
	});
});
