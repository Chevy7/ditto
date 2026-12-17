export interface HistoricalIndependentBannerProps {
	readonly isHistorical: boolean;
	readonly asOfDate: string | null;
	readonly scopeNote?: string | undefined;
}

/**
 * Q10 Tier-2 Historical Clock Banner for pages keeping their own independent analysis window
 * (Review, Factor Lab, Strategy Library): explicitly informs the trader that ledger & plan
 * writes stay read-only while local private research notes remain writable.
 */
export function HistoricalIndependentBanner({
	isHistorical,
	asOfDate,
	scopeNote = "本视图保留自身研究区间；历史快照态下账本与交易计划只读。",
}: HistoricalIndependentBannerProps) {
	if (!isHistorical) return null;
	return (
		<div
			role="status"
			aria-live="polite"
			data-testid="historical-independent-banner"
			className="flex flex-wrap items-center justify-between gap-2 rounded-(--radius-3) border border-(--feedback-banner-warning-border) bg-(--status-warn-bg) px-3 py-1.5 text-xs text-(--status-warn-fg)"
		>
			<div className="flex flex-wrap items-center gap-2">
				<span className="font-semibold">独立时段 · 账本与计划只读</span>
				{asOfDate && <span className="font-data tabular-nums">快照日 {asOfDate}</span>}
			</div>
			<span className="text-(--text-secondary)">{scopeNote}</span>
		</div>
	);
}
