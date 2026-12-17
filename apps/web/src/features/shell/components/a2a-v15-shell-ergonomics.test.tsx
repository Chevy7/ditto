import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ShortcutCheatsheetDialog } from "@/components/shell/shortcut-cheatsheet-dialog";
import { attachGlobalShortcuts } from "@/lib/keyboard-registry";
import { normalizeAccountScope, useUIPreferences } from "../hooks/use-ui-preferences";
import { HeaderUtilityBar } from "./header-utility-bar";
import { Panel } from "./panel";

describe("Batch A2A V15 Shell & Token Ergonomics", () => {
	beforeEach(() => {
		useUIPreferences.setState({
			theme: "mist",
			density: "standard",
			marketRegion: "cn",
			activeAccountScope: "all",
			defaultHomeAccount: "",
			sidebarCollapsed: false,
		});
	});

	it("renders Global Active Account Switcher in HeaderUtilityBar and persists account scope", async () => {
		const user = userEvent.setup();
		render(<HeaderUtilityBar />);

		expect(screen.getByTestId("shell-account-switcher")).toBeInTheDocument();
		expect(screen.getByTestId("account-scope-all")).toHaveAttribute("aria-pressed", "true");

		await user.click(screen.getByTestId("account-scope-manual"));
		expect(useUIPreferences.getState().activeAccountScope).toBe("manual");
		expect(screen.getByTestId("account-scope-manual")).toHaveAttribute("aria-pressed", "true");

		await user.click(screen.getByTestId("account-scope-paper"));
		expect(useUIPreferences.getState().activeAccountScope).toBe("paper");

		expect(normalizeAccountScope("model")).toBe("model");
		expect(normalizeAccountScope("invalid")).toBe("all");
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
