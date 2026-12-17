export interface DepthLevelItem {
	readonly price: number;
	readonly volume_shares: number;
	readonly amount_cny: number;
}

export interface OrderBookDepthLadderProps {
	readonly buyLevels: readonly DepthLevelItem[];
	readonly sellLevels: readonly DepthLevelItem[];
	readonly spreadBps?: number | null | undefined;
	readonly obi5?: number | null | undefined;
	readonly sameSideDepth5Cny?: number | null | undefined;
	readonly plannedOrderCny?: number | null | undefined;
	readonly orderToDepthRatio?: number | null | undefined;
	readonly side?: "buy" | "sell" | undefined;
	readonly warningReasons?: readonly string[] | undefined;
	readonly compact?: boolean | undefined;
}

function fmtAmount(value: number | null | undefined): string {
	if (value == null || !Number.isFinite(value)) return "—";
	if (Math.abs(value) >= 1e8) return `${(value / 1e8).toFixed(2)}亿`;
	if (Math.abs(value) >= 1e4) return `${(value / 1e4).toFixed(1)}万`;
	return value.toFixed(0);
}

function fmtLots(shares: number): string {
	const lots = shares / 100;
	if (lots >= 1e4) return `${(lots / 1e4).toFixed(1)}万手`;
	return `${Math.round(lots)}手`;
}

/**
 * Pure SVG/CSS Grid 5-level Bid/Ask Depth Ladder (`--chart-ob-bid` / `--chart-ob-ask`).
 * Highlights spread bps, `OBI_5`, and 1R notional / same-side depth impact ratio (>25% or spread >30 bps).
 */
export function OrderBookDepthLadder({
	buyLevels,
	sellLevels,
	spreadBps = null,
	obi5 = null,
	sameSideDepth5Cny = null,
	plannedOrderCny = null,
	orderToDepthRatio = null,
	side = "buy",
	warningReasons = [],
	compact = false,
}: OrderBookDepthLadderProps) {
	const asks = [...sellLevels.slice(0, 5)].reverse();
	const bids = buyLevels.slice(0, 5);
	const maxAmount = Math.max(1, ...asks.map((l) => l.amount_cny), ...bids.map((l) => l.amount_cny));

	const ratioHigh = orderToDepthRatio !== null && orderToDepthRatio > 0.25;
	const spreadHigh = spreadBps !== null && spreadBps > 30;
	const derivedWarnings: string[] = [...warningReasons];
	if (ratioHigh && !derivedWarnings.some((r) => r.includes("25%"))) {
		derivedWarnings.push(`计划金额占同侧 5 档深度 ${(orderToDepthRatio * 100).toFixed(1)}% (>25%)，建议拆单或挂限价`);
	}
	if (spreadHigh && !derivedWarnings.some((r) => r.includes("30 bps"))) {
		derivedWarnings.push(`盘口买卖点差 ${spreadBps.toFixed(1)} bps (>30 bps)，注意冲击滑点`);
	}

	return (
		<section
			aria-label="5 档买卖盘口深度与流动性评估"
			data-testid="order-book-depth-ladder"
			className="rounded-(--radius-4) border border-(--border-subtle) bg-(--surface-panel-base) p-2.5 text-xs"
		>
			<div className="mb-2 flex flex-wrap items-center justify-between gap-2 border-b border-(--border-subtle) pb-1.5">
				<span className="font-medium text-(--text-primary)">5 档盘口与流动性</span>
				<div className="flex flex-wrap items-center gap-3 font-data tabular-nums text-(--text-secondary)">
					<span>
						点差{" "}
						<strong className={spreadHigh ? "text-(--status-warn-fg)" : "text-(--text-primary)"}>
							{spreadBps !== null ? `${spreadBps.toFixed(1)} bps` : "—"}
						</strong>
					</span>
					<span>
						OBI₅{" "}
						<strong
							className={
								obi5 === null
									? "text-(--text-tertiary)"
									: obi5 > 0
										? "text-(--market-up-fg)"
										: obi5 < 0
											? "text-(--market-down-fg)"
											: "text-(--text-primary)"
							}
						>
							{obi5 !== null ? `${obi5 > 0 ? "+" : obi5 < 0 ? "−" : ""}${Math.abs(obi5).toFixed(2)}` : "—"}
						</strong>
					</span>
					{sameSideDepth5Cny !== null && (
						<span>
							{side === "buy" ? "卖5深度" : "买5深度"}{" "}
							<strong className="text-(--text-primary)">¥{fmtAmount(sameSideDepth5Cny)}</strong>
						</span>
					)}
					{orderToDepthRatio !== null && (
						<span>
							1R占比{" "}
							<strong className={ratioHigh ? "text-(--status-warn-fg)" : "text-(--text-primary)"}>
								{(orderToDepthRatio * 100).toFixed(1)}%
							</strong>
						</span>
					)}
				</div>
			</div>

			{derivedWarnings.length > 0 && (
				<div
					role="alert"
					data-testid="order-book-liquidity-warning"
					className="mb-2 rounded-(--radius-3) border border-(--feedback-banner-warning-border) bg-(--status-warn-bg) px-2.5 py-1.5 text-xs text-(--status-warn-fg)"
				>
					⚠ {derivedWarnings.join("；")}
				</div>
			)}

			{asks.length === 0 && bids.length === 0 ? (
				<p className="py-3 text-center text-xs text-(--text-tertiary)">暂无 5 档盘口快照</p>
			) : (
				<div className="space-y-0.5 font-data tabular-nums">
					{asks.map((level, idx) => {
						const rank = asks.length - idx;
						const pct = Math.max(2, Math.min(100, (level.amount_cny / maxAmount) * 100));
						return (
							<div
								key={`ask-${rank}-${level.price}`}
								className={`grid items-center gap-2 ${compact ? "grid-cols-[2.5rem_4.5rem_1fr_4.5rem]" : "grid-cols-[2.75rem_4.75rem_1fr_4.5rem_4.5rem]"}`}
							>
								<span className="text-(--text-tertiary)">卖{rank}</span>
								<span className="text-right font-medium text-(--market-down-fg)">{level.price.toFixed(2)}</span>
								<svg
									width="100%"
									height={14}
									viewBox="0 0 100 14"
									preserveAspectRatio="none"
									aria-hidden="true"
									className="block rounded-(--radius-2) bg-(--surface-canvas)"
								>
									<rect x={0} y={1} width={pct} height={12} rx={2} fill="var(--chart-ob-ask)" />
								</svg>
								<span className="text-right text-(--text-secondary)">{fmtLots(level.volume_shares)}</span>
								{!compact && <span className="text-right text-(--text-tertiary)">¥{fmtAmount(level.amount_cny)}</span>}
							</div>
						);
					})}

					<div className="my-1 border-t border-dashed border-(--border-subtle)" />

					{bids.map((level, idx) => {
						const rank = idx + 1;
						const pct = Math.max(2, Math.min(100, (level.amount_cny / maxAmount) * 100));
						return (
							<div
								key={`bid-${rank}-${level.price}`}
								className={`grid items-center gap-2 ${compact ? "grid-cols-[2.5rem_4.5rem_1fr_4.5rem]" : "grid-cols-[2.75rem_4.75rem_1fr_4.5rem_4.5rem]"}`}
							>
								<span className="text-(--text-tertiary)">买{rank}</span>
								<span className="text-right font-medium text-(--market-up-fg)">{level.price.toFixed(2)}</span>
								<svg
									width="100%"
									height={14}
									viewBox="0 0 100 14"
									preserveAspectRatio="none"
									aria-hidden="true"
									className="block rounded-(--radius-2) bg-(--surface-canvas)"
								>
									<rect x={0} y={1} width={pct} height={12} rx={2} fill="var(--chart-ob-bid)" />
								</svg>
								<span className="text-right text-(--text-secondary)">{fmtLots(level.volume_shares)}</span>
								{!compact && <span className="text-right text-(--text-tertiary)">¥{fmtAmount(level.amount_cny)}</span>}
							</div>
						);
					})}
				</div>
			)}

			{plannedOrderCny !== null && plannedOrderCny > 0 && (
				<div className="mt-2 border-t border-(--border-subtle) pt-1.5 font-data text-xs text-(--text-tertiary)">
					计划 1R 下单金额 ¥{fmtAmount(plannedOrderCny)}
					{sameSideDepth5Cny !== null ? ` / 同侧 5 档 ¥${fmtAmount(sameSideDepth5Cny)}` : ""}
				</div>
			)}
		</section>
	);
}
