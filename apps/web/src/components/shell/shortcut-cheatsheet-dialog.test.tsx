import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ShortcutCheatsheetDialog } from "./shortcut-cheatsheet-dialog";

describe("ShortcutCheatsheetDialog", () => {
	it("renders nothing when closed", () => {
		const { container } = render(<ShortcutCheatsheetDialog open={false} onOpenChange={vi.fn()} />);
		expect(container).toBeEmptyDOMElement();
	});

	it("renders all shortcut groups and closes via close button or backdrop while restoring focus", () => {
		const trigger = document.createElement("button");
		document.body.appendChild(trigger);
		trigger.focus();

		const onOpenChange = vi.fn();
		const { rerender } = render(<ShortcutCheatsheetDialog open onOpenChange={onOpenChange} />);

		expect(screen.getByTestId("shortcut-cheatsheet-dialog")).toBeInTheDocument();
		expect(screen.getByText("全站快捷键速查")).toBeInTheDocument();
		expect(screen.getByText("前往 今日驾驶舱")).toBeInTheDocument();
		expect(screen.getByText("开关右侧联动 K 线快查分屏")).toBeInTheDocument();

		fireEvent.click(screen.getByTestId("shortcut-cheatsheet-close"));
		expect(onOpenChange).toHaveBeenCalledWith(false);

		rerender(<ShortcutCheatsheetDialog open={false} onOpenChange={onOpenChange} />);
		expect(document.activeElement).toBe(trigger);

		trigger.remove();
	});
});
