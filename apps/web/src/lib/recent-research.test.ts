import { defaultParseSearch } from "@tanstack/react-router";
import { beforeEach, describe, expect, it } from "vitest";
import {
	buildBacktestCompareHref,
	isIndependentCompareTab,
	markIndependentCompareTab,
	parseBacktestRouteSearch,
	parseFactorLabRouteSearch,
	RECENT_RESEARCH_STORAGE_KEY,
	readRecentResearchSnapshot,
	saveRecentResearchSnapshot,
} from "./recent-research";

describe("recent-research storage & search helpers", () => {
	beforeEach(() => {
		window.localStorage.clear();
		window.sessionStorage.clear();
	});

	it("round-trips the ordinary comparison session without opting saved links in", () => {
		const href = buildBacktestCompareHref({
			primaryRunId: "C",
			tab: "compare",
			runs: ["A", "B", "C"],
			comparison: "session",
		});
		const params = new URL(href, "http://ditto.local").searchParams;
		expect(parseBacktestRouteSearch(Object.fromEntries(params))).toMatchObject({
			comparison: "session",
			runs: "A,B,C",
		});
		expect(parseBacktestRouteSearch({ comparison: "yes" }).comparison).toBeUndefined();
	});

	it("builds and parses full backtest comparison query context cleanly", () => {
		const href = buildBacktestCompareHref({
			primaryRunId: "run-baseline",
			tab: "compare",
			runs: ["run-baseline", "run-variant"],
			baseline: "run-baseline",
			variant: "run-variant",
			from: "2024-10-08",
			to: "2024-11-15",
			pinnedDate: "2024-11-09",
			judgmentId: "research-judgment:sha256:abc",
		});
		expect(href).toBe(
			"/research/backtests/run-baseline?tab=compare&runs=run-baseline%2Crun-variant&baseline=run-baseline&variant=run-variant&from=2024-10-08&to=2024-11-15&pinnedDate=2024-11-09&judgmentId=research-judgment%3Asha256%3Aabc",
		);
		const url = new URL(href, "http://ditto.local");
		const parsed = parseBacktestRouteSearch(Object.fromEntries(url.searchParams.entries()));
		expect(parsed).toEqual({
			tab: "compare",
			runs: "run-baseline,run-variant",
			baseline: "run-baseline",
			variant: "run-variant",
			from: "2024-10-08",
			to: "2024-11-15",
			pinnedDate: "2024-11-09",
			judgmentId: "research-judgment:sha256:abc",
		});
	});

	it.each([8, 64])("restores eight numeric identities of length %i without reversing the manual pair", (size) => {
		const ids = Array.from({ length: 8 }, (_, i) => String(i).repeat(size));
		const href = buildBacktestCompareHref({
			primaryRunId: ids[0] ?? "",
			tab: "compare",
			runs: ids,
			baseline: ids[6] ?? "",
			variant: ids[5] ?? "",
			compareTab: true,
		});
		const parsed = parseBacktestRouteSearch(defaultParseSearch(new URL(href, "http://localhost").search));
		expect(parsed.runs?.split(",")).toEqual(ids);
		expect(parsed).toMatchObject({ baseline: ids[6], variant: ids[5], compareTab: "1" });
	});
	it("rejects explicit malformed directions instead of selecting a default", () => {
		for (const bad of ["?", 12345678, "", "A,B", " A", null]) {
			expect(parseBacktestRouteSearch({ runs: "A,B,C", baseline: bad, variant: "B" }).invalidRuns).toBe(true);
			expect(parseBacktestRouteSearch({ runs: "A,B,C", variant: bad }).invalidRuns).toBe(true);
		}
	});
	it("rejects extra, duplicate and malformed members", () => {
		for (const runs of ["A,B,C,D,E,F,G,H,I", "A,B,A", "A,,B", `A,${"b".repeat(129)}`]) {
			expect(parseBacktestRouteSearch({ runs }).invalidRuns).toBe(true);
		}
	});

	it("rejects invalid dates and unknown tabs in search parsers", () => {
		expect(
			parseBacktestRouteSearch({
				tab: "evil",
				from: "2024-99-99",
				pinnedDate: "not-a-date",
				runs: "<script>",
			}),
		).toEqual({ invalidRuns: true });
		expect(parseFactorLabRouteSearch({ factor: "mom_20d", tab: "combiner" })).toEqual({
			factor: "mom_20d",
			tab: "combiner",
		});
	});

	it("prevents independent compare tabs from overwriting the primary tab Today continue snapshot", () => {
		const primarySnapshot = {
			title: "主标签比较",
			kind: "backtest" as const,
			href: "/research/backtests/run-a?tab=compare&runs=run-a,run-b&from=2024-10-08&to=2024-11-15&pinnedDate=2024-11-09",
			dateRange: "2024-10-08 → 2024-11-15",
			pinnedDate: "2024-11-09",
			baselineLabel: "基线 A",
			variantLabel: "变体 B",
			dates: ["2024-10-08", "2024-11-09"],
			baselineValues: [100, 99.4],
			variantValues: [100, 99.2],
		};
		expect(saveRecentResearchSnapshot(primarySnapshot)).toBe(true);
		expect(readRecentResearchSnapshot()?.title).toBe("主标签比较");

		markIndependentCompareTab(true);
		expect(isIndependentCompareTab()).toBe(true);
		expect(
			saveRecentResearchSnapshot({
				...primarySnapshot,
				title: "独立对照标签",
			}),
		).toBe(false);
		expect(readRecentResearchSnapshot()?.title).toBe("主标签比较");

		markIndependentCompareTab(false);
		expect(isIndependentCompareTab()).toBe(false);
		window.localStorage.setItem(RECENT_RESEARCH_STORAGE_KEY, "not-json");
		expect(readRecentResearchSnapshot()).toBeNull();
	});
});
