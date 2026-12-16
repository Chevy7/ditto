import { create } from "zustand";

export interface TrailFrame {
	readonly route: string;
	readonly search?: Readonly<Record<string, unknown>> | undefined;
	readonly label: string;
	readonly scrollTopByPane: Readonly<Record<string, number>>;
	readonly selectionKey?: string | undefined;
	readonly focusSelector?: string | undefined;
}

export interface PushTrailFrameInput {
	readonly route: string;
	readonly search?: Readonly<Record<string, unknown>> | undefined;
	readonly label: string;
	readonly scrollTopByPane?: Readonly<Record<string, number>> | undefined;
	readonly selectionKey?: string | undefined;
	readonly focusSelector?: string | undefined;
}

const MAX_TRAIL_DEPTH = 24;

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
				}
			}
		} catch {
			// Ignore malformed selection key.
		}
	}
}

interface NavigationTrailState {
	readonly frames: readonly TrailFrame[];
	readonly pendingRestore: TrailFrame | null;
	readonly pushFrame: (input: PushTrailFrameInput) => void;
	readonly popFrame: () => TrailFrame | null;
	readonly consumePendingRestore: () => TrailFrame | null;
	readonly clearTrail: () => void;
}

export const useNavigationTrailStore = create<NavigationTrailState>((set, get) => ({
	frames: [],
	pendingRestore: null,

	pushFrame: (input) => {
		const frame: TrailFrame = {
			route: input.route,
			...(input.search !== undefined ? { search: input.search } : {}),
			label: input.label,
			scrollTopByPane: input.scrollTopByPane ?? captureScrollTopByPane(),
			...(input.selectionKey !== undefined ? { selectionKey: input.selectionKey } : {}),
			...(input.focusSelector !== undefined ? { focusSelector: input.focusSelector } : {}),
		};
		set((state) => {
			const next = [...state.frames, frame];
			return {
				frames: next.length > MAX_TRAIL_DEPTH ? next.slice(next.length - MAX_TRAIL_DEPTH) : next,
			};
		});
	},

	popFrame: () => {
		const { frames } = get();
		if (frames.length === 0) return null;
		const top = frames[frames.length - 1] ?? null;
		set({
			frames: frames.slice(0, -1),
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

	clearTrail: () => {
		set({ frames: [], pendingRestore: null });
	},
}));
