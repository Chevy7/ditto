import { useNavigate } from "@tanstack/react-router";
import type { ReactNode } from "react";
import { lazy, Suspense, useCallback, useEffect, useState } from "react";
import { useQueryClockStore, WorkspaceShell } from "@/features/shell";
import { attachGlobalShortcuts } from "@/lib/keyboard-registry";
import { ContextActionsProvider, type ContextActionsRequest } from "@/providers";
import { QueryClockPillWorkflow, QueryClockTimeTravelBanner } from "./query-clock-pill-workflow";

const LazyAgentContextActions = lazy(() =>
	import("@/features/agent").then((module) => ({ default: module.AgentContextActions })),
);
const LazyCommandPaletteWorkflow = lazy(() =>
	import("./command-palette-workflow").then((module) => ({ default: module.CommandPaletteWorkflow })),
);
const LazyShortcutCheatsheetDialog = lazy(() =>
	import("@/components/shell").then((module) => ({ default: module.ShortcutCheatsheetDialog })),
);

function renderAgentContextActions(request: ContextActionsRequest): ReactNode {
	return (
		<Suspense fallback={null}>
			<LazyAgentContextActions {...request} />
		</Suspense>
	);
}

interface AppShellProps {
	readonly children: ReactNode;
}

export function AppShell({ children }: AppShellProps) {
	const navigate = useNavigate();
	const stepTradingDay = useQueryClockStore((state) => state.stepTradingDay);
	const [isCommandOpen, setIsCommandOpen] = useState(false);
	const [hasOpenedCommand, setHasOpenedCommand] = useState(false);
	const [isCheatsheetOpen, setIsCheatsheetOpen] = useState(false);
	const [hasOpenedCheatsheet, setHasOpenedCheatsheet] = useState(false);
	const [isClockPopoverOpen, setIsClockPopoverOpen] = useState(false);
	const [actionFeedback, setActionFeedback] = useState<string | null>(null);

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
		if (!actionFeedback) return;
		const timer = window.setTimeout(() => setActionFeedback(null), 5000);
		return () => window.clearTimeout(timer);
	}, [actionFeedback]);

	useEffect(() => {
		return attachGlobalShortcuts({
			priority: "modal",
			onOpenCommandPalette: toggleCommand,
			onToggleCheatsheet: toggleCheatsheet,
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
				void navigate({ to: path });
			},
			onStepClock: (delta) => {
				stepTradingDay(delta);
			},
		});
	}, [isCheatsheetOpen, isClockPopoverOpen, isCommandOpen, navigate, stepTradingDay, toggleCheatsheet, toggleCommand]);

	return (
		<ContextActionsProvider renderActions={renderAgentContextActions}>
			<WorkspaceShell
				onOpenCommand={openCommand}
				clockPill={<QueryClockPillWorkflow open={isClockPopoverOpen} onOpenChange={setIsClockPopoverOpen} />}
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
						{actionFeedback && (
							<div
								role="status"
								aria-live="polite"
								data-testid="app-shell-action-feedback"
								className="fixed right-4 bottom-4 z-50 flex items-center gap-3 rounded-md border border-(--color-border-strong) bg-(--color-surface-2) px-3 py-2 text-xs text-(--color-foreground)"
							>
								<span>{actionFeedback}</span>
								<button
									type="button"
									aria-label="关闭通知"
									onClick={() => setActionFeedback(null)}
									className="text-(--color-foreground-tertiary) hover:text-(--color-foreground)"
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
		</ContextActionsProvider>
	);
}
