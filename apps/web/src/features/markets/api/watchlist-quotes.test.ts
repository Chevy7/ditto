import { HttpResponse, http } from "msw";
import { describe, expect, it } from "vitest";
import { server } from "@/test/setup-msw";
import { fetchWatchlistQuotes, WATCHLIST_QUOTES_MAX_BATCH } from "./watchlist-quotes";

describe("fetchWatchlistQuotes", () => {
	it("returns empty response without network call when instrumentIds is empty", async () => {
		const res = await fetchWatchlistQuotes({ instrumentIds: [], mode: "latest" });
		expect(res).toEqual({
			mode: "latest",
			common_trade_date: null,
			asset_class_latest_dates: {},
			items: [],
		});
	});

	it("rejects unpaired asOfDate / phase fail-closed", async () => {
		await expect(
			fetchWatchlistQuotes({ instrumentIds: [1000001], mode: "latest", asOfDate: "2026-10-15" }),
		).rejects.toThrow("paired asOfDate and phase");
	});

	it("fetches latest mixed-date quotes and common_date aligned quotes with explicit NO_QUOTE_ON_DATE", async () => {
		const latest = await fetchWatchlistQuotes({
			instrumentIds: [1000001, 1000004, 1000005],
			mode: "latest",
		});
		expect(latest.mode).toBe("latest");
		expect(latest.asset_class_latest_dates?.["stock"]).toBe("2026-10-16");
		expect(latest.asset_class_latest_dates?.["etf"]).toBe("2026-10-15");
		expect(latest.items[0]?.quote_date).toBe("2026-10-16");
		expect(latest.items[1]?.waiting_update).toBe(true);

		const common = await fetchWatchlistQuotes({
			instrumentIds: [1000001, 1000004, 1000005],
			mode: "common_date",
			targetDate: "2026-10-15",
			asOfDate: "2026-10-16",
			phase: "POST_CLOSE",
		});
		expect(common.mode).toBe("common_date");
		expect(common.common_trade_date).toBe("2026-10-15");
		expect(common.items[2]?.close).toBeNull();
		expect(common.items[2]?.missing_reason).toBe("NO_QUOTE_ON_DATE");
	});

	it("chunks requests exceeding 200 instrument IDs and merges latest/common_date batches", async () => {
		const observedBatchSizes: number[] = [];
		server.use(
			http.post("/api/v1/markets/watchlist/quotes", async ({ request }) => {
				const body = (await request.json()) as {
					instrument_ids: number[];
					mode: "latest" | "common_date";
					target_date?: string;
				};
				observedBatchSizes.push(body.instrument_ids.length);
				const day = body.target_date ?? "2026-10-15";
				return HttpResponse.json({
					data: {
						mode: body.mode,
						common_trade_date: day,
						asset_class_latest_dates: { stock: "2026-10-16", etf: "2026-10-15" },
						items: body.instrument_ids.map((id) => ({
							instrument_id: id,
							ticker: String(id),
							name: `标的${id}`,
							asset_class: "stock",
							quote_date: day,
							close: 10.0,
							prev_close: 9.8,
							change: 0.2,
							change_pct: 0.2 / 9.8,
							waiting_update: false,
							missing_reason: null,
						})),
					},
				});
			}),
		);

		const ids = Array.from({ length: WATCHLIST_QUOTES_MAX_BATCH + 1 }, (_, i) => 1_000_001 + i);
		const latest = await fetchWatchlistQuotes({ instrumentIds: ids, mode: "latest" });
		expect(observedBatchSizes).toEqual([200, 1]);
		expect(latest.items).toHaveLength(201);
		expect(latest.common_trade_date).toBe("2026-10-15");

		observedBatchSizes.length = 0;
		const common = await fetchWatchlistQuotes({ instrumentIds: ids, mode: "common_date" });
		// Probe chunks (200 + 1) + aligned chunks (200 + 1)
		expect(observedBatchSizes).toEqual([200, 1, 200, 1]);
		expect(common.items).toHaveLength(201);
		expect(common.common_trade_date).toBe("2026-10-15");
	});
});
