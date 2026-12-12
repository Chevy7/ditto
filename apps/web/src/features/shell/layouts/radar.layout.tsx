import type { ReactNode } from "react";

interface RadarLayoutProps {
	contextBar?: ReactNode;
	scopeStrip?: ReactNode;
	main: ReactNode;
	rightRail?: ReactNode;
	tabBand?: ReactNode;
	className?: string;
}

/**
 * RadarLayout — /markets/* scrollable pages.
 * Single-column stack on <1024px/390px; two-column with sticky right rail on desktop.
 */
export function RadarLayout({ contextBar, scopeStrip, main, rightRail, tabBand, className }: RadarLayoutProps) {
	const hasContextBar = Boolean(contextBar);
	const offsets = buildStickyOffsets(hasContextBar);

	return (
		<div className={`flex min-h-full w-full flex-col overflow-y-auto ${className ?? ""}`.trim()}>
			{contextBar && (
				<div className="sticky top-0 z-15 min-h-8 shrink-0 overflow-x-auto" data-slot="context-bar">
					{contextBar}
				</div>
			)}
			{scopeStrip && (
				<div className={`shrink-0 ${offsets.scopeStrip}`} data-slot="scope-strip">
					{scopeStrip}
				</div>
			)}
			<div className="grid grid-cols-1 lg:grid-cols-[minmax(0,1fr)_var(--width-radar-right-rail)]">
				<div className="min-w-0" data-slot="main">
					{main}
				</div>
				{rightRail && (
					<div
						className={`border-t border-(--color-border-subtle) bg-(--color-surface-1) lg:border-t-0 lg:border-l lg:border-l-(--color-border-subtle) ${offsets.rightRail}`}
						data-slot="right-rail"
					>
						{rightRail}
					</div>
				)}
			</div>
			{tabBand && <div data-slot="tab-band">{tabBand}</div>}
		</div>
	);
}

function buildStickyOffsets(hasContextBar: boolean): {
	scopeStrip: string;
	rightRail: string;
} {
	if (hasContextBar) {
		return {
			scopeStrip: "sticky top-8 z-14",
			rightRail: "lg:sticky lg:top-8 lg:self-start",
		};
	}
	return {
		scopeStrip: "sticky top-0 z-14",
		rightRail: "lg:sticky lg:top-0 lg:self-start",
	};
}
