/**
 * Global terminal keyboard shortcut registry.
 *
 * - Suppresses bare single-key and G+X chords while focus is inside an editable control
 *   (`input`, `textarea`, `select`, `contentEditable`, `textbox`, `combobox`).
 * - Always allows `⌘K`/`Ctrl+K`, `⌘Enter`/`Ctrl+Enter`, and `Escape`.
 * - Tracks `G` + second-key chords within an 800ms timeout window.
 */

export interface ShortcutEntry {
	readonly keys: readonly string[];
	readonly label: string;
	readonly scope: "全局" | "导航" | "列表与行情" | "时点与操作";
}

export interface ShortcutGroup {
	readonly title: ShortcutEntry["scope"];
	readonly items: readonly ShortcutEntry[];
}

export const CHORD_ROUTES: Readonly<Record<string, string>> = {
	t: "/",
	m: "/markets",
	f: "/research/factors",
	s: "/research/strategies",
	b: "/research/backtests",
	p: "/portfolio",
	r: "/system",
};

export const SHORTCUT_GROUPS: readonly ShortcutGroup[] = [
	{
		title: "全局",
		items: [
			{ keys: ["⌘K", "Ctrl+K"], label: "打开命令面板（支持 > 执行动作）", scope: "全局" },
			{ keys: ["?"], label: "打开/关闭快捷键速查", scope: "全局" },
			{ keys: ["Esc"], label: "关闭浮层或收起侧栏并还焦", scope: "全局" },
		],
	},
	{
		title: "导航",
		items: [
			{ keys: ["G", "T"], label: "前往 今日驾驶舱", scope: "导航" },
			{ keys: ["G", "M"], label: "前往 市场全景", scope: "导航" },
			{ keys: ["G", "F"], label: "前往 研究 · 因子", scope: "导航" },
			{ keys: ["G", "S"], label: "前往 研究 · 策略", scope: "导航" },
			{ keys: ["G", "B"], label: "前往 研究 · 回测", scope: "导航" },
			{ keys: ["G", "P"], label: "前往 组合工作台", scope: "导航" },
			{ keys: ["G", "R"], label: "前往 系统与数据健康", scope: "导航" },
		],
	},
	{
		title: "列表与行情",
		items: [
			{ keys: ["J", "K"], label: "列表光标下移 / 上移", scope: "列表与行情" },
			{ keys: ["Space"], label: "开关右侧联动 K 线快查分屏", scope: "列表与行情" },
			{ keys: ["Enter"], label: "展开标的详情或钉住当前交易日", scope: "列表与行情" },
			{ keys: ["W"], label: "加入/移出自选列表", scope: "列表与行情" },
			{ keys: ["P"], label: "切换自选日期对齐模式 / 快速记录", scope: "列表与行情" },
		],
	},
	{
		title: "时点与操作",
		items: [
			{ keys: ["["], label: "QueryClock 退后一个交易日", scope: "时点与操作" },
			{ keys: ["]"], label: "QueryClock 前进一个交易日", scope: "时点与操作" },
			{ keys: ["⌘Enter", "Ctrl+Enter"], label: "确认当前命令或表单操作", scope: "时点与操作" },
		],
	},
];

export function isEditableTarget(target: EventTarget | null): boolean {
	if (!target || typeof target !== "object") return false;
	const el = target as {
		readonly tagName?: string;
		readonly isContentEditable?: boolean;
		readonly getAttribute?: (name: string) => string | null;
	};
	const tag = el.tagName?.toUpperCase();
	if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return true;
	if (el.isContentEditable) return true;
	const role = el.getAttribute?.("role");
	return role === "textbox" || role === "combobox";
}

export interface GlobalShortcutHandlers {
	readonly onOpenCommandPalette?: () => void;
	readonly onToggleCheatsheet?: () => void;
	readonly onEscape?: () => boolean | undefined;
	readonly onNavigate?: (path: string) => void;
	readonly onStepClock?: (delta: -1 | 1) => void;
	readonly onConfirm?: () => void;
	readonly onListKey?: (key: "j" | "k" | "space" | "enter" | "w" | "p") => void;
}

export interface ShortcutRegistryOptions {
	readonly chordWindowMs?: number;
	readonly target?: EventTarget;
}

/**
 * Attach global keyboard listener returning a cleanup function.
 */
export function attachGlobalShortcuts(
	handlers: GlobalShortcutHandlers,
	options: ShortcutRegistryOptions = {},
): () => void {
	const chordWindowMs = options.chordWindowMs ?? 800;
	const target = options.target ?? window;
	let pendingPrefix: "g" | null = null;
	let chordTimer: ReturnType<typeof setTimeout> | null = null;

	const clearChord = () => {
		pendingPrefix = null;
		if (chordTimer !== null) {
			clearTimeout(chordTimer);
			chordTimer = null;
		}
	};

	const onKeyDown = (rawEvent: Event) => {
		const event = rawEvent as KeyboardEvent;
		if (event.defaultPrevented) return;
		const key = event.key;
		const lower = key.toLowerCase();
		const hasCommandMod = event.metaKey || event.ctrlKey;

		// Modifier-safe commands that remain active inside editable inputs.
		if (hasCommandMod && !event.altKey && lower === "k") {
			event.preventDefault();
			clearChord();
			handlers.onOpenCommandPalette?.();
			return;
		}

		if (hasCommandMod && !event.altKey && key === "Enter") {
			if (handlers.onConfirm) {
				event.preventDefault();
				clearChord();
				handlers.onConfirm();
			}
			return;
		}

		if (key === "Escape") {
			clearChord();
			const handled = handlers.onEscape?.();
			if (handled) {
				event.preventDefault();
			}
			return;
		}

		// Suppress bare keys and chords while typing in inputs or holding modifiers.
		if (hasCommandMod || event.altKey || isEditableTarget(event.target)) {
			clearChord();
			return;
		}

		// Resolve second key of G+<target> chord.
		if (pendingPrefix === "g") {
			clearChord();
			const route = CHORD_ROUTES[lower];
			if (route && handlers.onNavigate) {
				event.preventDefault();
				handlers.onNavigate(route);
				return;
			}
		}

		if (lower === "g" && !event.shiftKey) {
			pendingPrefix = "g";
			if (chordTimer !== null) clearTimeout(chordTimer);
			chordTimer = setTimeout(clearChord, chordWindowMs);
			return;
		}

		if (key === "?") {
			event.preventDefault();
			handlers.onToggleCheatsheet?.();
			return;
		}

		if (key === "[") {
			event.preventDefault();
			handlers.onStepClock?.(-1);
			return;
		}

		if (key === "]") {
			event.preventDefault();
			handlers.onStepClock?.(1);
			return;
		}

		if (!handlers.onListKey) return;

		if (lower === "j" && !event.shiftKey) {
			event.preventDefault();
			handlers.onListKey("j");
		} else if (lower === "k" && !event.shiftKey) {
			event.preventDefault();
			handlers.onListKey("k");
		} else if (key === " " || key === "Spacebar") {
			event.preventDefault();
			handlers.onListKey("space");
		} else if (key === "Enter") {
			handlers.onListKey("enter");
		} else if (lower === "w" && !event.shiftKey) {
			event.preventDefault();
			handlers.onListKey("w");
		} else if (lower === "p" && !event.shiftKey) {
			event.preventDefault();
			handlers.onListKey("p");
		}
	};

	target.addEventListener("keydown", onKeyDown);
	return () => {
		clearChord();
		target.removeEventListener("keydown", onKeyDown);
	};
}
