import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { type ComponentRef, createRef } from "react";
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
		window.sessionStorage.clear();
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

	it("selects a directly focused row when expanding it with Enter, without affecting an input method", () => {
		const onActiveRowChange = vi.fn();
		render(
			<DittoTable
				tableId="direct-expansion"
				caption="展开行"
				rows={SAMPLE_ROWS}
				columns={SAMPLE_COLUMNS}
				getRowKey={(row) => String(row.id)}
				defaultPreset="basic_quote"
				onActiveRowChange={onActiveRowChange}
				renderExpandedRow={(row) => <div>{row.ticker} 详情</div>}
			/>,
		);
		const rows = screen.getAllByTestId("ditto-table-row");
		const second = rows[1]!;
		second.focus();
		fireEvent.keyDown(second, { key: "Enter", isComposing: true, keyCode: 229 });
		expect(onActiveRowChange).not.toHaveBeenCalled();
		fireEvent.keyDown(second, { key: "Enter" });
		expect(screen.getByText("600519.SH 详情")).toBeVisible();
		expect(second).toHaveAttribute("data-selected", "true");
		expect(onActiveRowChange).toHaveBeenCalledWith(SAMPLE_ROWS[1], 1);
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

		expect(rows[1]).not.toHaveAttribute("aria-expanded");
		const collapse = within(rows[1]!).getByRole("button", { name: "收起第 2 行详情", expanded: true });
		fireEvent.click(collapse);
		expect(screen.queryByTestId("expanded-2")).toBeNull();
		fireEvent.click(within(rows[1]!).getByRole("button", { name: "展开第 2 行详情", expanded: false }));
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

	it("按键定位排序后处在虚拟窗口外的第 100 行，缺失键不跳到首行", async () => {
		const ref = createRef<ComponentRef<typeof DittoTable>>();
		const rows = Array.from({ length: 100 }, (_, index) => ({ id: `trade-${index}`, qty: 100 - index }));
		const onActiveRowChange = vi.fn();
		render(
			<DittoTable
				ref={ref}
				tableId="focus-trade"
				caption="逐笔成交"
				rows={rows}
				columns={[{ id: "qty", header: "数量", sortKey: "qty", render: (row) => `${row.qty} 股` }]}
				getRowKey={(row) => row.id}
				onActiveRowChange={onActiveRowChange}
			/>,
		);
		fireEvent.click(screen.getByRole("button", { name: /数量/ }));
		expect(screen.queryByText("100 股")).toBeNull();
		act(() => {
			expect(ref.current?.focusRow("trade-0")).toBe(true);
		});
		const target = (await screen.findByText("100 股")).closest("tr");
		await waitFor(() => expect(target).toHaveFocus());
		expect(target).toHaveAttribute("tabindex", "0");
		expect(onActiveRowChange).toHaveBeenCalledWith(rows[0], 99);
		expect(ref.current?.focusRow("missing")).toBe(false);
		expect(onActiveRowChange).toHaveBeenCalledTimes(1);
		expect(target).toHaveFocus();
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

	it("clamps/resets virtual scroll when row count shrinks and scrolls active row into view on keyboard J", () => {
		const makeRows = (count: number): SampleRow[] =>
			Array.from({ length: count }, (_, i) => ({
				id: i + 1,
				ticker: `${String(600000 + i)}.SH`,
				name: `样本股${i + 1}`,
				close: 10 + i * 0.1,
				pctChange: 0.01,
				amount: 100_000_000,
				circMv: 5_000_000_000,
				return5d: 0.01,
				navLagDays: 0,
				adjStatus: "OK",
			}));

		const rows200 = makeRows(200);
		const { container, rerender } = render(
			<DittoTable
				tableId="virtual-shrink-test"
				caption="虚拟化表"
				rows={rows200}
				columns={SAMPLE_COLUMNS}
				getRowKey={(row) => String(row.id)}
				defaultPreset="basic_quote"
				virtualizeThreshold={50}
			/>,
		);

		const scrollBox = container.querySelector(".overflow-auto") as HTMLDivElement;
		expect(scrollBox).not.toBeNull();

		// Scroll near the bottom of 200 rows
		scrollBox.scrollTop = 6500;
		fireEvent.scroll(scrollBox);
		expect(screen.getAllByTestId("ditto-table-row").length).toBeGreaterThan(0);

		// Shrink to 90 rows (still virtualized): scroll clamps and still renders rows without blank table
		rerender(
			<DittoTable
				tableId="virtual-shrink-test"
				caption="虚拟化表"
				rows={makeRows(90)}
				columns={SAMPLE_COLUMNS}
				getRowKey={(row) => String(row.id)}
				defaultPreset="basic_quote"
				virtualizeThreshold={50}
			/>,
		);
		expect(screen.getAllByTestId("ditto-table-row").length).toBeGreaterThan(0);

		// Shrink below threshold (15 rows) then grow back to 200: scroll resets cleanly to top
		rerender(
			<DittoTable
				tableId="virtual-shrink-test"
				caption="虚拟化表"
				rows={makeRows(15)}
				columns={SAMPLE_COLUMNS}
				getRowKey={(row) => String(row.id)}
				defaultPreset="basic_quote"
				virtualizeThreshold={50}
			/>,
		);
		expect(screen.getAllByTestId("ditto-table-row")).toHaveLength(15);

		rerender(
			<DittoTable
				tableId="virtual-shrink-test"
				caption="虚拟化表"
				rows={rows200}
				columns={SAMPLE_COLUMNS}
				getRowKey={(row) => String(row.id)}
				defaultPreset="basic_quote"
				virtualizeThreshold={50}
				enableGlobalKeys
			/>,
		);
		expect(screen.getByText(/样本股1$/)).toBeInTheDocument();

		// Pressing J repeatedly past viewport height scrolls container down so active row stays mounted
		for (let step = 0; step < 30; step++) {
			fireEvent.keyDown(window, { key: "j" });
		}
		expect(scrollBox.scrollTop).toBeGreaterThan(0);
		expect(screen.getByText(/样本股31$/)).toBeInTheDocument();
	});

	it("preserves user sort across inline defaultSort rerenders, reorders columns with persistence, and restores sessionStorage row", () => {
		const { rerender, unmount } = render(
			<DittoTable
				tableId="reorder-persist-test"
				caption="列重排表"
				rows={[
					...SAMPLE_ROWS,
					{
						id: 4,
						ticker: "600999.SH",
						name: "空值样本",
						close: null,
						pctChange: null,
						amount: null,
						circMv: null,
						return5d: null,
						navLagDays: null,
						adjStatus: null,
					},
				]}
				columns={SAMPLE_COLUMNS}
				getRowKey={(row) => String(row.id)}
				defaultPreset="basic_quote"
				defaultSort={{ columnId: "amount", direction: "desc" }}
				showPresetBar
			/>,
		);

		// User clicks 最新价 -> asc; nulls stay last in both asc & desc
		const closeSortBtn = screen.getByRole("button", { name: /最新价/ });
		fireEvent.click(closeSortBtn);
		expect(screen.getAllByTestId("ditto-table-row").at(-1)).toHaveTextContent("空值样本");

		// Parent rerenders with fresh inline defaultSort object literal -> user's chosen sort must NOT reset!
		rerender(
			<DittoTable
				tableId="reorder-persist-test"
				caption="列重排表"
				rows={SAMPLE_ROWS}
				columns={SAMPLE_COLUMNS}
				getRowKey={(row) => String(row.id)}
				defaultPreset="basic_quote"
				defaultSort={{ columnId: "amount", direction: "desc" }}
				showPresetBar
			/>,
		);
		expect(closeSortBtn.closest("th")).toHaveAttribute("aria-sort", "ascending");

		// Reorder columns via ←/→ buttons in custom column picker
		fireEvent.click(screen.getByTestId("ditto-table-customize-columns"));
		fireEvent.click(screen.getByTestId("ditto-table-move-left-pct_change"));
		const headersAfterMove = screen.getAllByRole("columnheader").map((th) => th.textContent);
		expect(headersAfterMove[1]).toContain("涨跌幅");
		expect(headersAfterMove[2]).toContain("最新价");

		// Click row 2 to persist activeKey in sessionStorage
		const rows = screen.getAllByTestId("ditto-table-row");
		fireEvent.click(rows[1]!);
		const selectedKey = rows[1]!.getAttribute("data-row-key");

		// Remount verifies both localStorage column order and sessionStorage active row restore
		unmount();
		render(
			<DittoTable
				tableId="reorder-persist-test"
				caption="列重排表"
				rows={SAMPLE_ROWS}
				columns={SAMPLE_COLUMNS}
				getRowKey={(row) => String(row.id)}
				defaultPreset="basic_quote"
				defaultSort={{ columnId: "amount", direction: "desc" }}
				showPresetBar
			/>,
		);
		const restoredHeaders = screen.getAllByRole("columnheader").map((th) => th.textContent);
		expect(restoredHeaders[1]).toContain("涨跌幅");
		const selectedRow = screen
			.getAllByTestId("ditto-table-row")
			.find((r) => r.getAttribute("data-selected") === "true");
		expect(selectedRow?.getAttribute("data-row-key")).toBe(selectedKey);
	});

	it("shows all declared columns when showPresetBar is false even if a column id overlaps a market preset", () => {
		const cols: readonly DittoTableColumn<{ readonly id: string; readonly status: string; readonly qty: number }>[] = [
			{ id: "id", header: "ID", alwaysVisible: true, render: (r) => r.id },
			{ id: "qty", header: "数量", numeric: true, render: (r) => r.qty },
			{ id: "status", header: "状态", render: (r) => r.status },
		];
		render(
			<DittoTable
				tableId="no-preset-all-cols"
				caption="订单表"
				rows={[{ id: "o-1", status: "filled", qty: 100 }]}
				columns={cols}
				getRowKey={(r) => r.id}
				showPresetBar={false}
			/>,
		);
		expect(screen.getAllByRole("columnheader")).toHaveLength(3);
		expect(screen.getByText("100")).toBeInTheDocument();
	});

	it("sorts columns declared with sortKey without requiring boilerplate accessor closures", () => {
		const cols: readonly DittoTableColumn<{ readonly id: string; readonly qty: number }>[] = [
			{ id: "id", header: "ID", alwaysVisible: true, sortKey: "id", render: (r) => r.id },
			{ id: "qty", header: "数量", numeric: true, sortKey: "qty", render: (r) => r.qty },
		];
		render(
			<DittoTable
				tableId="sortkey-test"
				caption="排序表"
				rows={[
					{ id: "b", qty: 50 },
					{ id: "a", qty: 200 },
				]}
				columns={cols}
				getRowKey={(r) => r.id}
				showPresetBar={false}
			/>,
		);
		fireEvent.click(screen.getByRole("button", { name: /数量/ }));
		const rowsAsc = screen.getAllByTestId("ditto-table-row");
		expect(rowsAsc[0]).toHaveAttribute("data-row-key", "b");
		fireEvent.click(screen.getByRole("button", { name: /数量/ }));
		const rowsDesc = screen.getAllByTestId("ditto-table-row");
		expect(rowsDesc[0]).toHaveAttribute("data-row-key", "a");
	});

	it("keeps row 0 keyboard-reachable (tabIndex=0) when controlled activeRowKey is null or outside rows", () => {
		const cols: readonly DittoTableColumn<{ readonly id: string; readonly name: string }>[] = [
			{ id: "id", header: "ID", alwaysVisible: true, render: (r) => r.id },
			{ id: "name", header: "名称", render: (r) => r.name },
		];
		const { rerender } = render(
			<DittoTable
				tableId="controlled-null-tab"
				caption="受控表"
				rows={[
					{ id: "r1", name: "甲" },
					{ id: "r2", name: "乙" },
				]}
				columns={cols}
				getRowKey={(r) => r.id}
				activeRowKey={null}
				showPresetBar={false}
			/>,
		);
		const initialRows = screen.getAllByTestId("ditto-table-row");
		expect(initialRows[0]).toHaveAttribute("tabindex", "0");
		expect(initialRows[0]).not.toHaveAttribute("data-selected");
		expect(initialRows[1]).toHaveAttribute("tabindex", "-1");

		rerender(
			<DittoTable
				tableId="controlled-null-tab"
				caption="受控表"
				rows={[
					{ id: "r1", name: "甲" },
					{ id: "r2", name: "乙" },
				]}
				columns={cols}
				getRowKey={(r) => r.id}
				activeRowKey="stale-key-not-in-rows"
				showPresetBar={false}
			/>,
		);
		expect(screen.getAllByTestId("ditto-table-row")[0]).toHaveAttribute("tabindex", "0");
	});
});
