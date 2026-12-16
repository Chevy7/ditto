import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { CommandPalette, type CommandPaletteItem } from "./command-palette";

describe("CommandPalette", () => {
	const makeItems = () => {
		const calls: string[] = [];
		const items: CommandPaletteItem[] = [
			{
				id: "inst-600519",
				kind: "instrument",
				label: "600519 贵州茅台",
				badge: "SSE",
				keywords: ["gzmt", "maotai", "600519"],
				onSelect: () => calls.push("inst-600519"),
			},
			{
				id: "route-markets",
				kind: "route",
				label: "市场全景",
				description: "/markets",
				shortcut: "G M",
				keywords: ["markets", "scqj"],
				onSelect: () => calls.push("route-markets"),
			},
			{
				id: "action-theme",
				kind: "action",
				label: "切换暗/亮主题",
				description: "切换 Graphite G 暗色/亮色主题",
				keywords: ["theme", "dark", "light"],
				onSelect: () => calls.push("action-theme"),
			},
			{
				id: "action-wave1",
				kind: "action",
				label: "触发 Wave 1 补数",
				description: "向后端发起实时补数",
				keywords: ["wave1", "refetch"],
				onSelect: () => calls.push("action-wave1"),
			},
		];
		return { items, calls };
	};

	it("renders nothing when closed", () => {
		const { items } = makeItems();
		const { container } = render(<CommandPalette open={false} onOpenChange={vi.fn()} items={items} />);
		expect(container).toBeEmptyDOMElement();
	});

	it("matches ticker, Chinese name, and pinyin initials in jump mode and executes on Enter", () => {
		const { items, calls } = makeItems();
		const onOpenChange = vi.fn();
		render(<CommandPalette open onOpenChange={onOpenChange} items={items} />);

		expect(screen.getByTestId("command-palette-mode")).toHaveTextContent("跳转");
		const input = screen.getByTestId("command-palette-input");
		fireEvent.change(input, { target: { value: "gzmt" } });

		expect(screen.getByTestId("command-item-inst-600519")).toBeInTheDocument();
		expect(screen.queryByTestId("command-item-route-markets")).not.toBeInTheDocument();

		fireEvent.keyDown(input, { key: "Enter" });
		expect(onOpenChange).toHaveBeenCalledWith(false);
		expect(calls).toEqual(["inst-600519"]);
	});

	it("switches to action mode on '>' prefix, initializes activeIndex at -1, and guards Enter on empty results", () => {
		const { items, calls } = makeItems();
		const onOpenChange = vi.fn();
		render(<CommandPalette open onOpenChange={onOpenChange} items={items} />);

		const input = screen.getByTestId("command-palette-input");
		fireEvent.change(input, { target: { value: ">" } });
		expect(screen.getByTestId("command-palette-mode")).toHaveTextContent("动作 >");
		expect(screen.queryByTestId("command-item-inst-600519")).not.toBeInTheDocument();
		expect(screen.getByTestId("command-item-action-theme")).toHaveAttribute("aria-selected", "true");
		expect(screen.getByTestId("command-item-action-wave1")).toBeInTheDocument();

		// First ArrowDown activates index 0, second moves to index 1
		fireEvent.keyDown(input, { key: "ArrowDown" });
		fireEvent.keyDown(input, { key: "ArrowDown" });
		fireEvent.keyDown(input, { key: "Enter" });
		expect(calls).toEqual(["action-wave1"]);

		// Empty state when no action matches: Enter must NOT auto-execute or close
		onOpenChange.mockClear();
		fireEvent.change(input, { target: { value: ">nonexistent" } });
		expect(screen.getByTestId("command-palette-empty")).toBeInTheDocument();
		fireEvent.keyDown(input, { key: "Enter" });
		expect(onOpenChange).not.toHaveBeenCalled();
		expect(calls).toEqual(["action-wave1"]);
	});

	it("closes on Escape and losslessly restores focus with preventScroll: true", () => {
		const { items } = makeItems();
		const trigger = document.createElement("button");
		trigger.textContent = "Trigger";
		document.body.appendChild(trigger);
		trigger.focus();
		const focusSpy = vi.spyOn(trigger, "focus");

		const onOpenChange = vi.fn();
		const { rerender } = render(<CommandPalette open onOpenChange={onOpenChange} items={items} />);
		const input = screen.getByTestId("command-palette-input");

		fireEvent.keyDown(input, { key: "Escape" });
		expect(onOpenChange).toHaveBeenCalledWith(false);

		rerender(<CommandPalette open={false} onOpenChange={onOpenChange} items={items} />);
		expect(focusSpy).toHaveBeenCalledWith({ preventScroll: true });
		expect(document.activeElement).toBe(trigger);

		trigger.remove();
	});
});
