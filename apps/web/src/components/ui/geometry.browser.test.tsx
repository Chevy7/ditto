import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { DittoTable, type DittoTableColumn, FatTailHistogram, PriceRuler } from "@/components/data";
import { CapacityDecayChart } from "@/components/data/vis-primitives/capacity-decay-chart";
import { DittoCheckbox } from "./ditto-checkbox";
import { DittoDateInput } from "./ditto-date-input";
import { Popover, PopoverContent, PopoverTrigger } from "./popover";
import "@/styles/globals.css";

interface Row {
	readonly id: number;
	readonly ticker: string;
	readonly score: number;
}

const COLS: readonly DittoTableColumn<Row>[] = [
	{ id: "ticker", header: "代码", mono: true, sticky: true, render: (r) => r.ticker, accessor: (r) => r.ticker },
	{ id: "score", header: "得分", numeric: true, render: (r) => r.score.toFixed(1), accessor: (r) => r.score },
];

describe("V15 real browser geometry (Chromium)", () => {
	it("measures real non-zero bounding rects for virtualized DittoTable rows", () => {
		const rows: Row[] = Array.from({ length: 120 }, (_, i) => ({
			id: i + 1,
			ticker: `600${String(i).padStart(3, "0")}.SH`,
			score: 100 - i * 0.5,
		}));
		render(
			<div style={{ width: "600px", height: "320px" }} className="flex flex-col">
				<DittoTable
					tableId="browser-geom-table"
					caption="真实几何虚拟表"
					rows={rows}
					columns={COLS}
					getRowKey={(r) => String(r.id)}
					virtualizeThreshold={50}
					maxHeightClass="h-[260px]"
				/>
			</div>,
		);
		const renderedRows = screen.getAllByTestId("ditto-table-row");
		expect(renderedRows.length).toBeGreaterThan(0);
		expect(renderedRows.length).toBeLessThan(rows.length);
		const firstRect = renderedRows[0]!.getBoundingClientRect();
		expect(firstRect.height).toBeGreaterThan(20);
		expect(firstRect.width).toBeGreaterThan(100);
	});

	it("positions Base UI Popover via Positioner inside real viewport bounds", async () => {
		render(
			<div style={{ padding: "12px" }}>
				<Popover defaultOpen>
					<PopoverTrigger render={<button type="button" />}>打开浮层</PopoverTrigger>
					<PopoverContent data-testid="browser-geom-popover">浮层真实几何验证</PopoverContent>
				</Popover>
			</div>,
		);
		const popup = await screen.findByTestId("browser-geom-popover");
		const rect = popup.getBoundingClientRect();
		expect(rect.width).toBeGreaterThan(40);
		expect(rect.height).toBeGreaterThan(20);
		expect(rect.left).toBeGreaterThanOrEqual(0);
		expect(rect.top).toBeGreaterThanOrEqual(0);
	});

	it("renders d3-scale FatTailHistogram SVG rect marks with real clickable non-zero geometry", () => {
		const sample = [-0.032, -0.025, -0.018, -0.012, -0.005, 0.002, 0.006, 0.011, 0.019, 0.028];
		render(
			<div style={{ width: "560px" }}>
				<FatTailHistogram returns={sample} var95={-0.021} cvar99={-0.03} />
			</div>,
		);
		const bar = screen.getByTestId("fat-tail-bin-0");
		const rect = bar.getBoundingClientRect();
		expect(rect.width).toBeGreaterThan(2);
		expect(rect.height).toBeGreaterThan(2);
		fireEvent.click(bar);
		expect(screen.getByTestId("fat-tail-histogram-readout")).toBeTruthy();
	});

	it("renders PriceRuler and CapacityDecayChart with real non-zero Chromium geometry", () => {
		render(
			<div style={{ width: "420px" }} className="space-y-4">
				<PriceRuler stopPrice={1480} entryPrice={1560} spotPrice={1610} targetPrice={1740} />
				<CapacityDecayChart
					points={[
						{
							capitalCny: 500_000,
							annualReturnPct: 24,
							sharpe: 1.9,
							maxDrawdownPct: -8,
							costDragPct: 0.4,
							advCappedOrders: 0,
						},
						{
							capitalCny: 2_000_000,
							annualReturnPct: 21,
							sharpe: 1.65,
							maxDrawdownPct: -9,
							costDragPct: 0.9,
							advCappedOrders: 1,
						},
						{
							capitalCny: 10_000_000,
							annualReturnPct: 14,
							sharpe: 1.15,
							maxDrawdownPct: -12,
							costDragPct: 2.4,
							advCappedOrders: 4,
						},
					]}
				/>
			</div>,
		);
		const ruler = screen.getByRole("img", { name: /价位标尺/ });
		expect(ruler.getBoundingClientRect().width).toBeGreaterThanOrEqual(180);
		expect(ruler.getBoundingClientRect().height).toBeGreaterThanOrEqual(16);

		const capChart = screen.getByTestId("capacity-decay-chart");
		expect(capChart.getBoundingClientRect().width).toBeGreaterThan(200);
		expect(capChart.getBoundingClientRect().height).toBeGreaterThan(100);
	});

	it("renders DittoDateInput and DittoCheckbox with deterministic non-native controls", () => {
		let checked = false;
		let dateVal = "2026-10-15";
		render(
			<div className="flex items-center gap-3 p-2">
				<DittoCheckbox
					ariaLabel="测试复选框"
					testId="browser-geom-checkbox"
					checked={checked}
					onCheckedChange={(next) => {
						checked = next;
					}}
					label="勾选"
				/>
				<DittoDateInput
					ariaLabel="测试日期"
					testId="browser-geom-date"
					value={dateVal}
					onChange={(next) => {
						dateVal = next;
					}}
				/>
			</div>,
		);
		const cb = screen.getByTestId("browser-geom-checkbox");
		expect(cb.tagName).not.toBe("INPUT");
		expect(cb.getBoundingClientRect().width).toBeGreaterThanOrEqual(12);
		fireEvent.click(cb);
		expect(checked).toBe(true);

		const dateInput = screen.getByTestId("browser-geom-date") as HTMLInputElement;
		expect(dateInput.type).toBe("text");
		expect(dateInput.value).toBe("2026-10-15");
		expect(dateInput.getBoundingClientRect().height).toBeGreaterThanOrEqual(14);
		const dateWrapper = dateInput.closest('[data-slot="ditto-date-input"]') ?? dateInput.parentElement!;
		expect(dateWrapper.getBoundingClientRect().height).toBeGreaterThanOrEqual(24);
	});
});
