import "@/test/setup-msw";
import { describe, expect, it } from "vitest";
import {
	createInstrumentObservation,
	deleteInstrumentObservation,
	dualContextKeys,
	fetchInstrumentDualContext,
	listInstrumentObservations,
} from "./dual-context";

describe("instrument dual-context & observations API adapter", () => {
	it("fetches dual-context and persists SQLite observations", async () => {
		expect(dualContextKeys.context(1000001)).toEqual(["instrument-dual-context", 1000001, {}]);
		expect(dualContextKeys.observations(1000001)).toEqual(["instrument-observations", 1000001]);
		expect(dualContextKeys.observations()).toEqual(["instrument-observations", "all"]);

		const ctx = await fetchInstrumentDualContext(1000001, {
			asOfDate: "2026-10-15",
			phase: "POST_CLOSE",
			accountId: "manual-a",
		});
		expect(ctx.instrument_id).toBe(1000001);
		expect(ctx.has_both_objects).toBe(true);

		const ctxDefault = await fetchInstrumentDualContext(1000002);
		expect(ctxDefault.instrument_id).toBe(1000002);

		const created = await createInstrumentObservation({
			instrument_id: 1000001,
			basis_close_date: "2026-10-15",
			earliest_executable_date: "2026-10-16",
			source_view: "chart",
			thesis: "放量突破箱体上沿",
			invalidation_condition: "收盘跌破 5 日线",
		});
		expect(created.instrument_id).toBe(1000001);

		const listed = await listInstrumentObservations({ instrumentId: 1000001, limit: 20 });
		expect(listed.some((obs) => obs.observation_id === created.observation_id)).toBe(true);

		const listedAll = await listInstrumentObservations();
		expect(Array.isArray(listedAll)).toBe(true);

		const deleted = await deleteInstrumentObservation(created.observation_id);
		expect(deleted.deleted).toBe(true);
	});
});
