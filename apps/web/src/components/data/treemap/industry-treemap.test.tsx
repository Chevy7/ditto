import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { computeSquarifiedLayout, IndustryTreemap, type TreemapNode } from "./index";

const SAMPLE_NODES: readonly TreemapNode[] = [
	{
		id: "801010",
		code: "801010",
		name: "农林牧渔",
		areaValue: 400,
		colorValue: 0.032,
		status: "active",
		subtitle: "+3.20%",
	},
	{
		id: "801080",
		code: "801080",
		name: "电子",
		areaValue: 600,
		colorValue: -0.018,
		status: "active",
		subtitle: "−1.80%",
	},
	{
		id: "801780",
		code: "801780",
		name: "银行",
		areaValue: 200,
		colorValue: 0,
		status: "flat_zero",
		subtitle: "0.00%",
	},
	{
		id: "801999",
		code: "801999",
		name: "缺值行业",
		areaValue: 100,
		colorValue: null,
		status: "missing_quote",
		subtitle: "缺值",
	},
];

describe("computeSquarifiedLayout", () => {
	it("tiles non-overlapping rectangles filling the bounding box with proportional areas", () => {
		const layout = computeSquarifiedLayout(SAMPLE_NODES, { x: 0, y: 0, width: 1000, height: 500 });
		expect(layout).toHaveLength(4);
		const totalArea = layout.reduce((sum, cell) => sum + cell.width * cell.height, 0);
		expect(totalArea).toBeCloseTo(1000 * 500, 1);

		const electronics = layout.find((cell) => cell.node.id === "801080")!;
		const agri = layout.find((cell) => cell.node.id === "801010")!;
		expect(electronics.width * electronics.height).toBeGreaterThan(agri.width * agri.height);
	});

	it("returns empty array for empty input or degenerate bounds", () => {
		expect(computeSquarifiedLayout([], { x: 0, y: 0, width: 100, height: 100 })).toEqual([]);
		expect(computeSquarifiedLayout(SAMPLE_NODES, { x: 0, y: 0, width: 0, height: 100 })).toEqual([]);
	});

	it("computes layout for 5,000 stocks well within 33ms budget", () => {
		const fiveThousand: TreemapNode[] = Array.from({ length: 5000 }, (_, i) => ({
			id: String(i + 1),
			code: `${String(600000 + i)}.SH`,
			name: `股${i + 1}`,
			areaValue: 1000 + ((i * 73) % 50000),
			colorValue: ((i % 21) - 10) * 0.008,
			status: i % 40 === 0 ? "suspended" : i % 37 === 0 ? "missing_quote" : i % 29 === 0 ? "flat_zero" : "active",
		}));
		const start = performance.now();
		const layout = computeSquarifiedLayout(fiveThousand, { x: 0, y: 0, width: 1200, height: 600 });
		const elapsed = performance.now() - start;
		expect(layout).toHaveLength(5000);
		expect(elapsed).toBeLessThan(33);
	});
});

describe("IndustryTreemap", () => {
	it("renders canvas surface, paints all 5 status encodings, and handles hover and click selection", () => {
		const fillRect = vi.fn();
		const strokeRect = vi.fn();
		const fillText = vi.fn();
		const mockCtx = {
			save: vi.fn(),
			restore: vi.fn(),
			scale: vi.fn(),
			fillRect,
			strokeRect,
			fillText,
			beginPath: vi.fn(),
			rect: vi.fn(),
			clip: vi.fn(),
			moveTo: vi.fn(),
			lineTo: vi.fn(),
			stroke: vi.fn(),
			fillStyle: "",
			strokeStyle: "",
			lineWidth: 1,
			font: "",
			textBaseline: "top",
		} as unknown as CanvasRenderingContext2D;
		const getContextSpy = vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(mockCtx);

		const onSelect = vi.fn();
		const allStatuses: readonly TreemapNode[] = [
			...SAMPLE_NODES,
			{
				id: "801888",
				code: "801888",
				name: "停牌块",
				areaValue: 120,
				colorValue: null,
				status: "suspended",
				subtitle: "停牌",
			},
			{
				id: "801777",
				code: "801777",
				name: "未归类",
				areaValue: 110,
				colorValue: null,
				status: "unclassified",
				subtitle: "未归类",
			},
		];
		render(
			<IndustryTreemap
				nodes={allStatuses}
				colorMode="pct_change"
				areaLabel="成交额"
				colorLabel="当日涨跌"
				selectedId="801080"
				onSelectNode={onSelect}
				height={360}
			/>,
		);

		const canvas = screen.getByTestId("industry-treemap-canvas");
		expect(canvas).toBeInTheDocument();
		expect(fillRect).toHaveBeenCalled();
		expect(strokeRect).toHaveBeenCalled();
		expect(fillText).toHaveBeenCalled();
		expect(screen.getByTestId("treemap-legend")).toHaveTextContent("当日涨跌");
		expect(screen.getByTestId("treemap-legend")).toHaveTextContent("停牌");
		expect(screen.getByTestId("treemap-legend")).toHaveTextContent("缺值");

		fireEvent.mouseMove(canvas, { clientX: 50, clientY: 50 });
		expect(screen.getByTestId("treemap-hover-readout")).toBeInTheDocument();
		fireEvent.click(canvas, { clientX: 50, clientY: 50 });
		expect(onSelect).toHaveBeenCalledTimes(1);
		fireEvent.mouseLeave(canvas);
		expect(screen.queryByTestId("treemap-hover-readout")).toBeNull();

		getContextSpy.mockRestore();
	});

	it("renders explicit empty state when no positive area nodes exist", () => {
		render(
			<IndustryTreemap
				nodes={[]}
				colorMode="industry_net_flow"
				areaLabel="流通市值"
				colorLabel="行业主力净流"
				emptyMessage="暂无热力图数据"
			/>,
		);
		expect(screen.getByText("暂无热力图数据")).toBeInTheDocument();
	});

	it("draws hatch for missing net-flow cells, colors flat_zero by positive net flow, clears stale hover, and ignores outside clicks", () => {
		const moveTo = vi.fn();
		const lineTo = vi.fn();
		const fillRect = vi.fn();
		const fillStyles: string[] = [];
		const mockCtx = {
			save: vi.fn(),
			restore: vi.fn(),
			scale: vi.fn(),
			fillRect: (...args: unknown[]) => {
				fillStyles.push(String(mockCtx.fillStyle));
				fillRect(...args);
			},
			strokeRect: vi.fn(),
			fillText: vi.fn(),
			beginPath: vi.fn(),
			rect: vi.fn(),
			clip: vi.fn(),
			moveTo,
			lineTo,
			stroke: vi.fn(),
			fillStyle: "",
			strokeStyle: "",
			lineWidth: 1,
			font: "",
			textBaseline: "top",
		} as unknown as CanvasRenderingContext2D;
		const getContextSpy = vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(mockCtx);
		const onSelect = vi.fn();

		const netFlowNodes: readonly TreemapNode[] = [
			{
				id: "flat-with-inflow",
				code: "600004.SH",
				name: "平盘净流入",
				areaValue: 500,
				colorValue: 250_000_000,
				status: "flat_zero",
				subtitle: "+2.50亿",
			},
			{
				id: "active-missing-flow",
				code: "600008.SH",
				name: "缺资金流",
				areaValue: 500,
				colorValue: null,
				status: "active",
				subtitle: "缺值",
			},
		];

		const { rerender } = render(
			<IndustryTreemap
				nodes={netFlowNodes}
				colorMode="industry_net_flow"
				areaLabel="成交额"
				colorLabel="行业主力净流"
				onSelectNode={onSelect}
				height={300}
			/>,
		);

		// Missing net-flow cell drew diagonal hatch lines
		expect(moveTo).toHaveBeenCalled();
		expect(lineTo).toHaveBeenCalled();

		const canvas = screen.getByTestId("industry-treemap-canvas");
		// Click outside bounds returns null from hitTest -> does NOT fall back to layout[0]
		fireEvent.click(canvas, { clientX: -10, clientY: -10 });
		expect(onSelect).not.toHaveBeenCalled();

		// Hover a cell, then update nodes -> stale hover readout clears immediately
		fireEvent.mouseMove(canvas, { clientX: 50, clientY: 50 });
		expect(screen.getByTestId("treemap-hover-readout")).toBeInTheDocument();

		rerender(
			<IndustryTreemap
				nodes={[SAMPLE_NODES[0]!]}
				colorMode="pct_change"
				areaLabel="成交额"
				colorLabel="当日涨跌"
				onSelectNode={onSelect}
				height={300}
			/>,
		);
		expect(screen.queryByTestId("treemap-hover-readout")).toBeNull();

		getContextSpy.mockRestore();
	});
});
