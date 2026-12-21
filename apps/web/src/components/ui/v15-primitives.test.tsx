import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { DittoCheckbox } from "./ditto-checkbox";
import { DittoDateInput } from "./ditto-date-input";
import { DittoIcon } from "./ditto-icon";
import { QuantNumberField } from "./quant-number-field";
import { SegmentedControl } from "./segmented-control";

describe("V15 Base UI precision primitives", () => {
	it("renders QuantNumberField with 100-share lot steppers and breach state", () => {
		const onChange = vi.fn();
		render(
			<QuantNumberField
				value={1400}
				onValueChange={onChange}
				preset="lot"
				min={0}
				breach
				suffix="股"
				ariaLabel="委托数量"
				testId="lot-input"
			/>,
		);
		expect(screen.getByTestId("lot-input")).toHaveValue("1,400");
		fireEvent.click(screen.getByRole("button", { name: "增加 委托数量" }));
		expect(onChange).toHaveBeenCalledWith(1500);
	});

	it("toggles DittoCheckbox via Base UI without any visible native checkbox element", () => {
		const onChange = vi.fn();
		const { container } = render(
			<DittoCheckbox checked={false} onCheckedChange={onChange} label="已实际买入" testId="confirm-fill" />,
		);
		expect(container.querySelector('input[type="checkbox"]:not([aria-hidden="true"])')).toBeNull();
		const root = screen.getByTestId("confirm-fill");
		expect(root).toHaveAttribute("role", "checkbox");
		fireEvent.click(root);
		expect(onChange).toHaveBeenCalledWith(true);
	});

	it("validates ISO YYYY-MM-DD dates in DittoDateInput and clamps to max bound", () => {
		const onChange = vi.fn();
		render(
			<DittoDateInput value="2026-12-15" max="2026-12-18" onChange={onChange} ariaLabel="截止日期" testId="iso-date" />,
		);
		const input = screen.getByTestId("iso-date");
		fireEvent.change(input, { target: { value: "2026-12-25" } });
		expect(onChange).toHaveBeenCalledWith("2026-12-18");

		onChange.mockClear();
		fireEvent.change(input, { target: { value: "12/25/2026" } });
		fireEvent.blur(input);
		expect(onChange).not.toHaveBeenCalled();
		expect(input).toHaveAttribute("aria-invalid", "true");
	});

	it("switches SegmentedControl options with aria-pressed semantics", () => {
		const onChange = vi.fn();
		render(
			<SegmentedControl
				ariaLabel="任务模式"
				value="verify"
				onValueChange={onChange}
				options={[
					{ value: "browse", label: "浏览" },
					{ value: "verify", label: "核对" },
					{ value: "batch", label: "批量" },
				]}
			/>,
		);
		expect(screen.getByRole("button", { name: "核对" })).toHaveAttribute("aria-pressed", "true");
		fireEvent.click(screen.getByRole("button", { name: "批量" }));
		expect(onChange).toHaveBeenCalledWith("batch");
	});

	it("renders both Phosphor and proprietary 16x16 quant glyphs through DittoIcon", () => {
		const { container } = render(
			<div>
				<DittoIcon name="search" size={14} />
				<DittoIcon name="rank-wedge" size={16} />
				<DittoIcon name="vwap-band" size={16} />
			</div>,
		);
		expect(container.querySelector('[data-icon="search"]')).not.toBeNull();
		expect(container.querySelector('svg[data-icon="rank-wedge"]')).toHaveAttribute("viewBox", "0 0 16 16");
		expect(container.querySelector('svg[data-icon="vwap-band"]')).toHaveAttribute("viewBox", "0 0 16 16");
	});
});
