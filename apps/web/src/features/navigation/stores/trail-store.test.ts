import { beforeEach, describe, expect, it, vi } from "vitest";
import {
	captureScrollTopByPane,
	consumeHistoryReturn,
	restoreTrailFrameDom,
	returnThroughHistory,
	useNavigationTrailStore,
} from "./trail-store";

describe("useNavigationTrailStore (V15 global trail back-stack)", () => {
	beforeEach(() => {
		useNavigationTrailStore.getState().clearTrail();
		document.body.innerHTML = "";
	});

	it("pushes and pops TrailFrames in LIFO order and records pendingRestore", () => {
		const store = useNavigationTrailStore.getState();
		store.pushFrame({
			route: "/markets/screener",
			label: "选股器",
			scrollTopByPane: { main: 240, detail: 80 },
			selectionKey: "600519.SH",
			focusSelector: "[data-row-key='600519.SH']",
		});
		store.pushFrame({
			route: "/instruments/1000001",
			search: { tab: "chart" },
			label: "600519 贵州茅台",
			scrollTopByPane: { main: 120 },
		});

		expect(useNavigationTrailStore.getState().frames).toHaveLength(2);
		expect(useNavigationTrailStore.getState().frames.at(-1)?.label).toBe("600519 贵州茅台");

		const top = useNavigationTrailStore.getState().popFrame();
		expect(top?.route).toBe("/instruments/1000001");
		expect(top?.search).toEqual({ tab: "chart" });
		expect(useNavigationTrailStore.getState().pendingRestore).toEqual(top);
		expect(useNavigationTrailStore.getState().frames).toHaveLength(1);

		const consumed = useNavigationTrailStore.getState().consumePendingRestore();
		expect(consumed).toEqual(top);
		expect(useNavigationTrailStore.getState().pendingRestore).toBeNull();

		const second = useNavigationTrailStore.getState().popFrame();
		expect(second?.route).toBe("/markets/screener");
		expect(second?.selectionKey).toBe("600519.SH");

		expect(useNavigationTrailStore.getState().popFrame()).toBeNull();
	});

	it("returns a single step only for this source and destination at adjacent history indexes", () => {
		const old = window.history.state;
		const url = window.location.href;
		const back = vi.spyOn(window.history, "back").mockImplementation(() => {});
		const origin = "/markets/screener";
		const entry = "/instruments/100001";
		try {
			window.history.replaceState({ __TSR_index: 11 }, "", origin);
			useNavigationTrailStore.getState().pushFrame({ route: origin, label: "选股器", destination: entry });
			window.history.replaceState({ __TSR_index: 12 }, "", "/instruments/100002");
			expect(returnThroughHistory()).toBe(false);
			window.history.replaceState({ __TSR_index: 13 }, "", entry);
			expect(returnThroughHistory()).toBe(false);
			window.history.replaceState({ __TSR_index: 12 }, "", entry);
			expect(returnThroughHistory("/portfolio/signals")).toBe(false);
			expect(back).not.toHaveBeenCalled();
			expect(returnThroughHistory(origin)).toBe(true);
			expect(back).toHaveBeenCalledOnce();
			const source = { pathname: origin, state: { __TSR_index: 11 } };
			const chart = { pathname: entry, state: { __TSR_index: 12 } };
			consumeHistoryReturn(source, chart);
			expect(useNavigationTrailStore.getState().frames).toHaveLength(1);
			window.history.replaceState({ __TSR_index: 11 }, "", origin);
			consumeHistoryReturn(chart, source);
			consumeHistoryReturn(chart, source);
			expect(useNavigationTrailStore.getState().frames).toHaveLength(0);
			expect(useNavigationTrailStore.getState().pendingRestore?.route).toBe(origin);
		} finally {
			window.history.replaceState(old, "", url);
			back.mockRestore();
		}
	});

	it.each([
		["the same chart", "signals", "chart", true],
		["a different chart entry at the same path and index", "signals", "unrelated", false],
		["a different origin at the same path and index", "other-signals", "chart", false],
	] as const)("restores the original link after Back → Forward → Back for %s", (_, sourceKey, key, shouldRestore) => {
		const old = window.history.state;
		const url = window.location.href;
		const origin = { pathname: "/portfolio/signals", state: { __TSR_index: 1, __TSR_key: "signals" } };
		const chart = { pathname: "/instruments/100001", state: { __TSR_index: 2, __TSR_key: "chart" } };
		const next = { ...chart, state: { ...chart.state, __TSR_key: key } };
		const store = useNavigationTrailStore.getState();
		try {
			window.history.replaceState(origin.state, "", origin.pathname);
			store.pushFrame({
				route: origin.pathname,
				destination: chart.pathname,
				label: "次日信号",
				selectionKey: "sig-n3-exit-700",
			});
			consumeHistoryReturn(chart, origin);
			expect(store.consumePendingRestore()?.selectionKey).toBe("sig-n3-exit-700");
			consumeHistoryReturn({ ...origin, state: { ...origin.state, __TSR_key: sourceKey } }, next);
			expect(store.consumePendingRestore()).toBeNull();
			consumeHistoryReturn(next, origin);
			const restored = store.consumePendingRestore();
			if (!shouldRestore) {
				expect(restored).toBeNull();
				return;
			}
			if (!restored) throw new Error("Second Back lost the chart origin");
			document.body.innerHTML = '<a href="#" data-trail-selection-key="sig-n3-exit-700">看图</a>';
			restoreTrailFrameDom(restored);
			expect(document.activeElement).toBe(document.querySelector("a"));
			expect(store.consumePendingRestore()).toBeNull();
		} finally {
			window.history.replaceState(old, "", url);
		}
	});

	it("clears trail and pendingRestore on top-level domain switch", () => {
		useNavigationTrailStore.getState().pushFrame({
			route: "/",
			label: "今日驾驶舱",
			scrollTopByPane: { main: 100 },
		});
		useNavigationTrailStore.getState().clearTrail();
		expect(useNavigationTrailStore.getState().frames).toEqual([]);
		expect(useNavigationTrailStore.getState().pendingRestore).toBeNull();
	});

	it("captures and restores [data-scroll-pane] scrollTop on both root main and nested panes, plus focus with preventScroll", () => {
		const main = document.createElement("main");
		main.setAttribute("data-scroll-pane", "main");
		main.scrollTop = 180;
		const listPane = document.createElement("div");
		listPane.setAttribute("data-scroll-pane", "list");
		listPane.scrollTop = 360;
		const rowBtn = document.createElement("button");
		rowBtn.setAttribute("data-row-key", "600519.SH");
		const focusSpy = vi.spyOn(rowBtn, "focus");
		listPane.appendChild(rowBtn);
		main.appendChild(listPane);
		document.body.appendChild(main);

		const captured = captureScrollTopByPane(main);
		expect(captured).toEqual({ main: 180, list: 360 });

		// Simulate scroll reset after navigating back
		main.scrollTop = 0;
		listPane.scrollTop = 0;
		restoreTrailFrameDom(
			{
				route: "/markets/watchlist",
				label: "自选清单",
				scrollTopByPane: captured,
				focusSelector: "[data-row-key='600519.SH']",
			},
			main,
		);

		expect(main.scrollTop).toBe(180);
		expect(listPane.scrollTop).toBe(360);
		expect(focusSpy).toHaveBeenCalledWith({ preventScroll: true });
	});

	it("restores focus and visibility via frame.selectionKey when focusSelector is omitted or stale", () => {
		const main = document.createElement("main");
		const rowEl = document.createElement("a");
		rowEl.href = "/instruments/1000001";
		rowEl.setAttribute("data-trail-selection-key", "1000001");
		const focusSpy = vi.spyOn(rowEl, "focus");
		const scrollSpy = vi.fn();
		rowEl.scrollIntoView = scrollSpy;
		main.appendChild(rowEl);
		document.body.appendChild(main);

		restoreTrailFrameDom(
			{
				route: "/markets/screener",
				label: "选股器",
				scrollTopByPane: {},
				selectionKey: "1000001",
			},
			main,
		);

		expect(scrollSpy).toHaveBeenCalledWith({ block: "nearest" });
		expect(focusSpy).toHaveBeenCalledWith({ preventScroll: true });
	});
});
