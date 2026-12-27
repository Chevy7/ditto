import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useQueryClockStore } from "@/features/shell";
import { server } from "@/test/setup-msw";
import { MarketsLiveGlobalBoard } from "./markets-live-global-board";

vi.mock("@tanstack/react-router", () => ({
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

function wrapper() {
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	return ({ children }: { children: ReactNode }) => (
		<QueryClientProvider client={client}>{children}</QueryClientProvider>
	);
}

describe("MarketsLiveGlobalBoard (local-224 G8C Tier 2 6-group live dashboard)", () => {
	const originalVisibilityDescriptor = Object.getOwnPropertyDescriptor(document, "visibilityState");

	beforeEach(() => {
		useQueryClockStore.getState().reset();
	});

	afterEach(() => {
		if (originalVisibilityDescriptor) {
			Object.defineProperty(document, "visibilityState", originalVisibilityDescriptor);
		} else {
			Object.defineProperty(document, "visibilityState", {
				configurable: true,
				value: "visible",
			});
		}
	});

	it("renders all 6 live groups, AIP-140 yield/rate formatting, paired spreads, status badges & instrument links", async () => {
		render(<MarketsLiveGlobalBoard />, { wrapper: wrapper() });

		for (const groupKey of [
			"crypto",
			"us_treasury_yield",
			"precious_metal",
			"fx_and_dxy",
			"global_index",
			"us_index_futures",
		]) {
			await expect(screen.findByTestId(`live-market-group-${groupKey}`)).resolves.toBeInTheDocument();
		}

		// AIP-140 yield (0.0438 -> 4.380%) and 10Y-2Y spread (+26bp)
		const us10yRow = screen.getByTestId("live-quote-row-US10Y");
		expect(us10yRow).toHaveTextContent("4.380%");
		expect(screen.getByTestId("live-spread-US10Y")).toHaveTextContent("10Y-2Y +26bp");

		// Precious metal futures-spot spread & CNH-CNY basis
		expect(screen.getByTestId("live-spread-GC")).toHaveTextContent("期现 +13.80");
		expect(screen.getByTestId("live-spread-USDCNH")).toHaveTextContent("CNH-CNY +75bp");

		// Click-through link to /instruments/$id and backup source_badge attribution
		const btcLink = screen.getByRole("link", { name: "比特币 BTC" });
		expect(btcLink).toHaveAttribute("href", "/instruments/9001?tab=chart");
		expect(screen.getByTestId("live-source-GC")).toHaveTextContent("eltdx");

		// Badges render clean labels without raw backend enums
		expect(screen.getAllByTestId("live-freshness-live").length).toBeGreaterThan(0);
		expect(screen.getAllByTestId("live-freshness-delayed_10m").length).toBeGreaterThan(0);
		expect(screen.getAllByTestId("live-freshness-market_closed").length).toBeGreaterThan(0);
		const boardText = screen.getByTestId("markets-live-global-board").textContent ?? "";
		expect(boardText).not.toMatch(/delayed_10m|market_closed|binance_vision|cnbc_batch/);
	});

	it.each([
		["yahoo_chart", "Yahoo"],
		["eltdx", "eltdx"],
	])("marks %s degradation on fresh rows by provider", async (source, badge) => {
		server.use(
			http.get("*/api/v1/markets/live-overview", () =>
				HttpResponse.json({
					data: {
						fetched_at: "2026-12-23T03:35:00Z",
						degraded_sources: [source],
						groups: [
							{
								group_key: "fx_and_dxy",
								title: "外汇",
								items: [
									{
										ticker: "DXY",
										name: "美元指数",
										source_badge: badge,
										currency: "USD",
										freshness_state: "fresh",
										last_price: 104.25,
									},
								],
							},
						],
					},
				}),
			),
		);
		render(<MarketsLiveGlobalBoard />, { wrapper: wrapper() });
		expect(await screen.findByTestId("live-quote-row-DXY")).toHaveTextContent("来源降级，交叉核对后使用");
	});
	it("surfaces stale quotes and friendly degraded-source notice without leaking raw enum strings", async () => {
		server.use(
			http.get("/api/v1/markets/live-overview", () =>
				HttpResponse.json({
					data: {
						fetched_at: "2026-12-23T03:35:00Z",
						degraded_sources: ["cnbc_batch"],
						groups: [
							{
								group_key: "fx_and_dxy",
								title: "美元指数与外汇",
								items: [
									{
										instrument_id: null,
										ticker: "DXY",
										name: "美元指数 DXY",
										asset_class: "fx",
										group_key: "fx_and_dxy",
										last_price: 104.25,
										change_amount: -0.35,
										change_rate: -0.0033,
										day_high: null,
										day_low: null,
										quote_time: "2026-12-23T01:00:00Z",
										freshness_state: "stale",
										source_badge: "CNBC",
										currency: "USD",
										is_yield_rate: false,
										paired_spread_bps_or_points: null,
										paired_spread_unit: null,
										paired_spread_label: null,
									},
								],
							},
						],
					},
				}),
			),
		);

		render(<MarketsLiveGlobalBoard />, { wrapper: wrapper() });
		await expect(screen.findByTestId("live-market-degraded-banner")).resolves.toHaveTextContent("部分源降级：CNBC");
		expect(screen.getAllByTestId("live-freshness-stale")).toHaveLength(1);
		const stale = screen.getByTestId("live-quote-row-DXY");
		expect(stale).toHaveTextContent("12-23 09:00");
		expect(stale).toHaveTextContent("不可作当前报价");
		expect(stale).toHaveTextContent("CNBC");
		expect(screen.getByTestId("markets-live-global-board").textContent ?? "").not.toContain("cnbc_batch");
	});

	it("makes zero live HTTP requests when QueryClock is in historical mode", async () => {
		let requestCount = 0;
		server.use(
			http.get("/api/v1/markets/live-overview", () => {
				requestCount += 1;
				return HttpResponse.json({
					data: { fetched_at: "2026-12-23T03:35:00Z", degraded_sources: [], groups: [] },
				});
			}),
		);

		act(() => {
			useQueryClockStore.getState().enterHistorical("2026-05-20", "POST_CLOSE");
		});
		render(<MarketsLiveGlobalBoard />, { wrapper: wrapper() });
		expect(screen.getByText(/历史时点回放模式已暂停实时行情轮询/)).toBeInTheDocument();
		await waitFor(() => {
			expect(requestCount).toBe(0);
		});
	});

	it("pauses background polling when document.visibilityState becomes hidden", async () => {
		vi.useFakeTimers();
		let requestCount = 0;
		server.use(
			http.get("/api/v1/markets/live-overview", () => {
				requestCount += 1;
				return HttpResponse.json({
					data: { fetched_at: "2026-12-23T03:35:00Z", degraded_sources: [], groups: [] },
				});
			}),
		);

		try {
			render(<MarketsLiveGlobalBoard />, { wrapper: wrapper() });
			await act(async () => {
				await vi.advanceTimersByTimeAsync(50);
			});
			expect(requestCount).toBe(1);

			// Hide tab -> zero further polling over 30s
			Object.defineProperty(document, "visibilityState", { configurable: true, value: "hidden" });
			act(() => {
				document.dispatchEvent(new Event("visibilitychange"));
			});
			await act(async () => {
				await vi.advanceTimersByTimeAsync(30_000);
			});
			expect(requestCount).toBe(1);
		} finally {
			vi.useRealTimers();
		}
	});
});
