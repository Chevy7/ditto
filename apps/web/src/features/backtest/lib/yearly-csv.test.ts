import { describe, expect, it } from "vitest";
import type { BacktestYearlyRow } from "../types";
import { toYearlyCsv } from "./yearly-csv";

const rows: BacktestYearlyRow[] = [
	{
		year: 2014,
		startNav: 1.0,
		endNav: 1.1,
		periodReturnPct: 10.0,
		maxDrawdownPct: -8.333333,
		tradeCount: 2,
		totalFees: 12.5,
	},
	{
		year: 2015,
		startNav: 1.05,
		endNav: 1.26,
		periodReturnPct: 20.0,
		maxDrawdownPct: 0,
		tradeCount: 1,
		totalFees: 5,
	},
];

describe("toYearlyCsv", () => {
	it("mirrors the yearly table source with run identity header lines", () => {
		const csv = toYearlyCsv("bt-001", rows);
		const lines = csv.split("\r\n");
		expect(lines[0]).toBe("# run_id=bt-001");
		expect(lines[1]).toBe(
			"# source=GET /api/v1/backtests/runs/bt-001/report yearly_performance（与年度表现表同一读取结果）",
		);
		expect(lines[2]).toBe(
			"year,start_nav,end_nav,period_return_pct,max_drawdown_pct,trade_count,total_fees_cny",
		);
		expect(lines[3]).toBe("2014,1,1.1,10,-8.333333,2,12.5");
		expect(lines[4]).toBe("2015,1.05,1.26,20,0,1,5");
	});

	it("keeps original precision without reformatting for display", () => {
		const csv = toYearlyCsv("bt-001", [
			{
				year: 2020,
				startNav: 1.234567891,
				endNav: 2.0,
				periodReturnPct: 61.98765432,
				maxDrawdownPct: -12.345678,
				tradeCount: 33,
				totalFees: 1234.56,
			},
		]);
		expect(csv.split("\r\n")[3]).toBe("2020,1.234567891,2,61.98765432,-12.345678,33,1234.56");
	});

	it("uses CRLF record separators per RFC 4180", () => {
		const csv = toYearlyCsv("bt-001", rows);
		expect(csv.split("\r\n")).toHaveLength(5);
		expect(csv.replaceAll("\r\n", "")).not.toContain("\n");
	});

	it("emits only identity headers plus the header row for an empty year list", () => {
		const csv = toYearlyCsv("bt-001", []);
		expect(csv.split("\r\n")).toHaveLength(3);
	});
});
