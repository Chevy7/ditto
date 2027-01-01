import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { createElement, type ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { mockBacktestReport, mockBacktestRuns, mockBacktestTrades } from "@/mocks/fixtures/backtest";
import { backtestHandlers } from "@/mocks/handlers/backtest";
import { server } from "@/test/setup-msw";

// jsdom 无法承载 fancy-canvas：barrel 级同步 stub ChartCockpit，捕获 props 断言喂养数据。
const cockpitProps: Array<Record<string, unknown>> = [];
vi.mock("@/components/chart", () => ({
	ChartCockpit: (props: Record<string, unknown>) => {
		cockpitProps.push(props);
		return createElement("div", {
			"data-testid": "chart-cockpit-stub",
			"data-chart-panes": String(1 + ((props["subPanes"] as unknown[] | undefined)?.length ?? 0)),
		});
	},
}));

import { mapBacktestReport } from "../api/backtests";
import { BacktestAuditView } from "./backtest-audit-view";
import { BacktestCompareCommonWindow, CaliberTable } from "./backtest-compare-caliber-table";
import { BacktestKpiStrip } from "./backtest-kpi-strip";
import { BacktestListPage } from "./backtest-list-page";
import { BacktestOverview } from "./backtest-overview";
import { BacktestReturnsView } from "./backtest-returns-view";
import { BacktestTrades } from "./backtest-trades";
import { BacktestUsage } from "./backtest-usage";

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
	server.use(...backtestHandlers);
	cockpitProps.length = 0;
});

describe("Backtest route page contract handoffs", () => {
	it("比较口径和共同区间可按键核对同前后缀的完整运行编号", async () => {
		const user = userEvent.setup();
		const ids = ["a".repeat(64), `aaaaaaaaaaaa${"b".repeat(44)}aaaaaaaa`];
		const values = {
			assetPool: null,
			currency: "CNY",
			period: "2026-04-13 → 2026-06-05",
			returnDefinition: null,
			feePolicy: null,
			engineVersion: null,
		};
		render(
			<>
				<CaliberTable
					facts={ids.map((runId) => ({ runId, values }))}
					members={ids}
					excluded={[]}
					unverifiedAxes={["assetPool", "returnDefinition", "feePolicy", "engineVersion"]}
					reports={new Map()}
				/>
				<BacktestCompareCommonWindow
					commonStart="2026-05-11"
					commonEnd="2026-05-12"
					onCommonStartChange={vi.fn()}
					onCommonEndChange={vi.fn()}
					commonRequested
					exportPending={false}
					commonWindow={{
						start: "2026-05-11",
						end: "2026-05-12",
						sessions: 2,
						rows: ids.map((runId) => ({ runId, returnLabel: "+1.00%", openingNav: 100 })),
					}}
					commonWindowUnavailable={null}
				/>
			</>,
		);
		const table = screen.getByTestId("multi-run-caliber");
		for (const element of [table, screen.getByRole("region", { name: "共同区间收益" })]) {
			const area = within(element);
			const toggles = area.getAllByRole("button", { name: "aaaaaaaaaaaa…aaaaaaaa" });
			expect(toggles).toHaveLength(2);
			for (const [index, toggle] of toggles.entries()) {
				if (element === table) expect(toggle.closest("tr")).toHaveAttribute("data-run-id", ids[index]);
				toggle.focus();
				await user.keyboard("{Enter}");
				await user.tab();
				expect(area.getByRole("button", { name: "复制完整标识" })).toHaveFocus();
				await user.keyboard("{Enter}");
				expect(await navigator.clipboard.readText()).toBe(ids[index]);
				await user.click(toggle);
			}
			expect(element.querySelector("button button, a button")).toBeNull();
		}
	});

	it("长来源和研究快照保留命名空间，键盘展开和复制取回各自完整原串", async () => {
		const user = userEvent.setup();
		const digest = "6599e3c1069fac0c1b75849dc44b3635d8867cc84e2e064b72bacbfc3b806ba0";
		render(
			<BacktestUsage
				report={mapBacktestReport({
					...mockBacktestReport,
					strategy_promotion: {
						data_catalog_identities: [
							`catalog:${digest}`,
							{ instrument_id: 100001, source_snapshot_id: `snapshot:${digest}`, data_hash: `sha256:${digest}` },
						],
						research_snapshot_id: `research:${digest}`,
					},
				})}
			/>,
		);
		await user.click(screen.getByText("样本范围、来源与已知限制"));
		const panel = screen.getByRole("complementary", { name: "回测使用边界" });
		expect(panel).not.toHaveTextContent(digest);
		for (const namespace of ["catalog", "snapshot", "sha256", "research"]) {
			const value = `${namespace}:${digest}`;
			const toggle = screen.getByRole("button", { name: `${namespace}:6599e3c1069f…3b806ba0` });
			await user.tab();
			expect(toggle).toHaveFocus();
			await user.keyboard("{Enter}");
			expect(screen.getByText(value)).toBeVisible();
			await user.tab();
			expect(screen.getByRole("button", { name: "复制完整标识" })).toHaveFocus();
			await user.keyboard("{Enter}");
			expect(await navigator.clipboard.readText()).toBe(value);
			await user.tab({ shift: true });
			await user.keyboard("{Enter}");
			expect(panel).not.toHaveTextContent(digest);
		}
		expect(panel.querySelector("button button, a button")).toBeNull();
	});

	it("逐标的核对同一快照的不同数据摘要，同时读到费用、时间守卫及空值", async () => {
		const user = userEvent.setup();
		const source = {
			source_snapshot_id: "lake:eq_bar_daily:gen-2",
			source: "backtest:data_feed",
			date_range: ["2026-04-13", "2026-06-05"],
		};
		render(
			<BacktestUsage
				report={mapBacktestReport({
					...mockBacktestReport,
					strategy_promotion: {
						data_catalog_identities: [
							{ ...source, instrument_id: 100001, data_hash: "sha256:fb4f984a703bd41c" },
							{ ...source, instrument_id: 100012, data_hash: "sha256:e3da9f7ee50e51d1" },
						],
						cost_model: { total_fees: 384.0851457, cost_drag: 0 },
						research_snapshot_id: null,
						effective_parameters: [],
					},
					pit_policy: { guard: { allow_future: false, missing: null }, unsafe_time_policy: "" },
				})}
			/>,
		);
		await user.click(screen.getByText("样本范围、来源与已知限制"));
		const panel = screen.getByRole("complementary", { name: "回测使用边界" });
		expect(panel).not.toHaveTextContent("[object Object]");
		expect(screen.getAllByText("lake:eq_bar_daily:gen-2")).toHaveLength(2);
		expect(screen.getAllByText("2026-04-13 至 2026-06-05")).toHaveLength(2);
		expect(screen.getByText("sha256:fb4f984a703bd41c").closest("li")).toHaveTextContent("100001");
		expect(screen.getByText("sha256:e3da9f7ee50e51d1").closest("li")).toHaveTextContent("100012");
		for (const text of ["2026-04-13", "2026-06-05", "384.0851457", "cost_drag", "allow_future", "false", "[]", '""']) {
			expect(panel).toHaveTextContent(text);
		}
		expect(screen.getByText("0")).toBeVisible();
	});
	it("审计载荷展开后可核嵌套值，不能只显示字段名或数组下标", async () => {
		const user = userEvent.setup();
		server.use(
			http.get("/api/v1/backtests/runs/bt-001/audit", () =>
				HttpResponse.json({
					data: [
						{
							id: 3,
							run_id: "bt-001",
							record_type: "backtest.completed",
							trade_date: "2026-06-05",
							created_at: "2026-06-05T10:10:00Z",
							instrument_id: null,
							payload: {
								policy: { code: "not_certified", enabled: false },
								items: [{ quantity: 300 }, {}, null, "skipped"],
							},
						},
					],
				}),
			),
		);
		render(<BacktestAuditView jobId="bt-001" />, { wrapper: createWrapper() });
		await user.click(await screen.findByText("查看明细"));
		const evidence = screen.getByText("查看明细").parentElement;
		for (const text of ["not_certified", "false", "300", "{}", "—", "skipped"]) {
			expect(evidence).toHaveTextContent(text);
		}
	});

	it("长来源清单分段可查，切报告从第一条开始且不显示原报告数据", async () => {
		const user = userEvent.setup();
		function report(id: string) {
			return mapBacktestReport({
				...mockBacktestReport,
				run_id: id,
				strategy_promotion: {
					data_catalog_identities: Array.from({ length: 13 }, (_, i) => ({ source_snapshot_id: `${id}-source-${i}` })),
				},
				pit_policy: {},
			});
		}
		const { rerender } = render(<BacktestUsage report={report("one")} />);
		await user.click(screen.getByText("样本范围、来源与已知限制"));
		const next = screen.getByRole("button", { name: "下一页" });
		expect(screen.queryByText("one-source-12")).not.toBeInTheDocument();
		await user.click(next);
		expect(screen.getByText("one-source-12")).toBeVisible();
		expect(next).toBeDisabled();
		await user.click(screen.getByRole("button", { name: "上一页" }));
		expect(screen.getByText("one-source-0")).toBeVisible();
		await user.click(next);
		rerender(<BacktestUsage report={report("two")} />);
		expect(screen.getByText("two-source-0")).toBeVisible();
		expect(screen.queryByText("one-source-12")).not.toBeInTheDocument();
	});

	it("covers BacktestListPage route composition", async () => {
		render(<BacktestListPage />, { wrapper: createWrapper() });

		expect(await screen.findByRole("region", { name: "受控回测目录" })).toBeInTheDocument();
		expect(screen.getByText("回测记录与绩效对比")).toBeInTheDocument();
		expect(screen.getByRole("complementary", { name: "回测运行详情" })).toBeInTheDocument();
	});

	it("renders BacktestUsage cleanly for both undefined and populated metadata dictionaries", async () => {
		const { rerender } = render(<BacktestUsage report={undefined} />);
		expect(screen.getAllByText("未记录").length).toBeGreaterThanOrEqual(2);
		expect(screen.queryByText(/输入并集摘要/)).toBeNull();

		rerender(
			<BacktestUsage
				report={{
					runId: "bt-usage-1",
					periodStart: "2025-01-01",
					periodEnd: "2025-12-31",
					initialCash: 100000,
					finalNav: 1.05,
					rebalanceFreq: "monthly",
					engineVersion: "2.0",
					alphaStats: null,
					tradeStats: null,
					yearlyPerformance: null,
					yearlyDroppedRows: 0,
					usageContext: {
						intendedUse: "research_protocol",
						historicalAvailability: "not_certified",
						samplePool: "recorded_input_union",
						inputInstrumentIds: [2, 1],
						limitations: ["仅限研究"],
					},
					strategyPromotion: { strategy_version: "v1.0", note: null },
					pitPolicy: { cutoff: "POST_CLOSE", certified: null },
				}}
			/>,
		);
		expect(screen.getByText("strategy_version")).toBeInTheDocument();
		expect(screen.getByText("v1.0")).toBeInTheDocument();
		expect(screen.getByText("cutoff")).toBeInTheDocument();
		expect(screen.getByText("POST_CLOSE")).toBeInTheDocument();
		const user = userEvent.setup();
		await user.click(screen.getByText("样本范围、来源与已知限制"));
		expect(screen.getByText(/区间输入并集 2 只/)).toHaveTextContent("不能据此判断逐日成员相同");
		await user.click(await screen.findByRole("button", { name: "输入并集摘要" }));
		expect(screen.getByText("17f8af97ad4a7f7639a4c9171d5185cbafb85462877a4746c21bdb0a4f940ca0")).toBeVisible();
	});
});

describe("BacktestKpiStrip", () => {
	it("渲染 KPI 指标", async () => {
		render(<BacktestKpiStrip jobId="bt-001" />, { wrapper: createWrapper() });
		await expect(screen.findByText("Sharpe")).resolves.toBeInTheDocument();
		await expect(screen.findByText(/1.82/)).resolves.toBeInTheDocument();
		await expect(screen.findByText("58.3%")).resolves.toBeInTheDocument();
	});

	it("显示年化收益", async () => {
		render(<BacktestKpiStrip jobId="bt-001" />, { wrapper: createWrapper() });
		await expect(screen.findByText("年化收益")).resolves.toBeInTheDocument();
		await expect(screen.findByText(/18.2%/)).resolves.toBeInTheDocument();
	});
});

describe("BacktestTrades", () => {
	it("waits for saved trades when a live run completes", async () => {
		let completed = false;
		let reads = 0;
		server.use(
			http.get("/api/v1/backtests/runs/bt-001", () =>
				HttpResponse.json({ data: { ...mockBacktestRuns[0], status: completed ? "completed" : "running" } }),
			),
			http.get("/api/v1/backtests/runs/bt-001/trades", () => {
				reads++;
				const data = completed ? mockBacktestTrades : [];
				return HttpResponse.json({ data, pagination: { total: data.length, offset: 0, limit: 20, has_more: false } });
			}),
		);
		render(<BacktestTrades jobId="bt-001" />, { wrapper: createWrapper() });
		expect(await screen.findByText("成交记录将在回测报告保存后可读。")).toBeInTheDocument();
		expect(reads).toBe(0);
		completed = true;
		expect(await screen.findByText("显示 1–2 / 2 笔已平仓交易", undefined, { timeout: 4000 })).toBeInTheDocument();
		expect(reads).toBe(1);
	});

	it("渲染受控成交列", async () => {
		render(<BacktestTrades jobId="bt-001" />, { wrapper: createWrapper() });
		await expect(screen.findByText("标的")).resolves.toBeInTheDocument();
		expect(screen.getByText("盈亏")).toBeInTheDocument();
	});

	it("仅显示契约提供的 instrument identity", async () => {
		render(<BacktestTrades jobId="bt-001" />, { wrapper: createWrapper() });
		await expect(screen.findByText("标的 #600519")).resolves.toBeInTheDocument();
		expect(screen.getByText("标的 #300750")).toBeInTheDocument();
		expect(screen.queryByText("贵州茅台")).not.toBeInTheDocument();
	});

	it("打开成交证据抽屉：精确身份 + 时点过滤的审计证据行", async () => {
		render(<BacktestTrades jobId="bt-001" />, { wrapper: createWrapper() });
		const evidenceButton = await screen.findByTestId("trade-evidence-600519-2025-03-03");
		await userEvent.click(evidenceButton);
		await expect(screen.findByText("成交证据下钻")).resolves.toBeInTheDocument();
		// 精确成交身份（Entry/Exit/PnL）
		expect(screen.getByText(/2025-03-03 @ 1500\.0000/)).toBeInTheDocument();
		// 审计证据按标的+日期过滤（mock 中 600519 @2025-04-03 命中）
		const rows = await screen.findByTestId("trade-evidence-rows");
		expect(rows.textContent).toContain("2025-04-03");
		expect(rows.textContent).not.toContain("2025-09-18");
	});

	it("抽屉的 K 线定位链接携带跨域跳转上下文（对象/原因/知识时间/方向）", async () => {
		render(<BacktestTrades jobId="bt-001" />, { wrapper: createWrapper() });
		await userEvent.click(await screen.findByTestId("trade-evidence-600519-2025-03-03"));
		const buyLink = await screen.findByTestId("drill-link-buy-600519-2025-03-03");
		expect(buyLink).toHaveAttribute(
			"href",
			expect.stringContaining("/instruments/600519?tab=chart&focusDate=2025-03-03"),
		);
		const href = buyLink.getAttribute("href") ?? "";
		expect(href).toContain("drillRunId=bt-001");
		expect(href).toContain("drillDirection=buy");
		expect(href).toContain("drillAsOf=");
		const sellLink = screen.getByTestId("drill-link-sell-600519-2025-03-03");
		expect(sellLink.getAttribute("href")).toContain("focusDate=2025-04-03");
		expect(sellLink.getAttribute("href")).toContain("drillDirection=sell");
	});

	it("显示成交分页并按同一 run 导出全部交易", async () => {
		const rows = Array.from({ length: 205 }, (_, index) => ({
			...mockBacktestTrades[0],
			instrument_id: 600519 + index,
		}));
		const requests: number[] = [];
		server.use(
			http.get("/api/v1/backtests/runs/bt-001/trades", ({ request }) => {
				const { searchParams } = new URL(request.url);
				const offset = Number(searchParams.get("offset") ?? 0);
				const limit = Number(searchParams.get("limit") ?? 20);
				if (limit === 100) requests.push(offset);
				return HttpResponse.json({
					data: rows.slice(offset, offset + limit),
					pagination: { total: rows.length, offset, limit, has_more: offset + limit < rows.length },
				});
			}),
		);
		const createObjectURL = vi.fn<(blob: Blob) => string>(() => "blob:trades");
		const revokeObjectURL = vi.fn();
		vi.stubGlobal("URL", Object.assign(class extends URL {}, { createObjectURL, revokeObjectURL }));
		const anchorClick = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
		try {
			render(<BacktestTrades jobId="bt-001" />, { wrapper: createWrapper() });
			await expect(screen.findByText("显示 1–20 / 205 笔已平仓交易")).resolves.toBeInTheDocument();
			await userEvent.click(screen.getByRole("button", { name: "下一页" }));
			await expect(screen.findByText("显示 21–40 / 205 笔已平仓交易")).resolves.toBeInTheDocument();
			await userEvent.click(screen.getByRole("button", { name: "导出全部已平仓交易 CSV" }));
			await waitFor(() => expect(createObjectURL).toHaveBeenCalledOnce());
			const blob = createObjectURL.mock.calls[0]?.[0];
			if (!blob) throw new Error("trades export did not produce a Blob");
			const csv = await blob.text();
			expect(csv).toContain("# run_id=bt-001");
			expect(csv).toContain("2025-04-03,600519,long,2025-03-03,1500,2025-04-03,1625,100,12500");
			expect(csv).toContain("2025-04-03,600723,long,2025-03-03,1500,2025-04-03,1625,100,12500");
			expect(csv).toContain("# coverage=");
			expect(
				csv
					.split("\r\n")
					.filter((line) => !line.startsWith("#"))
					.slice(1),
			).toHaveLength(205);
			expect(requests).toEqual([0, 100, 200]);
			const anchor = anchorClick.mock.instances.at(-1) as HTMLAnchorElement | undefined;
			expect(anchor?.download).toBe("bt-001-trades.csv");
		} finally {
			anchorClick.mockRestore();
			vi.unstubAllGlobals();
		}
	});
});

describe("BacktestOverview", () => {
	it("does not fetch a benchmark or show excess returns if report identity failed", async () => {
		let probes = 0;
		server.use(
			http.get("/api/v1/backtests/runs/bt-001/report", () =>
				HttpResponse.json({ detail: "identity mismatch" }, { status: 400 }),
			),
			http.get("/api/v1/backtests/runs/bt-001/benchmark", () => {
				probes++;
			}),
		);
		render(<BacktestOverview jobId="bt-001" />, { wrapper: createWrapper() });
		await screen.findByTestId("chart-cockpit-stub");
		await screen.findByText(/报告无法核对，暂停基准比较/);
		expect(probes).toBe(0);
		expect(screen.queryByText(/% · 复算/)).not.toBeInTheDocument();
		expect((cockpitProps.at(-1) as { series: { id: string }[] }).series.map((s) => s.id)).toEqual(["nav"]);
	});
	it("渲染净值 vs 基准叠加 + 超额与回撤副图", async () => {
		render(<BacktestOverview jobId="bt-001" />, { wrapper: createWrapper() });
		await expect(screen.findByText("净值 vs 基准")).resolves.toBeInTheDocument();
		const chart = await screen.findByTestId("chart-cockpit-stub");
		// 主图（净值+基准）+ 超额副图 + 回撤副图 = 3 panes
		expect(chart).toHaveAttribute("data-chart-panes", "3");
		const last = cockpitProps.at(-1) as {
			series: Array<{ id: string; label: string; bars: unknown[] }>;
			subPanes: Array<{ id: string }>;
			bands: unknown[];
		};
		expect(last.series.map((spec) => spec.id)).toEqual(["nav", "benchmark"]);
		expect(last.series.map((spec) => spec.label)).toEqual(["策略净值", "基准"]);
		expect(last.subPanes.map((pane) => pane.id)).toEqual(["excess", "drawdown"]);
		expect(last.bands.length).toBeGreaterThan(0);
		expect(last).toMatchObject({ identity: { dataSourceName: expect.stringContaining("严格历史可得性未认证") } });
	});

	it("显示策略与基准的独立末值", async () => {
		render(<BacktestOverview jobId="bt-001" />, { wrapper: createWrapper() });
		await expect(screen.findByText("1.1820")).resolves.toBeInTheDocument();
		await expect(screen.findByText("1.0740")).resolves.toBeInTheDocument();
	});

	it("水下曲线最深点与报告最大回撤同口径展示", async () => {
		render(<BacktestOverview jobId="bt-001" />, { wrapper: createWrapper() });
		await screen.findByText("净值 vs 基准");
		// mock nav: 1 → 1.041 回撤至 1.041/1.056−1 ≈ −1.42%
		await expect(screen.findByText("最深回撤（水下曲线）")).resolves.toBeInTheDocument();
		expect(screen.getByText("−1.42%")).toBeInTheDocument();
	});

	it("基准缺失（404）时明确标注未配置并只渲染策略净值", async () => {
		server.use(
			http.get("/api/v1/backtests/runs/bt-no-bench/report", () =>
				HttpResponse.json({ data: { ...mockBacktestReport, run_id: "bt-no-bench", benchmark_status: null } }),
			),
		);
		render(<BacktestOverview jobId="bt-no-bench" />, { wrapper: createWrapper() });
		await expect(screen.findByText("净值 vs 基准")).resolves.toBeInTheDocument();
		expect(await screen.findByText("本运行未配置基准（benchmark 未发布）")).toHaveAttribute(
			"data-state",
			"benchmark-unavailable",
		);
		const last = cockpitProps.at(-1) as {
			series: Array<{ id: string }>;
			subPanes: Array<{ id: string }>;
		};
		expect(last.series.map((spec) => spec.id)).toEqual(["nav"]);
		expect(last.subPanes.map((pane) => pane.id)).toEqual(["drawdown"]);
	});

	it("显示本次归档的基准缺口，同时保留策略净值", async () => {
		server.use(
			http.get("/api/v1/backtests/runs/bt-empty-bench/report", () =>
				HttpResponse.json({
					data: {
						...mockBacktestReport,
						run_id: "bt-empty-bench",
						benchmark_status: "unavailable",
						benchmark_gap: {
							benchmark_instrument_id: 2000001,
							benchmark_code: "000300.SH",
							missing_dates: ["2026-11-17"],
							reason: "missing_benchmark_close",
						},
					},
				}),
			),
		);
		render(<BacktestOverview jobId="bt-empty-bench" />, { wrapper: createWrapper() });
		await expect(
			screen.findByText(/基准 000300\.SH.*2026-11-17.*基准收益、年化 Alpha、Beta、跟踪误差和信息比率不可用/),
		).resolves.toBeInTheDocument();
		expect(screen.getByTestId("chart-cockpit-stub")).toBeInTheDocument();
	});

	it("基准已配置但行情无覆盖（200 空序列）时给出不可得状态", async () => {
		server.use(
			http.get("/api/v1/backtests/runs/bt-empty-bench/report", () =>
				HttpResponse.json({ data: { ...mockBacktestReport, run_id: "bt-empty-bench", benchmark_status: null } }),
			),
		);
		render(<BacktestOverview jobId="bt-empty-bench" />, { wrapper: createWrapper() });
		await expect(screen.findByText("净值 vs 基准")).resolves.toBeInTheDocument();
		expect(await screen.findByText("未找到冻结基准轨迹，无法复算")).toBeInTheDocument();
	});

	it("清晰区分基准四态：摘要0点待核 / 未配置基准 / 缺基准收盘价N日 / N点可复算", async () => {
		const navPoints = [
			{ trade_date: "2026-01-05", nav: 100 },
			{ trade_date: "2026-01-06", nav: 102 },
		];
		// 1. Summary present + 0 curve points
		server.use(
			http.get("/api/v1/backtests/runs/bt-b1/nav", () => HttpResponse.json({ data: navPoints })),
			http.get("/api/v1/backtests/runs/bt-b1/report", () =>
				HttpResponse.json({ data: { ...mockBacktestReport, run_id: "bt-b1", benchmark_status: null } }),
			),
			http.get("/api/v1/backtests/runs/bt-b1/benchmark", () =>
				HttpResponse.json({ data: { run_id: "bt-b1", dates: [], navs: [], benchmark_return: 0.092 } }),
			),
		);
		const v1 = render(<BacktestOverview jobId="bt-b1" />, { wrapper: createWrapper() });
		await waitFor(() => {
			expect(screen.getByTestId("overview-benchmark-state")).toHaveTextContent("摘要 9.20% · 0 点待核");
		});
		v1.unmount();

		// 2. Unconfigured benchmark
		server.use(
			http.get("/api/v1/backtests/runs/bt-b2/nav", () => HttpResponse.json({ data: navPoints })),
			http.get("/api/v1/backtests/runs/bt-b2/report", () =>
				HttpResponse.json({ data: { ...mockBacktestReport, run_id: "bt-b2", benchmark_status: "not_configured" } }),
			),
		);
		const v2 = render(<BacktestOverview jobId="bt-b2" />, { wrapper: createWrapper() });
		await waitFor(() => {
			expect(screen.getByTestId("overview-benchmark-state")).toHaveTextContent("未配置基准");
		});
		v2.unmount();

		// 3. Missing benchmark close dates
		server.use(
			http.get("/api/v1/backtests/runs/bt-b3/nav", () => HttpResponse.json({ data: navPoints })),
			http.get("/api/v1/backtests/runs/bt-b3/report", () =>
				HttpResponse.json({
					data: {
						...mockBacktestReport,
						run_id: "bt-b3",
						benchmark_status: "unavailable",
						benchmark_gap: {
							benchmark_instrument_id: 2000001,
							benchmark_code: "000300.SH",
							missing_dates: ["2026-01-05", "2026-01-06"],
							reason: "missing_benchmark_close",
						},
					},
				}),
			),
		);
		const v3 = render(<BacktestOverview jobId="bt-b3" />, { wrapper: createWrapper() });
		await waitFor(() => {
			expect(screen.getByTestId("overview-benchmark-state")).toHaveTextContent("缺基准收盘价 2 日");
		});
		v3.unmount();

		// 4. Complete curve
		server.use(
			http.get("/api/v1/backtests/runs/bt-b4/nav", () => HttpResponse.json({ data: navPoints })),
			http.get("/api/v1/backtests/runs/bt-b4/report", () =>
				HttpResponse.json({
					data: {
						...mockBacktestReport,
						run_id: "bt-b4",
						benchmark_status: "complete",
						coverage: {
							requested_start: "2026-01-05",
							requested_end: "2026-01-06",
							actual_start: "2026-01-05",
							actual_end: "2026-01-06",
							planned_sessions: ["2026-01-05", "2026-01-06"],
							discarded_sessions: [],
							data_version: "gen-1",
							cutoff: "2026-01-06T15:00:00Z",
						},
					},
				}),
			),
			http.get("/api/v1/backtests/runs/bt-b4/benchmark", () =>
				HttpResponse.json({
					data: { run_id: "bt-b4", dates: ["2026-01-05", "2026-01-06"], navs: [1.0, 1.05], benchmark_return: 0.05 },
				}),
			),
		);
		render(<BacktestOverview jobId="bt-b4" />, { wrapper: createWrapper() });
		await waitFor(() => {
			expect(screen.getByTestId("overview-benchmark-state")).toHaveTextContent("5.00% · 2 点可复算");
		});
	});

	it("KPI 条在报告摘要回撤与真实净值曲线回撤冲突时显式告警", async () => {
		server.use(
			http.get("/api/v1/backtests/runs/bt-dd-conflict/nav", () =>
				HttpResponse.json({
					data: [
						{ trade_date: "2026-01-05", nav: 1_000_000 },
						{ trade_date: "2026-01-06", nav: 999_200 },
					],
				}),
			),
			http.get("/api/v1/backtests/runs/bt-dd-conflict/report", () =>
				HttpResponse.json({
					data: {
						...mockBacktestReport,
						run_id: "bt-dd-conflict",
						period: { start: "2026-01-05", end: "2026-01-06" },
						initial_cash: 1_000_000,
						final_nav: 999_200,
						fee_statement: { currency: "CNY", policy: "standard", fills: [] },
						coverage: {
							requested_start: "2026-01-05",
							requested_end: "2026-01-06",
							actual_start: "2026-01-05",
							actual_end: "2026-01-06",
							planned_sessions: ["2026-01-05", "2026-01-06"],
							discarded_sessions: [],
							data_version: "gen-1",
							cutoff: "2026-01-06T15:00:00Z",
						},
						alpha_stats: {
							...mockBacktestReport.alpha_stats,
							max_drawdown: 6.8,
						},
					},
				}),
			),
		);
		render(<BacktestKpiStrip jobId="bt-dd-conflict" />, { wrapper: createWrapper() });
		const conflict = await screen.findByTestId("kpi-drawdown-conflict");
		expect(conflict).toHaveTextContent("摘要 6.80%");
		expect(conflict).toHaveTextContent("曲线 −0.08%");
	});

	it("不展示没有公共资源支撑的持仓", async () => {
		render(<BacktestOverview jobId="bt-001" />, { wrapper: createWrapper() });
		await screen.findByText("净值 vs 基准");
		expect(screen.queryByText("当前持仓")).not.toBeInTheDocument();
	});
});

describe("BacktestReturnsView", () => {
	it("渲染已发布的 performance report", async () => {
		render(<BacktestReturnsView jobId="bt-001" />, { wrapper: createWrapper() });
		await expect(screen.findByText("绩效报告")).resolves.toBeInTheDocument();
	});

	it("显示报告资金与成交统计", async () => {
		render(<BacktestReturnsView jobId="bt-001" />, { wrapper: createWrapper() });
		await expect(screen.findByText(/1,000,000/)).resolves.toBeInTheDocument();
		expect(screen.getByText("24")).toBeInTheDocument();
	});

	it("不伪造月度收益", async () => {
		render(<BacktestReturnsView jobId="bt-001" />, { wrapper: createWrapper() });
		await screen.findByText("绩效报告");
		expect(screen.queryByText("月度收益")).not.toBeInTheDocument();
	});
});
