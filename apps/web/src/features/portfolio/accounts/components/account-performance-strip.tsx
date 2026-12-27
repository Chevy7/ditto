import { useEffect, useState } from "react";
import type { AccountPerformanceSummaryViewModel } from "../model/account-trust-view-model";

function formatSignedRate(rate: number | null): string {
	if (rate === null || !Number.isFinite(rate)) return "—";
	const pct = (Math.abs(rate) * 100).toFixed(2);
	if (rate > 0) return `+${pct}%`;
	if (rate < 0) return `−${pct}%`;
	return "0.00%";
}

function rateToneClass(rate: number | null): string {
	if (rate === null || !Number.isFinite(rate) || rate === 0) return "text-(--text-primary)";
	return rate > 0 ? "text-(--market-up-fg)" : "text-(--market-down-fg)";
}

function formatCny(val: number): string {
	return new Intl.NumberFormat("zh-CN", {
		minimumFractionDigits: 2,
		maximumFractionDigits: 2,
	}).format(val);
}

/**
 * Dual return (TWR + MWR/XIRR) and 7-term Decimal equity conservation strip
 * rendered in the `/portfolio/accounts` header for active Paper and Manual accounts.
 */
export function AccountPerformanceStrip({
	summary,
}: {
	readonly summary: AccountPerformanceSummaryViewModel | undefined;
}) {
	const isReconciled = summary?.conservation.isReconciled ?? true;
	const [expanded, setExpanded] = useState(() => !isReconciled);
	useEffect(() => {
		if (!isReconciled) {
			setExpanded(true);
		}
	}, [isReconciled]);
	if (!summary) return null;
	const c = summary.conservation;

	return (
		<section
			aria-label="双轨收益率与七项净值守恒"
			data-testid="account-performance-strip"
			className="border-b border-(--border-subtle) bg-(--surface-canvas) px-4 py-1 text-sm"
		>
			<div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1">
				<div className="flex flex-wrap items-center gap-4 whitespace-nowrap font-tabular">
					<span className="inline-flex items-baseline gap-1.5">
						<span className="text-(--text-tertiary)">TWR 时间加权</span>
						<strong data-testid="account-perf-twr" className={`font-semibold ${rateToneClass(summary.twrRate)}`}>
							{formatSignedRate(summary.twrRate)}
						</strong>
					</span>
					<span className="inline-flex items-baseline gap-1.5">
						<span className="text-(--text-tertiary)">XIRR 资金加权</span>
						<strong data-testid="account-perf-xirr" className={`font-semibold ${rateToneClass(summary.mwrXirrRate)}`}>
							{formatSignedRate(summary.mwrXirrRate)}
						</strong>
					</span>
					<span className="text-(--text-tertiary)">
						{summary.startDate} ~ {summary.endDate}
						{summary.valuationEndDate && (
							<>
								{" "}
								· 行情截至 {summary.valuationEndDate} · 代际 {summary.dataGeneration}
							</>
						)}
					</span>
				</div>

				<div className="flex items-center gap-2 whitespace-nowrap font-tabular">
					<span
						data-testid="account-perf-conservation-badge"
						className={`rounded-(--radius-2) border px-1.5 py-0.5 font-medium ${
							c.isReconciled
								? "border-(--status-ok-fg)/30 bg-(--status-ok-bg) text-(--status-ok-fg)"
								: "border-(--risk-critical-fg)/40 bg-(--risk-critical-bg) text-(--risk-critical-fg)"
						}`}
					>
						{c.isReconciled ? `7 项净值守恒 · 残差 ${formatCny(c.residual)}` : `守恒残差 ${formatCny(c.residual)}`}
					</span>
					<button
						type="button"
						data-testid="account-perf-conservation-toggle"
						aria-expanded={expanded}
						onClick={() => setExpanded((prev) => !prev)}
						className="text-(--text-secondary) underline underline-offset-2 hover:text-(--text-primary)"
					>
						{expanded ? "收起 7 项明细" : "展开 7 项明细"}
					</button>
				</div>
			</div>

			{expanded && (
				<div
					data-testid="account-perf-conservation-detail"
					className="mt-1.5 space-y-1 border-t border-(--border-subtle) pt-1.5 font-tabular text-(--text-secondary)"
				>
					<div className="flex flex-wrap items-center gap-x-3 gap-y-1">
						<span>期初 ¥{formatCny(c.openingEquity)}</span>
						<span>+ 净入金 ¥{formatCny(c.netExternalInflow)}</span>
						<span>+ 已实现价差 ¥{formatCny(c.realizedPricePnl)}</span>
						<span>+ Δ浮盈 ¥{formatCny(c.unrealizedPnlDelta)}</span>
						<span>+ 税前分红 ¥{formatCny(c.pretaxCashDividends)}</span>
						<span>− 红利税 ¥{formatCny(c.dividendAndWithholdingTaxes)}</span>
						<span>− 佣金规费 ¥{formatCny(c.tradingFeesAndCharges)}</span>
						<span className="font-semibold text-(--text-primary)">= 期末 ¥{formatCny(c.endingEquity)}</span>
					</div>
					{!c.isReconciled && (
						<div
							role="alert"
							data-testid="account-perf-discrepancy-sources"
							className="text-xs font-medium text-(--risk-critical-fg)"
						>
							差异诊断（零容差，不抹平）：预期期末 ¥{formatCny(c.expectedEndingEquity)} · 实得 ¥
							{formatCny(c.endingEquity)} · 残差 {formatCny(c.residual)}
							{c.discrepancySources.length > 0 ? ` · 可能来源：${c.discrepancySources.join("；")}` : ""}
						</div>
					)}
				</div>
			)}
		</section>
	);
}
