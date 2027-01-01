import { DittoTable, type DittoTableColumn } from "@/components/data";
import { formatPlanProgressShort, type SignalPlanDetailResponse } from "@/entities/account";
import type { LiveQuoteItemResponse } from "@/entities/instrument";
import { type InstrumentLabels, instrumentCaption } from "@/entities/instrument";
import type { ManualAccountLedger } from "../../api/manual-accounts";
import type { PortfolioRiskOverviewResponse } from "../../api/risk";
import type { PositionPricing } from "../model/account-trust-view-model";

export function formatMoney(value: string): string {
	const parsed = Number(value);
	if (!Number.isFinite(parsed)) return value;
	return new Intl.NumberFormat("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(parsed);
}

export function formatQuantity(value: string): string {
	const parsed = Number(value);
	if (!Number.isFinite(parsed)) return value;
	return new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 6 }).format(parsed);
}

export function SnapshotSummary({
	snapshot,
	showCashRatio = false,
	testId,
}: {
	readonly snapshot: ManualAccountLedger["snapshot"];
	readonly showCashRatio?: boolean | undefined;
	readonly testId?: string | undefined;
}) {
	const totalVal = Number(snapshot.total_value);
	const cashVal = Number(snapshot.cash.available);
	const cashRatioText =
		Number.isFinite(totalVal) && totalVal > 0 && Number.isFinite(cashVal)
			? `${((cashVal / totalVal) * 100).toFixed(1)}%`
			: "—";
	const unrealized = snapshot.valuation_complete ? formatMoney(snapshot.unrealized_pnl) : "未估值";
	const metrics = showCashRatio
		? ([
				[snapshot.valuation_complete ? "合并总权益" : "合并成本合计", formatMoney(snapshot.total_value)],
				["合并可用现金", formatMoney(snapshot.cash.available)],
				["现金占比", cashRatioText],
				["已实现盈亏", formatMoney(snapshot.realized_pnl)],
				["未实现盈亏", unrealized],
				["累计费用", formatMoney(snapshot.total_fees)],
			] as const)
		: ([
				[snapshot.valuation_complete ? "总资产" : "成本合计", formatMoney(snapshot.total_value)],
				["可用现金", formatMoney(snapshot.cash.available)],
				["已实现盈亏", formatMoney(snapshot.realized_pnl)],
				["未实现盈亏", unrealized],
				["累计费用", formatMoney(snapshot.total_fees)],
			] as const);
	return (
		<section
			aria-label="账户快照"
			data-testid={testId}
			className={`grid gap-3 border-y border-(--border-subtle) py-2 ${
				showCashRatio ? "grid-cols-2 sm:grid-cols-3 xl:grid-cols-6" : "grid-cols-2 sm:grid-cols-3 xl:grid-cols-5"
			}`}
		>
			{metrics.map(([label, value]) => (
				<div key={label} className="min-w-0">
					<p className="text-xs text-(--text-tertiary)">{label}</p>
					<p className="mt-0.5 font-data text-sm font-semibold tabular-nums text-(--text-primary)">{value}</p>
				</div>
			))}
		</section>
	);
}

export function ConsolidatedIndustryExposure({ risk }: { readonly risk: PortfolioRiskOverviewResponse }) {
	return (
		<section
			aria-label="合并申万一级行业集中度"
			data-testid="manual-consolidated-industry-exposure"
			className="space-y-2 border-b border-(--border-subtle) pb-3 text-xs"
		>
			<div className="flex flex-wrap items-baseline justify-between gap-2">
				<h2 className="text-sm font-semibold text-(--text-primary)">合并申万一级行业集中度</h2>
				<span className="font-data tabular-nums text-(--text-secondary)">
					Top-1 {risk.top1_weight != null ? `${(risk.top1_weight * 100).toFixed(1)}%` : "待核"} · Top-5{" "}
					{risk.top5_weight != null ? `${(risk.top5_weight * 100).toFixed(1)}%` : "待核"} · HHI{" "}
					{risk.hhi != null ? risk.hhi.toFixed(3) : "待核"}
				</span>
			</div>
			{risk.industry_exposures.length === 0 ? (
				<p className="text-(--text-secondary)">当前合并持仓暂无行业暴露。</p>
			) : (
				<div className="space-y-1.5">
					{risk.industry_exposures.map((item) => {
						const pct = Math.max(0, Math.min(100, item.weight * 100));
						return (
							<div key={item.label} className="space-y-0.5">
								<div className="flex items-center justify-between gap-2">
									<span className="font-medium text-(--text-primary)">
										{item.label}（{item.position_count} 只）
									</span>
									<span className="font-data tabular-nums text-(--text-secondary)">
										{(item.weight * 100).toFixed(1)}% · ¥
										{new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 0 }).format(item.market_value)}
									</span>
								</div>
								<svg viewBox="0 0 100 5" preserveAspectRatio="none" className="h-1.5 w-full" aria-hidden="true">
									<rect x={0} y={0} width={100} height={5} fill="var(--risk-gauge-track)" />
									<rect x={0} y={0} width={pct} height={5} fill="var(--chart-combo-manual)" />
								</svg>
							</div>
						);
					})}
				</div>
			)}
		</section>
	);
}

export function PositionsTable({
	historicalCutoff,
	pricing,
	labels,
	snapshot,
	liveQuotes,
	liveQuotesActive,
	liveQuotesFetching,
	planByInstrumentId,
}: {
	readonly historicalCutoff: string | null;
	readonly pricing: PositionPricing | undefined;
	readonly labels: InstrumentLabels;
	readonly snapshot: ManualAccountLedger["snapshot"];
	readonly liveQuotes: ReadonlyMap<number, LiveQuoteItemResponse>;
	readonly liveQuotesActive: boolean;
	readonly liveQuotesFetching: boolean;
	readonly planByInstrumentId: ReadonlyMap<number, SignalPlanDetailResponse>;
}) {
	return (
		<section className="space-y-2">
			<header className="flex flex-wrap items-center justify-between gap-2">
				<div className="flex items-center gap-2">
					<h2 className="text-sm font-semibold text-(--text-primary)">{historicalCutoff ? "历史持仓" : "当前持仓"}</h2>
					{historicalCutoff && (
						<span className="text-xs text-(--text-secondary)">
							交易截至 {snapshot.as_of} · 仅计 {historicalCutoff} 已登记的流水 · 深度复盘按最新修订，可能含事后补录
						</span>
					)}
					{liveQuotesActive && (
						<span
							data-testid="accounts-live-reference-badge"
							className="rounded-(--radius-2) bg-(--brand-accent-subtle) px-1.5 py-0.5 text-xs font-medium text-(--brand-accent-stamp-fg)"
						>
							盘中实时参考{liveQuotesFetching ? " · 刷新中" : ""}
						</span>
					)}
				</div>
				<span className="font-data text-xs text-(--text-tertiary)">{snapshot.positions.length} 只</span>
			</header>
			<DittoTable
				tableId="manual-account-positions"
				caption="手工账户持仓"
				tableAriaLabel="手工账户持仓"
				rows={snapshot.positions}
				columns={
					[
						{
							id: "instrument_id",
							header: "标的",
							sticky: true,
							alwaysVisible: true,
							sortable: true,
							sortKey: "instrument_id",
							render: (p) => {
								const plan = planByInstrumentId.get(p.instrument_id);
								return (
									<div className="flex flex-col gap-0.5">
										<span className="font-semibold select-text">{instrumentCaption(labels, p.instrument_id)}</span>
										{plan && (
											<span
												data-testid={`manual-position-plan-progress-${p.instrument_id}`}
												className="font-data text-xs text-(--brand-accent)"
											>
												{formatPlanProgressShort(plan.progress)}
											</span>
										)}
									</div>
								);
							},
						},
						{
							id: "quantity",
							header: historicalCutoff ? "当时数量 / 可用" : "数量 / 可用",
							numeric: true,
							accessor: (p) => Number(p.quantity),
							render: (p) => `${formatQuantity(p.quantity)} / ${formatQuantity(p.available_quantity)}`,
						},
						{
							id: "cost",
							header: snapshot.valuation_complete ? "成本 / 估值" : "成本单价",
							numeric: true,
							render: (p) => {
								const live = liveQuotesActive ? liveQuotes.get(p.instrument_id) : undefined;
								return (
									<div className="flex flex-col items-end">
										<span>{snapshot.valuation_complete ? `${p.average_cost} / ${p.last_price}` : p.average_cost}</span>
										{live && (
											<span
												data-testid={`manual-position-live-${p.instrument_id}`}
												className="font-data text-xs text-(--brand-accent)"
											>
												实时 {live.last_price.toFixed(2)}
											</span>
										)}
									</div>
								);
							},
						},
						{
							id: "market_value",
							header: snapshot.valuation_complete ? "市值" : "持仓成本",
							numeric: true,
							sortable: true,
							accessor: (p) => Number(p.market_value),
							render: (p) => (
								<div className="flex flex-col items-end">
									{formatMoney(p.market_value)}
									{pricing && (
										<span className="text-xs text-(--text-secondary)">
											七项期末 · {pricing.labels.get(p.instrument_id)}
										</span>
									)}
								</div>
							),
						},
						{
							id: "pnl",
							header: "已实现 / 未实现",
							numeric: true,
							render: (p) =>
								`${formatMoney(p.realized_pnl)} / ${snapshot.valuation_complete ? formatMoney(p.unrealized_pnl) : "未估值"}`,
						},
						{
							id: "fees",
							header: "费用",
							numeric: true,
							accessor: (p) => Number(p.total_fees),
							render: (p) => formatMoney(p.total_fees),
						},
					] satisfies readonly DittoTableColumn<(typeof snapshot.positions)[number]>[]
				}
				getRowKey={(p) => String(p.instrument_id)}
				showPresetBar={false}
				emptyMessage={historicalCutoff ? "此时点未见持仓。" : "暂无持仓；可在右侧登记期初持仓或买入成交。"}
			/>
		</section>
	);
}
