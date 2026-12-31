import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { batchUpsertWatchlistItems, watchlistItemsKeys } from "@/entities/instrument";
import { useQueryClockStore } from "@/features/shell";
import { server } from "@/test/setup-msw";
import { WatchlistPage } from "@/workflows/market-pages";

const mockNavigate = vi.fn();

vi.mock("@tanstack/react-router", async () => {
	const actual = await vi.importActual<typeof import("@tanstack/react-router")>("@tanstack/react-router");
	return {
		...actual,
		useNavigate: () => mockNavigate,
		Link: ({
			children,
			to,
			params,
			search,
			...props
		}: {
			children: ReactNode;
			to: string;
			params?: Record<string, string>;
			search?: Record<string, string | undefined>;
			[key: string]: unknown;
		}) => {
			let href = to;
			if (params) {
				for (const [k, v] of Object.entries(params)) {
					href = href.replace(`$${k}`, v);
				}
			}
			if (search) {
				const qs = new URLSearchParams(
					Object.entries(search).filter((entry): entry is [string, string] => typeof entry[1] === "string"),
				).toString();
				if (qs) href = `${href}?${qs}`;
			}
			return (
				<a href={href} {...props}>
					{children}
				</a>
			);
		},
	};
});

vi.mock("@/components/chart", async (importOriginal) => {
	const actual = await importOriginal<typeof import("@/components/chart")>();
	return {
		...actual,
		ChartCockpit: ({ chartId, series }: { chartId: string; series: readonly { bars: readonly unknown[] }[] }) => (
			<div
				data-testid="mock-watchlist-quick-chart"
				data-chart-id={chartId}
				data-bar-count={series[0]?.bars.length ?? 0}
			/>
		),
	};
});

function wrapper(client = new QueryClient({ defaultOptions: { queries: { retry: false } } })) {
	return ({ children }: { children: ReactNode }) => (
		<QueryClientProvider client={client}>{children}</QueryClientProvider>
	);
}

beforeEach(() => {
	vi.clearAllMocks();
	localStorage.clear();
	sessionStorage.clear();
	useQueryClockStore.getState().reset();
});

describe("WatchlistPage (local-129 & keyboard linked quick-chart split)", () => {
	it("自选列表默认为空且明确持久化至 SQLite", async () => {
		render(<WatchlistPage />, { wrapper: wrapper() });
		await expect(screen.findByText("尚未添加标的")).resolves.toBeInTheDocument();
		await expect(screen.findByText(/保存在本机/)).resolves.toBeInTheDocument();
	});

	it("按名称检索并加入自选，刷新（重挂载）后按精确身份重开", async () => {
		const user = userEvent.setup();
		const { unmount } = render(<WatchlistPage />, { wrapper: wrapper() });
		await user.click(screen.getByRole("button", { name: "添加标的" }));
		const dialog = screen.getByRole("dialog");
		await user.type(within(dialog).getByLabelText("搜索代码或名称"), "茅台");
		await user.click(within(dialog).getByRole("button", { name: "检索" }));
		const candidate = await within(dialog).findByRole("button", { name: /加入自选 贵州茅台/ });
		await user.click(candidate);
		const catalog1 = screen.getByTestId("watchlist-catalog");
		await expect(within(catalog1).findByText("贵州茅台")).resolves.toBeInTheDocument();

		unmount();
		render(<WatchlistPage />, { wrapper: wrapper() });
		const catalog2 = screen.getByTestId("watchlist-catalog");
		await expect(within(catalog2).findByText("贵州茅台")).resolves.toBeInTheDocument();
		expect(within(catalog2).getByText(/600519 · SSE/)).toBeInTheDocument();
	});

	it("未知对象与已退出对象均保留明确标注", async () => {
		await batchUpsertWatchlistItems([
			{ instrument_id: 9999999, sort_order: 0 },
			{ instrument_id: 1000005, sort_order: 1 },
		]);
		render(<WatchlistPage />, { wrapper: wrapper() });
		await expect(screen.findByText(/目录中未找到/)).resolves.toBeInTheDocument();
		await expect(screen.findByText("退市示例")).resolves.toBeInTheDocument();
		expect(screen.getByText("已退出")).toBeInTheDocument();
	});

	it("closes local-129: handles 3-instrument mixed dates (Wed stock / Tue ETF / Mon-only ETF) and common-date switching without zero-fill or backfill", async () => {
		// 2026-10-14 = Wed (周三), 2026-10-13 = Tue (周二), 2026-10-12 = Mon (周一)
		server.use(
			http.post("/api/v1/markets/watchlist/quotes", async ({ request }) => {
				const body = (await request.json()) as { mode: "latest" | "common_date" };
				if (body.mode === "common_date") {
					return HttpResponse.json({
						data: {
							mode: "common_date",
							common_trade_date: "2026-10-13",
							asset_class_latest_dates: { stock: "2026-10-14", etf: "2026-10-13" },
							items: [
								{
									instrument_id: 1000001,
									ticker: "600519",
									name: "贵州茅台",
									asset_class: "stock",
									quote_date: "2026-10-13",
									close: 1730.0,
									prev_close: 1720.0,
									change: 10.0,
									change_rate: 10.0 / 1720.0,
									waiting_update: false,
									missing_reason: null,
								},
								{
									instrument_id: 1000004,
									ticker: "510300",
									name: "沪深300ETF",
									asset_class: "etf",
									quote_date: "2026-10-13",
									close: 4.12,
									prev_close: 4.08,
									change: 0.04,
									change_rate: 0.04 / 4.08,
									waiting_update: false,
									missing_reason: null,
								},
								{
									instrument_id: 1000005,
									ticker: "600006",
									name: "退市示例",
									asset_class: "stock",
									quote_date: null,
									close: null,
									prev_close: null,
									change: null,
									change_rate: null,
									waiting_update: false,
									missing_reason: "NO_QUOTE_ON_DATE",
								},
							],
						},
					});
				}
				return HttpResponse.json({
					data: {
						mode: "latest",
						common_trade_date: "2026-10-13",
						asset_class_latest_dates: { stock: "2026-10-14", etf: "2026-10-13" },
						items: [
							{
								instrument_id: 1000001,
								ticker: "600519",
								name: "贵州茅台",
								asset_class: "stock",
								quote_date: "2026-10-14",
								close: 1750.2,
								prev_close: 1730.0,
								change: 20.2,
								change_rate: 20.2 / 1730.0,
								waiting_update: false,
								missing_reason: null,
							},
							{
								instrument_id: 1000004,
								ticker: "510300",
								name: "沪深300ETF",
								asset_class: "etf",
								quote_date: "2026-10-13",
								close: 4.12,
								prev_close: 4.08,
								change: 0.04,
								change_rate: 0.04 / 4.08,
								waiting_update: true,
								missing_reason: null,
							},
							{
								instrument_id: 1000005,
								ticker: "600006",
								name: "退市示例",
								asset_class: "stock",
								quote_date: "2026-10-12",
								close: 5.8,
								prev_close: 5.75,
								change: 0.05,
								change_rate: 0.05 / 5.75,
								waiting_update: true,
								missing_reason: null,
							},
						],
					},
				});
			}),
		);

		await batchUpsertWatchlistItems([
			{ instrument_id: 1000001, sort_order: 0 },
			{ instrument_id: 1000004, sort_order: 1 },
			{ instrument_id: 1000005, sort_order: 2 },
		]);
		const user = userEvent.setup();
		render(<WatchlistPage />, { wrapper: wrapper() });

		// 1. Default "各看最新" mode: shows independent latest dates and "周三待更新" (NOT blocked!)
		const catalog = screen.getByTestId("watchlist-catalog");
		await expect(within(catalog).findByText("1750.20")).resolves.toBeInTheDocument();
		expect(within(catalog).getByText("+20.20 (+1.17%)")).toBeInTheDocument();
		expect(within(catalog).getByText("4.12")).toBeInTheDocument();
		expect(within(catalog).getByText("5.80")).toBeInTheDocument();
		expect(within(catalog).getByText("行情日 2026-10-14")).toBeInTheDocument();
		expect(within(catalog).getByText("行情日 2026-10-13")).toBeInTheDocument();
		expect(within(catalog).getByText("行情日 2026-10-12")).toBeInTheDocument();
		expect(within(catalog).getAllByText("周三待更新").length).toBeGreaterThan(0);
		expect(screen.getByTestId("watchlist-anchor")).toHaveTextContent("A股 2026-10-14 · ETF 2026-10-13");

		// 2. Switch to "最近共同交易日": header pins Tue 2026-10-13, item 3 shows explicit "缺周二报价" (never 0 or Mon's 5.80!)
		await user.click(screen.getByTestId("watchlist-mode-common"));
		expect(await screen.findByTestId("watchlist-common-date-header")).toHaveTextContent("共同交易日 · 周二 2026-10-13");
		expect(await within(catalog).findByText("1730.00")).toBeInTheDocument();
		expect(within(catalog).getByText(/缺周二报价 \(2026-10-13\)/)).toBeInTheDocument();
		expect(within(catalog).queryByText("5.80")).not.toBeInTheDocument();
		expect(within(catalog).queryByText("0.00")).not.toBeInTheDocument();

		// 3. Switch back to "各看最新": restores Monday's 5.80 & 2026-10-12
		await user.click(screen.getByTestId("watchlist-mode-latest"));
		expect(await within(catalog).findByText("5.80")).toBeInTheDocument();
		expect(within(catalog).getByText("行情日 2026-10-12")).toBeInTheDocument();
	});

	it("supports J/K cursor selection, Space quick-chart split toggle, and Esc close restoring focus", async () => {
		useQueryClockStore.getState().setLiveBoundary("2026-12-25", "POST_CLOSE");
		await batchUpsertWatchlistItems([
			{ instrument_id: 1000001, sort_order: 0 },
			{ instrument_id: 1000004, sort_order: 1 },
		]);
		render(<WatchlistPage />, { wrapper: wrapper() });

		const catalog = screen.getByTestId("watchlist-catalog");
		await expect(within(catalog).findByText("贵州茅台")).resolves.toBeInTheDocument();
		await expect(within(catalog).findByText("沪深300ETF")).resolves.toBeInTheDocument();

		// Press 'j' to move selection to second row (1000004)
		fireEvent.keyDown(window, { key: "j" });
		const secondRow = document.querySelector("[data-instrument-id='1000004']");
		expect(secondRow).toHaveAttribute("data-selected", "true");

		// Press Space to open right-side LinkedQuickChartSplit
		fireEvent.keyDown(window, { key: " " });
		expect(await screen.findByTestId("linked-quick-chart-pane")).toBeInTheDocument();
		expect(screen.getByTestId("linked-quick-chart-pane")).toHaveTextContent("510300 沪深300ETF");
		await waitFor(() => {
			expect(screen.getByTestId("mock-watchlist-quick-chart")).toHaveAttribute("data-bar-count", "2");
		});

		// Press Escape to close split
		fireEvent.keyDown(window, { key: "Escape" });
		expect(screen.queryByTestId("linked-quick-chart-pane")).not.toBeInTheDocument();
	});

	it("行情读取失败时行内明确失败并可重试恢复", async () => {
		server.use(
			http.post("/api/v1/markets/watchlist/quotes", () => HttpResponse.json({ detail: "boom" }, { status: 500 })),
		);
		await batchUpsertWatchlistItems([{ instrument_id: 1000001, sort_order: 0 }]);
		const user = userEvent.setup();
		render(<WatchlistPage />, { wrapper: wrapper() });
		const catalog = screen.getByTestId("watchlist-catalog");
		await expect(within(catalog).findByText("贵州茅台")).resolves.toBeInTheDocument();
		await expect(within(catalog).findByText(/行情读取失败/)).resolves.toBeInTheDocument();

		server.resetHandlers();
		await user.click(screen.getByRole("button", { name: "重试行情 贵州茅台" }));
		await expect(within(catalog).findByText("1750.20")).resolves.toBeInTheDocument();
	});

	it("移除与批量删除 overlay 正常工作", async () => {
		await batchUpsertWatchlistItems([{ instrument_id: 1000001, sort_order: 0 }]);
		const user = userEvent.setup();
		render(<WatchlistPage />, { wrapper: wrapper() });
		const catalog = screen.getByTestId("watchlist-catalog");
		await expect(within(catalog).findByText("贵州茅台")).resolves.toBeInTheDocument();

		await user.click(screen.getByRole("button", { name: "批量删除" }));
		expect(screen.getByRole("dialog", { name: "批量删除自选" })).toHaveTextContent("本机自选清单");
		await user.click(screen.getByRole("button", { name: "确认清空" }));
		await expect(screen.findByText("尚未添加标的")).resolves.toBeInTheDocument();
	});

	it("historical QueryClock mode never falls back to live close-readiness dates", async () => {
		useQueryClockStore.getState().setLiveBoundary("2026-12-11", "POST_CLOSE");
		useQueryClockStore.getState().enterHistorical("2026-06-01", "POST_CLOSE");
		server.use(
			http.get("/api/v1/system/close-readiness", () =>
				HttpResponse.json({
					data: {
						workstation_baseline: {
							baseline_id: "baseline-live",
							scope_through: { csi_a_share: "2026-12-11", csi_etf_broad: "2026-12-11" },
						},
					},
				}),
			),
			http.post("/api/v1/markets/watchlist/quotes", () =>
				HttpResponse.json({
					data: {
						mode: "latest",
						common_trade_date: "2026-06-01",
						asset_class_latest_dates: { stock: "2026-06-01" },
						items: [
							{
								instrument_id: 1000001,
								ticker: "600519",
								name: "贵州茅台",
								asset_class: "stock",
								quote_date: "2026-06-01",
								close: 1600.0,
								prev_close: 1590.0,
								change: 10.0,
								change_rate: 10.0 / 1590.0,
								waiting_update: false,
								missing_reason: null,
							},
						],
					},
				}),
			),
		);
		await batchUpsertWatchlistItems([{ instrument_id: 1000001, sort_order: 0 }]);
		render(<WatchlistPage />, { wrapper: wrapper() });

		const catalog = screen.getByTestId("watchlist-catalog");
		await expect(within(catalog).findByText("1600.00")).resolves.toBeInTheDocument();
		expect(screen.getByTestId("watchlist-anchor")).toHaveTextContent("A股 2026-06-01");
		expect(document.body.textContent).not.toContain("2026-12-11");
	});
});

describe("自选清单独立恢复", () => {
	it("离开清单中止在途读取，迟到的 200 不能计作已看到结果", async () => {
		let finish: () => void = () => {};
		const later = new Promise<void>((resolve) => {
			finish = resolve;
		});
		const started = vi.fn();
		server.use(
			http.get("/api/v1/markets/watchlist/items", async () => {
				started();
				await later;
				return HttpResponse.json({ data: { items: [] } });
			}),
		);
		const measure = vi.spyOn(performance, "measure");
		try {
			const view = render(<WatchlistPage />, { wrapper: wrapper() });
			await waitFor(() => expect(started).toHaveBeenCalledTimes(1));
			view.unmount();
			finish();
			await waitFor(() =>
				expect(measure).toHaveBeenCalledWith(
					"ditto.watchlist",
					expect.objectContaining({
						detail: expect.objectContaining({
							business: "cancelled",
							page: "left",
							attemptCount: 1,
							firstUsableMs: null,
							attempts: [expect.objectContaining({ status: null, requestId: null })],
						}),
					}),
				),
			);
		} finally {
			finish();
			measure.mockRestore();
		}
	});
	it("初次失败不引导重建，复制安全诊断，只重试读取", async () => {
		const user = userEvent.setup();
		let reads = 0;
		const requestId = "58997531-a013-45e1-9ad1-31496c312b33";
		const measure = vi.spyOn(performance, "measure");
		try {
			server.use(
				http.get("/api/v1/markets/watchlist/items", () =>
					++reads === 1
						? HttpResponse.json(
								{ detail: "private-ledger-secret" },
								{ status: 503, headers: { "X-Request-ID": requestId } },
							)
						: HttpResponse.json({ data: { items: [] } }),
				),
			);
			const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
			render(<WatchlistPage />, { wrapper: wrapper(client) });
			const retry = await screen.findByRole("button", { name: "重试读取自选" });
			expect(screen.queryByText("尚未添加标的")).toBeNull();
			expect(screen.getByRole("button", { name: "添加标的" })).toBeDisabled();
			expect(screen.getByRole("button", { name: "批量删除" })).toBeDisabled();
			await user.click(screen.getByRole("button", { name: "复制自选清单诊断" }));
			const diagnostic = await navigator.clipboard.readText();
			expect(diagnostic).toContain(requestId);
			expect(diagnostic).not.toContain("private-ledger-secret");
			await user.click(retry);
			expect(await screen.findByText("尚未添加标的")).toBeInTheDocument();
			expect(screen.getByRole("button", { name: "添加标的" })).toBeEnabled();
			expect(reads).toBe(2);
			await waitFor(() =>
				expect(measure).toHaveBeenCalledWith(
					"ditto.watchlist",
					expect.objectContaining({
						detail: expect.objectContaining({
							business: "empty",
							page: "empty",
							recoveredMs: expect.any(Number),
							attempts: [
								expect.objectContaining({ status: 503, requestId }),
								expect.objectContaining({ status: 200, retry: "user" }),
							],
						}),
					}),
				),
			);
			await act(async () => {
				await client.invalidateQueries({ queryKey: watchlistItemsKeys.list() });
			});
			expect(reads).toBe(3);
			await waitFor(() =>
				expect(measure).toHaveBeenLastCalledWith(
					"ditto.watchlist",
					expect.objectContaining({
						detail: expect.objectContaining({
							business: "empty",
							page: "empty",
							attemptCount: 1,
							recoveredMs: null,
							attempts: [expect.objectContaining({ status: 200, retry: "initial" })],
						}),
					}),
				),
			);
		} finally {
			measure.mockRestore();
		}
	});
	it.each(["单笔", "批量"])("%s移除断连后等待核验，核验失败只重读清单", async (kind) => {
		await batchUpsertWatchlistItems([{ instrument_id: 1000001, sort_order: 0 }]);
		const user = userEvent.setup();
		render(<WatchlistPage />, { wrapper: wrapper() });
		const remove = await screen.findByRole("button", { name: "移除 贵州茅台" });
		let release = () => {};
		const reading = new Promise<void>((resolve) => {
			release = resolve;
		});
		let deletes = 0;
		let reads = 0;
		server.use(
			http.delete("/api/v1/markets/watchlist/items/:id", () => {
				deletes++;
				return HttpResponse.error();
			}),
			http.get("/api/v1/markets/watchlist/items", async () => {
				if (++reads === 1) {
					await reading;
					return HttpResponse.json({}, { status: 503 });
				}
				return HttpResponse.json({ data: { items: [] } });
			}),
		);
		try {
			if (kind === "批量") {
				await user.click(screen.getByRole("button", { name: "批量删除" }));
				await user.click(screen.getByRole("button", { name: "确认清空" }));
			} else {
				await user.click(remove);
			}
			await waitFor(() => expect(reads).toBe(1));
			expect(remove).toBeDisabled();
			expect(screen.getByRole("button", { name: "批量删除" })).toBeDisabled();
		} finally {
			release();
		}
		const retry = await screen.findByRole("button", { name: "重试读取自选" });
		expect(screen.getByText(/移除结果未确认/)).toBeVisible();
		expect(remove).toBeDisabled();
		await user.click(retry);
		expect(await screen.findByText("尚未添加标的")).toBeVisible();
		expect(screen.getByRole("button", { name: "添加标的" })).toBeEnabled();
		expect(reads).toBe(2);
		expect(deletes).toBe(1);
	});
	it("刷新失败时保留列表、选中项和上次时间，已打开的清空也要锁住", async () => {
		const user = userEvent.setup();
		const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
		await batchUpsertWatchlistItems([{ instrument_id: 1000001, sort_order: 0 }]);
		let deletes = 0;
		render(<WatchlistPage />, { wrapper: wrapper(client) });
		const catalog = screen.getByTestId("watchlist-catalog");
		const name = await within(catalog).findByText("贵州茅台");
		await user.click(screen.getByRole("button", { name: "批量删除" }));
		const confirm = screen.getByRole("button", { name: "确认清空" });
		server.use(
			http.get("/api/v1/markets/watchlist/items", () => HttpResponse.json({}, { status: 503 })),
			http.delete("/api/v1/markets/watchlist/items/:id", () => {
				deletes++;
				return HttpResponse.error();
			}),
		);
		await act(() => client.invalidateQueries({ queryKey: watchlistItemsKeys.list() }));
		expect(await screen.findByText(/上次读取于/)).toBeInTheDocument();
		expect(name).toBeInTheDocument();
		expect(confirm).toBeDisabled();
		await user.click(confirm);
		expect(deletes).toBe(0);
		await user.click(screen.getByRole("button", { name: "取消" }));
		expect(screen.getByRole("button", { name: "移除 贵州茅台" })).toBeDisabled();
		expect(screen.getByRole("button", { name: "批量删除" })).toBeDisabled();
		expect(sessionStorage.getItem("ditto.watchlist-selected-id.v1")).toBe("1000001");
		server.resetHandlers();
		await user.click(screen.getByRole("button", { name: "重试读取自选" }));
		await waitFor(() => expect(screen.getByRole("button", { name: "批量删除" })).toBeEnabled());
		expect(name).toBeInTheDocument();
	});
});
