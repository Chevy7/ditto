export interface LiveMarketPulseViewModel {
	readonly market_session: "PRE_OPEN" | "LIVE" | "LUNCH_BREAK" | "CLOSED" | "HISTORICAL";
	readonly short_circuited: boolean;
	readonly fetched_at: string;
	readonly degraded_reason?: string | null | undefined;
	readonly up_count?: number | null | undefined;
	readonly down_count?: number | null | undefined;
	readonly neutral_count?: number | null | undefined;
	readonly suspended_count?: number | null | undefined;
	readonly limit_up_count?: number | null | undefined;
	readonly limit_down_count?: number | null | undefined;
	readonly total_amount_cny?: number | null | undefined;
	readonly up_ratio?: number | null | undefined;
}

export interface LiveMarketPulseBarProps {
	readonly pulse: LiveMarketPulseViewModel | null;
	readonly isActive: boolean;
	readonly isFetching?: boolean | undefined;
}

function fmtTurnoverYi(amountCny: number | null | undefined): string {
	if (amountCny == null || !Number.isFinite(amountCny)) return "—";
	return `${Math.round(amountCny / 1e8)}亿`;
}

function formatClockHms(iso: string): string {
	const match = /T(\d{2}:\d{2}:\d{2})/u.exec(iso);
	return match?.[1] ?? "";
}

/**
 * Compact trading-session pulse bar.
 * Automatically renders nothing (`null`) when closed, inactive, or historical `QueryClock`.
 */
export function LiveMarketPulseBar({ pulse, isActive, isFetching = false }: LiveMarketPulseBarProps) {
	if (!isActive || !pulse || pulse.short_circuited) return null;
	if (pulse.market_session === "CLOSED" || pulse.market_session === "HISTORICAL") return null;

	const up = pulse.up_count ?? 0;
	const flat = pulse.neutral_count ?? 0;
	const down = pulse.down_count ?? 0;
	const total = Math.max(1, up + flat + down);
	const upW = (up / total) * 100;
	const flatW = (flat / total) * 100;
	const downW = Math.max(0, 100 - upW - flatW);

	const sessionLabel =
		pulse.market_session === "PRE_OPEN"
			? "盘前集合竞价"
			: pulse.market_session === "LUNCH_BREAK"
				? "午间休市"
				: "盘中连续交易";

	return (
		<aside
			aria-label="盘中全市场实时脉冲"
			data-testid="live-market-pulse-bar"
			className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1.5 border-b border-(--border-subtle) bg-(--surface-canvas) px-(--density-gutter) py-2 text-xs"
		>
			<div className="flex flex-wrap items-center gap-2">
				<span
					data-testid="live-pulse-reference-badge"
					className="inline-flex items-center gap-1 rounded-(--radius-2) bg-(--brand-accent-subtle) px-2 py-0.5 font-medium text-(--brand-accent-stamp-fg)"
				>
					<span aria-hidden="true">●</span>
					<span>盘中实时参考</span>
				</span>
				<span className="text-(--text-secondary)">{sessionLabel}</span>
				<svg width={96} height={8} viewBox="0 0 100 8" aria-hidden="true" className="block rounded-(--radius-2)">
					<rect x={0} y={0} width={upW} height={8} fill="var(--chart-series-up)" />
					<rect x={upW} y={0} width={flatW} height={8} fill="var(--chart-series-neutral)" />
					<rect x={upW + flatW} y={0} width={downW} height={8} fill="var(--chart-series-down)" />
				</svg>
			</div>

			<div className="flex flex-wrap items-center gap-x-3 gap-y-1 font-data tabular-nums text-(--text-secondary)">
				<span className="text-(--market-up-fg)">▲ 涨 {up}</span>
				<span>— 平 {flat}</span>
				<span className="text-(--market-down-fg)">▼ 跌 {down}</span>
				{pulse.limit_up_count != null && <span className="text-(--market-up-fg)">涨停 {pulse.limit_up_count}</span>}
				{pulse.limit_down_count != null && (
					<span className="text-(--market-down-fg)">跌停 {pulse.limit_down_count}</span>
				)}
				{pulse.total_amount_cny != null && (
					<span>
						成交 <strong className="text-(--text-primary)">{fmtTurnoverYi(pulse.total_amount_cny)}</strong>
					</span>
				)}
				<span className="text-(--text-tertiary)">
					{isFetching ? "刷新中…" : formatClockHms(pulse.fetched_at) ? `更新 ${formatClockHms(pulse.fetched_at)}` : ""}
				</span>
			</div>
		</aside>
	);
}
