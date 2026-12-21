import { render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ShortcutCheatsheetDialog } from "@/components/shell/shortcut-cheatsheet-dialog";
import { attachGlobalShortcuts } from "@/lib/keyboard-registry";
import { useUIPreferences } from "../stores/ui-preferences-store";
import { HeaderUtilityBar } from "./header-utility-bar";
import { Panel } from "./panel";

describe("Batch A2A V15 Shell & Token Ergonomics", () => {
	beforeEach(() => {
		useUIPreferences.setState({
			theme: "mist",
			density: "standard",
			marketRegion: "cn",
			defaultHomeAccount: "",
			sidebarCollapsed: false,
		});
	});

	it("keeps the top bar to search, the injected clock/alert slot and the theme pair", () => {
		render(<HeaderUtilityBar statusSlot={<span data-testid="injected-pill" />} />);

		expect(screen.getByRole("button", { name: "打开全局命令" })).toHaveAttribute("data-shell-utility", "command");
		expect(screen.getByTestId("injected-pill")).toBeInTheDocument();
		expect(screen.getByTestId("theme-pair-mist")).toBeInTheDocument();
		expect(screen.getByTestId("theme-pair-carbon")).toBeInTheDocument();
		// The account switcher had no consumer and the preferences menu duplicated /system/settings.
		expect(screen.queryByTestId("shell-account-switcher")).toBeNull();
		expect(screen.queryByRole("button", { name: "账户与视图偏好" })).toBeNull();
	});

	it("notifies onChordChange when G prefix enters and exits pending state", () => {
		const chords: Array<"g" | null> = [];
		const onNavigate = vi.fn();
		const detach = attachGlobalShortcuts({
			onNavigate,
			onChordChange: (prefix) => chords.push(prefix),
		});

		try {
			window.dispatchEvent(new KeyboardEvent("keydown", { key: "g", bubbles: true }));
			expect(chords).toEqual(["g"]);

			window.dispatchEvent(new KeyboardEvent("keydown", { key: "m", bubbles: true }));
			expect(chords).toEqual(["g", null]);
			expect(onNavigate).toHaveBeenCalledWith("/markets");
		} finally {
			detach();
		}
	});

	it("uses translucent --surface-modal-backdrop on ShortcutCheatsheetDialog and removes static Panel hover glow", () => {
		const { container } = render(
			<>
				<Panel>
					<span>V15 hairline surface</span>
				</Panel>
				<ShortcutCheatsheetDialog open={true} onOpenChange={() => {}} />
			</>,
		);

		const panel = container.querySelector("[data-slot='panel']");
		expect(panel?.className).not.toContain("hover:shadow");

		const backdrop = document.querySelector("[data-slot='shortcut-cheatsheet-backdrop']");
		expect(backdrop?.className).toContain("bg-(--surface-modal-backdrop)");
		expect(backdrop?.className).not.toContain("bg-(--color-surface-overlay)");
	});
});
