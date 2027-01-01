/**
 * Global terminal keyboard shortcut registry.
 *
 * - Uses a single shared per-target dispatcher so multiple mounted listeners
 *   (e.g. AppShell + WatchlistPage + LinkedQuickChartSplit) never hijack or
 *   shadow each other regardless of React effect re-registration order.
 * - Suppresses bare single-key and G+X chords while focus is inside an editable control
 *   (`input`, `textarea`, `select`, `contentEditable`, `textbox`, `combobox`).
 * - Leaves `Space` on buttons/controls and `Enter` on links/buttons to native/router activation.
 * - Always allows `⌘K`/`Ctrl+K`, `⌘Enter`/`Ctrl+Enter`, and layered `Escape` (modal priority first, then LIFO).
 * - Tracks `G` + second-key chords within an 800ms timeout window globally per target.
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
			{ keys: ["⌘K", "Ctrl+K"], label: "打开无损覆盖式命令面板（支持 > 执行动作）", scope: "全局" },
			{ keys: ["T"], label: "瞬切冰川银雾 / 纯炭主题", scope: "全局" },
			{ keys: ["?"], label: "打开/关闭快捷键速查", scope: "全局" },
			{ keys: ["Esc"], label: "逐层退出浮层、侧栏或沿返回栈退回上一视图", scope: "全局" },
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
			{ keys: ["["], label: "QueryClock 退后一个交易日（回放时退后一根 K 线）", scope: "时点与操作" },
			{ keys: ["]"], label: "QueryClock 前进一个交易日（回放时推进一根 K 线）", scope: "时点与操作" },
			{ keys: ["⌘Enter", "Ctrl+Enter"], label: "确认当前命令或表单操作", scope: "时点与操作" },
		],
	},
];

interface TargetElementLike {
	readonly tagName?: string;
	readonly isContentEditable?: boolean;
	readonly getAttribute?: (name: string) => string | null;
}

function asTargetElement(target: EventTarget | null): TargetElementLike | null {
	if (!target || typeof target !== "object") return null;
	return target as TargetElementLike;
}

// Native auto popovers and open Base UI floating surfaces consume Escape before chart pins and route history.
export function nativePopoverOwnsEscape(): boolean {
	if (typeof document === "undefined") return false;
	if (
		typeof HTMLElement !== "undefined" &&
		typeof HTMLElement.prototype.showPopover === "function" &&
		document.querySelector('[popover="auto"]:popover-open') !== null
	) {
		return true;
	}
	return (
		document.querySelector(
			'[data-slot="popover-content"][data-open], [data-slot="menu-content"][data-open], [data-slot="dialog-content"][data-open]',
		) !== null
	);
}

export function isEditableTarget(target: EventTarget | null): boolean {
	const el = asTargetElement(target);
	if (!el) return false;
	const tag = el.tagName?.toUpperCase();
	if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return true;
	if (el.isContentEditable) return true;
	const role = el.getAttribute?.("role");
	return role === "textbox" || role === "combobox";
}

function isSpaceNativeControlTarget(target: EventTarget | null): boolean {
	const el = asTargetElement(target);
	if (!el) return false;
	const tag = el.tagName?.toUpperCase();
	if (tag === "BUTTON" || tag === "SUMMARY") return true;
	const role = el.getAttribute?.("role");
	return (
		role === "button" ||
		role === "checkbox" ||
		role === "switch" ||
		role === "tab" ||
		role === "menuitem" ||
		role === "option" ||
		role === "radio" ||
		role === "slider"
	);
}

function isEnterNativeControlTarget(target: EventTarget | null): boolean {
	const el = asTargetElement(target);
	if (!el) return false;
	const tag = el.tagName?.toUpperCase();
	if (tag === "BUTTON" || tag === "A" || tag === "SUMMARY") return true;
	const role = el.getAttribute?.("role");
	return role === "button" || role === "link" || role === "menuitem" || role === "tab" || role === "option";
}

export interface GlobalShortcutHandlers {
	readonly priority?: "modal" | "default" | "fallback";
	readonly onOpenCommandPalette?: () => void;
	readonly onToggleCheatsheet?: () => void;
	readonly onToggleTheme?: () => void;
	readonly onEscape?: () => boolean | undefined;
	readonly onNavigate?: (path: string) => void;
	readonly onStepClock?: (delta: -1 | 1) => void;
	readonly onConfirm?: () => void;
	readonly onListKey?: (key: "j" | "k" | "space" | "enter" | "w" | "p") => void;
	readonly onChordChange?: (prefix: "g" | null) => void;
}

export interface ShortcutRegistryOptions {
	readonly chordWindowMs?: number;
	readonly target?: EventTarget;
}

interface SubscriberEntry {
	readonly handlers: GlobalShortcutHandlers;
	readonly chordWindowMs: number;
}

interface TargetDispatcher {
	readonly subscribers: SubscriberEntry[];
	pendingPrefix: "g" | null;
	chordTimer: ReturnType<typeof setTimeout> | null;
	readonly listener: (rawEvent: Event) => void;
}

const dispatchers = new WeakMap<EventTarget, TargetDispatcher>();

function findLatestHandler<K extends keyof GlobalShortcutHandlers>(
	subscribers: readonly SubscriberEntry[],
	key: K,
): NonNullable<GlobalShortcutHandlers[K]> | undefined {
	for (let i = subscribers.length - 1; i >= 0; i--) {
		const candidate = subscribers[i]?.handlers[key];
		if (candidate) {
			return candidate as NonNullable<GlobalShortcutHandlers[K]>;
		}
	}
	return undefined;
}

function getOrCreateDispatcher(target: EventTarget): TargetDispatcher {
	const existing = dispatchers.get(target);
	if (existing) return existing;

	const state: TargetDispatcher = {
		subscribers: [],
		pendingPrefix: null,
		chordTimer: null,
		listener: () => {},
	};

	const notifyChordChange = (prefix: "g" | null) => {
		for (const sub of state.subscribers) {
			sub.handlers.onChordChange?.(prefix);
		}
	};

	const clearChord = () => {
		const hadPrefix = state.pendingPrefix !== null;
		state.pendingPrefix = null;
		if (state.chordTimer !== null) {
			clearTimeout(state.chordTimer);
			state.chordTimer = null;
		}
		if (hadPrefix) {
			notifyChordChange(null);
		}
	};

	const onKeyDown = (rawEvent: Event) => {
		const event = rawEvent as KeyboardEvent;
		if (event.defaultPrevented) return;
		// Chinese/CJK IME composition owns Escape, Enter, and navigation keys.
		if (event.isComposing || event.keyCode === 229) return;
		const key = event.key;
		const lower = key.toLowerCase();
		const hasCommandMod = event.metaKey || event.ctrlKey;

		// Modifier-safe commands that remain active inside editable inputs.
		if (hasCommandMod && !event.altKey && lower === "k") {
			const openCommand = findLatestHandler(state.subscribers, "onOpenCommandPalette");
			if (openCommand) {
				event.preventDefault();
				clearChord();
				openCommand();
			}
			return;
		}

		if (hasCommandMod && !event.altKey && key === "Enter") {
			const confirm = findLatestHandler(state.subscribers, "onConfirm");
			if (confirm) {
				event.preventDefault();
				clearChord();
				confirm();
			}
			return;
		}

		if (key === "Escape") {
			// One physical press is one unwind step: auto-repeat must not pop several layers.
			if (event.repeat) return;
			clearChord();
			if (nativePopoverOwnsEscape()) return;
			// Strict layered unwind: 1) modal (CommandPalette / topbar popovers) -> 2) default (local drawers/splits) -> 3) fallback (trail.pop).
			const reversed = [...state.subscribers].reverse();
			const ordered = [
				...reversed.filter((s) => s.handlers.priority === "modal"),
				...reversed.filter((s) => s.handlers.priority !== "modal" && s.handlers.priority !== "fallback"),
				...reversed.filter((s) => s.handlers.priority === "fallback"),
			];
			for (const sub of ordered) {
				if (sub.handlers.onEscape?.()) {
					event.preventDefault();
					return;
				}
			}
			return;
		}

		// Suppress bare keys and chords while typing in inputs or holding modifiers.
		if (hasCommandMod || event.altKey || isEditableTarget(event.target)) {
			clearChord();
			return;
		}

		const navigate = findLatestHandler(state.subscribers, "onNavigate");

		// Resolve second key of G+<target> chord globally before any single-key list handler.
		if (state.pendingPrefix === "g") {
			clearChord();
			const route = CHORD_ROUTES[lower];
			if (route && navigate) {
				event.preventDefault();
				navigate(route);
				return;
			}
		}

		if (lower === "g" && !event.shiftKey && navigate) {
			state.pendingPrefix = "g";
			notifyChordChange("g");
			if (state.chordTimer !== null) clearTimeout(state.chordTimer);
			const windowMs = state.subscribers.findLast((s) => Boolean(s.handlers.onNavigate))?.chordWindowMs ?? 800;
			state.chordTimer = setTimeout(clearChord, windowMs);
			return;
		}

		if (lower === "t" && !event.shiftKey) {
			const toggleTheme = findLatestHandler(state.subscribers, "onToggleTheme");
			if (toggleTheme) {
				event.preventDefault();
				toggleTheme();
			}
			return;
		}

		if (key === "?") {
			const toggleCheatsheet = findLatestHandler(state.subscribers, "onToggleCheatsheet");
			if (toggleCheatsheet) {
				event.preventDefault();
				toggleCheatsheet();
			}
			return;
		}

		if (key === "[" || key === "]") {
			if (
				nativePopoverOwnsEscape() ||
				(event.target instanceof Element && event.target.closest('[role="dialog"],[role="alertdialog"],dialog[open]'))
			)
				return;
			const stepClock = findLatestHandler(state.subscribers, "onStepClock");
			if (stepClock) {
				event.preventDefault();
				stepClock(key === "[" ? -1 : 1);
			}
			return;
		}

		const onListKey = findLatestHandler(state.subscribers, "onListKey");
		if (!onListKey) return;

		if (lower === "j" && !event.shiftKey) {
			event.preventDefault();
			onListKey("j");
		} else if (lower === "k" && !event.shiftKey) {
			event.preventDefault();
			onListKey("k");
		} else if (key === " " || key === "Spacebar") {
			if (isSpaceNativeControlTarget(event.target)) return;
			event.preventDefault();
			onListKey("space");
		} else if (key === "Enter") {
			if (isEnterNativeControlTarget(event.target)) return;
			event.preventDefault();
			onListKey("enter");
		} else if (lower === "w" && !event.shiftKey) {
			event.preventDefault();
			onListKey("w");
		} else if (lower === "p" && !event.shiftKey) {
			event.preventDefault();
			onListKey("p");
		}
	};

	const dispatcher: TargetDispatcher = {
		subscribers: state.subscribers,
		get pendingPrefix() {
			return state.pendingPrefix;
		},
		set pendingPrefix(value) {
			state.pendingPrefix = value;
		},
		get chordTimer() {
			return state.chordTimer;
		},
		set chordTimer(value) {
			state.chordTimer = value;
		},
		listener: onKeyDown,
	};

	target.addEventListener("keydown", onKeyDown);
	dispatchers.set(target, dispatcher);
	return dispatcher;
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
	const dispatcher = getOrCreateDispatcher(target);
	const entry: SubscriberEntry = { handlers, chordWindowMs };
	dispatcher.subscribers.push(entry);

	return () => {
		const idx = dispatcher.subscribers.indexOf(entry);
		if (idx >= 0) {
			dispatcher.subscribers.splice(idx, 1);
		}
		if (dispatcher.subscribers.length === 0) {
			if (dispatcher.chordTimer !== null) {
				clearTimeout(dispatcher.chordTimer);
				dispatcher.chordTimer = null;
			}
			dispatcher.pendingPrefix = null;
			target.removeEventListener("keydown", dispatcher.listener);
			dispatchers.delete(target);
		}
	};
}
