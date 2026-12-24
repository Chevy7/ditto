import "@/test/setup-msw";
import { describe, expect, it } from "vitest";
import {
	batchUpsertWatchlistItems,
	deleteWatchlistItem,
	importLegacyWatchlist,
	listWatchlistItems,
	upsertWatchlistItem,
	watchlistItemsKeys,
} from "./watchlist-items";

describe("watchlist-items SQLite API adapter", () => {
	it("builds keys and performs CRUD + idempotent legacy import", async () => {
		expect(watchlistItemsKeys.list()).toEqual(["watchlist-items", "list", ""]);
		expect(watchlistItemsKeys.list("manual-a")).toEqual(["watchlist-items", "list", "manual-a"]);

		const empty = await listWatchlistItems();
		expect(empty).toEqual([]);

		const imported = await importLegacyWatchlist([
			{ instrument_id: 1000001, sort_order: 0 },
			{ instrument_id: 1000004, sort_order: 1 },
		]);
		expect(imported.imported_count).toBe(2);

		const upserted = await upsertWatchlistItem(1000001, {
			planned_entry: 1700,
			planned_stop: 1620,
			planned_target: 1920,
			thesis: "龙头缩量回踩支撑",
			invalidation_condition: "放量跌破 1620",
			sort_order: 0,
		});
		expect(upserted.planned_entry).toBe(1700);
		expect(upserted.thesis).toBe("龙头缩量回踩支撑");

		const batch = await batchUpsertWatchlistItems([{ instrument_id: 1000002, sort_order: 2 }]);
		expect(batch.some((item) => item.instrument_id === 1000002)).toBe(true);

		const listed = await listWatchlistItems("manual-a");
		expect(listed.length).toBeGreaterThanOrEqual(3);

		const deleted = await deleteWatchlistItem(1000004);
		expect(deleted.deleted).toBe(true);
	});
});
