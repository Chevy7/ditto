import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { LinkedQuickChartSplit } from "./linked-quick-chart-split";

describe("LinkedQuickChartSplit", () => {
	beforeEach(() => {
		window.localStorage.clear();
	});

	it("defaults to 45% width, persists keyboard resize within 30%-65%, and expands full screen", () => {
		const onExpandFullScreen = vi.fn();
		render(
			<LinkedQuickChartSplit
				open
				onClose={vi.fn()}
				title="600519 贵州茅台"
				subtitle="观察日 2026-10-16"
				onExpandFullScreen={onExpandFullScreen}
				chartContent={<div data-testid="chart-body">Chart</div>}
			>
				<div data-testid="list-body">List</div>
			</LinkedQuickChartSplit>,
		);

		const pane = screen.getByTestId("linked-quick-chart-pane");
		expect(pane).toHaveAttribute("data-width-pct", "45");
		expect(screen.getByTestId("chart-body")).toBeInTheDocument();

		const resizer = screen.getByTestId("quick-chart-resizer");
		fireEvent.keyDown(resizer, { key: "ArrowLeft", shiftKey: true });
		expect(pane).toHaveAttribute("data-width-pct", "50");
		expect(window.localStorage.getItem("ditto.quick-chart-width-pct")).toBe("50");

		fireEvent.keyDown(resizer, { key: "End" });
		expect(pane).toHaveAttribute("data-width-pct", "65");

		fireEvent.keyDown(resizer, { key: "Home" });
		expect(pane).toHaveAttribute("data-width-pct", "30");

		fireEvent.keyDown(resizer, { key: "ArrowRight" });
		expect(pane).toHaveAttribute("data-width-pct", "30");

		fireEvent.click(screen.getByTestId("quick-chart-expand"));
		expect(onExpandFullScreen).toHaveBeenCalledTimes(1);
	});

	it("closes on Escape and restores focus to returnFocusEl", () => {
		const row = document.createElement("button");
		document.body.appendChild(row);
		const onClose = vi.fn();

		const rafSpy = vi.spyOn(window, "requestAnimationFrame").mockImplementation((cb) => {
			cb(0);
			return 0;
		});

		render(
			<LinkedQuickChartSplit open onClose={onClose} returnFocusEl={row} chartContent={<div>Chart</div>}>
				<div>List</div>
			</LinkedQuickChartSplit>,
		);

		fireEvent.keyDown(window, { key: "Escape" });
		expect(onClose).toHaveBeenCalledTimes(1);
		expect(document.activeElement).toBe(row);

		rafSpy.mockRestore();
		row.remove();
	});

	it("restores stored width from localStorage and clamps invalid values", () => {
		window.localStorage.setItem("ditto.quick-chart-width-pct", "99");
		render(
			<LinkedQuickChartSplit open onClose={vi.fn()} chartContent={<div>Chart</div>}>
				<div>List</div>
			</LinkedQuickChartSplit>,
		);
		expect(screen.getByTestId("linked-quick-chart-pane")).toHaveAttribute("data-width-pct", "65");
	});
});
