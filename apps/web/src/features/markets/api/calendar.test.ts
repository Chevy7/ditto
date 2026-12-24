import "@/test/setup-msw";
import { describe, expect, it } from "vitest";
import {
	createCalendarCustomEvent,
	deleteCalendarCustomEvent,
	fetchMarketsCalendar,
	marketsCalendarKeys,
	updateCalendarCustomEvent,
} from "./calendar";

describe("markets calendar API adapter", () => {
	it("builds query keys and runs full calendar CRUD", async () => {
		expect(marketsCalendarKeys.range({ startDate: "2026-10-01", endDate: "2026-10-31" })).toEqual([
			"markets-calendar",
			"range",
			{ startDate: "2026-10-01", endDate: "2026-10-31" },
		]);

		const cal = await fetchMarketsCalendar({
			startDate: "2026-10-01",
			endDate: "2026-10-31",
			asOfDate: "2026-10-15",
			phase: "POST_CLOSE",
			accountId: "manual-a",
			category: "macro",
			holdingsOnly: false,
		});
		expect(cal.events.length).toBeGreaterThan(0);

		const created = await createCalendarCustomEvent({
			event_date: "2026-10-22",
			title: "半导体调研纪要复核",
			category: "personal",
			instrument_id: 1000001,
			notes: "核对渠道库存",
		});
		expect(created.title).toBe("半导体调研纪要复核");

		const updated = await updateCalendarCustomEvent(created.event_id, {
			title: "半导体调研复查（已更新）",
			notes: "补充最新季报",
		});
		expect(updated.title).toBe("半导体调研复查（已更新）");

		const deleted = await deleteCalendarCustomEvent(created.event_id);
		expect(deleted.deleted).toBe(true);

		const minimalCal = await fetchMarketsCalendar({
			startDate: "2026-10-01",
			endDate: "2026-10-31",
		});
		expect(minimalCal.start_date).toBe("2026-10-01");
	});
});
