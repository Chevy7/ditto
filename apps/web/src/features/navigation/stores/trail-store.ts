import type { HistoryLocation } from "@tanstack/react-router";
import { create } from "zustand";

export interface TrailClockSnapshot {
	readonly mode: "live" | "historical";
	readonly asOfDate: string | null;
	readonly phase: "PRE_OPEN" | "POST_CLOSE";
}

export interface TrailFrame {
	readonly route: string;
	readonly destination?: string | undefined;
	readonly historyIndex?: number | undefined;
	readonly search?: Readonly<Record<string, unknown>> | undefined;
	readonly label: string;
	readonly scrollTopByPane: Readonly<Record<string, number>>;
	readonly selectionKey?: string | undefined;
	readonly focusSelector?: string | undefined;
	readonly groupKey?: string | undefined;
	readonly clockSnapshot?: TrailClockSnapshot | undefined;
	readonly accountId?: string | undefined;
	readonly planId?: string | undefined;
	readonly planVersion?: number | undefined;
}

export interface PushTrailFrameInput {
	readonly destination?: string | undefined;
	readonly route: string;
	readonly search?: Readonly<Record<string, unknown>> | undefined;
	readonly label: string;
	readonly scrollTopByPane?: Readonly<Record<string, number>> | undefined;
	readonly selectionKey?: string | undefined;
	readonly focusSelector?: string | undefined;
	readonly groupKey?: string | undefined;
	readonly clockSnapshot?: TrailClockSnapshot | undefined;
	readonly accountId?: string | undefined;
	readonly planId?: string | undefined;
	readonly planVersion?: number | undefined;
}

const MAX_TRAIL_DEPTH = 24;
const TRAIL_STORAGE_KEY = "ditto.nav-trail.v1";

function loadPersistedFrames(): readonly TrailFrame[] {
	if (typeof window === "undefined") return [];
	try {
		const raw = window.sessionStorage.getItem(TRAIL_STORAGE_KEY);
		if (!raw) return [];
		const parsed = JSON.parse(raw) as unknown;
		if (!Array.isArray(parsed)) return [];
		return parsed
			.filter(
				(item): item is TrailFrame =>
					typeof item === "object" &&
					item !== null &&
					typeof (item as TrailFrame).route === "string" &&
					typeof (item as TrailFrame).label === "string",
			)
			.slice(-MAX_TRAIL_DEPTH);
	} catch {
		return [];
	}
}

function savePersistedFrames(frames: readonly TrailFrame[]): void {
	if (typeof window === "undefined") return;
	try {
		window.sessionStorage.setItem(TRAIL_STORAGE_KEY, JSON.stringify(frames));
	} catch {
		// Ignore quota/privacy errors; callers may display unprotected-draft notice.
	}
}

export function captureScrollTopByPane(root?: ParentNode | null): Record<string, number> {
	if (typeof document === "undefined") return {};
	const scope = root ?? document.querySelector("main") ?? document;
	const scrollTopByPane: Record<string, number> = {};
	if (scope instanceof HTMLElement) {
		const selfKey = scope.getAttribute("data-scroll-pane");
		if (selfKey) {
			scrollTopByPane[selfKey] = scope.scrollTop;
		}
	}
	const panes = scope.querySelectorAll<HTMLElement>("[data-scroll-pane]");
	for (const pane of panes) {
		const key = pane.getAttribute("data-scroll-pane");
		if (key) {
			scrollTopByPane[key] = pane.scrollTop;
		}
	}
	if (Object.keys(scrollTopByPane).length === 0 && scope instanceof HTMLElement) {
		scrollTopByPane["main"] = scope.scrollTop;
	}
	return scrollTopByPane;
}

export function restoreTrailFrameDom(frame: TrailFrame, root?: ParentNode | null): void {
	if (typeof document === "undefined") return;
	const scope = root ?? document.querySelector("main") ?? document;
	for (const [key, scrollTop] of Object.entries(frame.scrollTopByPane)) {
		if (scope instanceof HTMLElement && scope.getAttribute("data-scroll-pane") === key) {
			scope.scrollTop = scrollTop;
			continue;
		}
		const pane = scope.querySelector<HTMLElement>(`[data-scroll-pane="${CSS.escape(key)}"]`);
		if (pane) {
			pane.scrollTop = scrollTop;
			continue;
		}
		if (key === "main" && scope instanceof HTMLElement) {
			scope.scrollTop = scrollTop;
		}
	}
	let focused = false;
	if (frame.focusSelector) {
		try {
			const target =
				scope.querySelector<HTMLElement>(frame.focusSelector) ??
				document.querySelector<HTMLElement>(frame.focusSelector);
			if (target?.isConnected) {
				target.focus({ preventScroll: true });
				focused = true;
			}
		} catch {
			// Ignore malformed selector from stale route state.
		}
	}
	if (frame.selectionKey) {
		try {
			const escaped = CSS.escape(frame.selectionKey);
			const selectionTarget =
				scope.querySelector<HTMLElement>(`[data-trail-selection-key="${escaped}"]`) ??
				scope.querySelector<HTMLElement>(`[data-row-key="${escaped}"]`) ??
				document.querySelector<HTMLElement>(`[data-trail-selection-key="${escaped}"]`) ??
				document.querySelector<HTMLElement>(`[data-row-key="${escaped}"]`);
			if (selectionTarget?.isConnected) {
				if (typeof selectionTarget.scrollIntoView === "function") {
					selectionTarget.scrollIntoView({ block: "nearest" });
				}
				if (!focused) {
					selectionTarget.focus({ preventScroll: true });
					focused = true;
				}
				useNavigationTrailStore.getState().setRestoreNotice(null);
			} else if (!focused) {
				useNavigationTrailStore
					.getState()
					.setRestoreNotice(`原查看行（${frame.selectionKey}）当前未在列表中显示（可能已筛选、虚拟化或被移除）。`);
			}
		} catch {
			// Ignore malformed selection key.
		}
	}
	if (!focused && frame.groupKey) {
		try {
			const g = CSS.escape(frame.groupKey);
			const groupFallback =
				scope.querySelector<HTMLElement>(`[data-trail-group="${g}"] [data-trail-selection-key]`) ??
				scope.querySelector<HTMLElement>(`[data-trail-group-header="${g}"]`);
			if (groupFallback?.isConnected) {
				groupFallback.focus({ preventScroll: true });
			}
		} catch {
			// Ignore malformed group key.
		}
	}
}

interface NavigationTrailState {
	readonly frames: readonly TrailFrame[];
	readonly forwardFrames: readonly { origin: string; destination: string; frame: TrailFrame }[];
	readonly pendingRestore: TrailFrame | null;
	readonly lastRestoreNotice: string | null;
	readonly pushFrame: (input: PushTrailFrameInput) => void;
	readonly popFrame: () => TrailFrame | null;
	readonly consumePendingRestore: () => TrailFrame | null;
	readonly setRestoreNotice: (notice: string | null) => void;
	readonly clearTrail: () => void;
}

export const useNavigationTrailStore = create<NavigationTrailState>((set, get) => ({
	frames: loadPersistedFrames(),
	forwardFrames: [],
	pendingRestore: null,
	lastRestoreNotice: null,

	pushFrame: (input) => {
		const frame: TrailFrame = {
			route: input.route,
			...(input.destination ? { destination: input.destination, historyIndex: historyIndex() } : {}),
			...(input.search !== undefined ? { search: input.search } : {}),
			label: input.label,
			scrollTopByPane: input.scrollTopByPane ?? captureScrollTopByPane(),
			...(input.selectionKey !== undefined ? { selectionKey: input.selectionKey } : {}),
			...(input.focusSelector !== undefined ? { focusSelector: input.focusSelector } : {}),
			...(input.groupKey !== undefined ? { groupKey: input.groupKey } : {}),
			...(input.clockSnapshot !== undefined ? { clockSnapshot: input.clockSnapshot } : {}),
			...(input.accountId !== undefined ? { accountId: input.accountId } : {}),
			...(input.planId !== undefined ? { planId: input.planId } : {}),
			...(input.planVersion !== undefined ? { planVersion: input.planVersion } : {}),
		};
		set((state) => {
			const next = [...state.frames, frame];
			const trimmed = next.length > MAX_TRAIL_DEPTH ? next.slice(next.length - MAX_TRAIL_DEPTH) : next;
			savePersistedFrames(trimmed);
			return { frames: trimmed, forwardFrames: [], lastRestoreNotice: null };
		});
	},

	popFrame: () => {
		const { frames } = get();
		if (frames.length === 0) return null;
		const top = frames[frames.length - 1] ?? null;
		const next = frames.slice(0, -1);
		savePersistedFrames(next);
		set({
			frames: next,
			pendingRestore: top,
		});
		return top;
	},

	consumePendingRestore: () => {
		const pending = get().pendingRestore;
		if (pending !== null) {
			set({ pendingRestore: null });
		}
		return pending;
	},

	setRestoreNotice: (notice) => {
		set({ lastRestoreNotice: notice });
	},

	clearTrail: () => {
		savePersistedFrames([]);
		set({ frames: [], forwardFrames: [], pendingRestore: null, lastRestoreNotice: null });
	},
}));

function historyIndex(): number | undefined {
	const state: unknown = window.history.state;
	return typeof state === "object" && state !== null && "__TSR_index" in state && typeof state.__TSR_index === "number"
		? state.__TSR_index
		: undefined;
}
/** Only rewind a known single in-tab transition. Pop the frame on popstate, once. */
export function returnThroughHistory(origin?: string) {
	const frame = useNavigationTrailStore.getState().frames.at(-1);
	if (
		!frame?.destination ||
		(origin && origin !== frame.route) ||
		frame.destination !== window.location.pathname ||
		frame.historyIndex === undefined ||
		frame.historyIndex + 1 !== historyIndex()
	)
		return false;
	window.history.back();
	return true;
}

type TrailLocation = Pick<HistoryLocation, "pathname" | "state">;

export function consumeHistoryReturn(previous: TrailLocation, current: TrailLocation) {
	const state = useNavigationTrailStore.getState();
	const frame = state.frames.at(-1);
	const { __TSR_index: index, __TSR_key: key } = current.state;
	const previousKey = previous.state.__TSR_key;
	if (frame?.destination && frame.route === current.pathname && frame.historyIndex === index) {
		state.popFrame();
		// Forward does not click the original link. Keep only this tab's exact pair of entries.
		if (previous.pathname === frame.destination && previous.state.__TSR_index === index + 1 && previousKey && key) {
			useNavigationTrailStore.setState({
				forwardFrames: [...state.forwardFrames, { origin: key, destination: previousKey, frame }].slice(
					-MAX_TRAIL_DEPTH,
				),
			});
		}
		return;
	}
	const next = state.forwardFrames.at(-1);
	if (
		next &&
		next.origin === previousKey &&
		next.destination === key &&
		next.frame.route === previous.pathname &&
		next.frame.destination === current.pathname &&
		next.frame.historyIndex === index - 1 &&
		previous.state.__TSR_index === index - 1
	) {
		const frames = [...state.frames, next.frame].slice(-MAX_TRAIL_DEPTH);
		savePersistedFrames(frames);
		useNavigationTrailStore.setState({ frames, forwardFrames: state.forwardFrames.slice(0, -1), pendingRestore: null });
	}
}
