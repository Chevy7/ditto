import { useState } from "react";
import type {
	ExposureBarItemResponse,
	HoldingLiquidityItemResponse,
	IndustryLiquidityItemResponse,
} from "../../api/risk";

export interface RiskExposureRulerProps {
	readonly title: string;
	readonly items: readonly ExposureBarItemResponse[];
	readonly limitPct?: number;
	readonly scaleMaxPct?: number;
	readonly liquidityByIndustry?: readonly IndustryLiquidityItemResponse[] | undefined;
	readonly holdingsLiquidity?: readonly HoldingLiquidityItemResponse[] | undefined;
}

/**
 * V15 Horizontal Exposure Ruler (`0% – 50%`) with vertical 30% limit tick,
 * base/breach segments, `10% ADV` liquidation days, and click-to-expand sector holdings.
 */
export function RiskExposureRuler({
	title,
	items,
	limitPct = 30,
	scaleMaxPct = 50,
	liquidityByIndustry,
	holdingsLiquidity,
}: RiskExposureRulerProps) {
	const [expandedSector, setExpandedSector] = useState<string | null>(null);
	const liqMap = new Map((liquidityByIndustry ?? []).map((l) => [l.industry, l]));
	const limitX = Math.min(100, (limitPct / scaleMaxPct) * 100);

	return (
		<section aria-label={title} className="space-y-2.5 border-b border-(--border-subtle) px-4 py-3.5 text-sm">
			<div className="flex flex-wrap items-baseline justify-between gap-2">
				<h2 className="ditto-sec-title text-(--text-primary)">{title}</h2>
				<span className="font-tabular text-(--text-tertiary)">
					标尺 0% – {scaleMaxPct}% · 约束红线 {limitPct}%
				</span>
			</div>

			{items.length === 0 ? (
				<p className="py-2 text-(--text-tertiary)">当前评估日暂无持仓暴露。</p>
			) : (
				<div className="space-y-2">
					{items.map((item) => {
						const pct = Math.max(0, item.weight * 100);
						const clampedPct = Math.min(scaleMaxPct, pct);
						const basePct = Math.min(limitPct, clampedPct);
						const breachPct = Math.max(0, clampedPct - limitPct);
						const baseW = (basePct / scaleMaxPct) * 100;
						const breachW = (breachPct / scaleMaxPct) * 100;
						const liq = liqMap.get(item.label);
						const sectorHoldings = (holdingsLiquidity ?? []).filter((h) => h.industry === item.label);
						const isExpanded = expandedSector === item.label;

						return (
							<div key={item.label} className="space-y-1">
								<button
									type="button"
									onClick={() => setExpandedSector((prev) => (prev === item.label ? null : item.label))}
									aria-expanded={sectorHoldings.length > 0 ? isExpanded : undefined}
									className="flex w-full items-center justify-between gap-2 text-left hover:text-(--text-link)"
								>
									<span className="truncate font-medium text-(--text-primary)">
										{item.label}（{item.position_count} 只）
									</span>
									<span className="shrink-0 font-tabular text-(--text-secondary)">
										<span className={pct > limitPct ? "font-semibold text-(--status-danger-fg)" : ""}>
											{pct.toFixed(1)}%
										</span>
										<span className="mx-1.5 text-(--border-default)">·</span>
										<span>
											¥{new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 0 }).format(item.market_value)}
										</span>
										{liq?.max_days != null && (
											<>
												<span className="mx-1.5 text-(--border-default)">·</span>
												<span className="text-(--text-tertiary)">
													{(sectorHoldings.length < liq.position_count ||
														sectorHoldings.some((h) => h.days_to_liquidate == null || (h.adv_sample_days ?? 0) < 20)) &&
														"已覆盖部分 · "}
													退清 {liq.max_days > 0 && liq.max_days < 0.1 ? "<0.1" : liq.max_days.toFixed(1)} 天
												</span>
											</>
										)}
									</span>
								</button>

								<svg viewBox="0 0 100 8" preserveAspectRatio="none" className="h-2 w-full" aria-hidden="true">
									<rect x={0} y={1} width={100} height={6} fill="var(--risk-gauge-track)" />
									<rect x={0} y={1} width={baseW} height={6} fill="var(--brand-accent)" />
									{breachW > 0 && <rect x={limitX} y={1} width={breachW} height={6} fill="var(--status-danger-fg)" />}
									<line
										x1={limitX}
										y1={0}
										x2={limitX}
										y2={8}
										stroke="var(--status-danger-fg)"
										strokeWidth="0.6"
										strokeDasharray="1.5 1"
									/>
								</svg>

								{isExpanded && sectorHoldings.length > 0 && (
									<div className="border-l-2 border-(--border-default) pl-3 pt-1 text-sm text-(--text-secondary)">
										{sectorHoldings.map((h) => (
											<div
												key={h.instrument_id}
												className="flex items-center justify-between gap-2 py-0.5 font-tabular"
											>
												<span>
													{h.symbol} {h.name}
												</span>
												<span>
													¥{new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 0 }).format(h.position_value)} ·{" "}
													{h.days_to_liquidate != null
														? `${h.days_to_liquidate > 0 && h.days_to_liquidate < 0.01 ? "<0.01" : h.days_to_liquidate.toFixed(2)} 天 · ${h.adv_sample_days ?? "—"}/20 日`
														: "缺成交额"}
												</span>
											</div>
										))}
									</div>
								)}
							</div>
						);
					})}
				</div>
			)}
		</section>
	);
}
