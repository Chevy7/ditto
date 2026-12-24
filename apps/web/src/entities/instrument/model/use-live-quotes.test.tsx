import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { server } from "@/test/setup-msw";
import { useLiveQuotes, useTodayLivePulse } from "./use-live-quotes";

function makeWrapper() {
	const client = new QueryClient({
		defaultOptions: {
			queries: { retry: false },
		},
	});
	return ({ children }: { readonly children: ReactNode }) => (
		<QueryClientProvider client={client}>{children}</QueryClientProvider>
	);
}

afterEach(() => {
	server.resetHandlers();
	vi.restoreAllMocks();
});

describe("useLiveQuotes and useTodayLivePulse", () => {
	it("issues ZERO network calls in historical clock mode or closed session", async () => {
		const quotesSpy = vi.fn();
		const pulseSpy = vi.fn();
		server.use(
			http.post("/api/v1/markets/live/quotes", () => {
				quotesSpy();
				return HttpResponse.json({ data: { items: [], short_circuited: true } });
			}),
			http.get("/api/v1/today/live-pulse", () => {
				pulseSpy();
				return HttpResponse.json({ data: { short_circuited: true } });
			}),
		);

		const historicalQuotes = renderHook(
			() =>
				useLiveQuotes({
					instrumentIds: [1, 2],
					clockMode: "historical",
					asOfDate: "2026-10-15",
					nowMs: Date.parse("2026-10-16T10:15:00+08:00"),
				}),
			{ wrapper: makeWrapper() },
		);
		const closedQuotes = renderHook(
			() =>
				useLiveQuotes({
					instrumentIds: [1, 2],
					clockMode: "live",
					asOfDate: null,
					nowMs: Date.parse("2026-10-16T20:30:00+08:00"),
				}),
			{ wrapper: makeWrapper() },
		);
		const closedPulse = renderHook(
			() =>
				useTodayLivePulse({
					clockMode: "historical",
					asOfDate: "2026-10-15",
					nowMs: Date.parse("2026-10-16T10:15:00+08:00"),
				}),
			{ wrapper: makeWrapper() },
		);

		await new Promise((resolve) => setTimeout(resolve, 40));
		expect(historicalQuotes.result.current.isActive).toBe(false);
		expect(closedQuotes.result.current.isActive).toBe(false);
		expect(closedPulse.result.current.isActive).toBe(false);
		expect(quotesSpy).not.toHaveBeenCalled();
		expect(pulseSpy).not.toHaveBeenCalled();
	});

	it("polls live quotes and live pulse only during active live session and exposes lookup map", async () => {
		const liveMs = Date.parse("2026-10-16T10:15:00+08:00");
		const quotesHook = renderHook(
			() =>
				useLiveQuotes({
					instrumentIds: [1],
					clockMode: "live",
					asOfDate: null,
					nowMs: liveMs,
				}),
			{ wrapper: makeWrapper() },
		);
		const pulseHook = renderHook(
			() =>
				useTodayLivePulse({
					clockMode: "live",
					asOfDate: null,
					nowMs: liveMs,
				}),
			{ wrapper: makeWrapper() },
		);

		await waitFor(() => {
			expect(quotesHook.result.current.quoteByInstrumentId.size).toBeGreaterThan(0);
			expect(pulseHook.result.current.query.data?.up_count).toBeGreaterThan(0);
		});
		expect(quotesHook.result.current.isActive).toBe(true);
		expect(quotesHook.result.current.session).toBe("LIVE");
		expect(pulseHook.result.current.isActive).toBe(true);
	});

	it("aborts in-flight live quote request when instrument list changes rapidly", async () => {
		let abortedCount = 0;
		server.use(
			http.post("/api/v1/markets/live/quotes", async ({ request }) => {
				const body = (await request.json()) as { instrument_ids?: number[] };
				if (body.instrument_ids?.[0] === 1) {
					await new Promise<void>((resolve) => {
						request.signal.addEventListener("abort", () => {
							abortedCount += 1;
							resolve();
						});
					});
					return HttpResponse.json({ data: { items: [], short_circuited: true } });
				}
				return HttpResponse.json({
					data: {
						freshness_semantics: "intraday_live_ephemeral",
						market_session: "LIVE",
						short_circuited: false,
						short_circuit_reason: null,
						fetched_at: "2026-10-16T10:16:00+08:00",
						degraded_reason: null,
						items: [
							{
								instrument_id: 2,
								ts_code: "510300.SH",
								name: "沪深300ETF",
								last_price: 4.12,
								pre_close: 4.08,
								open_price: 4.09,
								high_price: 4.14,
								low_price: 4.07,
								change_pct: 0.98,
								volume_shares: 500000,
								amount_cny: 2060000,
								inside_dish_shares: 200000,
								outer_disc_shares: 300000,
								inside_outer_ratio: 1.5,
								is_limit_up: false,
								is_limit_down: false,
								fetched_at: "2026-10-16T10:16:00+08:00",
							},
						],
					},
				});
			}),
		);

		const liveMs = Date.parse("2026-10-16T10:15:00+08:00");
		const { result, rerender } = renderHook(
			({ ids }: { readonly ids: readonly number[] }) =>
				useLiveQuotes({
					instrumentIds: ids,
					clockMode: "live",
					asOfDate: null,
					nowMs: liveMs,
				}),
			{ initialProps: { ids: [1] as readonly number[] }, wrapper: makeWrapper() },
		);

		await new Promise((resolve) => setTimeout(resolve, 15));
		rerender({ ids: [2] });

		await waitFor(() => {
			expect(result.current.quoteByInstrumentId.get(2)?.last_price).toBe(4.12);
		});
		expect(abortedCount).toBe(1);
	});
});
