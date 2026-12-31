import { beforeEach, describe, expect, it, vi } from "vitest";

const key = "ditto.backtest-comparison.v1";

describe("backtest comparison session", () => {
	beforeEach(() => {
		vi.resetModules();
		sessionStorage.clear();
	});

	it("deduplicates, caps at eight, restores order after reload, and persists removal", async () => {
		const { useBacktestComparison: store } = await import("./backtest-comparison-store");
		for (let id = 0; id < 8; id += 1) expect(store.getState().setIncluded(`run-${id}`, true)).toBe(true);
		expect(store.getState().setIncluded("run-0", true)).toBe(true);
		expect(store.getState().setIncluded("run-8", true)).toBe(false);
		expect(store.getState().runIds).toHaveLength(8);
		vi.resetModules();
		const { useBacktestComparison: restored } = await import("./backtest-comparison-store");
		expect(restored.getState().runIds).toEqual(store.getState().runIds);
		expect(restored.getState().setIncluded("run-3", false)).toBe(true);
		expect(restored.getState().setIncluded("run-8", true)).toBe(true);
		expect(JSON.parse(sessionStorage.getItem(key) ?? "null")).toEqual(restored.getState().runIds);
		expect(restored.getState().runIds).toEqual([
			"run-0",
			"run-1",
			"run-2",
			"run-4",
			"run-5",
			"run-6",
			"run-7",
			"run-8",
		]);
	});

	it.each([
		"invalid json",
		'{"runIds":[]}',
		'["same","same"]',
		"[null]",
		'[""]',
		JSON.stringify(Array.from({ length: 9 }, (_, id) => `run-${id}`)),
	])("rejects an invalid session and recovers on a new selection: %s", async (stored) => {
		sessionStorage.setItem(key, stored);
		const { useBacktestComparison: store } = await import("./backtest-comparison-store");
		expect(store.getState().runIds).toEqual([]);
		expect(store.getState().error).toContain("无法恢复");
		expect(store.getState().setIncluded("valid-run", true)).toBe(true);
		expect(store.getState().error).toBeNull();
		expect(JSON.parse(sessionStorage.getItem(key) ?? "null")).toEqual(["valid-run"]);
	});

	it("scopes a pin to its report pair and clock and drops it when either report is removed", async () => {
		const { comparisonStoreFor } = await import("./backtest-comparison-store");
		const live = comparisonStoreFor(null);
		for (const id of ["A", "B", "C"]) live.getState().setIncluded(id, true);
		expect(live.getState().selectPair("C", "B", "2026-05-11")).toBe(true);
		live.getState().setIncluded("A", false);
		expect(comparisonStoreFor("2026-05-11:PRE_OPEN").getState().pinnedDate).toBeNull();
		vi.resetModules();
		const { useBacktestComparison: restored } = await import("./backtest-comparison-store");
		expect(restored.getState()).toMatchObject({ pair: ["C", "B"], pinnedDate: "2026-05-11" });
		restored.getState().setIncluded("B", false);
		restored.getState().setIncluded("B", true);
		expect(restored.getState()).toMatchObject({ pair: ["C", "B"], pinnedDate: null });
	});

	it("restores a window only for the same two reports, including reverse direction", async () => {
		const { useBacktestComparison: store } = await import("./backtest-comparison-store");
		const interval = { from: "2026-05-11", to: "2026-05-18" };
		for (const id of ["A", "B", "C"]) store.getState().setIncluded(id, true);
		store.getState().selectPair("C", "B", null, interval);
		store.getState().selectPair("B", "C", "2026-05-11");
		store.getState().setIncluded("A", false);
		vi.resetModules();
		const { useBacktestComparison: restored } = await import("./backtest-comparison-store");
		expect(restored.getState()).toMatchObject({ interval, pair: ["B", "C"], pinnedDate: "2026-05-11" });
		restored.getState().setIncluded("A", true);
		expect(restored.getState().interval).toEqual(interval);
		restored.getState().selectPair("A", "B");
		expect(restored.getState().interval).toBeNull();
		restored.getState().selectPair("A", "B", null, interval);
		restored.getState().setIncluded("B", false);
		restored.getState().setIncluded("B", true);
		expect(restored.getState()).toMatchObject({ pair: ["A", "B"], interval: null });
	});

	it("keeps an incomplete draft but rejects a corrupt date without extending it to a default boundary", async () => {
		const selection = { runIds: ["A", "B"], pair: ["B", "A"], pinnedDate: "2026-05-11" };
		sessionStorage.setItem(key, JSON.stringify({ ...selection, interval: { from: "2026-02-30", to: "2026-05-18" } }));
		const { useBacktestComparison: store } = await import("./backtest-comparison-store");
		expect(store.getState()).toMatchObject({
			...selection,
			interval: null,
			error: expect.stringContaining("区间未恢复"),
		});
		const partial = { from: "2026-05-11", to: "" };
		store.getState().selectPair("B", "A", null, partial);
		vi.resetModules();
		const { useBacktestComparison: restored } = await import("./backtest-comparison-store");
		expect(restored.getState()).toMatchObject({ interval: partial, error: null });
		restored.getState().selectPair("B", "A", null, { from: "", to: "" });
		expect(restored.getState().interval).toBeNull();
	});

	it.each(["2026-02-30", 0, ["2026-01-01"]])(
		"drops an invalid stored pin %j without losing direction",
		async (pinnedDate) => {
			sessionStorage.setItem(key, JSON.stringify({ runIds: ["A", "B"], pair: ["B", "A"], pinnedDate }));
			const { useBacktestComparison: store } = await import("./backtest-comparison-store");
			expect(store.getState()).toMatchObject({ pair: ["B", "A"], pinnedDate: null });
		},
	);
});

it("keeps the independent report comparison apart from live and other snapshot samples", async () => {
	sessionStorage.clear();
	const { comparisonStoreFor } = await import("./backtest-comparison-store");
	const live = comparisonStoreFor(null);
	live.setState({ runIds: [], error: null });
	live.getState().setIncluded("now", true);
	const past = comparisonStoreFor("2026-06-03:PRE_OPEN");
	past.getState().setIncluded("report-through-05", true);
	expect(live.getState().runIds).toEqual(["now"]);
	expect(comparisonStoreFor("2026-06-03:POST_CLOSE").getState().runIds).toEqual([]);
	expect(comparisonStoreFor("2026-06-03:PRE_OPEN").getState().runIds).toEqual(["report-through-05"]);
});

it("restores explicit direction with its clock, including removed members, until cleared", async () => {
	vi.resetModules();
	sessionStorage.clear();
	const first = await import("./backtest-comparison-store");
	const store = first.comparisonStoreFor(null);
	for (const id of ["A", "B", "C"]) store.getState().setIncluded(id, true);
	expect(store.getState().selectPair("C", "B")).toBe(true);
	expect(first.comparisonStoreFor("2026-06-02:PRE_OPEN").getState().pair).toBeNull();
	store.getState().setIncluded("C", false);
	vi.resetModules();
	const { useBacktestComparison: restored } = await import("./backtest-comparison-store");
	expect(restored.getState()).toMatchObject({ runIds: ["A", "B"], pair: ["C", "B"] });
	const fail = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
		throw new Error("quota exceeded");
	});
	try {
		expect(restored.getState().selectPair("A", "B")).toBe(false);
		expect(restored.getState().pair).toEqual(["C", "B"]);
	} finally {
		fail.mockRestore();
	}
	for (const id of ["A", "B"]) restored.getState().setIncluded(id, false);
	expect(restored.getState().pair).toBeNull();
});
