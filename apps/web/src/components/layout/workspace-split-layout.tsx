import type { CSSProperties, ReactNode } from "react";
import { useEffect, useState } from "react";
import { publishStatusHint } from "@/lib/status-hint-bus";
import { cn } from "@/lib/utils";

export type WorkspaceSplitPaneId = "left" | "center" | "right";

export interface WorkspaceSplitLayoutProps {
	/** Primary working surface (`--surface-panel-base`, independently scrollable). */
	readonly left: ReactNode;
	/** Contextual inspector / secondary surface (`--surface-canvas`, 1px left hairline, independently scrollable). */
	readonly right?: ReactNode;
	/** Optional linked K-line quick-chart slot (replaces right 55/45 at 1366–1600px, or pins center at >=1800px). */
	readonly quickChart?: ReactNode;
	/** Whether quick-chart is currently active. */
	readonly quickChartOpen?: boolean;
	/** On >=1800px viewports, allow 3-column master-detail (`42% left | 36% quickChart | 22% right`). */
	readonly pinThreeColumnOnWide?: boolean;
	/** Optional fixed CSS width for right pane (e.g. `"300px"`, `"340px"`), or proportional tracks. */
	readonly rightWidth?: string;
	/** Optional proportional left/right template (e.g. `"48fr 52fr"`, `"62fr 38fr"`, `"58fr 42fr"`). */
	readonly splitColumns?: string;
	/** Optional top full-width header slot rendered above the split panes. */
	readonly header?: ReactNode;
	/** Contextual shortcut hints published to the 28px StatusBar on pane focus. */
	readonly leftHint?: string;
	readonly centerHint?: string;
	readonly rightHint?: string;
	/** On `< 900px` viewports, stack the right rail above the left canvas instead of squeezing side-by-side. */
	readonly stackRightFirstOnNarrow?: boolean;
	readonly className?: string;
	readonly leftClassName?: string;
	readonly rightClassName?: string;
	readonly testId?: string;
}

const WIDE_THREE_COL_QUERY = "(min-width: 1800px)";
const NARROW_STACK_QUERY = "(max-width: 899px)";

function useMediaQueryMatch(query: string): boolean {
	const [matches, setMatches] = useState(() => {
		if (typeof window === "undefined" || typeof window.matchMedia !== "function") return false;
		return window.matchMedia(query).matches;
	});

	useEffect(() => {
		if (typeof window === "undefined" || typeof window.matchMedia !== "function") return;
		const mq = window.matchMedia(query);
		const update = () => setMatches(mq.matches);
		update();
		mq.addEventListener("change", update);
		return () => mq.removeEventListener("change", update);
	}, [query]);

	return matches;
}

/**
 * V15 Full-Bleed `100vh` Hairline Split Layout:
 * - Zero outer padding, zero nested rounded cards
 * - Left surface `--surface-panel-base` / Right surface `--surface-canvas` separated by 1px `--border-subtle`
 * - Each pane scrolls independently (`overflow-y-auto min-h-0`)
 * - 1366–1600px: strict 2-column (`quickChartOpen` swaps right pane in-place 55/45)
 * - >=1800px / 4K: optional 3-column master-detail (`42% | 36% | 22%`)
 * - Active focused pane lights up a 1px `--brand-accent` top indicator & publishes contextual shortcut hints
 */
export function WorkspaceSplitLayout({
	left,
	right,
	quickChart,
	quickChartOpen = false,
	pinThreeColumnOnWide = true,
	rightWidth,
	splitColumns,
	header,
	leftHint,
	centerHint,
	rightHint,
	stackRightFirstOnNarrow = false,
	className,
	leftClassName,
	rightClassName,
	testId,
}: WorkspaceSplitLayoutProps) {
	const isWide = useMediaQueryMatch(WIDE_THREE_COL_QUERY);
	const isNarrow = useMediaQueryMatch(NARROW_STACK_QUERY);
	const stackNarrow = stackRightFirstOnNarrow && isNarrow && !quickChartOpen;
	const [focusedPane, setFocusedPane] = useState<WorkspaceSplitPaneId | null>(null);

	useEffect(() => {
		return () => publishStatusHint(null);
	}, []);

	const handleFocusPane = (pane: WorkspaceSplitPaneId) => {
		setFocusedPane(pane);
		const hint = pane === "left" ? leftHint : pane === "center" ? centerHint : rightHint;
		publishStatusHint(hint ?? null);
	};

	const showQuickChart = Boolean(quickChartOpen && quickChart);
	const useThreeCol = showQuickChart && Boolean(right) && isWide && pinThreeColumnOnWide;
	const hasRightColumn = Boolean(right) || showQuickChart;

	const gridStyle: CSSProperties | undefined = (() => {
		if (!hasRightColumn || stackNarrow) return { gridTemplateColumns: "minmax(0, 1fr)" };
		if (useThreeCol) {
			return { gridTemplateColumns: "minmax(0, 42fr) minmax(0, 36fr) minmax(0, 22fr)" };
		}
		if (showQuickChart) {
			return { gridTemplateColumns: "minmax(0, 55fr) minmax(0, 45fr)" };
		}
		if (splitColumns) {
			return { gridTemplateColumns: splitColumns };
		}
		if (rightWidth) {
			return { gridTemplateColumns: `minmax(0, 1fr) ${rightWidth}` };
		}
		return { gridTemplateColumns: "minmax(0, 62fr) minmax(0, 38fr)" };
	})();

	return (
		<div
			data-slot="workspace-split-layout"
			data-testid={testId}
			data-layout-mode={useThreeCol ? "three-col" : hasRightColumn ? "two-col" : "single-col"}
			className={cn("flex h-full min-h-0 w-full flex-col overflow-hidden bg-(--surface-panel-base)", className)}
		>
			{header && <div className="shrink-0 border-b border-(--border-subtle) bg-(--surface-panel-base)">{header}</div>}

			<div style={gridStyle} className={cn("grid min-h-0 flex-1", stackNarrow ? "overflow-y-auto" : "overflow-hidden")}>
				{/* Left primary working surface */}
				<div
					data-slot="split-pane-left"
					data-scroll-pane="split-left"
					data-pane-focused={focusedPane === "left" ? "true" : undefined}
					onFocusCapture={() => handleFocusPane("left")}
					className={cn(
						"relative flex min-h-0 min-w-0 flex-col border-t bg-(--surface-panel-base)",
						stackNarrow ? "order-2" : "overflow-y-auto",
						focusedPane === "left" ? "border-t-(--brand-accent)" : "border-t-transparent",
						leftClassName,
					)}
				>
					{left}
				</div>

				{/* Wide-viewport pinned center quick-chart pane (42% | 36% | 22%) */}
				{useThreeCol && (
					<div
						data-slot="split-pane-center"
						data-scroll-pane="split-center"
						data-pane-focused={focusedPane === "center" ? "true" : undefined}
						onFocusCapture={() => handleFocusPane("center")}
						className={cn(
							"relative flex min-h-0 min-w-0 flex-col overflow-y-auto border-t border-l border-l-(--border-subtle) bg-(--surface-panel-base)",
							focusedPane === "center" ? "border-t-(--brand-accent)" : "border-t-transparent",
						)}
					>
						{quickChart}
					</div>
				)}

				{/* Right secondary surface (or in-place 55/45 quick-chart swap on 1366–1600px) */}
				{hasRightColumn && (
					<aside
						data-slot="split-pane-right"
						data-scroll-pane="split-right"
						data-pane-focused={focusedPane === "right" ? "true" : undefined}
						onFocusCapture={() => handleFocusPane("right")}
						className={cn(
							"relative flex min-h-0 min-w-0 flex-col border-t bg-(--surface-canvas)",
							stackNarrow
								? "order-1 border-b border-b-(--border-subtle)"
								: "overflow-y-auto border-l border-l-(--border-subtle)",
							focusedPane === "right" ? "border-t-(--brand-accent)" : "border-t-transparent",
							rightClassName,
						)}
					>
						{showQuickChart && !useThreeCol ? quickChart : right}
					</aside>
				)}
			</div>
		</div>
	);
}
