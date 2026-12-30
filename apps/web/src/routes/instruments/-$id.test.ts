import { describe, expect, it } from "vitest";
import { parseInstrumentSearch, serializeInstrumentSearch } from "./$id";

describe("parseInstrumentSearch", () => {
	it("只在筛选入口保留运行访问标识", () => {
		const parsed = parseInstrumentSearch({ source: "screener", visit: "a" });
		expect(serializeInstrumentSearch(parsed, "technical")).toMatchObject({ source: "screener", visit: "a" });
		expect(parseInstrumentSearch({ source: "signals", visit: "a" }).visit).toBeUndefined();
	});
	it("解析合法观察日锚点（自选/筛选带入图表截至日期）", () => {
		const search = parseInstrumentSearch({ tab: "chart", observeDate: "2026-03-10" });
		expect(search.tab).toBe("chart");
		expect(search.observeDate).toBe("2026-03-10");
	});

	it("缺失或非法观察日不产生锚点，不封死默认窗口", () => {
		expect(parseInstrumentSearch({ observeDate: undefined }).observeDate).toBeUndefined();
		expect(parseInstrumentSearch({}).observeDate).toBeUndefined();
		expect(parseInstrumentSearch({ observeDate: "not-a-date" }).observeDate).toBeUndefined();
		expect(parseInstrumentSearch({ observeDate: "2026-3-10" }).observeDate).toBeUndefined();
		// 形似合法的假日期：Date.parse 为 NaN，进日期算术会抛 RangeError。
		expect(parseInstrumentSearch({ observeDate: "2026-13-45" }).observeDate).toBeUndefined();
		expect(parseInstrumentSearch({ observeDate: "2026-02-30" }).observeDate).toBeUndefined();
	});

	it("既有 tab 与回测下钻参数不受影响", () => {
		const search = parseInstrumentSearch({
			tab: "technical",
			focusDate: "2026-03-09",
			drillRunId: "bt-1",
			drillAsOf: "2026-03-27",
			drillDirection: "sell",
			observeDate: "2026-03-10",
		});
		expect(search).toMatchObject({
			drill: { date: "2026-03-09", runId: "bt-1", asOf: "2026-03-27", direction: "sell" },
			observeDate: "2026-03-10",
			tab: "technical",
		});
	});

	it("serializeInstrumentSearch preserves nested backtest drill and observeDate across tab switches", () => {
		const parsed = parseInstrumentSearch({
			tab: "chart",
			focusDate: "2026-03-09",
			drillRunId: "bt-99",
			drillAsOf: "2026-03-27",
			drillDirection: "buy",
			observeDate: "2026-03-10",
		});
		const nextUrlParams = serializeInstrumentSearch(parsed, "fundamentals");
		expect(nextUrlParams).toEqual({
			tab: "fundamentals",
			observeDate: "2026-03-10",
			focusDate: "2026-03-09",
			drillRunId: "bt-99",
			drillAsOf: "2026-03-27",
			drillDirection: "buy",
		});
		// Round-tripping back through parseInstrumentSearch preserves full drill object
		expect(parseInstrumentSearch(nextUrlParams)).toMatchObject({
			tab: "fundamentals",
			observeDate: "2026-03-10",
			drill: { date: "2026-03-09", runId: "bt-99", asOf: "2026-03-27", direction: "buy" },
		});
	});
});
