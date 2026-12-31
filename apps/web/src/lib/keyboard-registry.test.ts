import { afterEach, describe, expect, it, vi } from "vitest";
import { DOMAINS } from "@/features/navigation";
import { attachGlobalShortcuts, CHORD_ROUTES, isEditableTarget, SHORTCUT_GROUPS } from "./keyboard-registry";

describe("keyboard-registry", () => {
	afterEach(() => {
		vi.useRealTimers();
	});

	it("exports shortcut metadata groups for the cheatsheet", () => {
		expect(SHORTCUT_GROUPS.map((group) => group.title)).toEqual(["全局", "导航", "列表与行情", "时点与操作"]);
		expect(CHORD_ROUTES["t"]).toBe("/");
		expect(CHORD_ROUTES["r"]).toBe("/system");
	});

	it("detects editable targets accurately", () => {
		const input = document.createElement("input");
		const textarea = document.createElement("textarea");
		const select = document.createElement("select");
		const div = document.createElement("div");
		const combobox = document.createElement("div");
		combobox.setAttribute("role", "combobox");

		expect(isEditableTarget(null)).toBe(false);
		expect(isEditableTarget(input)).toBe(true);
		expect(isEditableTarget(textarea)).toBe(true);
		expect(isEditableTarget(select)).toBe(true);
		expect(isEditableTarget(combobox)).toBe(true);
		expect(isEditableTarget(div)).toBe(false);
	});

	it("handles Cmd/Ctrl+K, ?, [, ], Escape, and Cmd+Enter", () => {
		const onOpenCommandPalette = vi.fn();
		const onToggleCheatsheet = vi.fn();
		const onEscape = vi.fn(() => true);
		const onStepClock = vi.fn();
		const onConfirm = vi.fn();

		const detach = attachGlobalShortcuts({
			onOpenCommandPalette,
			onToggleCheatsheet,
			onEscape,
			onStepClock,
			onConfirm,
		});

		window.dispatchEvent(new KeyboardEvent("keydown", { key: "k", metaKey: true, cancelable: true }));
		expect(onOpenCommandPalette).toHaveBeenCalledTimes(1);

		window.dispatchEvent(new KeyboardEvent("keydown", { key: "k", ctrlKey: true, cancelable: true }));
		expect(onOpenCommandPalette).toHaveBeenCalledTimes(2);

		window.dispatchEvent(new KeyboardEvent("keydown", { key: "?", shiftKey: true, cancelable: true }));
		expect(onToggleCheatsheet).toHaveBeenCalledTimes(1);

		window.dispatchEvent(new KeyboardEvent("keydown", { key: "[", cancelable: true }));
		window.dispatchEvent(new KeyboardEvent("keydown", { key: "]", cancelable: true }));
		expect(onStepClock).toHaveBeenNthCalledWith(1, -1);
		expect(onStepClock).toHaveBeenNthCalledWith(2, 1);

		window.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", metaKey: true, cancelable: true }));
		expect(onConfirm).toHaveBeenCalledTimes(1);

		window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", cancelable: true }));
		expect(onEscape).toHaveBeenCalledTimes(1);

		detach();
	});

	it("resolves all G+X two-key navigation chords and expires after chordWindowMs", () => {
		vi.useFakeTimers();
		const onNavigate = vi.fn();
		const detach = attachGlobalShortcuts({ onNavigate }, { chordWindowMs: 500 });

		for (const [secondKey, expectedRoute] of Object.entries(CHORD_ROUTES)) {
			window.dispatchEvent(new KeyboardEvent("keydown", { key: "g", cancelable: true }));
			window.dispatchEvent(new KeyboardEvent("keydown", { key: secondKey, cancelable: true }));
			expect(onNavigate).toHaveBeenLastCalledWith(expectedRoute);
		}
		expect(onNavigate).toHaveBeenCalledTimes(Object.keys(CHORD_ROUTES).length);

		// Expire chord window.
		window.dispatchEvent(new KeyboardEvent("keydown", { key: "g", cancelable: true }));
		vi.advanceTimersByTime(600);
		window.dispatchEvent(new KeyboardEvent("keydown", { key: "t", cancelable: true }));
		expect(onNavigate).toHaveBeenCalledTimes(Object.keys(CHORD_ROUTES).length);

		detach();
	});

	it("suppresses single-key shortcuts inside editable inputs while preserving Cmd+K and Escape", () => {
		const onOpenCommandPalette = vi.fn();
		const onToggleCheatsheet = vi.fn();
		const onNavigate = vi.fn();
		const onEscape = vi.fn(() => true);
		const onListKey = vi.fn();

		const input = document.createElement("input");
		document.body.appendChild(input);
		const detach = attachGlobalShortcuts({
			onOpenCommandPalette,
			onToggleCheatsheet,
			onNavigate,
			onEscape,
			onListKey,
		});

		input.dispatchEvent(new KeyboardEvent("keydown", { key: "?", bubbles: true, cancelable: true }));
		input.dispatchEvent(new KeyboardEvent("keydown", { key: "j", bubbles: true, cancelable: true }));
		input.dispatchEvent(new KeyboardEvent("keydown", { key: "g", bubbles: true, cancelable: true }));
		input.dispatchEvent(new KeyboardEvent("keydown", { key: "m", bubbles: true, cancelable: true }));
		expect(onToggleCheatsheet).not.toHaveBeenCalled();
		expect(onListKey).not.toHaveBeenCalled();
		expect(onNavigate).not.toHaveBeenCalled();

		input.dispatchEvent(new KeyboardEvent("keydown", { key: "k", metaKey: true, bubbles: true, cancelable: true }));
		input.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }));
		expect(onOpenCommandPalette).toHaveBeenCalledTimes(1);
		expect(onEscape).toHaveBeenCalledTimes(1);

		detach();
		input.remove();
	});

	it("routes J/K/Space/Enter/W/P list shortcuts when onListKey is provided", () => {
		const onListKey = vi.fn();
		const detach = attachGlobalShortcuts({ onListKey });

		for (const key of ["j", "k", " ", "Enter", "w", "p"]) {
			window.dispatchEvent(new KeyboardEvent("keydown", { key, cancelable: true }));
		}
		expect(onListKey.mock.calls.map((call) => call[0])).toEqual(["j", "k", "space", "enter", "w", "p"]);
		detach();
	});

	it("preserves shell shortcuts and G+P chords when a list-only listener attaches before the shell listener", () => {
		const onListKey = vi.fn();
		const onOpenCommandPalette = vi.fn();
		const onToggleCheatsheet = vi.fn();
		const onNavigate = vi.fn();
		const onStepClock = vi.fn();

		// Register list-only listener FIRST, then shell listener SECOND (simulating AppShell effect re-run).
		const detachList = attachGlobalShortcuts({ onListKey });
		const detachShell = attachGlobalShortcuts({
			priority: "modal",
			onOpenCommandPalette,
			onToggleCheatsheet,
			onNavigate,
			onStepClock,
		});

		window.dispatchEvent(new KeyboardEvent("keydown", { key: "k", metaKey: true, cancelable: true }));
		window.dispatchEvent(new KeyboardEvent("keydown", { key: "?", shiftKey: true, cancelable: true }));
		window.dispatchEvent(new KeyboardEvent("keydown", { key: "[", cancelable: true }));
		window.dispatchEvent(new KeyboardEvent("keydown", { key: "]", cancelable: true }));
		window.dispatchEvent(new KeyboardEvent("keydown", { key: "g", cancelable: true }));
		window.dispatchEvent(new KeyboardEvent("keydown", { key: "p", cancelable: true }));

		expect(onOpenCommandPalette).toHaveBeenCalledTimes(1);
		expect(onToggleCheatsheet).toHaveBeenCalledTimes(1);
		expect(onStepClock).toHaveBeenNthCalledWith(1, -1);
		expect(onStepClock).toHaveBeenNthCalledWith(2, 1);
		expect(onNavigate).toHaveBeenCalledWith("/portfolio");
		expect(onListKey).not.toHaveBeenCalled();

		detachShell();
		detachList();
	});

	it("does not hijack Space on buttons or Enter on links/buttons, and runs modal Escape before default Escape", () => {
		const onListKey = vi.fn();
		const onSplitEscape = vi.fn(() => true);
		const onModalEscape = vi.fn(() => true);

		const button = document.createElement("button");
		const link = document.createElement("a");
		link.href = "/instruments/1";
		document.body.append(button, link);

		const detachSplit = attachGlobalShortcuts({ onEscape: onSplitEscape, onListKey });
		const detachModal = attachGlobalShortcuts({ priority: "modal", onEscape: onModalEscape });

		const spaceEv = new KeyboardEvent("keydown", { key: " ", bubbles: true, cancelable: true });
		button.dispatchEvent(spaceEv);
		expect(spaceEv.defaultPrevented).toBe(false);
		expect(onListKey).not.toHaveBeenCalled();

		const enterLinkEv = new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true });
		link.dispatchEvent(enterLinkEv);
		expect(enterLinkEv.defaultPrevented).toBe(false);
		expect(onListKey).not.toHaveBeenCalled();

		// First Escape handled by modal priority only; split stays open.
		window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", cancelable: true }));
		expect(onModalEscape).toHaveBeenCalledTimes(1);
		expect(onSplitEscape).not.toHaveBeenCalled();

		detachModal();
		// Second Escape reaches split pane.
		window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", cancelable: true }));
		expect(onSplitEscape).toHaveBeenCalledTimes(1);

		detachSplit();
		button.remove();
		link.remove();
	});

	it("keeps every DOMAINS / subNav shortcut 1-to-1 aligned with CHORD_ROUTES", () => {
		const declared: Array<{ readonly shortcut: string; readonly path: string }> = [];
		for (const domain of DOMAINS) {
			if (domain.shortcut) declared.push({ shortcut: domain.shortcut, path: domain.path });
			for (const sub of domain.subNav) {
				if (sub.shortcut) declared.push({ shortcut: sub.shortcut, path: sub.path });
			}
		}
		expect(declared.length).toBe(Object.keys(CHORD_ROUTES).length);
		for (const { shortcut, path } of declared) {
			const match = /^G\s+([A-Z])$/u.exec(shortcut);
			expect(match, `Invalid shortcut format: ${shortcut}`).not.toBeNull();
			const secondKey = match![1]!.toLowerCase();
			expect(CHORD_ROUTES[secondKey]).toBe(path);
		}
	});

	it("triggers onToggleTheme on bare T outside inputs without breaking G+T navigation chord", () => {
		const onToggleTheme = vi.fn();
		const onNavigate = vi.fn();
		const input = document.createElement("input");
		document.body.appendChild(input);

		const detach = attachGlobalShortcuts({ onToggleTheme, onNavigate });

		// Bare 't' toggles theme
		window.dispatchEvent(new KeyboardEvent("keydown", { key: "t", cancelable: true }));
		expect(onToggleTheme).toHaveBeenCalledTimes(1);
		expect(onNavigate).not.toHaveBeenCalled();

		// Inside editable input, 't' is suppressed
		input.dispatchEvent(new KeyboardEvent("keydown", { key: "t", bubbles: true, cancelable: true }));
		expect(onToggleTheme).toHaveBeenCalledTimes(1);

		// G + T chord navigates to "/" and does NOT toggle theme
		window.dispatchEvent(new KeyboardEvent("keydown", { key: "g", cancelable: true }));
		window.dispatchEvent(new KeyboardEvent("keydown", { key: "t", cancelable: true }));
		expect(onNavigate).toHaveBeenCalledWith("/");
		expect(onToggleTheme).toHaveBeenCalledTimes(1);

		detach();
		input.remove();
	});

	it("unwinds Escape strictly in priority order: modal -> default -> fallback (trail)", () => {
		const order: string[] = [];
		let modalOpen = true;
		let splitOpen = true;
		let trailDepth = 1;

		const detachSplit = attachGlobalShortcuts({
			priority: "default",
			onEscape: () => {
				if (splitOpen) {
					splitOpen = false;
					order.push("split");
					return true;
				}
				return false;
			},
		});
		// Register fallback AFTER default to prove priority beats LIFO registration order.
		const detachFallback = attachGlobalShortcuts({
			priority: "fallback",
			onEscape: () => {
				if (trailDepth > 0) {
					trailDepth -= 1;
					order.push("trail");
					return true;
				}
				return false;
			},
		});
		const detachModal = attachGlobalShortcuts({
			priority: "modal",
			onEscape: () => {
				if (modalOpen) {
					modalOpen = false;
					order.push("modal");
					return true;
				}
				return false;
			},
		});

		window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", cancelable: true }));
		window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", cancelable: true }));
		window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", cancelable: true }));

		expect(order).toEqual(["modal", "split", "trail"]);

		detachModal();
		detachSplit();
		detachFallback();
	});

	it("suppresses onEscape and [ / ] while a Base UI popover is open", () => {
		const onEscape = vi.fn(() => true);
		const onStepClock = vi.fn();
		const detach = attachGlobalShortcuts({ onEscape, onStepClock });

		const popup = document.createElement("div");
		popup.setAttribute("data-slot", "popover-content");
		popup.setAttribute("data-open", "");
		document.body.appendChild(popup);

		try {
			window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", cancelable: true }));
			window.dispatchEvent(new KeyboardEvent("keydown", { key: "[", cancelable: true }));
			window.dispatchEvent(new KeyboardEvent("keydown", { key: "]", cancelable: true }));
			expect(onEscape).not.toHaveBeenCalled();
			expect(onStepClock).not.toHaveBeenCalled();

			popup.removeAttribute("data-open");
			window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", cancelable: true }));
			window.dispatchEvent(new KeyboardEvent("keydown", { key: "]", cancelable: true }));
			expect(onEscape).toHaveBeenCalledTimes(1);
			expect(onStepClock).toHaveBeenCalledWith(1);
		} finally {
			popup.remove();
			detach();
		}
	});
});
