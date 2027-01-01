import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { CapacityDecayChart, type CapacityDecayPoint } from "./capacity-decay-chart";

const SAMPLE_POINTS: readonly CapacityDecayPoint[] = [
	{
		capitalCny: 500_000,
		annualReturnPct: 24.5,
		sharpe: 1.92,
		maxDrawdownPct: -8.1,
		costDragPct: 0.4,
		advCappedOrders: 0,
	},
	{
		capitalCny: 5_000_000,
		annualReturnPct: 19.2,
		sharpe: 1.48,
		maxDrawdownPct: -9.8,
		costDragPct: 1.2,
		advCappedOrders: 2,
	},
	{
		capitalCny: 100_000_000,
		annualReturnPct: 11.4,
		sharpe: 0.91,
		maxDrawdownPct: -14.2,
		costDragPct: 3.1,
		advCappedOrders: 15,
	},
];

describe("CapacityDecayChart", () => {
	it("returns null when points are empty", () => {
		const { container } = render(<CapacityDecayChart points={[]} />);
		expect(container.firstChild).toBeNull();
	});

	it("renders d3-scale capacity decay chart and supports keyboard & click navigation", () => {
		render(<CapacityDecayChart points={SAMPLE_POINTS} />);
		const chart = screen.getByTestId("capacity-decay-chart");
		expect(chart).toHaveTextContent("聚焦 50万");

		const slider = screen.getByRole("slider");
		fireEvent.keyDown(slider, { key: "ArrowRight" });
		expect(chart).toHaveTextContent("聚焦 500万");
		fireEvent.keyDown(slider, { key: "End" });
		expect(chart).toHaveTextContent("聚焦 1亿");
		fireEvent.keyDown(slider, { key: "Home" });
		expect(chart).toHaveTextContent("聚焦 50万");

		const tier2 = chart.querySelector('[data-cap-idx="2"]');
		expect(tier2).not.toBeNull();
		fireEvent.click(tier2!);
		expect(chart).toHaveTextContent("聚焦 1亿");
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
			height: 220,
			top: 0,
			left: 0,
			bottom: 220,
			right: 420,
			x: 0,
			y: 0,
			toJSON: () => ({}),
		} as DOMRect);
		try {
			const { unmount } = render(<CapacityDecayChart points={SAMPLE_POINTS} />);
			expect(screen.getByTestId("capacity-decay-chart").querySelector("svg")).toHaveAttribute(
				"viewBox",
				expect.stringContaining("420 "),
			);
			unmount();
			expect(disconnect).toHaveBeenCalledTimes(1);
		} finally {
			rectSpy.mockRestore();
			globalThis.ResizeObserver = originalRO;
		}
	});
});
