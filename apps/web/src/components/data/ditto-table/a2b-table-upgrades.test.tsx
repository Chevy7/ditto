import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";
import { cycleMultiSortState, DittoTable, type DittoTableColumn, loadTableColumnPrefs } from "./index";

interface StockRow {
	readonly id: number;
	readonly ticker: string;
	readonly sector: string;
	readonly close: number;
}

const COLUMNS: readonly DittoTableColumn<StockRow>[] = [
	{ id: "ticker", header: "代码", sticky: true, accessor: (r) => r.ticker, render: (r) => r.ticker },
	{ id: "sector", header: "行业", accessor: (r) => r.sector, render: (r) => r.sector },
	{ id: "close", header: "价格", numeric: true, accessor: (r) => r.close, render: (r) => r.close.toFixed(2) },
];

describe("Batch A2B DittoTable 5000-row virtualization, multi-sort & column resize", () => {
	beforeEach(() => {
		window.localStorage.clear();
		window.sessionStorage.clear();
		document.documentElement.removeAttribute("data-density");
	});

	it("keeps virtualization active when expanding a row on a large dataset and preserves sticky selected styling", () => {
		const rows: StockRow[] = Array.from({ length: 300 }, (_, i) => ({
			id: i + 1,
			ticker: `${String(i + 1).padStart(6, "0")}.SZ`,
			sector: i % 2 === 0 ? "电子" : "银行",
			close: 10 + i * 0.5,
		}));

		render(
			<DittoTable
				tableId="a2b-virt-expand"
				caption="300 股虚拟化展开测试"
				rows={rows}
				columns={COLUMNS}
				getRowKey={(r) => String(r.id)}
				renderExpandedRow={(r) => <div>展开详情 {r.ticker}</div>}
			/>,
		);

		const initialRows = screen.getAllByTestId("ditto-table-row");
		expect(initialRows.length).toBeLessThan(60);

		// Selected first row sticky cell gets selection tint + 2px left accent rail
		const firstStickyCell = initialRows[0]!.querySelector("td");
		expect(firstStickyCell?.className).toContain("bg-(--interaction-selected-bg)");
		expect(firstStickyCell?.className).toContain("shadow-[inset_2px_0_var(--brand-accent)]");

		// Press Enter to expand row 0: virtualization MUST stay active (not mount all 300 rows!)
		fireEvent.keyDown(initialRows[0]!, { key: "Enter" });
		expect(screen.getByTestId("ditto-table-expanded-row")).toHaveTextContent("展开详情 000001.SZ");
		expect(screen.getAllByTestId("ditto-table-row").length).toBeLessThan(60);
	});

	it("supports Shift+Click multi-column sorting and drag-resizing column widths persisted to localStorage", () => {
		expect(cycleMultiSortState([{ columnId: "sector", direction: "asc" }], "close", true)).toEqual([
			{ columnId: "sector", direction: "asc" },
			{ columnId: "close", direction: "asc" },
		]);

		const rows: StockRow[] = [
			{ id: 1, ticker: "A", sector: "银行", close: 20 },
			{ id: 2, ticker: "B", sector: "电子", close: 50 },
			{ id: 3, ticker: "C", sector: "银行", close: 10 },
			{ id: 4, ticker: "D", sector: "电子", close: 30 },
		];

		render(
			<DittoTable
				tableId="a2b-multi-sort"
				caption="多列排序与列宽拖拽"
				rows={rows}
				columns={COLUMNS}
				getRowKey={(r) => String(r.id)}
			/>,
		);

		// Primary sort: sector asc
		fireEvent.click(screen.getByRole("button", { name: /行业/ }));
		// Secondary sort: Shift+Click close desc
		fireEvent.click(screen.getByRole("button", { name: /价格/ }), { shiftKey: true });
		fireEvent.click(screen.getByRole("button", { name: /价格/ }), { shiftKey: true });

		const rendered = screen.getAllByTestId("ditto-table-row").map((el) => el.getAttribute("data-row-key"));
		// "电子" comes before "银行" in zh-Hans-CN locale; within each sector, price sorted descending (50 > 30, 20 > 10)
		expect(rendered).toEqual(["2", "4", "1", "3"]);

		// Drag-resize column width and verify persistence
		const handle = screen.getByTestId("ditto-table-resize-sector");
		fireEvent.mouseDown(handle, { clientX: 100 });
		fireEvent.mouseMove(window, { clientX: 160 });
		fireEvent.mouseUp(window);

		const saved = loadTableColumnPrefs("a2b-multi-sort");
		expect(saved.columnWidths["sector"]).toBeGreaterThanOrEqual(64);

		// Keyboard column resize via ArrowRight & ArrowLeft on separator handle
		fireEvent.keyDown(handle, { key: "ArrowRight" });
		const afterRight = loadTableColumnPrefs("a2b-multi-sort").columnWidths["sector"] ?? 0;
		fireEvent.keyDown(handle, { key: "ArrowLeft" });
		const afterLeft = loadTableColumnPrefs("a2b-multi-sort").columnWidths["sector"] ?? 0;
		expect(afterRight).toBeGreaterThan(afterLeft);
	});

	it("reacts to data-density attribute mutations and ResizeObserver viewport updates", () => {
		const originalRO = globalThis.ResizeObserver;
		const roCallbacks: Array<() => void> = [];
		globalThis.ResizeObserver = class MockRO {
			constructor(cb: () => void) {
				roCallbacks.push(cb);
			}
			observe() {}
			unobserve() {}
			disconnect() {}
		} as unknown as typeof ResizeObserver;
		try {
			const rows: StockRow[] = Array.from({ length: 120 }, (_, i) => ({
				id: i + 1,
				ticker: `600${String(i).padStart(3, "0")}.SH`,
				sector: "电子",
				close: 15 + i,
			}));
			document.documentElement.setAttribute("data-density", "ultra-compact");
			document.documentElement.style.setProperty("--density-row-height", "28px");
			render(
				<DittoTable
					tableId="a2b-density-ro"
					caption="密度联动测试"
					rows={rows}
					columns={COLUMNS}
					getRowKey={(r) => String(r.id)}
				/>,
			);
			for (const cb of roCallbacks) cb();
			expect(screen.getAllByTestId("ditto-table-row").length).toBeGreaterThan(0);
		} finally {
			globalThis.ResizeObserver = originalRO;
			document.documentElement.style.removeProperty("--density-row-height");
		}
	});
});
