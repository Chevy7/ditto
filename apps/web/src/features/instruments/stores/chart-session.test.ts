import { describe, expect, it } from "vitest";
import type { InstrumentChart } from "../api/instrument-workspace";
import { chartSnapshot, chartVisit, chartVisitKey, previousChartVisit } from "./chart-session";

const clock = { mode: "live", asOfDate: "2026-12-27", phase: "PRE_OPEN" } as const;
const signal = {
	id: "100001",
	source: "signals",
	accountId: "manual",
	planId: "plan",
	planVersion: 1,
	observeDate: "2026-06-05",
	returnTo: "/portfolio/signals?lake_generation_id=18",
} as const;
const windowState = { seriesDatasetKey: "weekly", range: { from: -12.2, to: 2.75 }, pinnedTime: 1773100800 };
const chart: InstrumentChart = {
	instrument_id: 100001,
	period: "weekly",
	adjustment: "none",
	as_of: "2026-12-27T01:00:00Z",
	knowledge_cutoff: "2026-12-27T01:00:00Z",
	publication_cutoff: "2026-12-27T01:00:00Z",
	source_snapshot_ids: ["snapshot-1"],
	calendar_snapshot_ids: ["calendar-1"],
	data_version_id: "version-1",
	bars: [],
	missing_adjustment_sessions: [],
	missing_sessions: [],
	timezone: "Asia/Shanghai",
	stale_reason: null,
	sources: ["tushare"],
	latest_price_date: "2026-06-05",
	provisional_adjustment: false,
};

describe("同一标签页的看图记录", () => {
	it("同证券同日换条件重跑不带入原筛选周线和钉点", () => {
		const source = { id: "100001", source: "screener", observeDate: "2026-06-01", visit: "a" } as const;
		const key = chartVisitKey(source, clock);
		if (!key) throw Error("需要筛选身份");
		chartVisit(key, "weekly", "snapshot").onViewClose(windowState);
		expect(previousChartVisit(chartVisitKey({ ...source }, clock))?.view).toEqual(windowState);
		expect(previousChartVisit(chartVisitKey({ ...source, visit: "b" }, clock))).toBeUndefined();
		expect(previousChartVisit(chartVisitKey({ ...source, visit: undefined }, clock))).toBeUndefined();
	});
	it("同一计划重开时忽略临时勾选凭证，仍区分原始信号和代际", () => {
		const href = `${signal.returnTo}&signal_id=s1`;
		const first = { ...signal, returnTo: `${href}&review_key=one` };
		const later = { ...signal, returnTo: `${href}&review_key=two` };
		const key = chartVisitKey(first, clock);
		if (!key) throw Error("需要计划身份");
		chartVisit(key, "weekly", "snapshot").onViewClose(windowState);
		expect(previousChartVisit(chartVisitKey(later, clock))?.view).toEqual(windowState);
		expect(chartVisitKey({ ...later, returnTo: href }, clock)).toEqual(key);
		for (const url of [href.replace("s1", "s2"), href.replace("18", "19")]) {
			expect(chartVisitKey({ ...later, returnTo: url }, clock)).not.toEqual(key);
		}
		expect(later.returnTo).toBe(`${href}&review_key=two`);
	});

	it("只恢复同一证券、来源、计划版本、账户、观察日、业务钟与代际", () => {
		const key = chartVisitKey(signal, clock);
		if (!key) throw Error("需要完整信号来源");
		chartVisit(key, "weekly", "snapshot").onViewClose(windowState);
		expect(previousChartVisit(key)?.period).toBe("weekly");
		expect(chartVisit(key, "weekly", "snapshot").initialView).toEqual(windowState);
		expect(chartVisit(key, "daily", "snapshot").initialView).toBeUndefined();
		for (const patch of [
			{ id: "100002" },
			{ source: "screener" },
			{ planId: "other" },
			{ accountId: "paper" },
			{ planVersion: 2 },
			{ observeDate: "2026-06-04" },
			{ returnTo: "/portfolio/signals?lake_generation_id=19" },
		] as const) {
			expect(previousChartVisit(chartVisitKey({ ...signal, ...patch }, clock))).toBeUndefined();
		}
		for (const patch of [{ mode: "historical" }, { asOfDate: "2026-12-26" }, { phase: "POST_CLOSE" }] as const) {
			expect(previousChartVisit(chartVisitKey(signal, { ...clock, ...patch }))).toBeUndefined();
		}
		for (const patch of [
			{ planVersion: undefined },
			{ accountId: undefined },
			{ planId: undefined },
			{ source: undefined },
			{ observeDate: undefined },
		]) {
			expect(chartVisitKey({ ...signal, ...patch }, clock)).toBeNull();
		}
	});
	it("换版与来源不明都拒绝恢复，分钟源独立核验", () => {
		const snapshot = chartSnapshot(chart);
		if (!snapshot) throw Error("需要图表快照");
		chartVisit("stock", "weekly", snapshot).onViewClose(windowState);
		for (const patch of [
			{ calendar_snapshot_ids: ["calendar-2"] },
			{ source_snapshot_ids: ["snapshot-2"] },
			{ data_version_id: "version-2" },
			{ adjustment: "qfq" },
			{ knowledge_cutoff: "2026-12-26T01:00:00Z" },
		]) {
			const changed = chartSnapshot({ ...chart, ...patch });
			if (!changed) throw Error("需要变更后快照");
			expect(chartVisit("stock", "weekly", changed)).toMatchObject({ changed: true, initialView: undefined });
		}
		expect(chartSnapshot({ ...chart, source_snapshot_ids: [] })).toBeNull();
		const minute = {
			source: "eltdx",
			fetched_at: "2026-06-05T07:00:00Z",
			freshness_semantics: "intraday_cached_non_pit",
		};
		expect(chartSnapshot(chart, minute)).not.toBe(chartSnapshot(chart, { ...minute, source: "other" }));
		expect(chartSnapshot(chart, { ...minute, fetched_at: null })).toBeNull();
	});
	it("按离开顺序保留最近 32 个入口", () => {
		for (let index = 0; index < 33; index++) chartVisit(String(index), "weekly", "snapshot").onViewClose(windowState);
		expect(previousChartVisit("0")).toBeUndefined();
		expect(previousChartVisit("1")?.view).toEqual(windowState);
		expect(previousChartVisit("32")?.view).toEqual(windowState);
	});
});
