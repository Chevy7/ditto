import { describe, expect, it } from "vitest";
import {
	parseSignalSearch,
	receiptConflict,
	signalComparison,
	signalHref,
	signalReceipt,
	signalSearch,
} from "./signal-receipt";

const sample = {
	signalId: "s/2",
	signalDate: "2026-06-05",
	accountId: "A",
	planId: "p2",
	version: 5,
	date: "2026-06-05",
	phase: "PRE_OPEN" as const,
	generation: 18,
	mode: "verify" as const,
	strategy: "ETF&动量",
	queueCount: 2,
	selectedIds: ["s,1", "s/2"],
	historical: true,
};
const clock = { as_of_date: sample.date, phase: sample.phase, lake_generation_id: sample.generation };
const plan = { signal_id: sample.signalId, plan_id: "p2", plan_version: 5, account_id: "A", signal_date: "2026-06-05" };
describe("signal return receipt", () => {
	it("retains filters, selected order and clock on reload and comparison", () => {
		const search = signalSearch(sample);
		const saved = parseSignalSearch(Object.fromEntries(new URLSearchParams(signalHref(search).split("?")[1])));
		expect(signalReceipt(saved)).toMatchObject(sample);
		const compare = signalComparison(signalHref(search), plan, clock);
		expect(compare?.mode).toBe("batch");
		expect(compare?.signal_id).toBe("s/2");
		expect(compare?.strategy).toBe(sample.strategy);
		expect(signalReceipt(compare!)?.selectedIds).toEqual(sample.selectedIds);
	});
	it("does not compare another account, version, plan, date or redirect", () => {
		const url = signalHref(signalSearch(sample));
		for (const mismatch of [{ plan_id: "p1" }, { plan_version: 6 }, { account_id: "B" }, { signal_date: "2026-06-06" }])
			expect(signalComparison(url, { ...plan, ...mismatch }, clock)).toBeNull();
		for (const path of ["//other", "/portfolio/risk", `${url}&signal_id=s1`, `${url}&plan_version=3`])
			expect(signalComparison(path, plan, clock)).toBeNull();
	});
	it("checks a comparison against the actual risk clock, publication and signal", () => {
		const url = signalHref(signalSearch(sample));
		for (const mismatch of [{ as_of_date: "2026-06-04" }, { phase: "POST_CLOSE" as const }, { lake_generation_id: 19 }])
			expect(signalComparison(url, plan, { ...clock, ...mismatch })).toBeNull();
		expect(signalComparison(url, { ...plan, signal_id: "other" }, clock)).toBeNull();
		expect(signalComparison(url, plan, undefined)).toBeNull();
		expect(signalComparison(signalHref(signalSearch({ ...sample, generation: undefined })), plan, clock)).toBeNull();
	});
	it("does not reinterpret an incomplete identity, malformed basket or broken clock as a live entry", () => {
		const valid = signalSearch(sample);
		expect(parseSignalSearch({ as_of_date: sample.date, phase: "PRE_OPEN", lake_generation_id: 12 })).toEqual({
			invalid: 1,
		});
		expect(parseSignalSearch({ queue_preview: "x" })).toEqual({ invalid: 1 });
		expect(parseSignalSearch({ ...valid, lake_generation_id: 0 })).toMatchObject({ lake_generation_id: 0 });
		expect(signalComparison(signalHref(valid), { ...plan, signal_id: null }, clock)).toBeNull();
		expect(parseSignalSearch({ mode: "browse" })).toEqual({ mode: "browse" });
		expect(parseSignalSearch({})).toEqual({});
		for (const override of [
			{ signal_date: "2026-02-29" },
			{ signal_id: " " },
			{ account_id: undefined },
			{ lake_generation_id: true },
			{ lake_generation_id: {} },
			{ phase: false },
			{ strategy: 5 },
			{ plan_version: 0 },
			{ plan_version: undefined },
			{ basket: "s,s" },
			{ basket: "%ZZ" },
			{ basket: ["s"] },
			{ historical: 1, phase: undefined },
			{ historical: 1, as_of_date: undefined },
			{ queue_count: 0 },
			{ queue_count: ["2"] },
			{ queue_count: "02" },
			{ auction: true },
			{ netted: "1x" },
			{ historical: "false" },
		]) {
			const parsed = parseSignalSearch({ ...valid, ...override });
			expect(parsed.invalid, JSON.stringify(override)).toBe(1);
			expect(parseSignalSearch(parsed).invalid).toBe(1);
		}
		expect(signalReceipt({})).toBeUndefined();
		expect(receiptConflict({ ...sample, invalid: true }, plan, 18)).toContain("无效");
		expect(signalComparison(undefined, plan, clock)).toBeNull();
		expect(signalComparison(signalHref(valid), null, clock)).toBeNull();
	});
	it("keeps the visible queue, including identifiers with punctuation, distinct from the selected orders", () => {
		const request = {
			...sample,
			queuePreview: ["s,1", "s/2"],
			selectedIds: ["s/2"],
			netted: true,
			auction: true,
			returnTo: "/portfolio/risk?x=1",
		};
		const search = signalSearch(request);
		const saved = parseSignalSearch(Object.fromEntries(new URLSearchParams(signalHref(search).split("?")[1])));
		expect(signalReceipt(saved)).toMatchObject(request);
	});
	it("requires a fresh choice on removal, version change or generation change", () => {
		expect(receiptConflict(sample, null, 18)).toContain("计划");
		expect(receiptConflict(sample, { ...plan, plan_version: 6 }, 18)).toContain("版本");
		expect(receiptConflict(sample, plan, 19)).toContain("代际");
		expect(receiptConflict(sample, plan, 18)).toBeNull();
	});
});
