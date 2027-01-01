import { useEffect, useState } from "react";
import type {
	AccountPerformanceSummaryViewModel,
	SevenTermConservationViewModel,
} from "../model/account-trust-view-model";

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

const formatCny = new Intl.NumberFormat("zh-CN", {
	minimumFractionDigits: 2,
	maximumFractionDigits: 2,
}).format;

export function ConservationDetail({
	conservation: c,
	showPricing = false,
}: {
	readonly conservation: SevenTermConservationViewModel;
	readonly showPricing?: boolean;
}) {
	const valuationComplete = c.openingValuationComplete && c.endingValuationComplete;
	return (
		<div data-testid="account-perf-conservation-detail" className="space-y-1 font-tabular text-(--text-secondary)">
			<p>
				期初截至 {c.openingAsOf} · 期末截至 {c.endingAsOf}
				{showPricing && (
					<span className="ml-3 text-xs">
						{valuationComplete
							? "持仓按查询范围内最近可得收盘价估值。查询上界不代表实际取价日。"
							: "存在缺失收盘价的持仓，成本仅作参考，未计入完整净值守恒。"}
					</span>
				)}
			</p>
			<div className="flex flex-wrap items-center gap-x-3 gap-y-1">
				<span>期初 ¥{formatCny(c.openingEquity)}</span>
				<span>+ 净入金 ¥{formatCny(c.netExternalInflow)}</span>
				<span>+ 已实现价差 ¥{formatCny(c.realizedPricePnl)}</span>
				<span>+ 浮盈变化 ¥{formatCny(c.unrealizedPnlDelta)}</span>
				<span>+ 税前分红 ¥{formatCny(c.pretaxCashDividends)}</span>
				<span>− 红利税 ¥{formatCny(c.dividendAndWithholdingTaxes)}</span>
				<span>− 佣金规费 ¥{formatCny(c.tradingFeesAndCharges)}</span>
				<span className="font-semibold text-(--text-primary)">
					= {!valuationComplete ? "参考期末" : c.isReconciled ? "期末" : "预期期末"} ¥
					{formatCny(c.expectedEndingEquity)}
				</span>
			</div>
			{!valuationComplete && (
				<div
					role="status"
					data-testid="account-perf-valuation-pending"
					className="text-xs font-medium text-(--status-warn-fg)"
				>
					{c.cashReconciled ? "现金流水已核对守恒；" : "现金流水待核；"}
					{!c.openingValuationComplete && "期初持仓缺价"}
					{!c.openingValuationComplete && !c.endingValuationComplete && " · "}
					{!c.endingValuationComplete && "期末持仓缺价"}
					，暂不出具 7 项净值守恒结论。
				</div>
			)}
			{valuationComplete && !c.isReconciled && (
				<div
					role="alert"
					data-testid="account-perf-discrepancy-sources"
					className="text-xs font-medium text-(--risk-critical-fg)"
				>
					预期期末 ¥{formatCny(c.expectedEndingEquity)} · 实得 ¥{formatCny(c.endingEquity)} · 残差{" "}
					{formatCny(c.residual)}
					{c.discrepancySources.length > 0 ? ` · 可能来源为${c.discrepancySources.join("、")}` : ""}
				</div>
			)}
		</div>
	);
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
	const valuationComplete = summary
		? summary.openingValuationComplete &&
			summary.endingValuationComplete &&
			(summary.conservation
				? summary.conservation.openingValuationComplete && summary.conservation.endingValuationComplete
				: true)
		: true;
	const hasConservationDiscrepancy =
		valuationComplete && summary?.conservation !== null && summary?.conservation !== undefined
			? !summary.conservation.isReconciled
			: false;
	const [expanded, setExpanded] = useState(() => hasConservationDiscrepancy);
	useEffect(() => {
		if (hasConservationDiscrepancy) {
			setExpanded(true);
		}
	}, [hasConservationDiscrepancy]);
	if (!summary) return null;
	const c = summary.conservation;
	const missingIds = summary.missingQuoteInstruments;
	const cashReconciled = c?.cashReconciled ?? summary.cashReconciled;

	return (
		<section
			aria-label="双轨收益率与七项净值守恒"
			data-testid="account-performance-strip"
			className="border-b border-(--border-subtle) bg-(--surface-canvas) px-4 py-1 text-sm"
		>
			<div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1">
				<div className="flex flex-wrap items-center gap-4 font-tabular">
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
						账本 {summary.startDate} ~ {summary.endDate}
						{summary.valuationEndDate && (
							<>
								{" "}
								· 行情查询上界 {summary.valuationEndDate} · 代际 {summary.dataGeneration}
							</>
						)}
					</span>
				</div>

				{c ? (
					<div className="flex flex-wrap items-center gap-2 whitespace-nowrap font-tabular">
						{!valuationComplete ? (
							<>
								<span
									data-testid="account-perf-conservation-badge"
									className="rounded-(--radius-2) border border-(--status-warn-fg)/40 bg-(--status-warn-bg) px-1.5 py-0.5 font-medium text-(--status-warn-fg)"
								>
									缺价待核{missingIds.length > 0 ? `（${missingIds.join(", ")}）` : ""}
								</span>
								{cashReconciled && (
									<span
										data-testid="account-perf-cash-reconciled-badge"
										className="rounded-(--radius-2) border border-(--status-ok-fg)/30 bg-(--status-ok-bg) px-1.5 py-0.5 font-medium text-(--status-ok-fg)"
									>
										现金流水守恒
									</span>
								)}
							</>
						) : (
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
						)}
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
				) : (
					<span role="alert" className="text-(--risk-critical-fg)">
						7 项数据异常，无法核账
					</span>
				)}
			</div>

			{expanded && c && (
				<div className="mt-0.5 border-t border-(--border-subtle) pt-0.5">
					<ConservationDetail conservation={c} showPricing />
				</div>
			)}
		</section>
	);
}
