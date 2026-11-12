import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { toYearlyCsv } from "../lib/yearly-csv";
import type { BacktestYearlyRow } from "../types";
import { BacktestYearlyTable } from "./backtest-yearly-table";

const rows: BacktestYearlyRow[] = [
	{
		year: 2014,
		startNav: 1.0,
		endNav: 1.1,
		periodReturnPct: 10.0,
		maxDrawdownPct: -8.33,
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

const downloadTextBlob = vi.hoisted(() => vi.fn());

vi.mock("../lib/download", () => ({
	downloadTextBlob,
}));

beforeEach(() => {
	downloadTextBlob.mockReset();
});

describe("BacktestYearlyTable", () => {
	it("renders one row per derived year with mono right-aligned numbers", () => {
		render(<BacktestYearlyTable jobId="bt-001" rows={rows} />);
		const table = screen.getByRole("table", { name: "年度表现" });
		expect(table.querySelectorAll("tbody tr")).toHaveLength(2);
		const firstRow = table.querySelector("tbody tr");
		if (!firstRow) throw new Error("missing first yearly row");
		const firstCells = Array.from(firstRow.querySelectorAll("td"));
		expect(firstCells.map((cell) => cell.textContent)).toEqual([
			"2014",
			"1.0000",
			"1.1000",
			"10.00%",
			"-8.33%",
			"2",
			"12.50",
		]);
		for (const cell of firstCells.slice(1)) {
			expect(cell.className).toContain("text-right");
		}
		expect(table.querySelector("tbody")?.className).toContain("font-data");
	});

	it("exports the same yearly rows as CSV without recomputation", async () => {
		const user = userEvent.setup();
		render(<BacktestYearlyTable jobId="bt-001" rows={rows} />);
		await user.click(screen.getByRole("button", { name: "导出年度 CSV" }));
		expect(downloadTextBlob).toHaveBeenCalledTimes(1);
		const [content, filename] = downloadTextBlob.mock.calls[0] ?? [];
		if (content === undefined || filename === undefined) throw new Error("missing download payload");
		expect(content).toBe(toYearlyCsv("bt-001", rows));
		expect(filename).toBe("bt-001-yearly.csv");
	});

	it("explains honestly when no yearly rows exist", () => {
		const { rerender } = render(<BacktestYearlyTable jobId="bt-001" rows={null} />);
		expect(screen.getByText("本运行没有可按年汇总的净值产物。")).toBeInTheDocument();
		rerender(<BacktestYearlyTable jobId="bt-001" rows={[]} />);
		expect(screen.getByText("本次运行没有跨年净值点，无年度汇总行。")).toBeInTheDocument();
		expect(screen.queryByRole("button", { name: "导出年度 CSV" })).not.toBeInTheDocument();
	});

	it("notes degraded rows with non-positive nav endpoints while rendering the remainder", () => {
		const { rerender } = render(<BacktestYearlyTable jobId="bt-001" rows={rows} droppedRows={1} />);
		expect(
			screen.getByText("另有 1 个年度行因净值端点非正（缺失或 ≤ 0）被跳过，未纳入上表与导出。"),
		).toBeInTheDocument();
		expect(screen.getByRole("table", { name: "年度表现" }).querySelectorAll("tbody tr")).toHaveLength(2);
		// 全部行被降级：如实说明跳过原因，不冒充「没有跨年净值点」。
		rerender(<BacktestYearlyTable jobId="bt-001" rows={[]} droppedRows={2} />);
		expect(screen.getByText("2 个年度行的净值端点非正，已跳过；本次读取没有可展示的年度汇总行。")).toBeInTheDocument();
	});
});
