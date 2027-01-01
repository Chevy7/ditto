import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { HoldingDecayZeroBars } from "./holding-decay-zero-bars";

describe("HoldingDecayZeroBars shared zero-baseline primitive", () => {
	it("draws proportional bars from a shared zero baseline with value labels strictly outside bar rects", () => {
		const { container } = render(
			<HoldingDecayZeroBars
				title="持仓衰减与 Q4/Q5 倒挂对照"
				items={[
					{ key: "Q1", label: "Q1", value: -2.0, formattedValue: "−2.00%" },
					{ key: "Q4", label: "Q4", value: 4.0, formattedValue: "+4.00%", emphasis: "accent" },
					{ key: "Q5", label: "Q5", value: 2.0, formattedValue: "+2.00%", emphasis: "warn" },
				]}
				differenceBracket={{
					fromKey: "Q4",
					toKey: "Q5",
					label: "Q4 − Q5 = +2.00 pp",
				}}
			/>,
		);

		const zeroLine = screen.getByTestId("holding-decay-zero-line");
		const zeroY = Number(zeroLine.getAttribute("y1"));
		expect(zeroY).toBeGreaterThan(20);
		expect(Number(zeroLine.getAttribute("y2"))).toBe(zeroY);

		const barQ1 = screen.getByTestId("holding-decay-bar-Q1");
		const barQ4 = screen.getByTestId("holding-decay-bar-Q4");
		const barQ5 = screen.getByTestId("holding-decay-bar-Q5");

		const hQ1 = Number(barQ1.getAttribute("height"));
		const hQ4 = Number(barQ4.getAttribute("height"));
		const hQ5 = Number(barQ5.getAttribute("height"));
		expect(hQ4).toBeCloseTo(hQ5 * 2, 1);
		expect(hQ1).toBeCloseTo(hQ5, 1);

		// Positive bar label must sit strictly above bar top; negative bar label strictly below bar bottom
		const labelQ4 = screen.getByTestId("holding-decay-label-Q4");
		const labelQ1 = screen.getByTestId("holding-decay-label-Q1");
		expect(Number(labelQ4.getAttribute("y"))).toBeLessThan(Number(barQ4.getAttribute("y")));
		expect(Number(labelQ1.getAttribute("y"))).toBeGreaterThan(
			Number(barQ1.getAttribute("y")) + Number(barQ1.getAttribute("height")),
		);

		// Difference bracket renders cleanly
		expect(screen.getByTestId("holding-decay-bracket")).toHaveTextContent("Q4 − Q5 = +2.00 pp");
		// Zero inline style attributes
		expect(container.querySelector("[style]")).toBeNull();
	});

	it("invokes onSelect when clicking an interactive bar", async () => {
		const user = userEvent.setup();
		const onSelect = vi.fn();
		render(
			<HoldingDecayZeroBars
				title="多期持有衰减"
				items={[
					{ key: "H5", label: "5d", value: 0.045, formattedValue: "+0.045" },
					{ key: "H10", label: "10d", value: 0.032, formattedValue: "+0.032" },
				]}
				activeKey="H5"
				onSelect={onSelect}
			/>,
		);

		await user.click(screen.getByTestId("holding-decay-hit-H10"));
		expect(onSelect).toHaveBeenCalledWith("H10");
	});

	it("places dual-negative Q4/Q5 difference bracket above the zero baseline without overlapping bars or labels", () => {
		const { container } = render(
			<HoldingDecayZeroBars
				title="Q4 / Q5 倒挂"
				items={[
					{ key: "Q4", label: "Q4", value: -2.4, formattedValue: "−2.40%", emphasis: "accent" },
					{ key: "Q5", label: "Q5", value: -4.8, formattedValue: "−4.80%", emphasis: "warn" },
				]}
				differenceBracket={{
					fromKey: "Q4",
					toKey: "Q5",
					label: "Q4 − Q5 = +2.40 pp",
				}}
			/>,
		);

		const svg = container.querySelector("svg");
		const vbHeight = Number((svg?.getAttribute("viewBox") ?? "").split(/\s+/)[3]);
		const zeroY = Number(screen.getByTestId("holding-decay-zero-line").getAttribute("y1"));
		const bracket = screen.getByTestId("holding-decay-bracket");
		expect(bracket).toHaveAttribute("data-placement", "above-zero");
		const bracketTextY = Number(bracket.querySelector("text")?.getAttribute("y"));
		expect(bracketTextY).toBeGreaterThanOrEqual(12);
		expect(bracketTextY).toBeLessThan(zeroY);

		const barQ5 = screen.getByTestId("holding-decay-bar-Q5");
		const labelQ5 = screen.getByTestId("holding-decay-label-Q5");
		const q5Bottom = Number(barQ5.getAttribute("y")) + Number(barQ5.getAttribute("height"));
		const valueLabelY = Number(labelQ5.getAttribute("y"));
		expect(valueLabelY).toBeGreaterThan(q5Bottom);
		expect(valueLabelY).toBeLessThan(vbHeight);
		// Ensure negative value label has >= 18px baseline separation from bottom category label ("Q5")
		const categoryLabel = [...(svg?.querySelectorAll("text") ?? [])].find((el) => el.textContent === "Q5");
		expect(categoryLabel).toBeTruthy();
		expect(Number(categoryLabel?.getAttribute("y")) - valueLabelY).toBeGreaterThanOrEqual(18);
		expect(container.querySelector("[style]")).toBeNull();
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
			const { container, unmount } = render(
				<HoldingDecayZeroBars
					title="自适应宽度"
					items={[{ key: "Q1", label: "Q1", value: 1.5, formattedValue: "+1.50%" }]}
				/>,
			);
			expect(container.querySelector("svg")).toHaveAttribute("viewBox", expect.stringContaining("400 "));
			unmount();
			expect(disconnect).toHaveBeenCalledTimes(1);
		} finally {
			rectSpy.mockRestore();
			globalThis.ResizeObserver = originalRO;
		}
	});
});
