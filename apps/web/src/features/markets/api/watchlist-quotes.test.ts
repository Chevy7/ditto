import { describe, expect, it } from "vitest";
import { fetchWatchlistQuotes } from "./watchlist-quotes";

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
});
