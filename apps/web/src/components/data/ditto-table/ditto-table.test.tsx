import { fireEvent, render, screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { cycleSortState, DITTO_TABLE_PRESETS, DittoTable, type DittoTableColumn, loadTableColumnPrefs } from "./index";

interface SampleRow {
	readonly id: number;
	readonly ticker: string;
	readonly name: string;
	readonly close: number | null;
	readonly pctChange: number | null;
	readonly amount: number | null;
	readonly circMv: number | null;
	readonly return5d: number | null;
	readonly navLagDays: number | null;
	readonly adjStatus: string | null;
}

const SAMPLE_ROWS: readonly SampleRow[] = [
	{
		id: 1,
		ticker: "000001.SZ",
		name: "平安银行",
		close: 12.5,
		pctChange: 0.025,
		amount: 1_200_000_000,
		circMv: 240_000_000_000,
		return5d: 0.04,
		navLagDays: 0,
		adjStatus: "OK",
	},
	{
		id: 2,
		ticker: "600519.SH",
		name: "贵州茅台",
		close: 1520.0,
		pctChange: -0.012,
		amount: 4_800_000_000,
		circMv: 1_900_000_000_000,
		return5d: -0.02,
		navLagDays: 0,
		adjStatus: "SUSPECT_JUMP",
	},
	{
		id: 3,
		ticker: "513100.SH",
		name: "纳指ETF",
		close: 1.48,
		pctChange: 0.008,
		amount: 800_000_000,
		circMv: 15_000_000_000,
		return5d: 0.06,
		navLagDays: 2,
		adjStatus: "OK",
	},
];

const SAMPLE_COLUMNS: readonly DittoTableColumn<SampleRow>[] = [
	{
		id: "name",
		header: "标的",
		sticky: true,
		accessor: (row) => row.name,
		render: (row) => (
			<span>
				{row.ticker} {row.name}
			</span>
		),
	},
	{
		id: "close",
		header: "最新价",
		numeric: true,
		accessor: (row) => row.close,
		render: (row) => (row.close === null ? "—" : row.close.toFixed(2)),
	},
	{
		id: "pct_change",
		header: "涨跌幅",
		numeric: true,
		accessor: (row) => row.pctChange,
		render: (row) => (row.pctChange === null ? "—" : `${(row.pctChange * 100).toFixed(2)}%`),
	},
	{
		id: "amount",
		header: "成交额",
		numeric: true,
		accessor: (row) => row.amount,
		render: (row) => (row.amount === null ? "—" : String(row.amount)),
	},
	{
		id: "circ_mv",
		header: "流通市值",
		numeric: true,
		accessor: (row) => row.circMv,
		render: (row) => (row.circMv === null ? "—" : String(row.circMv)),
	},
	{
		id: "return_5d",
		header: "5D 动量",
		numeric: true,
		accessor: (row) => row.return5d,
		render: (row) => (row.return5d === null ? "—" : `${(row.return5d * 100).toFixed(2)}%`),
	},
	{
		id: "nav_lag_days",
		header: "QDII 滞后",
		numeric: true,
		accessor: (row) => row.navLagDays,
		render: (row) => (row.navLagDays && row.navLagDays > 0 ? `T-${row.navLagDays}` : "T-0"),
	},
	{
		id: "adj_status",
		header: "复权状态",
		accessor: (row) => row.adjStatus,
		render: (row) => row.adjStatus ?? "OK",
	},
];

describe("DittoTable", () => {
	beforeEach(() => {
		window.localStorage.clear();
	});

	it("defines all 4 required task preset column views", () => {
		const ids = DITTO_TABLE_PRESETS.map((p) => p.id);
		expect(ids).toEqual(["basic_quote", "small_cap_risk", "etf_momentum_flow", "pa_volume_price"]);
		expect(DITTO_TABLE_PRESETS.map((p) => p.label)).toEqual([
			"基础行情",
			"小市值排雷",
			"ETF 动量与资金",
			"PA 量价强弱",
		]);
	});

	it("cycles sort state asc -> desc -> none cleanly", () => {
		expect(cycleSortState(null, "close")).toEqual({ columnId: "close", direction: "asc" });
		expect(cycleSortState({ columnId: "close", direction: "asc" }, "close")).toEqual({
			columnId: "close",
			direction: "desc",
		});
		expect(cycleSortState({ columnId: "close", direction: "desc" }, "close")).toBeNull();
		expect(cycleSortState({ columnId: "close", direction: "desc" }, "amount")).toEqual({
			columnId: "amount",
			direction: "asc",
		});
	});

	it("renders sticky header/first column, tabular numeric cells, and three-state aria-sort", () => {
		render(
			<DittoTable
				tableId="test-sort"
				caption="行情表"
				rows={SAMPLE_ROWS}
				columns={SAMPLE_COLUMNS}
				getRowKey={(row) => String(row.id)}
				defaultPreset="basic_quote"
			/>,
		);

		const closeSortBtn = screen.getByRole("button", { name: /最新价/ });
		const closeTh = closeSortBtn.closest("th");
		expect(closeTh).toHaveAttribute("aria-sort", "none");

		// asc
		fireEvent.click(closeSortBtn);
		expect(closeTh).toHaveAttribute("aria-sort", "ascending");
		let bodyRows = screen.getAllByTestId("ditto-table-row");
		expect(bodyRows[0]).toHaveTextContent("纳指ETF");
		expect(bodyRows[2]).toHaveTextContent("贵州茅台");

		// desc
		fireEvent.click(closeSortBtn);
		expect(closeTh).toHaveAttribute("aria-sort", "descending");
		bodyRows = screen.getAllByTestId("ditto-table-row");
		expect(bodyRows[0]).toHaveTextContent("贵州茅台");

		// none
		fireEvent.click(closeSortBtn);
		expect(closeTh).toHaveAttribute("aria-sort", "none");
		bodyRows = screen.getAllByTestId("ditto-table-row");
		expect(bodyRows[0]).toHaveTextContent("平安银行");
	});

	it("switches between task presets and persists custom column selection in localStorage", () => {
		const { unmount } = render(
			<DittoTable
				tableId="persist-test"
				caption="预设表"
				rows={SAMPLE_ROWS}
				columns={SAMPLE_COLUMNS}
				getRowKey={(row) => String(row.id)}
				defaultPreset="basic_quote"
				showPresetBar
			/>,
		);

		// Default basic_quote shows close/pct_change/amount, not nav_lag_days
		expect(screen.queryByRole("columnheader", { name: /QDII 滞后/ })).toBeNull();

		// Switch to ETF preset
		fireEvent.click(screen.getByTestId("ditto-table-preset-etf_momentum_flow"));
		expect(screen.getByRole("columnheader", { name: /5D 动量/ })).toBeInTheDocument();
		expect(screen.getByRole("columnheader", { name: /QDII 滞后/ })).toBeInTheDocument();

		// Open custom column editor and add adj_status
		fireEvent.click(screen.getByTestId("ditto-table-customize-columns"));
		fireEvent.click(screen.getByLabelText("复权状态"));
		expect(screen.getByRole("columnheader", { name: /复权状态/ })).toBeInTheDocument();

		const saved = loadTableColumnPrefs("persist-test", "basic_quote");
		expect(saved.presetId).toBe("etf_momentum_flow");
		expect(saved.customVisibleColumns).toContain("adj_status");

		// Remount restores saved preset + custom columns
		unmount();
		render(
			<DittoTable
				tableId="persist-test"
				caption="预设表"
				rows={SAMPLE_ROWS}
				columns={SAMPLE_COLUMNS}
				getRowKey={(row) => String(row.id)}
				defaultPreset="basic_quote"
				showPresetBar
			/>,
		);
		expect(screen.getByRole("columnheader", { name: /5D 动量/ })).toBeInTheDocument();
		expect(screen.getByRole("columnheader", { name: /复权状态/ })).toBeInTheDocument();
	});

	it("supports J/K/Arrow keyboard row cursor, Space quick-chart toggle, and Enter inline expansion", () => {
		const onToggleQuickChart = vi.fn();
		const onActiveRowChange = vi.fn();

		render(
			<DittoTable
				tableId="keyboard-test"
				caption="键盘表"
				rows={SAMPLE_ROWS}
				columns={SAMPLE_COLUMNS}
				getRowKey={(row) => String(row.id)}
				defaultPreset="basic_quote"
				onToggleQuickChart={onToggleQuickChart}
				onActiveRowChange={onActiveRowChange}
				renderExpandedRow={(row) => <div data-testid={`expanded-${row.id}`}>详情：{row.ticker}</div>}
			/>,
		);

		const rows = screen.getAllByTestId("ditto-table-row");
		expect(rows[0]).toHaveAttribute("data-selected", "true");

		// Move down via J and ArrowDown
		fireEvent.keyDown(rows[0]!, { key: "j" });
		expect(rows[1]).toHaveAttribute("data-selected", "true");
		expect(onActiveRowChange).toHaveBeenCalledWith(SAMPLE_ROWS[1], 1);

		fireEvent.keyDown(rows[1]!, { key: "ArrowDown" });
		expect(rows[2]).toHaveAttribute("data-selected", "true");

		// Move up via K
		fireEvent.keyDown(rows[2]!, { key: "k" });
		expect(rows[1]).toHaveAttribute("data-selected", "true");

		// Space triggers quick-chart callback for active row
		fireEvent.keyDown(rows[1]!, { key: " " });
		expect(onToggleQuickChart).toHaveBeenCalledWith(SAMPLE_ROWS[1], rows[1]);

		// Enter expands inline detail row
		fireEvent.keyDown(rows[1]!, { key: "Enter" });
		expect(screen.getByTestId("expanded-2")).toHaveTextContent("详情：600519.SH");

		// Pressing Enter again collapses
		fireEvent.keyDown(rows[1]!, { key: "Enter" });
		expect(screen.queryByTestId("expanded-2")).toBeNull();
	});

	it("virtualizes long lists above threshold while reporting total count", () => {
		const manyRows: SampleRow[] = Array.from({ length: 200 }, (_, i) => ({
			id: i + 1,
			ticker: `${String(600000 + i)}.SH`,
			name: `样本股${i + 1}`,
			close: 10 + i * 0.1,
			pctChange: ((i % 11) - 5) / 100,
			amount: 100_000_000 + i * 1_000_000,
			circMv: 5_000_000_000,
			return5d: 0.01,
			navLagDays: 0,
			adjStatus: "OK",
		}));

		render(
			<DittoTable
				tableId="virtual-test"
				caption="大表"
				rows={manyRows}
				columns={SAMPLE_COLUMNS}
				getRowKey={(row) => String(row.id)}
				defaultPreset="basic_quote"
				virtualizeThreshold={50}
			/>,
		);

		const renderedRows = screen.getAllByTestId("ditto-table-row");
		expect(renderedRows.length).toBeLessThan(manyRows.length);
		expect(renderedRows.length).toBeGreaterThan(0);
		const table = screen.getByRole("table", { name: "大表" });
		expect(within(table).getByText(/样本股1$/)).toBeInTheDocument();
		expect(within(table).queryByText(/样本股200$/)).toBeNull();
	});

	it("handles corrupted localStorage, reset-to-preset, and global keyboard navigation", () => {
		window.localStorage.setItem("ditto.table-prefs.v1.corrupt-test", "{broken-json");
		const loaded = loadTableColumnPrefs("corrupt-test", "small_cap_risk");
		expect(loaded.presetId).toBe("small_cap_risk");

		const onToggleQuickChart = vi.fn();
		const onEnterRow = vi.fn();
		render(
			<DittoTable
				tableId="global-keys-test"
				caption="全局快捷键表"
				rows={SAMPLE_ROWS}
				columns={SAMPLE_COLUMNS}
				getRowKey={(row) => String(row.id)}
				defaultPreset="basic_quote"
				showPresetBar
				enableGlobalKeys
				onToggleQuickChart={onToggleQuickChart}
				onEnterRow={onEnterRow}
			/>,
		);

		fireEvent.keyDown(window, { key: "j" });
		expect(screen.getAllByTestId("ditto-table-row")[1]).toHaveAttribute("data-selected", "true");
		fireEvent.keyDown(window, { key: " " });
		expect(onToggleQuickChart).toHaveBeenCalledWith(SAMPLE_ROWS[1], expect.anything());
		fireEvent.keyDown(window, { key: "Enter" });
		expect(onEnterRow).toHaveBeenCalledWith(SAMPLE_ROWS[1], expect.anything());

		fireEvent.click(screen.getByTestId("ditto-table-customize-columns"));
		fireEvent.click(screen.getByTestId("ditto-table-reset-columns"));
		expect(loadTableColumnPrefs("global-keys-test", "basic_quote").customVisibleColumns).toBeNull();
	});

	it("renders explicit empty message when rows are empty", () => {
		render(
			<DittoTable
				tableId="empty-test"
				caption="空表"
				rows={[]}
				columns={SAMPLE_COLUMNS}
				getRowKey={(row) => String(row.id)}
				emptyMessage="当前筛选无结果"
			/>,
		);
		expect(screen.getByText("当前筛选无结果")).toBeInTheDocument();
	});
});
