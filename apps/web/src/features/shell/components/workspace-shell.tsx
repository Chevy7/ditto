import type { ReactNode } from "react";
import { useEffect } from "react";
import { useActiveDomain } from "../hooks/use-active-domain";
import { DomainSubNav } from "./domain-sub-nav";
import { ShellHeader } from "./header";

interface WorkspaceShellProps {
	readonly children: ReactNode;
	readonly onOpenCommand?: (() => void) | undefined;
	readonly clockPill?: ReactNode;
	readonly timeTravelBanner?: ReactNode;
	readonly overlays?: ReactNode;
}

/**
 * WorkspaceShell — Vertical flex skeleton:
 * 1) 48px single-row five-domain ShellHeader
 * 2) Conditional bright-amber QueryClock historical time-travel banner
 * 3) 36px persistent DomainSubNav (non-Today domains)
 * 4) Scrollable main content viewport (`min-h-0 flex-1 overflow-y-auto`)
 */
export function WorkspaceShell({
	children,
	onOpenCommand,
	clockPill,
	timeTravelBanner,
	overlays,
}: WorkspaceShellProps) {
	const activeDomain = useActiveDomain();

	useEffect(() => {
		document.documentElement.setAttribute("data-domain", activeDomain);
	}, [activeDomain]);

	return (
		<div
			data-slot="app-shell"
			className="relative flex h-screen w-screen flex-col overflow-hidden bg-(--color-surface-app)"
		>
			<ShellHeader activeDomain={activeDomain} onOpenCommand={onOpenCommand} clockPill={clockPill} />
			{timeTravelBanner}
			<DomainSubNav activeDomain={activeDomain} />
			<main className="relative min-h-0 flex-1 overflow-y-auto">{children}</main>
			{overlays}
		</div>
	);
}
