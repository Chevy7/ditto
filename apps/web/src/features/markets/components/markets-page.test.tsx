import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { createElement, type ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useQueryClockStore } from "@/features/shell";
import { QueryProvider } from "@/providers/query-provider";
import { server } from "@/test/setup-msw";
import { MarketsPage } from "@/workflows/market-pages";

vi.mock("@/components/chart", () => ({
	ChartCockpit: () => createElement("div", { "data-testid": "cockpit-stub" }),
}));

vi.mock("@tanstack/react-router", () => ({
	useNavigate: () => vi.fn(),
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

function wrapper(client = new QueryClient({ defaultOptions: { queries: { retry: false } } })) {
	return ({ children }: { children: ReactNode }) => (
		<QueryClientProvider client={client}>{children}</QueryClientProvider>
	);
}

function recordOverviewAndHeatmap() {
	const calls: string[] = [];
	const record = ({ request }: { request: Request }) => {
		const url = new URL(request.url);
		if (url.searchParams.has("projection") || url.pathname.endsWith("/industry-heatmap")) {
			calls.push(`${url.pathname.split("/").at(-1)}/${url.searchParams.get("projection") ?? "full"}`);
		}
	};
	server.events.on("request:start", record);
	return { calls, stop: () => server.events.removeListener("request:start", record) };
}

describe("MarketsPage v2 three views, public evidence boundary & server-side catalog summary", () => {
	beforeEach(() => {
		window.localStorage.clear();
		window.sessionStorage.clear();
		useQueryClockStore.getState().reset();
		useQueryClockStore.getState().setLiveBoundary("2026-12-25", "POST_CLOSE");
	});
	it("waits for an authoritative clock, issues one request per surface and switches to historical mode together", async () => {
		useQueryClockStore.getState().reset();
		const calls: string[] = [];
		const endpoints = ["macro-quadrants", "industry-heatmap", "etf-rotation", "context"];
		const record = ({ request }: { request: Request }) => {
			const url = new URL(request.url);
			const api = url.pathname.split("/").at(-1) ?? "";
			if (endpoints.includes(api))
				calls.push([api, url.searchParams.get("as_of_date"), url.searchParams.get("phase")].join("/"));
		};
		server.events.on("request:start", record);
		try {
			render(<MarketsPage />, { wrapper: wrapper() });
			await screen.findByText("5 个标的");
			const liveRow = await screen.findByTestId("live-quote-row-US10Y");
			expect(calls).toEqual([]);
			expect(screen.queryByText(/均衡/)).toBeNull();
			act(() => useQueryClockStore.getState().setLiveBoundary("2026-12-26", "PRE_OPEN"));
			const live = endpoints.map((k) => `${k}/2026-12-26/PRE_OPEN`);
			await waitFor(() => expect(calls.toSorted()).toEqual(live.toSorted()));
			await screen.findByTestId("markets-overview-hero");
			expect(screen.getByTestId("live-quote-row-US10Y")).toBe(liveRow);
			act(() => useQueryClockStore.getState().enterHistorical("2026-05-20", "POST_CLOSE"));
			await waitFor(() =>
				expect(calls.toSorted()).toEqual([...live, ...endpoints.map((k) => `${k}/2026-05-20/POST_CLOSE`)].toSorted()),
			);
		} finally {
			server.events.removeListener("request:start", record);
		}
	});

	it("reports an empty observation window without inventing a snapshot or model version", async () => {
		server.use(
			http.get("/api/v1/markets/context", () =>
				HttpResponse.json({
					data: {
						as_of: "2026-12-27",
						status: "blocked",
						missing_inputs: ["source_snapshots"],
						source_snapshot_ids: [],
						source_snapshot_set_id: null,
						feature_version: null,
						feature_set_id: null,
						regime_label: null,
						regime_score: null,
						impacts: [],
						drivers: [],
					},
				}),
			),
		);
		render(<MarketsPage />, { wrapper: wrapper() });
		await screen.findByText(/当前观察窗口内没有可用的市场快照/);
		expect(screen.getByTestId("markets-overview-hero")).toHaveTextContent("输入不全，暂停判断");
		expect(screen.queryByText(/null|均衡|快照 0/)).toBeNull();
	});

	it.each(["missing", "degraded", "unresolved", "failed"])(
		"never infers balance when the model is %s",
		async (state) => {
			server.use(
				http.get("/api/v1/markets/context", () =>
					state === "failed"
						? HttpResponse.json({ detail: "unavailable" }, { status: 503 })
						: HttpResponse.json({
								data: {
									as_of: "2026-12-25",
									status: state === "degraded" ? "degraded" : "ready",
									regime_label: "balanced",
									regime_score: 0,
									feature_version: "v2",
									source_snapshot_ids: state === "unresolved" ? [] : ["snapshot"],
									missing_inputs: state === "missing" ? ["benchmark_return_20d"] : [],
								},
							}),
				),
				http.get("/api/v1/markets/industry-heatmap", () =>
					HttpResponse.json({
						data: {
							projection: "overview",
							formal_industry_count: 31,
							trade_date: "2026-12-25",
							advancing_formal_count: 5,
							effective_formal_count: 31,
							expected_formal_count: 31,
							data_available: true,
							industries: [],
						},
					}),
				),
			);
			render(<MarketsPage />, { wrapper: wrapper() });
			await screen.findByText(state === "failed" ? "市场上下文加载失败" : state === "degraded" ? "降级" : "就绪");
			await waitFor(() => expect(screen.getByTestId("markets-overview-hero")).toHaveTextContent("5/31 行业上涨"));
			expect(screen.queryAllByText(/均衡/)).toHaveLength(0);
		},
	);
	it.each([null, 0])("only ranks a current ETF with a known 20D return (%s)", async (rate) => {
		useQueryClockStore.getState().setLiveBoundary("2026-12-25", "POST_CLOSE");
		const current = {
			instrument_id: 1,
			name: "新上市",
			ticker: "515000",
			asset_class_group: "broad_index",
			trade_date: "2026-12-25",
			close: 1,
			return_20d: rate,
			change_rate: 0,
			ols_r2: null,
		};
		const stale = {
			...current,
			instrument_id: 2,
			name: "上日领先",
			ticker: "513000",
			trade_date: "2026-12-24",
			return_20d: 0.99,
		};
		server.use(
			http.get("/api/v1/markets/etf-rotation", () =>
				HttpResponse.json({
					data: {
						projection: "overview",
						data_available: true,
						current_quote_count: 1,
						trade_date: current.trade_date,
						groups: [{ asset_class_group: "broad_index", count: 2, items: [stale, current] }],
					},
				}),
			),
		);
		render(<MarketsPage />, { wrapper: wrapper() });
		await screen.findByRole("link", { name: "新上市" });
		expect(screen.queryByText(/上日领先/)).toBeNull();
		expect(screen.getByText(/当日报价 1\/2/)).toBeInTheDocument();
		if (rate === null) {
			expect(screen.queryByText(/动量领跑/)).toBeNull();
			expect(screen.getByText("暂无可比较的 20 日收益")).toBeVisible();
		} else {
			expect(screen.getByText("新上市 (515000)")).toBeVisible();
			expect(screen.getByText(/动量领跑/)).toBeVisible();
		}
	});
	it.each([
		["industry-heatmap", "行业热力图", "暂无申万行业热力数据。"],
		["etf-rotation", "ETF 轮动", "暂无 ETF 轮动数据。"],
		["macro-quadrants", "宏观总览", "没有共同有效的基准日或后续报价不足，可展开宏观四象限核对。"],
	] as const)(
		"separates an unavailable %s from confirmed absence and retries only that view",
		async (path, name, empty) => {
			let failed = true;
			const calls: string[] = [];
			const observe = ({ request }: { request: Request }) => {
				const url = new URL(request.url);
				if (url.searchParams.get("projection") === "overview") calls.push(url.pathname.split("/").at(-1) ?? "");
			};
			server.events.on("request:start", observe);
			server.use(
				http.get(`/api/v1/markets/${path}`, () => {
					if (failed) return HttpResponse.json({ detail: "读取临时中断" }, { status: 503 });
				}),
			);
			try {
				render(<MarketsPage />, { wrapper: QueryProvider });
				const retry = await screen.findByRole("button", { name: `重试${name}` }, { timeout: 3000 });
				expect(screen.queryByText(empty)).toBeNull();
				await waitFor(() => expect(calls).toHaveLength(3));
				failed = false;
				await userEvent.click(retry);
				await waitFor(() => expect(screen.queryByRole("button", { name: `重试${name}` })).toBeNull());
				expect(calls.slice(3)).toEqual([path]);
			} finally {
				server.events.removeListener("request:start", observe);
			}
		},
	);
	it("marks the same-clock industry result stale when a refresh fails and never carries it to another day", async () => {
		const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
		render(
			<QueryClientProvider client={client}>
				<MarketsPage />
			</QueryClientProvider>,
		);
		await screen.findByText(/共 2 个行业/);
		server.use(
			http.get("/api/v1/markets/industry-heatmap", () => HttpResponse.json({ detail: "暂时中断" }, { status: 503 })),
		);
		await act(async () => {
			await client.invalidateQueries({ queryKey: ["markets", "industry"] });
		});
		expect(await screen.findByText(/行业热力图刷新失败，保留上次结果/)).toBeVisible();
		expect(screen.getByText(/共 2 个行业/)).toBeVisible();
		act(() => useQueryClockStore.getState().enterHistorical("2026-05-20", "PRE_OPEN"));
		expect(await screen.findByText(/行业热力图暂时无法读取/)).toBeVisible();
		expect(screen.queryByText(/共 2 个行业/)).toBeNull();
	});
	it("skips abandoned overview work on immediate drill-down and still reads the selected detail", async () => {
		const { calls, stop } = recordOverviewAndHeatmap();
		vi.useFakeTimers();
		try {
			render(<MarketsPage />, { wrapper: wrapper() });
			await act(async () => vi.advanceTimersByTimeAsync(40));
			expect(screen.queryByText(/暂无 ETF 轮动数据|暂无申万行业热力数据|没有共同有效的基准日/)).toBeNull();
			fireEvent.click(screen.getByTestId("markets-view-tab-industry"));
			await act(async () => vi.advanceTimersByTimeAsync(500));
			expect(screen.getByTestId("industry-area-amount")).toBeVisible();
			expect(calls).toEqual(["industry-heatmap/full"]);
		} finally {
			vi.useRealTimers();
			stop();
		}
	});
	it.each(["industry", "overview"])("prioritizes the initial breadth read without blocking %s", async (view) => {
		const { calls, stop } = recordOverviewAndHeatmap();
		let release = () => {};
		const hold = new Promise<void>((resolve) => {
			release = resolve;
		});
		server.use(
			http.get("/api/v1/markets/industry-heatmap", async ({ request }) => {
				if (new URL(request.url).searchParams.get("projection") === "overview") await hold;
			}),
		);
		vi.useFakeTimers();
		try {
			render(<MarketsPage />, { wrapper: wrapper() });
			await act(async () => vi.advanceTimersByTimeAsync(100));
			expect(calls).toEqual(["industry-heatmap/overview"]);
			if (view === "industry") fireEvent.click(screen.getByTestId("markets-view-tab-industry"));
			await act(async () => vi.advanceTimersByTimeAsync(500));
			if (view === "industry") {
				expect(calls).toEqual(["industry-heatmap/overview", "industry-heatmap/full"]);
				expect(screen.getByTestId("industry-area-amount")).toBeVisible();
			} else {
				expect(calls.toSorted()).toEqual([
					"etf-rotation/overview",
					"industry-heatmap/overview",
					"macro-quadrants/overview",
				]);
			}
		} finally {
			release();
			vi.useRealTimers();
			stop();
		}
	});
	it("starts overview scans only once the document becomes visible", async () => {
		const visibility = vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
		const { calls, stop } = recordOverviewAndHeatmap();
		vi.useFakeTimers();
		try {
			render(<MarketsPage />, { wrapper: wrapper() });
			await act(async () => vi.advanceTimersByTimeAsync(500));
			expect(calls).toEqual([]);
			visibility.mockReturnValue("visible");
			act(() => {
				document.dispatchEvent(new Event("visibilitychange"));
			});
			await act(async () => vi.advanceTimersByTimeAsync(100));
			await act(async () => vi.advanceTimersByTimeAsync(10));
			expect(calls.toSorted()).toEqual([
				"etf-rotation/overview",
				"industry-heatmap/overview",
				"macro-quadrants/overview",
			]);
		} finally {
			visibility.mockRestore();
			vi.useRealTimers();
			stop();
		}
	});
	it("opens only the three projections and caches each separately from its detail", async () => {
		const calls: string[] = [];
		function record({ request }: { request: Request }) {
			const url = new URL(request.url);
			const key = url.pathname.split("/").at(-1);
			if (key && ["macro-quadrants", "industry-heatmap", "etf-rotation"].includes(key)) {
				calls.push(
					[
						key,
						url.searchParams.get("projection") ?? "full",
						url.searchParams.get("as_of_date"),
						url.searchParams.get("phase"),
					].join("/"),
				);
			}
		}
		server.events.on("request:start", record);
		try {
			const user = userEvent.setup();
			render(<MarketsPage />, { wrapper: wrapper() });
			await screen.findByText(/共 2 个行业/);
			expect(await screen.findByRole("link", { name: "沪深300ETF" })).toBeVisible();
			const surfaces = ["macro-quadrants", "industry-heatmap", "etf-rotation"];
			const summary = surfaces.map((s) => `${s}/overview/2026-12-25/POST_CLOSE`);
			expect(calls.toSorted()).toEqual(summary.toSorted());
			for (const [tab, testId] of [
				["macro", "macro-quadrant-erp"],
				["industry", "industry-area-amount"],
				["etf", "etf-bucket-all"],
			] as const) {
				await user.click(screen.getByTestId(`markets-view-tab-${tab}`));
				await screen.findByTestId(testId);
			}
			await user.click(screen.getByTestId("markets-view-tab-overview"));
			await screen.findByText(/共 2 个行业/);
			expect(calls.toSorted()).toEqual(
				[...summary, ...surfaces.map((s) => `${s}/full/2026-12-25/POST_CLOSE`)].toSorted(),
			);
		} finally {
			server.events.removeListener("request:start", record);
		}
	});
	it("renders V15 overview by default and switches between Macro Quadrants, Industry Heatmap, and ETF Rotation on the same page", async () => {
		useQueryClockStore.getState().setLiveBoundary("2026-12-25", "POST_CLOSE");
		const user = userEvent.setup();
		render(<MarketsPage />, { wrapper: wrapper() });
		await expect(screen.findByTestId("markets-overview-view")).resolves.toBeInTheDocument();
		await expect(screen.findByTestId("markets-verdict-headline")).resolves.toBeInTheDocument();
		expect(screen.queryByRole("button", { name: "固定视角" })).not.toBeInTheDocument();

		await user.click(screen.getByTestId("markets-view-tab-macro"));
		await expect(screen.findByTestId("macro-quadrant-erp")).resolves.toBeInTheDocument();

		await user.click(screen.getByTestId("markets-view-tab-industry"));
		await expect(screen.findByTestId("industry-area-amount")).resolves.toBeInTheDocument();

		await user.click(screen.getByTestId("markets-view-tab-etf"));
		await expect(screen.findByTestId("etf-bucket-all")).resolves.toBeInTheDocument();
	});

	it("separates failed context loading from connection state and can retry", async () => {
		server.use(
			http.get("/api/v1/markets/context", () => HttpResponse.json({ detail: "unavailable" }, { status: 422 })),
		);
		const user = userEvent.setup();
		render(<MarketsPage />, { wrapper: wrapper() });
		await expect(screen.findByText("市场上下文加载失败")).resolves.toBeInTheDocument();
		expect(screen.queryByText("加载中")).not.toBeInTheDocument();
		server.resetHandlers();
		await user.click(screen.getByRole("button", { name: "重试市场上下文" }));
		await expect(screen.findByText("就绪")).resolves.toBeInTheDocument();
	});

	it("does not substitute a catalog page for missing exchange totals and retries only the summary", async () => {
		const requests: string[] = [];
		const record = ({ request }: { request: Request }) => {
			const path = new URL(request.url).pathname;
			if (path.startsWith("/api/v1/instruments")) requests.push(path);
		};
		const summary = "/api/v1/instruments/summary";
		server.use(http.get(summary, () => HttpResponse.json({ detail: "unavailable" }, { status: 503 }), { once: true }));
		server.events.on("request:start", record);
		try {
			const user = userEvent.setup();
			render(<MarketsPage />, { wrapper: wrapper() });
			const retry = await screen.findByRole("button", { name: "重试标的覆盖" });
			expect(requests).toEqual([summary]);
			expect(screen.queryByTestId("markets-exchange-coverage-capsule")).not.toBeInTheDocument();
			expect(screen.queryByText(/个标的$/)).not.toBeInTheDocument();
			await user.click(retry);
			await screen.findByText("5 个标的");
			expect(screen.getByTestId("markets-exchange-coverage-capsule")).toBeInTheDocument();
			expect(requests).toEqual([summary, summary]);
		} finally {
			server.events.removeListener("request:start", record);
		}
	});

	it("withdraws cached coverage after a failed refresh until the summary is reloaded", async () => {
		const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
		const user = userEvent.setup();
		render(<MarketsPage />, { wrapper: wrapper(client) });
		await screen.findByText("5 个标的");
		server.use(
			http.get("/api/v1/instruments/summary", () => HttpResponse.json({ detail: "unavailable" }, { status: 503 }), {
				once: true,
			}),
		);
		await act(async () => {
			await client.invalidateQueries({ queryKey: ["market-page-catalog", "summary"] });
		});
		const retry = await screen.findByRole("button", { name: "重试标的覆盖" });
		expect(screen.queryByText("5 个标的")).not.toBeInTheDocument();
		expect(screen.queryByTestId("markets-exchange-coverage-capsule")).not.toBeInTheDocument();
		await user.click(retry);
		await screen.findByText("5 个标的");
	});

	it("shows an explicitly empty summary as zero without inventing an exchange breakdown", async () => {
		server.use(
			http.get("/api/v1/instruments/summary", () => HttpResponse.json({ data: { total: 0, exchange_counts: {} } })),
		);
		render(<MarketsPage />, { wrapper: wrapper() });

		await screen.findByText("0 个标的");
		expect(screen.queryByTestId("markets-exchange-coverage-capsule")).not.toBeInTheDocument();
		expect(screen.queryByRole("button", { name: "重试标的覆盖" })).not.toBeInTheDocument();
	});

	it("uses server-side exchange summary counts so exchange totals match total catalog denominator", async () => {
		server.use(
			http.get("/api/v1/instruments/summary", () =>
				HttpResponse.json({
					data: {
						total: 5300,
						exchange_counts: { BSE: 300, SSE: 2300, SZSE: 2700 },
					},
				}),
			),
		);
		render(<MarketsPage />, { wrapper: wrapper() });

		await expect(screen.findByText("5300 个标的")).resolves.toBeInTheDocument();
		expect(screen.getByText(/SSE 2300/)).toBeInTheDocument();
		expect(screen.getByText(/SZSE 2700/)).toBeInTheDocument();
		expect(screen.getByText(/BSE 300/)).toBeInTheDocument();
		expect(screen.queryByText(/北向资金/)).not.toBeInTheDocument();
	});

	it("shows independent A-share and ETF latest publishable dates when they diverge (local-129)", async () => {
		server.use(
			http.get("/api/v1/system/close-readiness", () =>
				HttpResponse.json({
					data: {
						datasets: [],
						deadlines: [],
						workstation_baseline: {
							scope_through: { csi_a_share: "2026-10-14", csi_etf_broad: "2026-10-13" },
						},
					},
				}),
			),
		);
		render(<MarketsPage />, { wrapper: wrapper() });
		const item = await screen.findByText("最新行情日");
		await waitFor(() =>
			expect(item.closest('[data-info-unit="market-observation-anchor"]')).toHaveTextContent(
				"A股 2026-10-14 · ETF 2026-10-13",
			),
		);
	});

	it("收盘基线不可得时最新行情日如实显示未解析，页面其余事实不受阻断", async () => {
		server.use(
			http.get("/api/v1/system/close-readiness", () => HttpResponse.json({ detail: "boom" }, { status: 500 })),
		);
		render(<MarketsPage />, { wrapper: wrapper() });
		const item = await screen.findByText("最新行情日");
		await waitFor(() =>
			expect(item.closest('[data-info-unit="market-observation-anchor"]')).toHaveTextContent("未解析"),
		);
		await expect(screen.findByText("5 个标的")).resolves.toBeInTheDocument();
	});

	it.each([5, 15])(
		"keeps %i advancing industries separate from the cross-asset regime and the unclassified group",
		async (advancing) => {
			const groups = Array.from({ length: 32 }, (_, idx) => ({
				industry_name: `行业${idx}`,
				industry_code: idx === 31 ? "UNCLASSIFIED" : `i${idx}`,
				weighted_change_rate: idx < advancing || idx === 31 ? 0.01 : -0.01,
				stock_count: 1,
			}));
			server.use(
				http.get("/api/v1/markets/context", () =>
					HttpResponse.json({
						data: {
							as_of: "2026-12-17",
							status: "ready",
							regime_label: "balanced",
							feature_version: "v2",
							source_snapshot_ids: ["lake:eq_bar_daily:gen-1"],
							metrics: [
								{
									name: "a_share_breadth",
									observed_on: "2026-12-16",
									observation_count: 5104,
									evidence_ref: "lake:eq_bar_daily:gen-1",
								},
							],
							regime_score: 0,
							missing_inputs: [],
						},
					}),
				),
				http.get("/api/v1/markets/industry-heatmap", () =>
					HttpResponse.json({
						data: {
							projection: "overview",
							formal_industry_count: 31,
							trade_date: "2026-12-25",
							advancing_formal_count: advancing,
							effective_formal_count: 31,
							expected_formal_count: 31,
							data_available: true,
							industries: groups.slice(0, 24),
							unclassified_summary: { stock_count: 1, sample_tickers: [] },
						},
					}),
				),
			);
			render(<MarketsPage />, { wrapper: wrapper() });
			const hero = await screen.findByTestId("markets-overview-hero");
			await waitFor(() => expect(hero).toHaveTextContent(`申万一级 · 12-25 · ${advancing}/31 行业上涨`));
			expect(hero).toHaveTextContent("跨资产环境 · 12-17 · 均衡");
			expect(hero).not.toHaveTextContent(`${advancing}/32`);
			expect(screen.getByText(/共 31 个行业/)).toBeVisible();
			fireEvent.click(screen.getByText("核对市场数据"));
			const breadth = screen.getByText(/A 股涨跌.*2026-12-16.*5,104 只/);
			expect(breadth).toBeVisible();
			expect(await screen.findByText(/当日报价 2\/2 只/)).toBeVisible();
			expect(breadth).toHaveTextContent("lake:eq_bar_daily:gen-1");
			expect(await screen.findByText(/权益风险溢价.*中债源降级/)).toBeVisible();
			expect(hero).toHaveTextContent("未分类单列");
		},
	);
	it("renders degraded and blocked MarketContext statuses honestly", async () => {
		server.use(
			http.get("/api/v1/markets/context", () =>
				HttpResponse.json({
					data: {
						status: "degraded",
						regime_label: "risk_off",
						feature_version: "v2",
						source_snapshot_ids: ["snap-1"],
						missing_inputs: [],
					},
				}),
			),
		);
		const { unmount } = render(<MarketsPage />, { wrapper: wrapper() });
		await expect(screen.findByText("降级")).resolves.toBeInTheDocument();
		expect(screen.getByText("风险规避")).toBeInTheDocument();
		unmount();

		server.use(
			http.get("/api/v1/markets/context", () =>
				HttpResponse.json({
					data: {
						status: "blocked",
						regime_label: "balanced",
						feature_version: "v2",
						source_snapshot_ids: [],
						missing_inputs: ["eq_bar_daily"],
					},
				}),
			),
		);
		render(<MarketsPage />, { wrapper: wrapper() });
		await expect(screen.findByText("已阻断")).resolves.toBeInTheDocument();
		expect(screen.queryByText("均衡")).not.toBeInTheDocument();
		expect(screen.getByText("暂不判断")).toBeInTheDocument();
		expect(screen.getByText(/缺少 1 项核心输入/)).toBeInTheDocument();
	});

	it("shows historical QueryClock label in ContextBar instead of leaking future live close-readiness dates", async () => {
		server.use(
			http.get("/api/v1/system/close-readiness", () =>
				HttpResponse.json({
					data: {
						datasets: [],
						deadlines: [],
						workstation_baseline: {
							scope_through: { csi_a_share: "2026-10-14", csi_etf_broad: "2026-10-13" },
						},
					},
				}),
			),
		);
		act(() => {
			useQueryClockStore.getState().enterHistorical("2026-05-20", "POST_CLOSE");
		});
		render(<MarketsPage />, { wrapper: wrapper() });

		const item = await screen.findByText("历史观测时点");
		expect(screen.getByText("最新目录覆盖")).toBeVisible();
		const unit = item.closest('[data-info-unit="market-observation-anchor"]');
		expect(unit).toHaveTextContent("2026-05-20 POST_CLOSE");
		expect(unit?.textContent).not.toContain("2026-10-14");
	});

	it("refreshes open linked quick-chart split immediately when pressing J in ETF view", async () => {
		useQueryClockStore.getState().setLiveBoundary("2026-12-25", "POST_CLOSE");
		render(<MarketsPage view="etf" />, { wrapper: wrapper() });
		const rows = await screen.findAllByTestId("ditto-table-row");
		expect(rows.length).toBeGreaterThanOrEqual(2);

		// Press Space on first row to open linked quick-chart split
		fireEvent.keyDown(rows[0]!, { key: " " });
		const pane = await screen.findByTestId("linked-quick-chart-pane");
		const initialTitle = pane.textContent ?? "";

		// Press J to move to second row -> already-open split updates to second ETF
		fireEvent.keyDown(rows[0]!, { key: "j" });
		await waitFor(() => {
			expect(screen.getByTestId("linked-quick-chart-pane").textContent).not.toBe(initialTitle);
		});
	});
});
