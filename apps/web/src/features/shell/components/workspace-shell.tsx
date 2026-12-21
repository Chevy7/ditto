import type { ReactNode } from "react";
import { useEffect } from "react";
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
