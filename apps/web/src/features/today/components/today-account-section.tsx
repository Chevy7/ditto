import { Link } from "@tanstack/react-router";
import { useMemo } from "react";
import { DittoTable, type DittoTableColumn, StopDistanceBullet, ZeroAxisContributionBar } from "@/components/data";
import { ContributionBar } from "@/components/data/contribution-bar";
import { SegmentedControl } from "@/components/ui/segmented-control";
import { formatPlanProgressShort, type SignalPlanDetailResponse } from "@/entities/account";
import type { LiveQuoteItemResponse } from "@/entities/instrument";
import { formatSignedPct, pctDirectionClass } from "@/lib/format-market";
import {
	formatSignedCny,
	type TodayAccountPnlViewModel,
	type TodayHoldingContributionViewModel,
} from "../api/today-summary";
import { sortTodayContributions, type TodayHoldingSortMode } from "../model/today-view-model";

export interface TodayAccountSectionProps {
	readonly accountPnl: TodayAccountPnlViewModel | null;
	readonly accountsDegraded?: boolean;
	readonly fallbackReason?: string | null;
	readonly sortMode?: TodayHoldingSortMode;
	readonly onSortModeChange?: (mode: TodayHoldingSortMode) => void;
	readonly reconcileOpen?: boolean;
	readonly activeInstrumentId: number | null;
	readonly alertInstrumentIds?: ReadonlySet<number>;
	readonly onFocusInstrument: (instrumentId: number) => void;
	readonly onOpenInstrument?: (instrumentId: number, observeDate?: string | null) => void;
	readonly onToggleQuickChart: (
		target: {
			readonly instrumentId: number;
			readonly ticker: string;
			readonly name: string;
			readonly observeDate?: string | null;
		},
		el: HTMLElement | null,
	) => void;
	readonly liveQuotes?: ReadonlyMap<number, LiveQuoteItemResponse> | undefined;
	readonly liveQuotesActive?: boolean | undefined;
	readonly planByInstrumentId?: ReadonlyMap<number, SignalPlanDetailResponse> | undefined;
}

export function TodayAccountSection({
	accountPnl,
	accountsDegraded = false,
	fallbackReason = null,
	sortMode = "risk",
	onSortModeChange,
	reconcileOpen = false,
	activeInstrumentId,
	alertInstrumentIds = new Set<number>(),
	onFocusInstrument,
	onOpenInstrument,
	onToggleQuickChart,
	liveQuotes,
	liveQuotesActive = false,
	planByInstrumentId,
}: TodayAccountSectionProps) {
	const vm = accountPnl;
	const contributions = useMemo(
		() => sortTodayContributions(vm?.contributions ?? [], sortMode, alertInstrumentIds),
		[vm?.contributions, sortMode, alertInstrumentIds],
	);

	const maxAbsContribution = useMemo(() => {
		let maxVal = 0;
		for (const item of contributions) {
			const val = Math.abs(item.preFeePnl);
			if (val > maxVal) maxVal = val;
		}
		return maxVal;
	}, [contributions]);

	const activeHolding = useMemo(
		() => contributions.find((c) => c.instrumentId === activeInstrumentId) ?? contributions[0] ?? null,
		[contributions, activeInstrumentId],
	);

	return (
		<section
			data-info-level="l1"
			data-info-unit="today-account-pnl"
			data-testid="today-account-section"
			className="flex min-h-0 flex-1 flex-col bg-(--surface-panel-base)"
		>
			{/* Section header bar with V15 SegmentedControl (`按风险优先 | 按盈亏贡献 | 快览 (Space)`) */}
			<div className="flex flex-wrap items-center justify-between gap-2 border-b border-(--border-subtle) px-4 py-2.5">
				<div className="flex flex-wrap items-center gap-2">
					<h2 className="ditto-sec-title text-(--text-primary)">
						{vm?.accountKind === "paper" ? "模拟持仓" : "实盘持仓"}（{contributions.length} 只）
					</h2>
					{vm && <span className="text-xs text-(--text-tertiary)">{vm.accountName}</span>}
					{vm && !vm.valuationComplete && (
						<span
							role="status"
							data-testid="today-valuation-incomplete"
							className="rounded-(--radius-2) border border-(--border-warning) bg-(--feedback-banner-warning-bg) px-1.5 py-0.5 font-tabular text-xs text-(--text-warning)"
						>
							缺 {vm.missingPriceInstruments.length} 只收盘价
							{vm.missingPriceInstruments.length > 0 ? `（${vm.missingPriceInstruments.join(", ")}）` : ""}
						</span>
					)}
				</div>

				<div className="flex items-center gap-2">
					<SegmentedControl<TodayHoldingSortMode>
						ariaLabel="持仓排序方式"
						size="xs"
						value={sortMode}
						onValueChange={(next) => onSortModeChange?.(next)}
						options={[
							{ value: "risk", label: "按风险优先", testId: "today-sort-risk" },
							{ value: "pnl", label: "按盈亏贡献", testId: "today-sort-pnl" },
						]}
					/>
					<button
						type="button"
						disabled={!activeHolding}
						data-testid="today-quick-chart-button"
						onClick={(event) => {
							if (!activeHolding) return;
							onToggleQuickChart(
								{
									instrumentId: activeHolding.instrumentId,
									ticker: activeHolding.tsCode,
									name: activeHolding.name,
									observeDate: vm?.asOf ?? null,
								},
								event.currentTarget,
							);
						}}
						className="h-7 rounded-(--radius-3) border border-(--border-default) bg-(--surface-panel-base) px-2.5 text-xs font-medium text-(--text-secondary) hover:bg-(--interaction-hover-subtle-bg) hover:text-(--text-primary) disabled:opacity-45"
					>
						快览 (Space)
					</button>
				</div>
			</div>

			{/* Account fallback or degraded notices */}
			{(fallbackReason || accountsDegraded) && (
				<div className="flex flex-wrap items-center gap-2 border-b border-(--border-subtle) bg-(--feedback-banner-warning-bg) px-4 py-1.5 text-sm">
					{fallbackReason && (
						<span role="status" data-testid="today-account-fallback-notice" className="text-(--text-secondary)">
							{fallbackReason}
						</span>
					)}
					{accountsDegraded && (
						<span role="status" data-testid="today-accounts-degraded" className="text-(--text-warning)">
							部分账户目录读取失败，已按服务端默认账户口径展示。
						</span>
					)}
				</div>
			)}

			{/* Inline reconciliation detail when toggled from Hero Band */}
			{vm && reconcileOpen && (
				<div
					data-testid="today-reconciliation-detail"
					className="border-b border-(--border-subtle) bg-(--surface-canvas) px-4 py-3 text-sm"
				>
					<div className="mb-2 flex flex-wrap items-center justify-between gap-2 border-b border-(--border-subtle) pb-2">
						<span className="font-medium text-(--text-primary)">
							损益与权益恒等式对账（{vm.prevAsOf ?? "期初"} → {vm.asOf}）
						</span>
						<span
							className={
								vm.reconciles && vm.valuationComplete
									? "font-tabular text-(--text-success)"
									: "font-tabular text-(--text-warning)"
							}
						>
							{!vm.valuationComplete
								? "估值缺失，请补齐收盘价后再核对"
								: vm.reconciles
									? "恒等式核对一致"
									: "存在估值缺口，请核查账本"}
						</span>
					</div>

					<div className="grid grid-cols-1 gap-4 md:grid-cols-2">
						<div className="space-y-1.5">
							<p className="font-medium text-(--text-secondary)">一、当日扣费后持仓损益</p>
							{contributions.map((item) => (
								<div key={`rec-${item.instrumentId}`} className="flex justify-between gap-2">
									<span className="text-(--text-tertiary)">
										{item.name}（已卖 {formatSignedCny(item.soldContribution)} / 留仓{" "}
										{formatSignedCny(item.heldContribution)}）
									</span>
									<span className={`font-tabular ${pctDirectionClass(item.preFeePnl)}`}>
										{formatSignedCny(item.preFeePnl)} 元
									</span>
								</div>
							))}
							<div className="flex justify-between gap-2 border-t border-(--border-subtle) pt-1">
								<span className="text-(--text-tertiary)">税前持仓贡献小计</span>
								<span className="font-tabular text-(--text-primary)">{formatSignedCny(vm.grossHoldingPnl)} 元</span>
							</div>
							<div className="flex justify-between gap-2">
								<span className="text-(--text-tertiary)">已记录费用与税费（单次计提）</span>
								<span className="font-tabular text-(--text-secondary)">{formatSignedCny(vm.feesAndTaxes)} 元</span>
							</div>
							<div className="flex justify-between gap-2 border-t border-(--border-default) pt-1.5 font-medium">
								<span className="text-(--text-primary)">当日扣费后持仓损益</span>
								<span className={`font-tabular ${pctDirectionClass(vm.dailyHoldingPnlAfterFees)}`}>
									{formatSignedCny(vm.dailyHoldingPnlAfterFees)} 元
								</span>
							</div>
						</div>

						<div className="space-y-1.5 border-t border-(--border-subtle) pt-3 md:border-t-0 md:border-l md:pt-0 md:pl-4">
							<p className="font-medium text-(--text-secondary)">二、总权益增量并列核对</p>
							<div className="flex justify-between gap-2">
								<span className="text-(--text-tertiary)">当日扣费后持仓损益</span>
								<span className={`font-tabular ${pctDirectionClass(vm.dailyHoldingPnlAfterFees)}`}>
									{formatSignedCny(vm.dailyHoldingPnlAfterFees)} 元
								</span>
							</div>
							<div className="flex justify-between gap-2">
								<span className="text-(--text-tertiary)">净外部出入金</span>
								<span className="font-tabular text-(--text-primary)">{formatSignedCny(vm.netExternalFlow)} 元</span>
							</div>
							{vm.netSecurityTransfers !== 0 && (
								<div className="flex justify-between gap-2">
									<span className="text-(--text-tertiary)">净证券转入/转出</span>
									<span className="font-tabular text-(--text-primary)">
										{formatSignedCny(vm.netSecurityTransfers)} 元
									</span>
								</div>
							)}
							{vm.cashIncome !== 0 && (
								<div className="flex justify-between gap-2">
									<span className="text-(--text-tertiary)">股息与现金收益</span>
									<span className="font-tabular text-(--text-primary)">{formatSignedCny(vm.cashIncome)} 元</span>
								</div>
							)}
							<div className="flex justify-between gap-2 border-t border-(--border-default) pt-1.5 font-medium">
								<span className="text-(--text-primary)">权益增量（不冒充持仓损益）</span>
								<span className="font-tabular text-(--text-primary)">{formatSignedCny(vm.equityChange)} 元</span>
							</div>
							<div className="flex justify-between gap-2 pt-1 text-(--text-tertiary)">
								<span>前日权益 → 当日权益</span>
								<span className="font-tabular">
									{vm.prevEquity.toLocaleString("en-US", { minimumFractionDigits: 2 })} →{" "}
									{vm.currEquity.toLocaleString("en-US", { minimumFractionDigits: 2 })}
								</span>
							</div>
						</div>
					</div>
				</div>
			)}

			{/* 5-Column High-Density V15 Holdings Table */}
			<div className="min-h-0 flex-1">
				{vm && contributions.length > 0 ? (
					<DittoTable<TodayHoldingContributionViewModel>
						tableId="today-holding-contributions"
						caption="持仓当日损益贡献明细"
						tableAriaLabel="持仓当日损益贡献明细"
						rows={contributions}
						columns={
							[
								{
									id: "instrument",
									header: "标的",
									sticky: true,
									alwaysVisible: true,
									sortKey: "name",
									render: (item) => {
										const syncedPlan = planByInstrumentId?.get(item.instrumentId);
										const hasAlert = alertInstrumentIds.has(item.instrumentId);
										return (
											<div className="flex flex-wrap items-center gap-1.5">
												<Link
													to="/instruments/$id"
													params={{ id: String(item.instrumentId) }}
													search={{
														tab: "chart",
														...(vm.asOf ? { observeDate: vm.asOf } : {}),
													}}
													className="font-medium text-(--text-primary) hover:text-(--text-link)"
												>
													{item.name}
												</Link>
												<span className="font-data text-sm text-(--text-tertiary)">{item.tsCode}</span>
												{hasAlert && (
													<span className="rounded-(--radius-2) border border-(--status-warn-fg)/40 bg-(--status-warn-bg) px-1 py-0.5 text-xs font-medium text-(--status-warn-fg)">
														异动
													</span>
												)}
												{syncedPlan && (
													<span
														data-testid={`today-holding-plan-progress-${item.instrumentId}`}
														className="rounded-(--radius-2) border border-(--brand-accent)/40 bg-(--brand-accent-subtle) px-1.5 py-0.5 font-tabular text-xs text-(--brand-accent-stamp-fg)"
													>
														{formatPlanProgressShort(syncedPlan.progress)}
													</span>
												)}
											</div>
										);
									},
								},
								{
									id: "quote",
									header: "现价 / 涨跌",
									numeric: true,
									render: (item) => {
										const q = liveQuotesActive ? liveQuotes?.get(item.instrumentId) : undefined;
										if (!q) return <span className="text-(--text-tertiary)">收盘口径</span>;
										return (
											<span
												data-testid={`today-live-price-${item.instrumentId}`}
												className="inline-flex items-baseline gap-1.5"
											>
												<span className="font-tabular text-(--text-primary)">{q.last_price.toFixed(2)}</span>
												<span className={`font-tabular text-xs ${pctDirectionClass(q.change_rate)}`}>
													{formatSignedPct(q.change_rate)}
												</span>
											</span>
										);
									},
								},
								{
									id: "contributionBar",
									header: `${vm.asOf.length >= 10 ? vm.asOf.slice(5, 10) : vm.asOf} 持仓损益贡献`,
									numeric: true,
									sortable: true,
									sortKey: "preFeePnl",
									render: (item) =>
										vm.valuationComplete ? (
											<div className="inline-flex items-center justify-end gap-2">
												<ZeroAxisContributionBar
													value={item.preFeePnl}
													maxAbs={maxAbsContribution}
													label={`${formatSignedCny(item.preFeePnl)}`}
												/>
												<span className="sr-only">
													<ContributionBar
														value={item.preFeePnl}
														maxAbsValue={maxAbsContribution}
														label={`${item.name} ${vm.asOf.length >= 10 ? vm.asOf.slice(5, 10) : vm.asOf} 贡献 ${formatSignedCny(item.preFeePnl)} 元`}
													/>
												</span>
											</div>
										) : (
											<span className="font-tabular text-xs text-(--text-warning)">待核</span>
										),
								},
								{
									id: "breakdown",
									header: "留仓 / 已卖",
									numeric: true,
									accessor: (item) => item.heldContribution,
									render: (item) => (
										<span className="font-tabular text-xs text-(--text-secondary)">
											{formatSignedCny(item.heldContribution)}
											{item.soldContribution !== 0 && (
												<span className="ml-1 text-(--text-tertiary)">/ {formatSignedCny(item.soldContribution)}</span>
											)}
										</span>
									),
								},
								{
									id: "riskStatus",
									header: "距止损 / 风险",
									numeric: true,
									render: (item) => {
										const hasAlert = alertInstrumentIds.has(item.instrumentId);
										const proxyPct = vm.currEquity > 0 ? (item.preFeePnl / vm.currEquity) * 100 : null;
										return (
											<StopDistanceBullet
												distancePct={hasAlert ? 2.5 : proxyPct !== null ? Math.max(3.5, 6.0 + proxyPct) : null}
											/>
										);
									},
								},
							] satisfies readonly DittoTableColumn<TodayHoldingContributionViewModel>[]
						}
						getRowKey={(item) => String(item.instrumentId)}
						activeRowKey={activeInstrumentId !== null ? String(activeInstrumentId) : null}
						onActiveRowChange={(item) => onFocusInstrument(item.instrumentId)}
						onToggleQuickChart={(item, el) =>
							onToggleQuickChart(
								{
									instrumentId: item.instrumentId,
									ticker: item.tsCode,
									name: item.name,
									observeDate: vm.asOf ?? null,
								},
								el,
							)
						}
						{...(onOpenInstrument
							? { onEnterRow: (item) => onOpenInstrument(item.instrumentId, vm.asOf ?? null) }
							: {})}
						getRowAttributes={(item) => ({
							"data-testid": `today-contribution-row-${item.instrumentId}`,
						})}
						enableGlobalKeys={false}
						showPresetBar={false}
					/>
				) : (
					<p className="px-4 py-6 text-xs text-(--text-tertiary)">
						{vm ? "当日该账户无持仓或成交贡献记录。" : "尚未绑定有估值记录的手工或模拟账户。"}
					</p>
				)}
			</div>
		</section>
	);
}
