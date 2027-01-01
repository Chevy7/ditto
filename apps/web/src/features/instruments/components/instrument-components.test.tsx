import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { createElement, type ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useQueryClockStore } from "@/entities/query-clock";
import { instrumentsHandlers } from "@/mocks/handlers/instruments";
import { server } from "@/test/setup-msw";
import { InstrumentChartView } from "./instrument-chart-view";
import { InstrumentHubPage } from "./instrument-hub-page";
import { InstrumentMetaStrip } from "./instrument-meta-strip";
import { InstrumentPageOverlays } from "./instrument-page-overlays";

vi.mock("@tanstack/react-router", async () => {
	const actual = await vi.importActual<typeof import("@tanstack/react-router")>("@tanstack/react-router");
	return { ...actual, useParams: () => ({ id: "1000001" }) };
});
vi.mock("@/components/chart", () => ({
	ChartCockpit: (props: unknown) => {
		cockpitProps.push(props);
		return createElement("div", {
			"data-testid": "cockpit-stub",
			"data-chart-aria": (props as { ariaLabel: string }).ariaLabel,
		});
	},
}));

// lightweight-charts / fancy-canvas 在 jsdom 中产生大量未处理错误；图表内部
// 行为由 cockpit 组件测试覆盖，这里在 barrel 层同步 mock 组件，
// 只断言服务端图表结果喂养的外部合同。
const cockpitProps: unknown[] = [];

function createQueryClient(): QueryClient {
	return new QueryClient({
		defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false } },
	});
}

function createWrapper() {
	const qc = createQueryClient();
	return function Wrapper({ children }: { children: ReactNode }) {
		return <QueryClientProvider client={qc}>{children}</QueryClientProvider>;
	};
}

beforeEach(() => {
	useQueryClockStore.getState().setLiveBoundary("2026-03-10", "POST_CLOSE");
	localStorage.clear();
	cockpitProps.length = 0;
	server.use(...instrumentsHandlers);
});

describe("InstrumentMetaStrip", () => {
	it("渲染标的信息", async () => {
		render(<InstrumentMetaStrip id="1000001" />, { wrapper: createWrapper() });
		await expect(screen.findByText("贵州茅台")).resolves.toBeInTheDocument();
		await expect(screen.findByText("600519 · SSE")).resolves.toBeInTheDocument();
	});

	it.each([
		["09:20", "正常上市 · 盘中"],
		["10:05", "正常上市 · 盘中"],
		["16:00", "正常上市"],
	] as const)("上海 %s 只显示公开 metadata 合同提供的身份字段", async (time, label) => {
		const clock = vi.spyOn(Date, "now").mockReturnValue(Date.parse(`2026-03-10T${time}:00+08:00`));
		try {
			const user = userEvent.setup();
			render(<InstrumentMetaStrip id="1000001" />, { wrapper: createWrapper() });
			await expect(screen.findByText(label)).resolves.toBeInTheDocument();
			await user.click(screen.getByTestId("instrument-master-popover-trigger"));
			await expect(screen.findByText("2001-08-27")).resolves.toBeInTheDocument();
			expect(screen.queryByText("白酒")).not.toBeInTheDocument();
		} finally {
			clock.mockRestore();
		}
	});
});

describe("InstrumentChartView", () => {
	it("默认日期使用上海交易日而非 UTC 日", async () => {
		const user = userEvent.setup();
		const clock = vi.spyOn(Date, "now").mockReturnValue(Date.parse("2026-09-25T16:30:00Z"));
		try {
			render(<InstrumentChartView id="1000001" />, { wrapper: createWrapper() });
			await user.click(screen.getByTestId("chart-range-adj-popover-trigger"));
			expect(screen.getByLabelText("截至日期")).toHaveValue("2026-09-26");
			expect(screen.getByLabelText("开始日期")).toHaveValue("2025-09-26");
		} finally {
			clock.mockRestore();
		}
	});

	it("渲染 V15 双行工具栏、对比基准、1+2 布局与浮层控件", async () => {
		const user = userEvent.setup();
		render(<InstrumentChartView id="1000001" />, { wrapper: createWrapper() });
		await expect(screen.findByText("行情图表")).resolves.toBeInTheDocument();
		expect(screen.getByTestId("instrument-chart-two-row-toolbar")).toBeInTheDocument();
		expect(screen.getByTestId("chart-周期-control")).toBeInTheDocument();
		const controls = screen.getByTestId("instrument-chart-toolbar-row2");
		for (const id of ["chart-benchmark-select", "chart-focus-mode-btn", "chart-layout-mode"]) {
			expect(controls).toContainElement(screen.getByTestId(id));
		}
		expect(screen.getByTestId("chart-layout-mode")).toBeInTheDocument();
		await user.click(screen.getByTestId("chart-range-adj-popover-trigger"));
		expect(screen.getByTestId("chart-复权-control")).toBeInTheDocument();
		expect(screen.queryByTestId("chart-experimental-toggle")).not.toBeInTheDocument();
	});

	it("回测下钻上下文：定位 marker + as_of 水位线 + drill-focus 状态条", async () => {
		const originalScroll = HTMLElement.prototype.scrollIntoView;
		const scrollSpy = vi.fn();
		HTMLElement.prototype.scrollIntoView = scrollSpy;
		try {
			const rendered = render(
				<InstrumentChartView
					id="1000001"
					drill={{ date: "2026-03-09", runId: "sys-fx-nav-001", asOf: "2026-03-27", direction: "buy" }}
				/>,
				{ wrapper: createWrapper() },
			);
			await screen.findByTestId("cockpit-stub");
			const chip = await screen.findByTestId("drill-focus-1000001");
			expect(chip).toHaveAttribute("data-state", "drill-focus");
			expect(chip.textContent).toContain("买入");
			expect(chip.textContent).toContain("sys-fx-nav-001");
			expect(chip.textContent).toContain("as_of 2026-03-27");
			const props = cockpitProps.at(-1) as {
				markers: Array<{ time: number; direction: string }>;
				initialFocusTime: number | null;
				asOf: { time: number; label: string } | null;
			};
			expect(props.markers).toHaveLength(1);
			expect(props.markers[0]).toMatchObject({ direction: "buy" });
			// 定位与水位线都按 UTC 日锚定；下钻流保留源 run 的 as_of 水印（契约
			// receive-trade-drill），非下钻流才回落到当前图表决策时间。
			expect(props.initialFocusTime).toBe(Date.parse("2026-03-09T00:00:00Z") / 1000);
			expect(props.asOf).not.toBeNull();
			expect(props.asOf?.time).toBe(Date.parse("2026-03-27T00:00:00Z") / 1000);
			expect(props.asOf?.label).toContain("as_of 2026-03-27");
			expect(props.asOf?.label).toContain("回测下钻 sys-fx-nav-001");
			expect(scrollSpy).toHaveBeenCalledWith({ block: "nearest" });
			rendered.unmount();
		} finally {
			HTMLElement.prototype.scrollIntoView = originalScroll;
		}
	});

	it("下钻状态条提供返回源运行的链接：成交定位标的与日期后可以返回", async () => {
		const view = render(
			<InstrumentChartView
				id="1000001"
				drill={{ date: "2026-03-09", runId: "sys-fx-nav-001", asOf: "2026-03-27", direction: "sell" }}
			/>,
			{ wrapper: createWrapper() },
		);
		await screen.findByTestId("cockpit-stub");
		const chip = await screen.findByTestId("drill-focus-1000001");
		const back = within(chip).getByRole("link", { name: "返回回测 sys-fx-nav-001" });
		expect(back).toHaveAttribute("href", "/research/backtests/sys-fx-nav-001");
		// 无下钻上下文时不出现该入口（不虚构来源）
		view.unmount();
		render(<InstrumentChartView id="1000001" />, { wrapper: createWrapper() });
		await screen.findByTestId("cockpit-stub");
		expect(screen.queryByRole("link", { name: /返回回测/ })).not.toBeInTheDocument();
	});

	it("以蜡烛形态喂给图表 shell 并展示 Primary Answer 关键数字", async () => {
		render(<InstrumentChartView id="1000001" />, { wrapper: createWrapper() });
		await screen.findByTestId("cockpit-stub");
		const props = cockpitProps.at(-1) as {
			series: Array<{
				id: string;
				kind: string;
				bars: Array<{ open: number; high: number; low: number; close: number; volume: number }>;
			}>;
		};
		expect(props.series[0]!.id).toBe("ohlc");
		expect(props.series[0]!.kind).toBe("candle");
		// mock 两根日 K（03-09/03-10），OHLCV 完整进入 view model
		expect(props.series[0]!.bars).toHaveLength(2);
		expect(props.series[0]!.bars[1]).toMatchObject({ open: 1744.6, close: 1750.2, volume: 3210000 });
		const watermark = cockpitProps.at(-1) as { asOf: { label: string } | null };
		expect(watermark.asOf?.label).toContain("行情决策 2026-03-10T08:00:00Z");

		const scope = await screen.findByText(/2026-03-10 收盘/);
		expect(scope.closest("[data-primary-answer]")).not.toBeNull();
		expect(screen.getByText("1750.20")).toBeInTheDocument();
		expect(screen.getByText(/\+3\.90/)).toBeInTheDocument();
		expect(screen.getByText(/1732\.10–1768\.80/)).toBeInTheDocument();
		expect(screen.getByText(/快照 bars-exact-1/)).toBeInTheDocument();
		expect(screen.getByText(/价格可得 2026-03-10/)).toBeInTheDocument();
	});

	it.each([true, false])("空行情仍独立显示缺口状态：%s", async (gap) => {
		server.use(
			http.get("/api/v1/instruments/:id/chart", () =>
				HttpResponse.json({
					data: {
						instrument_id: 1000001,
						period: "daily",
						adjustment: "none",
						as_of: "2026-03-10T08:00:00Z",
						knowledge_cutoff: "2026-03-10T08:00:00Z",
						publication_cutoff: "2026-03-10T08:00:00Z",
						timezone: "Asia/Shanghai",
						calendar_snapshot_ids: ["calendar-exact-1"],
						source_snapshot_ids: [],
						sources: [],
						latest_price_date: null,
						stale_reason: gap ? "no_visible_price" : null,
						missing_sessions: gap ? ["2026-03-10"] : [],
						bars: [],
					},
				}),
			),
		);
		render(<InstrumentChartView id="1000001" />, { wrapper: createWrapper() });
		await screen.findByText(/所选日期范围没有可见行情/);
		expect(screen.getByTestId("cockpit-stub")).toBeInTheDocument();
		if (gap) {
			expect(screen.getByText(/数据截至 — · 当前没有可见价格/)).toBeInTheDocument();
			expect(screen.getByTestId("stale-indicator")).toBeInTheDocument();
			// 长缺口收敛为摘要行：默认折叠（主图优先），展开后仍见完整逐日清单
			const gaps = screen.getByTestId("chart-gaps-1000001");
			expect(gaps).toHaveTextContent("缺失交易日 1 天（展开查看）");
			// 折叠态：日期在 DOM 中但不可见（text.content 断言会穿透折叠，用可见性）
			expect(within(gaps).getByText("2026-03-10")).not.toBeVisible();
			const user = userEvent.setup();
			await user.click(within(gaps).getByText("缺失交易日 1 天（展开查看）"));
			expect(within(gaps).getByText("2026-03-10")).toBeVisible();
		} else {
			// 空范围且不陈旧：没有截至日可标，交给空状态文案
			expect(screen.queryByText(/数据截至/)).not.toBeInTheDocument();
			expect(screen.queryByText(/当前没有可见价格/)).not.toBeInTheDocument();
			expect(screen.queryByTestId("chart-gaps-1000001")).not.toBeInTheDocument();
		}
	});

	it("周线切换消费服务端周桶与 partial", async () => {
		const user = userEvent.setup();
		render(<InstrumentChartView id="1000001" />, { wrapper: createWrapper() });
		await screen.findByTestId("cockpit-stub");
		await user.click(screen.getByRole("button", { name: "周" }));
		const props = cockpitProps.at(-1) as { series: Array<{ bars: unknown[] }> };
		expect(props.series[0]!.bars).toHaveLength(1);
		expect(await screen.findByText(/部分周期不完整/)).toBeInTheDocument();
	});

	it("复权切换触发重新取数（查询键携带 adjustment）", async () => {
		const user = userEvent.setup();
		render(<InstrumentChartView id="1000001" />, { wrapper: createWrapper() });
		await screen.findByTestId("cockpit-stub");
		await user.click(screen.getByTestId("chart-range-adj-popover-trigger"));
		await user.click(screen.getByRole("button", { name: "前复权" }));
		await screen.findByText(/复权：qfq/);
	});

	it("休市后旧价格日不被浏览器自然日误判为 stale", async () => {
		render(<InstrumentChartView id="1000001" />, { wrapper: createWrapper() });
		await screen.findByTestId("cockpit-stub");
		// 截至哪天由服务端给出并标出；旧价格日本身不算 stale
		expect(screen.getByText(/日线截至 2026-03-10 收盘/)).toBeInTheDocument();
		expect(screen.queryByTestId("stale-indicator")).not.toBeInTheDocument();
	});

	it("观察日上下文锚定截至日期并以同一观察日进入图表请求", async () => {
		const user = userEvent.setup();
		const requested: Array<{ end_date: string; start_date: string }> = [];
		server.use(
			http.get("/api/v1/instruments/:id/chart", ({ request }) => {
				const query = new URL(request.url).searchParams;
				requested.push({
					end_date: query.get("end_date") ?? "",
					start_date: query.get("start_date") ?? "",
				});
				return HttpResponse.json({
					data: {
						instrument_id: 1000001,
						period: "daily",
						adjustment: "none",
						as_of: "2026-03-10T08:00:00Z",
						knowledge_cutoff: "2026-03-10T08:00:00Z",
						publication_cutoff: "2026-03-10T08:00:00Z",
						timezone: "Asia/Shanghai",
						calendar_snapshot_ids: ["calendar-exact-1"],
						source_snapshot_ids: ["bars-exact-1", "bars-exact-2"],
						sources: ["tushare"],
						latest_price_date: "2026-03-10",
						stale_reason: null,
						missing_sessions: [],
						bars: [
							{
								trade_date: "2026-03-09",
								first_trade_date: "2026-03-09",
								last_trade_date: "2026-03-09",
								open: 1752,
								high: 1760,
								low: 1732.1,
								close: 1746.3,
								volume: 3140000,
								amount: 5490000000,
								source_snapshot_ids: ["bars-exact-1"],
								available_at: "2026-03-10T08:00:00Z",
								published_at: "2026-03-10T08:00:00Z",
								partial: false,
							},
							{
								trade_date: "2026-03-10",
								first_trade_date: "2026-03-10",
								last_trade_date: "2026-03-10",
								open: 1744.6,
								high: 1768.8,
								low: 1738.4,
								close: 1750.2,
								volume: 3210000,
								amount: 5632000000,
								source_snapshot_ids: ["bars-exact-2"],
								available_at: "2026-03-10T08:00:00Z",
								published_at: "2026-03-10T08:00:00Z",
								partial: false,
							},
						],
					},
				});
			}),
		);
		render(<InstrumentChartView id="1000001" observeDate="2026-03-10" />, { wrapper: createWrapper() });
		await screen.findByTestId("cockpit-stub");
		// 观察锚点：进入工作面携带的观察日成为图表截至日期与请求边界。
		expect(requested.at(-1)).toMatchObject({ end_date: "2026-03-10" });
		const chip = screen.getByTestId("observe-anchor-1000001");
		expect(chip).toHaveAttribute("data-state", "observe-anchor");
		expect(chip.textContent).toContain("2026-03-10");
		// Primary Answer 与自选行情列同日同收盘（表图数字对齐）。
		expect(screen.getByText("1750.20")).toBeInTheDocument();
		expect(screen.getByText(/2026-03-10 收盘/)).toBeInTheDocument();
		await user.click(screen.getByTestId("chart-range-adj-popover-trigger"));
		expect(screen.getByLabelText("截至日期")).toHaveValue("2026-03-10");
		expect(screen.getAllByText(/快照 bars-exact-1, bars-exact-2/).length).toBeGreaterThan(0);
	});

	it("非法观察日不锚定，回落到默认窗口不封死页面", async () => {
		const user = userEvent.setup();
		render(<InstrumentChartView id="1000001" observeDate="not-a-date" />, { wrapper: createWrapper() });
		await screen.findByTestId("cockpit-stub");
		expect(screen.queryByTestId("observe-anchor-1000001")).not.toBeInTheDocument();
		// 默认窗口仍是合法日期（上海今天），非法参数不进入请求边界。
		await user.click(screen.getByTestId("chart-range-adj-popover-trigger"));
		const endInput = screen.getByLabelText("截至日期") as HTMLInputElement;
		expect(endInput.value).toMatch(/^\d{4}-\d{2}-\d{2}$/);
		expect(endInput.value).not.toBe("not-a-date");
	});

	it("形似合法的假观察日（2026-13-45）不进入日期算术，不炸渲染", async () => {
		const user = userEvent.setup();
		render(<InstrumentChartView id="1000001" observeDate="2026-13-45" />, { wrapper: createWrapper() });
		await screen.findByTestId("cockpit-stub");
		expect(screen.queryByTestId("observe-anchor-1000001")).not.toBeInTheDocument();
		await user.click(screen.getByTestId("chart-range-adj-popover-trigger"));
		const endInput = screen.getByLabelText("截至日期") as HTMLInputElement;
		expect(endInput.value).toMatch(/^\d{4}-\d{2}-\d{2}$/);
		expect(endInput.value).not.toBe("2026-13-45");
	});

	it("手动改期后锚定条如实转「已手动覆盖」，不再宣称 K 线截至锚点日", async () => {
		const user = userEvent.setup();
		render(<InstrumentChartView id="1000001" observeDate="2026-03-10" />, { wrapper: createWrapper() });
		await screen.findByTestId("cockpit-stub");
		const chip = screen.getByTestId("observe-anchor-1000001");
		expect(chip.textContent).toContain("K 线截至该日");
		expect(chip.textContent).not.toContain("已手动覆盖");
		await user.click(screen.getByTestId("chart-range-adj-popover-trigger"));
		await user.clear(screen.getByLabelText("截至日期"));
		await user.type(screen.getByLabelText("截至日期"), "2026-03-06");
		expect(chip.textContent).not.toContain("K 线截至该日");
		expect(chip.textContent).toContain("截至日期已手动覆盖");
	});

	it("指标开关把 MA overlay 与 MACD/RSI 副图喂给图表 shell，并持久化选择", async () => {
		const user = userEvent.setup();
		const view = render(<InstrumentChartView id="1000001" />, { wrapper: createWrapper() });
		await screen.findByTestId("cockpit-stub");
		const propsBefore = cockpitProps.at(-1) as { overlays?: unknown[]; subPanes?: unknown[] };
		expect(propsBefore.overlays ?? []).toHaveLength(0);

		await user.click(screen.getByTestId("chart-indicators-popover-trigger"));
		await user.click(screen.getByTestId("indicator-toggle-ma"));
		await user.click(screen.getByTestId("indicator-toggle-macd"));
		await user.click(screen.getByTestId("indicator-toggle-rsi"));

		const props = await waitForCockpit(
			(next) => (next.overlays ?? []).length === 3 && (next.subPanes ?? []).length === 2,
		);
		// 导出范围说明（视觉门 V4②）：叠加线在图有图例身份，但不入 CSV 导出。
		expect(props.identity?.dataSourceName).toContain("叠加线不入 CSV 导出");
		expect(screen.getByText(/CSV 导出仅含 K 线；叠加线（MA\/轨道\/净值）不入导出/)).toBeInTheDocument();
		const overlayIds = (props.overlays as Array<{ id: string }>).map((overlay) => overlay.id);
		expect(overlayIds).toEqual(["ma_5", "ma_20", "ma_60"]);
		const paneIds = (props.subPanes as Array<{ id: string }>).map((pane) => pane.id);
		expect(paneIds).toEqual(["macd", "rsi"]);
		expect(localStorage.getItem("ditto.instrument-chart-indicators.v1")).toContain('"ma":true');

		// 卸载重挂载后选择保持（页面级持久化）
		view.unmount();
		render(<InstrumentChartView id="1000001" />, { wrapper: createWrapper() });
		await screen.findByTestId("cockpit-stub");
		expect((await waitForCockpit((next) => (next.overlays ?? []).length === 3)).overlays).toHaveLength(3);
	});

	it("ETF 净值不可得时显式提示而非隐藏（nav 开关存在）", async () => {
		const user = userEvent.setup();
		const requests: string[] = [];
		server.use(
			http.get("/api/v1/instruments/:id/etf-nav", ({ request }) => {
				requests.push(request.url);
			}),
		);

		render(<InstrumentChartView id="1000004" />, { wrapper: createWrapper() });
		await screen.findByTestId("cockpit-stub");
		await user.click(screen.getByTestId("chart-indicators-popover-trigger"));
		expect(requests).toHaveLength(0);
		await user.click(screen.getByTestId("indicator-toggle-nav"));
		const badge = await screen.findByText("净值数据不可得", { exact: false });
		expect(badge).toBeInTheDocument();
		// #628：覆盖限制随数据传播——库尾测量窗口可见，空数据≠不覆盖
		expect(badge.textContent).toContain("库内至 2026-10-26");
		expect(requests).toHaveLength(1);
		expect(requests[0]).toContain("/1000004/etf-nav");
		expect(requests[0]).toContain("phase=POST_CLOSE");
	});

	it("支持 PA Swing / ICT FVG / RVOL / 主力净流开关（默认关闭）及 [ / ] 逐根推演回放", async () => {
		const user = userEvent.setup();
		render(<InstrumentChartView id="1000001" />, { wrapper: createWrapper() });
		await screen.findByTestId("cockpit-stub");

		await user.click(screen.getByTestId("chart-indicators-popover-trigger"));
		expect(screen.getByTestId("indicator-toggle-swing")).not.toBeChecked();
		expect(screen.getByTestId("indicator-toggle-fvg")).not.toBeChecked();
		expect(screen.getByTestId("indicator-toggle-rvol")).not.toBeChecked();
		expect(screen.getByTestId("indicator-toggle-smartMoney")).not.toBeChecked();

		await user.click(screen.getByTestId("indicator-toggle-swing"));
		await user.click(screen.getByTestId("indicator-toggle-fvg"));
		await user.click(screen.getByTestId("indicator-toggle-rvol"));
		await user.click(screen.getByTestId("indicator-toggle-smartMoney"));
		expect(screen.getByTestId("indicator-toggle-swing")).toBeChecked();
		expect(screen.getByTestId("indicator-toggle-fvg")).toBeChecked();
		expect(screen.getByTestId("indicator-toggle-rvol")).toBeChecked();
		expect(screen.getByTestId("indicator-toggle-smartMoney")).toBeChecked();

		await user.click(screen.getByTestId("instrument-bar-replay-toggle"));
		expect(screen.getByTestId("instrument-bar-replay-toggle")).toHaveTextContent("退出");
		await user.click(screen.getByTestId("instrument-bar-replay-toggle"));
		expect(screen.getByTestId("instrument-bar-replay-toggle")).toHaveTextContent("逐根推演");
	});

	it("支持基准对比叠加（沪深300）与 1+2 非对称主从多图布局切换", async () => {
		const user = userEvent.setup();
		render(<InstrumentChartView id="1000001" />, { wrapper: createWrapper() });
		await screen.findByTestId("cockpit-stub");

		await user.selectOptions(screen.getByTestId("chart-benchmark-select"), "hs300");
		await waitForCockpit(
			(next) =>
				Array.isArray((next as { comparisonSeries?: unknown[] }).comparisonSeries) &&
				((next as { comparisonSeries?: unknown[] }).comparisonSeries?.length ?? 0) > 0,
		);

		await user.click(screen.getByRole("button", { name: "1+2 主从" }));
		expect(screen.getByTestId("chart-multi-layout-1-plus-2")).toBeInTheDocument();
		expect(screen.getByTestId("multi-sync-time")).toHaveAttribute("aria-pressed", "true");
		await user.click(screen.getByTestId("multi-sync-range"));
		expect(screen.getByTestId("multi-sync-range")).toHaveAttribute("aria-pressed", "true");
		await user.click(screen.getByTestId("multi-sync-symbol"));
		expect(screen.getByTestId("multi-sync-symbol")).toHaveAttribute("aria-pressed", "true");
		await user.selectOptions(screen.getByTestId("chart-benchmark-select"), "zz1000");
		expect(await screen.findByTestId("chart-benchmark-status")).toHaveTextContent("未在主表就绪");
		await user.selectOptions(screen.getByTestId("chart-benchmark-select"), "none");
		expect(screen.getByTestId("instrument-multi-bench-empty")).toBeInTheDocument();
	});
});

function waitForCockpit(
	predicate: (props: { overlays?: unknown[]; subPanes?: unknown[]; identity?: { dataSourceName: string } }) => boolean,
): Promise<{ overlays?: unknown[]; subPanes?: unknown[]; identity?: { dataSourceName: string } }> {
	return new Promise((resolve, reject) => {
		const started = Date.now();
		const tick = () => {
			const props = cockpitProps.at(-1) as {
				overlays?: unknown[];
				subPanes?: unknown[];
				identity?: { dataSourceName: string };
			};
			if (props && predicate(props)) {
				resolve(props);
				return;
			}
			if (Date.now() - started > 4000) {
				reject(new Error("cockpit props predicate timeout"));
				return;
			}
			setTimeout(tick, 50);
		};
		tick();
	});
}

describe("InstrumentHubPage overlays", () => {
	it("sends instrument, observeDate, and technical snapshot identity to Factor Lab without legacy selectionRunId", () => {
		render(
			<InstrumentPageOverlays
				active="send-research"
				instrumentId="2001724"
				observeDate="2026-06-05"
				onAddWatchlist={() => undefined}
				onClose={() => undefined}
				technicalEvidence={{
					instrumentId: "2001724",
					observeDate: "2026-06-05",
					snapshotId: "technical-analysis:sha256:technical",
				}}
			/>,
		);

		expect(screen.getByText("technical-analysis:sha256:technical")).toBeInTheDocument();
		expect(screen.getByText("2026-06-05")).toBeInTheDocument();
		const link = screen.getByRole("link", { name: "打开因子实验室" });
		expect(link).toHaveAttribute("href", expect.stringContaining("/research/factors?"));
		expect(link).toHaveAttribute("href", expect.stringContaining("instrumentId=2001724"));
		expect(link).toHaveAttribute("href", expect.stringContaining("observeDate=2026-06-05"));
		expect(link).toHaveAttribute(
			"href",
			expect.stringContaining("technicalSnapshotId=technical-analysis%3Asha256%3Atechnical"),
		);
	});

	it("constrains the technical tab to the object-hub viewport so its evidence remains scrollable", async () => {
		render(<InstrumentHubPage search={{ observeDate: "2026-06-05", tab: "technical" }} />, {
			wrapper: createWrapper(),
		});
		// The hub waits for identity before mounting any view, so the panel arrives asynchronously.
		expect(await screen.findByRole("tabpanel", { name: "技术证据" })).toHaveClass(
			"h-full",
			"min-h-0",
			"overflow-hidden",
		);
	});

	it("persists the exact instrument identity to the workstation watchlist", async () => {
		let upsertedId: string | null = null;
		server.use(
			http.put("/api/v1/markets/watchlist/items/:instrumentId", ({ params }) => {
				upsertedId = String(params["instrumentId"]);
				return HttpResponse.json({
					data: {
						instrument_id: 1000001,
						ticker: "600519",
						name: "贵州茅台",
						asset_class: "stock",
						exchange: "SSE",
						group_tag: "核心观察",
						sort_order: 1,
						added_at: "2026-03-10T08:00:00Z",
						updated_at: "2026-03-10T08:00:00Z",
					},
				});
			}),
		);
		const user = userEvent.setup();
		render(<InstrumentHubPage />, { wrapper: createWrapper() });
		await user.click(await screen.findByRole("button", { name: "加入自选" }));
		expect(screen.getByRole("dialog", { name: "加入自选" })).toHaveTextContent("1000001");
		await user.click(screen.getByRole("button", { name: "确认加入本机自选" }));
		await expect(screen.findByText(/已加入自选股/)).resolves.toBeInTheDocument();
		expect(upsertedId).toBe("1000001");
	});
});
