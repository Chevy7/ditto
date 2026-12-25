import type { ReactNode } from "react";
import { useEffect, useSyncExternalStore } from "react";
import { getLatestCompatibilityResult, subscribeCompatibilityResult } from "@/api/bootstrap";
import { useActiveDomain } from "../hooks/use-active-domain";
import { useBlindReplayCanvasStore } from "../stores/blind-replay-canvas-store";
import { DomainNavRail } from "./domain-nav-rail";
import { ShellHeader } from "./header";
import { StatusBar } from "./status-bar";

interface WorkspaceShellProps {
	readonly children: ReactNode;
	readonly onOpenCommand?: (() => void) | undefined;
	readonly onPopTrail?: (() => void) | undefined;
	readonly statusSlot?: ReactNode;
	readonly timeTravelBanner?: ReactNode;
	readonly overlays?: ReactNode;
}

/**
 * WorkspaceShell — V15 Desktop Shell CSS Grid:
 * - Left rail: 52px five-domain vertical rail (`grid-column: 1; grid-row: 1 / 4`)
 * - Top bar: 44px single-row sub-tab header (`grid-column: 2; grid-row: 1`)
 * - Main viewport: `grid-column: 2; grid-row: 2`, single scroll container (`[data-scroll-pane="main"]`)
 * - Status bar: 28px unified global status bar (`grid-column: 2; grid-row: 3`)
 */
export function WorkspaceShell({
	children,
	onOpenCommand,
	onPopTrail,
	statusSlot,
	timeTravelBanner,
	overlays,
}: WorkspaceShellProps) {
	const activeDomain = useActiveDomain();
	const blindReplayCanvasActive = useBlindReplayCanvasStore((state) => state.active);
	const compatibility = useSyncExternalStore(
		subscribeCompatibilityResult,
		getLatestCompatibilityResult,
		getLatestCompatibilityResult,
	);

	useEffect(() => {
		document.documentElement.setAttribute("data-domain", activeDomain);
	}, [activeDomain]);

	return (
		<div
			data-slot="app-shell"
			data-testid={blindReplayCanvasActive ? "blind-replay-full-canvas-shell" : undefined}
			className={
				blindReplayCanvasActive
					? "relative flex h-screen w-screen flex-col overflow-hidden bg-(--surface-canvas)"
					: "relative grid h-screen w-screen grid-cols-[var(--width-rail)_minmax(0,1fr)] grid-rows-[var(--height-topbar)_minmax(0,1fr)_var(--height-status-bar)] overflow-hidden bg-(--surface-panel-base)"
			}
		>
			{!blindReplayCanvasActive && <DomainNavRail activeDomain={activeDomain} onOpenCommand={onOpenCommand} />}
			{!blindReplayCanvasActive && (
				<ShellHeader
					activeDomain={activeDomain}
					onOpenCommand={onOpenCommand}
					statusSlot={statusSlot}
					onPopTrail={onPopTrail}
				/>
			)}
			<main
				data-slot="main-viewport"
				className={
					blindReplayCanvasActive
						? "relative flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden border-t-2 border-t-(--temporal-historical-rule) bg-(--surface-canvas)"
						: "relative col-start-2 row-start-2 flex min-h-0 min-w-0 flex-col overflow-hidden bg-(--surface-panel-base)"
				}
			>
				{!blindReplayCanvasActive && compatibility.versionMismatch && compatibility.bannerMessage && (
					<div
						role="status"
						aria-live="polite"
						data-testid="contract-version-mismatch-banner"
						className="flex flex-wrap items-center justify-between gap-2 border-b border-b-(--feedback-banner-warning-border) bg-(--feedback-banner-warning-bg) px-4 py-1.5 text-xs text-(--color-foreground)"
					>
						<span className="font-medium">{compatibility.bannerMessage}</span>
						<button
							type="button"
							onClick={() => window.location.reload()}
							className="rounded border border-(--feedback-banner-warning-border) bg-(--color-surface-1) px-2.5 py-0.5 text-xs font-semibold text-(--color-foreground) hover:bg-(--color-surface-2)"
						>
							立即刷新
						</button>
					</div>
				)}
				{!blindReplayCanvasActive && timeTravelBanner}
				<div data-scroll-pane="main" className="relative flex min-h-0 min-w-0 flex-1 flex-col overflow-y-auto">
					{children}
				</div>
			</main>
			{!blindReplayCanvasActive && <StatusBar />}
			{!blindReplayCanvasActive && overlays}
		</div>
	);
}
