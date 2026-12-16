import { create } from "zustand";

export interface BlindReplayCanvasState {
	readonly active: boolean;
	readonly setActive: (active: boolean) => void;
	readonly reset: () => void;
}

/**
 * Full-canvas anti-peeking shell mode store for Blind Replay Training Camp (US 25):
 * When `active === true`, WorkspaceShell hides global rail/topbar/QueryClock/bell/status bar
 * and AppShell suspends global `[`/`]` QueryClock stepping so `[`/`]` step 5m replay bars exclusively.
 */
export const useBlindReplayCanvasStore = create<BlindReplayCanvasState>()((set) => ({
	active: false,
	setActive: (active) => set({ active }),
	reset: () => set({ active: false }),
}));
