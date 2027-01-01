import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { MacroMiniChart } from "./index";
import { spreadEndLabels } from "./macro-mini-chart";

describe("MacroMiniChart", () => {
	it("marks isolated observations, breaks gaps and never shows an earlier close as today's value", () => {
		render(
			<MacroMiniChart
				title="跨资产"
				ariaLabel="跨资产图"
				dates={["2026-11-02", "2026-11-03", "2026-11-04", "2026-11-05", "2026-11-06", "2026-11-09"]}
				series={[
					{ id: "gold", label: "黄金", values: [100, null, 110, null, 90, null], color: "gold" },
					{ id: "ndx", label: "纳指", values: [100, 102, null, 106, null, 109], color: "blue" },
				]}
			/>,
		);
		const chart = screen.getByRole("img", { name: "跨资产图" });
		expect(chart.querySelector('[data-isolated="gold"]')?.getAttribute("d")?.match(/M/g)).toHaveLength(3);
		expect(chart.querySelector('[data-isolated="ndx"]')?.getAttribute("d")?.match(/M/g)).toHaveLength(2);
		expect(chart.querySelector('path[data-series-id="ndx"]')?.getAttribute("d")?.match(/L/g)).toHaveLength(1);
		expect(screen.getByTestId("macro-mini-chart-end-label-gold")).toHaveTextContent("黄金 —");
		expect(screen.getByTestId("macro-mini-chart-end-label-ndx")).toHaveTextContent("纳指 109.00");
	});

	it("keeps the right-end labels at least 13px apart inside the plot when the line ends bunch up", () => {
		render(
			<MacroMiniChart
				title="期指年化贴水率"
				ariaLabel="中金所 IM、IC、IF、IH 期指年化贴水率走势图"
				dates={["2026-11-02", "2026-11-03", "2026-11-04", "2026-11-05"]}
				height={144}
				zeroLine
				series={[
					{ id: "im", label: "IM", values: [-3.12, -3.1, -3.05, -3.02], color: "var(--chart-run-1)" },
					{ id: "ic", label: "IC", values: [-2.9, -2.95, -3.0, -2.98], color: "var(--chart-run-2)" },
					{ id: "if", label: "IF", values: [-1.1, -1.2, -1.15, -1.12], color: "var(--chart-run-3)" },
					{ id: "ih", label: "IH", values: [-0.8, -0.9, -1.1, -1.08], color: "var(--chart-run-4)" },
				]}
			/>,
		);

		const ys = ["im", "ic", "if", "ih"]
			.map((id) => Number(screen.getByTestId(`macro-mini-chart-end-label-${id}`).getAttribute("y")))
			.sort((a, b) => a - b);
		for (let k = 1; k < ys.length; k += 1) {
			expect((ys[k] ?? 0) - (ys[k - 1] ?? 0)).toBeGreaterThanOrEqual(13);
		}
		// plot top + 10 .. plot bottom - 4 for a 144px chart
		expect(ys[0]).toBeGreaterThanOrEqual(26);
		expect(ys.at(-1)).toBeLessThanOrEqual(114);
	});

	it("spreadEndLabels leaves roomy labels alone, anchors a bottom pile-up and shares a too-short track", () => {
		expect(spreadEndLabels([30, 80], 13, 26, 114)).toEqual([30, 80]);
		expect(spreadEndLabels([110, 111, 112], 13, 26, 114)).toEqual([88, 101, 114]);
		// Input order is preserved even when it is not sorted.
		expect(spreadEndLabels([112, 110], 13, 26, 114)).toEqual([114, 101]);
		// Nine labels need 104px but only 88px exist: evenly spaced, still inside the track.
		const crowded = spreadEndLabels(
			Array.from({ length: 9 }, () => 70),
			13,
			26,
			114,
		);
		expect(crowded[0]).toBe(26);
		expect(crowded.at(-1)).toBe(114);
		expect(crowded[1]).toBeCloseTo(37);
	});

	it("renders multi-series SVG lines with solid/dashed/dotted styles, percentile band, and right-end labels", () => {
		render(
			<MacroMiniChart
				title="CSI300 ERP 10Y"
				ariaLabel="沪深300 ERP 十年分位带图"
				dates={["2025-01-02", "2025-06-02", "2026-01-05", "2026-06-01"]}
				series={[
					{
						id: "erp",
						label: "ERP",
						values: [0.052, 0.058, 0.061, 0.064],
						color: "var(--chart-run-1)",
						lineStyle: "solid",
						axis: "left",
						formatValue: (v) => `${(v * 100).toFixed(2)}%`,
					},
					{
						id: "benchmark",
						label: "基准",
						values: [0.045, 0.046, 0.048, 0.049],
						color: "var(--chart-run-2)",
						lineStyle: "dashed",
						axis: "right",
						formatValue: (v) => `${(v * 100).toFixed(2)}%`,
					},
				]}
				band={{ low: 0.04, mid: 0.055, high: 0.07, label: "20%/50%/80%" }}
			/>,
		);

		const svg = screen.getByRole("img", { name: "沪深300 ERP 十年分位带图" });
		expect(svg).toBeInTheDocument();
		expect(screen.getByTestId("macro-mini-chart-band")).toBeInTheDocument();
		const paths = svg.querySelectorAll("path[data-series-id]");
		expect(paths).toHaveLength(2);
		expect(paths[1]).toHaveAttribute("stroke-dasharray");
		expect(screen.getByTestId("macro-mini-chart-end-label-erp")).toHaveTextContent("6.40%");
		expect(screen.getByTestId("macro-mini-chart-end-label-benchmark")).toHaveTextContent("4.90%");
	});

	it("renders explicit empty message when no finite data points exist", () => {
		render(
			<MacroMiniChart
				title="空序列"
				ariaLabel="空序列图表"
				dates={[]}
				series={[{ id: "s1", label: "S1", values: [], color: "var(--chart-run-1)" }]}
				emptyMessage="当前时点无可用宏观序列"
			/>,
		);
		expect(screen.getByText("当前时点无可用宏观序列")).toBeInTheDocument();
	});

	it("tracks container resizes via ResizeObserver and disconnects on unmount", () => {
		const originalRO = globalThis.ResizeObserver;
		const disconnect = vi.fn();
		globalThis.ResizeObserver = class MockRO {
			observe() {}
			unobserve() {}
			disconnect() {
				disconnect();
			}
		} as unknown as typeof ResizeObserver;
		const rectSpy = vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockReturnValue({
			width: 420,
			height: 160,
			top: 0,
			left: 0,
			bottom: 160,
			right: 420,
			x: 0,
			y: 0,
			toJSON: () => ({}),
		} as DOMRect);
		try {
			const { unmount } = render(
				<MacroMiniChart
					title="响应式"
					ariaLabel="响应式宏观图"
					dates={["2026-11-02", "2026-11-03"]}
					series={[{ id: "s1", label: "S1", values: [1, 2], color: "var(--chart-run-1)" }]}
				/>,
			);
			unmount();
			expect(disconnect).toHaveBeenCalledTimes(1);
		} finally {
			rectSpy.mockRestore();
			globalThis.ResizeObserver = originalRO;
		}
	});
});
