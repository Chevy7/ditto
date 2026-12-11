import { afterEach, describe, expect, it, vi } from "vitest";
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
});
