import { type RouterHistory, useLocation, useNavigate, useRouter } from "@tanstack/react-router";
import type { ReactNode } from "react";
import { lazy, Suspense, useCallback, useEffect, useState } from "react";
import {
	consumeHistoryReturn,
	restoreTrailFrameDom,
	returnThroughHistory,
	useNavigationTrailStore,
} from "@/features/navigation";
import { useBlindReplayCanvasStore, useQueryClockStore, useUIPreferences, WorkspaceShell } from "@/features/shell";
import { attachGlobalShortcuts } from "@/lib/keyboard-registry";
import { QueryClockPillWorkflow, QueryClockTimeTravelBanner } from "./query-clock-pill-workflow";
import { SystemAlertCapsule } from "./system-alert-capsule";

const LazyCommandPaletteWorkflow = lazy(() =>
	import("./command-palette-workflow").then((module) => ({ default: module.CommandPaletteWorkflow })),
);
const LazyShortcutCheatsheetDialog = lazy(() =>
	import("@/components/shell").then((module) => ({ default: module.ShortcutCheatsheetDialog })),
);

interface AppShellProps {
	readonly children: ReactNode;
}

export function AppShell({ children }: AppShellProps) {
	const navigate = useNavigate();
	const history: RouterHistory = useRouter().history;
	const { pathname } = useLocation();
	const stepTradingDay = useQueryClockStore((state) => state.stepTradingDay);
	const toggleTheme = useUIPreferences((state) => state.toggleTheme);
	const pendingRestore = useNavigationTrailStore((state) => state.pendingRestore);
	const [isCommandOpen, setIsCommandOpen] = useState(false);
	const [hasOpenedCommand, setHasOpenedCommand] = useState(false);
	const [isCheatsheetOpen, setIsCheatsheetOpen] = useState(false);
	const [hasOpenedCheatsheet, setHasOpenedCheatsheet] = useState(false);
	const [isClockPopoverOpen, setIsClockPopoverOpen] = useState(false);
	const [actionFeedback, setActionFeedback] = useState<string | null>(null);
	const [pendingChord, setPendingChord] = useState<"g" | null>(null);

	const openCommand = useCallback(() => {
		setHasOpenedCommand(true);
		setIsCheatsheetOpen(false);
		setIsClockPopoverOpen(false);
		setIsCommandOpen(true);
	}, []);

	const toggleCommand = useCallback(() => {
		setHasOpenedCommand(true);
		setIsCheatsheetOpen(false);
		setIsClockPopoverOpen(false);
		setIsCommandOpen((prev) => !prev);
	}, []);

	const toggleCheatsheet = useCallback(() => {
		setHasOpenedCheatsheet(true);
		setIsCommandOpen(false);
		setIsClockPopoverOpen(false);
		setIsCheatsheetOpen((prev) => !prev);
	}, []);

	const handleFeedback = useCallback((message: string) => {
		setActionFeedback(message);
	}, []);

	useEffect(() => {
		// Both live history getters can already point to the destination during popstate.
		let previous = history.location;
		return history.subscribe(({ action, location }) => {
			const from = previous;
			previous = location;
			if (action.type !== "PUSH" && action.type !== "REPLACE") consumeHistoryReturn(from, location);
		});
	}, [history]);

	const popTrail = useCallback(() => {
		const trail = useNavigationTrailStore.getState();
		// A dated frame belongs only to the immediately following history entry.
		if (trail.frames.at(-1)?.destination) return returnThroughHistory();
		const frame = trail.popFrame();
		if (!frame) return false;
		if (frame.search) {
			void navigate({ to: frame.route, search: frame.search });
		} else {
			void navigate({ to: frame.route });
		}
		return true;
	}, [navigate]);

	useEffect(() => {
		if (!pendingRestore || pendingRestore.route !== pathname) return;
		const frame = pendingRestore;
		// Data-driven panes mount after their account and plan requests resolve.
		let observer: MutationObserver | undefined;
		let raf = 0;
		function cancelRestore() {
			finish(false);
		}
		function cleanup() {
			observer?.disconnect();
			cancelAnimationFrame(raf);
			window.clearTimeout(timeout);
			document.removeEventListener("focusin", cancelRestore, true);
		}
		function finish(restore: boolean) {
			cleanup();
			if (useNavigationTrailStore.getState().pendingRestore !== frame) return;
			if (restore) restoreTrailFrameDom(frame);
			useNavigationTrailStore.getState().consumePendingRestore();
		}
		function check() {
			if (frame.destination && frame.focusSelector) {
				try {
					const el = document.querySelector<HTMLElement>(frame.focusSelector);
					if (!el || el.closest("[hidden],[inert]")) return;
				} catch {
					finish(false);
					return;
				}
			}
			finish(true);
		}
		const timeout = window.setTimeout(cancelRestore, 6000);
		if (frame.destination) {
			// A new focus choice takes precedence over a late return link.
			if (frame.focusSelector) document.addEventListener("focusin", cancelRestore, true);
			observer = new MutationObserver(() => {
				if (!raf)
					raf = window.requestAnimationFrame(() => {
						raf = 0;
						check();
					});
			});
			observer.observe(document.body, {
				subtree: true,
				childList: true,
				attributes: true,
				attributeFilter: ["hidden", "inert"],
			});
		}
		raf = window.requestAnimationFrame(() => {
			raf = 0;
			check();
		});
		return cleanup;
	}, [pathname, pendingRestore]);

	useEffect(() => {
		if (!actionFeedback) return;
		const timer = window.setTimeout(() => setActionFeedback(null), 5000);
		return () => window.clearTimeout(timer);
	}, [actionFeedback]);

	// The shared dispatcher uses the most recently registered clock handler.
	// Opening or closing a dialog must not reclaim brackets from an active replay.
	useEffect(() => {
		return attachGlobalShortcuts({
			onStepClock: (delta) => {
				if (useBlindReplayCanvasStore.getState().active) return;
				stepTradingDay(delta);
			},
		});
	}, [stepTradingDay]);

	// Tier 1 & Tier 2 (modal priority): CommandPalette -> Topbar popovers/dialogs, plus global T / G+X.
	useEffect(() => {
		return attachGlobalShortcuts({
			priority: "modal",
			onOpenCommandPalette: toggleCommand,
			onToggleCheatsheet: toggleCheatsheet,
			onToggleTheme: toggleTheme,
			onEscape: () => {
				if (isCommandOpen) {
					setIsCommandOpen(false);
					return true;
				}
				if (isCheatsheetOpen) {
					setIsCheatsheetOpen(false);
					return true;
				}
				if (isClockPopoverOpen) {
					setIsClockPopoverOpen(false);
					return true;
				}
				return false;
			},
			onNavigate: (path) => {
				setIsCommandOpen(false);
				setIsCheatsheetOpen(false);
				setIsClockPopoverOpen(false);
				useNavigationTrailStore.getState().clearTrail();
				void navigate({ to: path });
			},
			onChordChange: setPendingChord,
		});
	}, [isCheatsheetOpen, isClockPopoverOpen, isCommandOpen, navigate, toggleCheatsheet, toggleCommand, toggleTheme]);

	// ⇧⌘0 / Ctrl+Shift+0: instantly return QueryClock to latest live boundary (V15 Temporal Framing).
	useEffect(() => {
		const onKeyDown = (event: KeyboardEvent) => {
			if ((event.metaKey || event.ctrlKey) && event.shiftKey && event.key === "0") {
				if (useQueryClockStore.getState().mode === "historical") {
					event.preventDefault();
					useQueryClockStore.getState().returnToLive();
				}
			}
		};
		window.addEventListener("keydown", onKeyDown);
		return () => window.removeEventListener("keydown", onKeyDown);
	}, []);

	// Tier 4 (fallback priority): runs strictly AFTER route-local drawers/splits (Tier 3 default priority).
	useEffect(() => {
		return attachGlobalShortcuts({
			priority: "fallback",
			onEscape: popTrail,
		});
	}, [popTrail]);

	return (
		<WorkspaceShell
			onOpenCommand={openCommand}
			onPopTrail={() => {
				popTrail();
			}}
			statusSlot={
				<>
					<SystemAlertCapsule />
					<QueryClockPillWorkflow open={isClockPopoverOpen} onOpenChange={setIsClockPopoverOpen} />
				</>
			}
			timeTravelBanner={<QueryClockTimeTravelBanner />}
			overlays={
				<>
					{hasOpenedCommand && (
						<Suspense fallback={null}>
							<LazyCommandPaletteWorkflow
								open={isCommandOpen}
								onOpenChange={setIsCommandOpen}
								onOpenClockPopover={() => setIsClockPopoverOpen(true)}
								onActionFeedback={handleFeedback}
							/>
						</Suspense>
					)}
					{hasOpenedCheatsheet && (
						<Suspense fallback={null}>
							<LazyShortcutCheatsheetDialog open={isCheatsheetOpen} onOpenChange={setIsCheatsheetOpen} />
						</Suspense>
					)}
					{pendingChord === "g" && (
						<div
							role="status"
							aria-live="polite"
							data-testid="keyboard-chord-hud"
							className="fixed right-4 bottom-9 z-(--z-toast) flex items-center gap-2 rounded-(--radius-4) border border-(--border-strong) bg-(--surface-overlay) px-3 py-1.5 text-xs text-(--text-secondary) shadow-(--interaction-popover-shadow)"
						>
							<kbd className="rounded-(--radius-2) border border-(--border-strong) bg-(--surface-panel-elevated) px-1.5 py-0.5 font-data font-semibold text-(--text-primary)">
								G
							</kbd>
							<span className="font-data text-(--text-tertiary)">
								T 今日 · M 市场 · F 因子 · S 策略 · B 回测 · P 组合 · R 系统
							</span>
						</div>
					)}
					{actionFeedback && (
						<div
							role="status"
							aria-live="polite"
							data-testid="app-shell-action-feedback"
							className="fixed right-4 bottom-9 z-(--z-toast) flex items-center gap-3 rounded-(--radius-4) border border-(--border-strong) bg-(--surface-overlay) px-3 py-2 text-xs text-(--text-primary) shadow-(--interaction-popover-shadow)"
						>
							<span>{actionFeedback}</span>
							<button
								type="button"
								aria-label="关闭通知"
								onClick={() => setActionFeedback(null)}
								className="text-(--text-tertiary) hover:text-(--text-primary)"
							>
								×
							</button>
						</div>
					)}
				</>
			}
		>
			{children}
		</WorkspaceShell>
	);
}
