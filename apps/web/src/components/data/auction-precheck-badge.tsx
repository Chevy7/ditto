export type PrecheckVerdict = "executable" | "chase_warning" | "tight_liquidity" | "halted_or_limit_blocked";

export type AuctionTrend = "rising" | "falling" | "flat" | "unavailable";

export interface AuctionPrecheckBadgeProps {
	readonly verdict: PrecheckVerdict;
	readonly gapAtr?: number | null | undefined;
	readonly gapPct?: number | null | undefined;
	readonly auctionVolRatio?: number | null | undefined;
	readonly auctionTrend?: AuctionTrend | undefined;
	readonly auctionPriceChangePct?: number | null | undefined;
	readonly isSuspended?: boolean | undefined;
	readonly isSt?: boolean | undefined;
	readonly isOneWordLimit?: boolean | undefined;
	readonly isLimitUpBlocked?: boolean | undefined;
	readonly isLimitDownBlocked?: boolean | undefined;
	readonly reasons?: readonly string[] | undefined;
	readonly compact?: boolean | undefined;
}

const VERDICT_META: Readonly<
	Record<PrecheckVerdict, { readonly symbol: string; readonly label: string; readonly className: string }>
> = {
	executable: {
		symbol: "●",
		label: "可执行",
		className: "border-(--border-subtle) bg-(--status-ok-bg) text-(--status-ok-fg)",
	},
	chase_warning: {
		symbol: "▲",
		label: "追高警示",
		className: "border-(--feedback-banner-warning-border) bg-(--status-warn-bg) text-(--status-warn-fg)",
	},
	tight_liquidity: {
		symbol: "◆",
		label: "流动性偏紧",
		className: "border-(--feedback-banner-warning-border) bg-(--status-warn-bg) text-(--status-warn-fg)",
	},
	halted_or_limit_blocked: {
		symbol: "✕",
		label: "停牌/一字拦截",
		className: "border-(--feedback-banner-critical-border) bg-(--status-danger-bg) text-(--status-danger-fg)",
	},
};

const TREND_LABEL: Readonly<Record<AuctionTrend, string>> = {
	rising: "↗ 走强",
	falling: "↘ 回落",
	flat: "→ 平稳",
	unavailable: "— 暂无",
};

/**
 * 4-level dual-encoded pre-open call auction & liquidity verdict pill (`09:20–09:29`).
 */
export function AuctionPrecheckBadge({
	verdict,
	gapAtr = null,
	gapPct = null,
	auctionVolRatio = null,
	auctionTrend = "unavailable",
	auctionPriceChangePct = null,
	isSuspended = false,
	isSt = false,
	isOneWordLimit = false,
	isLimitUpBlocked = false,
	isLimitDownBlocked = false,
	reasons = [],
	compact = false,
}: AuctionPrecheckBadgeProps) {
	const meta = VERDICT_META[verdict];
	const blockFlags: string[] = [];
	if (isSuspended) blockFlags.push("停牌");
	if (isSt) blockFlags.push("ST");
	if (isOneWordLimit) blockFlags.push("一字板");
	if (isLimitUpBlocked) blockFlags.push("涨停封死");
	if (isLimitDownBlocked) blockFlags.push("跌停封死");

	return (
		<div data-testid="auction-precheck-badge" className="inline-flex flex-col gap-1 text-xs">
			<div className="flex flex-wrap items-center gap-1.5">
				<span
					className={`inline-flex items-center gap-1 rounded-(--radius-3) border px-2 py-0.5 font-medium ${meta.className}`}
				>
					<span aria-hidden="true">{meta.symbol}</span>
					<span>{meta.label}</span>
				</span>
				{blockFlags.map((flag) => (
					<span
						key={flag}
						className="rounded-(--radius-2) bg-(--status-danger-bg) px-1.5 py-0.5 font-medium text-(--status-danger-fg)"
					>
						{flag}
					</span>
				))}
			</div>
			{!compact && (
				<div className="flex flex-wrap items-center gap-x-2.5 gap-y-0.5 font-data tabular-nums text-(--text-secondary)">
					{gapAtr !== null && (
						<span>
							Gap{" "}
							<strong className={Math.abs(gapAtr) > 1.5 ? "text-(--status-warn-fg)" : "text-(--text-primary)"}>
								{gapAtr.toFixed(2)} ATR
							</strong>
							{gapPct !== null
								? ` (${gapPct > 0 ? "+" : gapPct < 0 ? "−" : ""}${Math.abs(gapPct * 100).toFixed(2)}%)`
								: ""}
						</span>
					)}
					{auctionVolRatio !== null && <span>竞价量比 {auctionVolRatio.toFixed(2)}x</span>}
					{auctionTrend !== "unavailable" && (
						<span>
							09:20→09:25 {TREND_LABEL[auctionTrend]}
							{auctionPriceChangePct !== null
								? ` (${auctionPriceChangePct > 0 ? "+" : auctionPriceChangePct < 0 ? "−" : ""}${Math.abs(auctionPriceChangePct * 100).toFixed(2)}%)`
								: ""}
						</span>
					)}
				</div>
			)}
			{!compact && reasons.length > 0 && <p className="text-xs text-(--text-tertiary)">{reasons.join("；")}</p>}
		</div>
	);
}
