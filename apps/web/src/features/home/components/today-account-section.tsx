import { Link } from "@tanstack/react-router";
import type { KeyboardEvent as ReactKeyboardEvent } from "react";
import { useMemo, useState } from "react";
import { ContributionBar } from "@/components/data/contribution-bar";
import { pctDirectionClass } from "@/lib/format-market";
import {
	adaptTodayAccountPnl,
	formatSignedCny,
	type TodayAccountPnlResponse,
	type TodayHoldingContributionViewModel,
} from "../api/today-summary";

export interface TodayAccountSectionProps {
	readonly accountPnl: TodayAccountPnlResponse | null;
	readonly accountsDegraded?: boolean;
	readonly activeInstrumentId: number | null;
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
}

function directionArrow(value: number): string {
	if (value > 0) return "▲ ";
	if (value < 0) return "▼ ";
	return "";
}

export function TodayAccountSection({
	accountPnl,
	accountsDegraded = false,
	activeInstrumentId,
	onFocusInstrument,
	onOpenInstrument,
	onToggleQuickChart,
}: TodayAccountSectionProps) {
	const [reconcileOpen, setReconcileOpen] = useState(false);

	const vm = useMemo(() => adaptTodayAccountPnl(accountPnl), [accountPnl]);
	const contributions = vm?.contributions ?? [];

	const maxAbsContribution = useMemo(() => {
		let maxVal = 0;
		for (const item of contributions) {
			const val = Math.abs(item.preFeePnl);
			if (val > maxVal) maxVal = val;
		}
		return maxVal;
	}, [contributions]);

	const ledgerTo = vm?.accountKind === "paper" ? ("/portfolio/paper" as const) : ("/portfolio/manual" as const);

	const handleRowKeyDown = (
		event: ReactKeyboardEvent<HTMLTableRowElement>,
		item: TodayHoldingContributionViewModel,
	) => {
		if (event.key === " " || event.key === "Spacebar") {
			event.preventDefault();
			onToggleQuickChart(
				{
					instrumentId: item.instrumentId,
					ticker: item.tsCode,
					name: item.name,
					observeDate: vm?.asOf ?? null,
				},
				event.currentTarget,
			);
			return;
		}
		if (event.key === "Enter" && onOpenInstrument) {
			const tag = (event.target as HTMLElement | null)?.tagName?.toUpperCase();
			if (tag !== "A" && tag !== "BUTTON") {
				event.preventDefault();
				onOpenInstrument(item.instrumentId, vm?.asOf ?? null);
			}
		}
	};

	return (
		<section
			data-info-level="l1"
			data-info-unit="today-account-pnl"
			data-testid="today-account-section"
			className="grid grid-cols-1 gap-x-6 gap-y-4 border-t border-(--color-border-subtle) px-(--density-gutter) py-4 sm:grid-cols-[clamp(156px,16vw,216px)_minmax(0,1fr)]"
		>
			{/* Left column: section icon + title + 24px primary readout + account context + link */}
			<div className="flex flex-col gap-2">
				<div className="flex items-center gap-1.5 text-sm font-medium text-(--color-foreground)">
					<svg
						width={16}
						height={16}
						viewBox="0 0 20 20"
						fill="none"
						stroke="currentColor"
						strokeWidth={2}
						aria-hidden="true"
						className="shrink-0 text-(--icon-primary)"
					>
						<path d="M3 15V6.5A1.5 1.5 0 0 1 4.5 5h11A1.5 1.5 0 0 1 17 6.5V15a1.5 1.5 0 0 1-1.5 1.5h-11A1.5 1.5 0 0 1 3 15Z" />
						<path d="M3 9h14" />
					</svg>
					<h2>当日持仓损益</h2>
				</div>

				{vm ? (
					<>
						<div
							data-testid="today-account-pnl-primary"
							className={`font-data text-2xl font-medium max-[600px]:text-xl ${pctDirectionClass(vm.dailyHoldingPnlAfterFees)}`}
						>
							<span className="sr-only">当日扣费后持仓损益</span>
							{formatSignedCny(vm.dailyHoldingPnlAfterFees)}
							<span className="ml-1 font-sans text-xs font-normal text-(--color-foreground-tertiary)">元</span>
						</div>
						<p className="text-xs text-(--color-foreground-secondary)">
							{vm.accountName} · 估值日 <span className="font-data">{vm.asOf}</span>
						</p>
						<p className="text-xs text-(--color-foreground-tertiary)">扣费后持仓损益（不含外部出入金）</p>
						{!vm.valuationComplete && (
							<p
								role="status"
								data-testid="today-valuation-incomplete"
								className="rounded-(--radius-sm) border border-(--border-warning) bg-(--feedback-banner-warning-bg) px-2 py-1 text-xs text-(--text-warning)"
							>
								估值不完整：缺失 {vm.missingPriceInstruments.length} 只持仓收盘价（ID:{" "}
								{vm.missingPriceInstruments.join(", ") || "未知"}）
							</p>
						)}
						<div className="flex flex-wrap items-center gap-3 pt-0.5 text-xs">
							<button
								type="button"
								data-testid="today-reconciliation-toggle"
								aria-expanded={reconcileOpen}
								onClick={() => setReconcileOpen((prev) => !prev)}
								className="text-(--text-link) underline underline-offset-2 hover:text-(--text-link-hover)"
							>
								{reconcileOpen ? "收起权益对账" : "展开损益与权益对账"}
							</button>
							<Link
								to={ledgerTo}
								className="text-(--color-foreground-secondary) underline underline-offset-2 hover:text-(--color-foreground)"
							>
								账户账本 →
							</Link>
						</div>
					</>
				) : (
					<div className="space-y-1.5">
						<p className="font-data text-2xl font-medium text-(--color-foreground-tertiary) max-[600px]:text-xl">—</p>
						<p className="text-xs text-(--color-foreground-tertiary)">尚未绑定有估值记录的手工或模拟账户。</p>
						<Link to="/portfolio/manual" className="text-xs text-(--text-link) underline underline-offset-2">
							前往组合建账 →
						</Link>
					</div>
				)}

				<div className="pt-1 text-xs text-(--color-foreground-tertiary)">
					<Link to="/system/settings" className="underline underline-offset-2 hover:text-(--color-foreground)">
						偏好设置切换首页默认账户
					</Link>
				</div>

				{accountsDegraded && (
					<p role="status" data-testid="today-accounts-degraded" className="text-xs text-(--text-warning)">
						部分账户目录读取失败，已按服务端默认账户口径展示。
					</p>
				)}
			</div>

			{/* Right column: directional contribution table + inline reconciliation */}
			<div className="min-w-0 space-y-3">
				{vm && contributions.length > 0 ? (
					<div className="overflow-x-auto">
						<table className="w-full border-collapse text-xs">
							<caption className="sr-only">持仓当日损益贡献明细</caption>
							<thead>
								<tr className="h-(--density-header-height) border-b border-(--color-border) text-(--color-foreground-tertiary)">
									<th scope="col" className="py-1.5 pr-3 text-left font-medium">
										标的
									</th>
									<th scope="col" className="w-[40%] px-3 py-1.5 text-center font-medium">
										贡献图（0 轴）
									</th>
									<th scope="col" className="py-1.5 pl-3 text-right font-medium">
										当日税前贡献
									</th>
								</tr>
							</thead>
							<tbody>
								{contributions.map((item) => {
									const isSelected = activeInstrumentId === item.instrumentId;
									return (
										<tr
											key={item.instrumentId}
											tabIndex={0}
											data-testid={`today-contribution-row-${item.instrumentId}`}
											data-selected={isSelected ? "true" : undefined}
											onClick={() => onFocusInstrument(item.instrumentId)}
											onKeyDown={(event) => handleRowKeyDown(event, item)}
											className="h-(--density-row-height) cursor-pointer border-b border-(--color-border-subtle) transition-colors hover:bg-(--color-interaction-hover-subtle-bg)"
										>
											<td className="py-1.5 pr-3">
												<div className="flex items-baseline gap-2">
													<Link
														to="/instruments/$id"
														params={{ id: String(item.instrumentId) }}
														search={{
															tab: "chart",
															...(vm.asOf ? { observeDate: vm.asOf } : {}),
														}}
														className="font-medium text-(--color-foreground) hover:text-(--text-link)"
													>
														{item.name}
													</Link>
													<span className="font-data text-(--color-foreground-tertiary)">{item.tsCode}</span>
												</div>
											</td>
											<td className="w-[40%] px-3 py-1.5">
												<ContributionBar
													value={item.preFeePnl}
													maxAbsValue={maxAbsContribution}
													label={`${item.name} 当日贡献 ${formatSignedCny(item.preFeePnl)} 元`}
												/>
											</td>
											<td
												className={`py-1.5 pl-3 text-right font-data font-medium ${pctDirectionClass(item.preFeePnl)}`}
											>
												{directionArrow(item.preFeePnl)}
												{formatSignedCny(item.preFeePnl)} 元
											</td>
										</tr>
									);
								})}
							</tbody>
						</table>
					</div>
				) : (
					<p className="py-2 text-xs text-(--color-foreground-tertiary)">
						{vm ? "当日该账户无持仓或成交贡献记录。" : "暂无可展示的账户持仓贡献。"}
					</p>
				)}

				{/* Inline reconciliation expandable (+390 holding P&L vs +1,390 equity change) */}
				{vm && reconcileOpen && (
					<div
						data-testid="today-reconciliation-detail"
						className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-muted) p-3 text-xs"
					>
						<div className="mb-2 flex flex-wrap items-center justify-between gap-2 border-b border-(--color-border-subtle) pb-2">
							<span className="font-medium text-(--color-foreground)">
								损益与权益恒等式对账（{vm.prevAsOf ?? "期初"} → {vm.asOf}）
							</span>
							<span
								className={
									vm.reconciles && vm.valuationComplete
										? "font-data text-(--text-success)"
										: "font-data text-(--text-warning)"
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
							{/* Column A: Holding P&L after fees */}
							<div className="space-y-1.5">
								<p className="font-medium text-(--color-foreground-secondary)">一、当日扣费后持仓损益</p>
								{contributions.map((item) => (
									<div key={`rec-${item.instrumentId}`} className="flex justify-between gap-2">
										<span className="text-(--color-foreground-tertiary)">
											{item.name}（已卖 {formatSignedCny(item.soldContribution)} / 留仓{" "}
											{formatSignedCny(item.heldContribution)}）
										</span>
										<span className={`font-data ${pctDirectionClass(item.preFeePnl)}`}>
											{formatSignedCny(item.preFeePnl)} 元
										</span>
									</div>
								))}
								<div className="flex justify-between gap-2 border-t border-(--color-border-subtle) pt-1">
									<span className="text-(--color-foreground-tertiary)">税前持仓贡献小计</span>
									<span className="font-data text-(--color-foreground)">{formatSignedCny(vm.grossHoldingPnl)} 元</span>
								</div>
								<div className="flex justify-between gap-2">
									<span className="text-(--color-foreground-tertiary)">已记录费用与税费（单次计提）</span>
									<span className="font-data text-(--color-foreground-secondary)">
										{formatSignedCny(vm.feesAndTaxes)} 元
									</span>
								</div>
								<div className="flex justify-between gap-2 border-t border-(--color-border) pt-1.5 font-medium">
									<span className="text-(--color-foreground)">当日扣费后持仓损益</span>
									<span className={`font-data ${pctDirectionClass(vm.dailyHoldingPnlAfterFees)}`}>
										{formatSignedCny(vm.dailyHoldingPnlAfterFees)} 元
									</span>
								</div>
							</div>

							{/* Column B: Equity change side-by-side */}
							<div className="space-y-1.5 border-t border-(--color-border-subtle) pt-3 md:border-t-0 md:border-l md:pt-0 md:pl-4">
								<p className="font-medium text-(--color-foreground-secondary)">二、总权益增量并列核对</p>
								<div className="flex justify-between gap-2">
									<span className="text-(--color-foreground-tertiary)">当日扣费后持仓损益</span>
									<span className={`font-data ${pctDirectionClass(vm.dailyHoldingPnlAfterFees)}`}>
										{formatSignedCny(vm.dailyHoldingPnlAfterFees)} 元
									</span>
								</div>
								<div className="flex justify-between gap-2">
									<span className="text-(--color-foreground-tertiary)">净外部出入金</span>
									<span className="font-data text-(--color-foreground)">{formatSignedCny(vm.netExternalFlow)} 元</span>
								</div>
								{vm.netSecurityTransfers !== 0 && (
									<div className="flex justify-between gap-2">
										<span className="text-(--color-foreground-tertiary)">净证券转入/转出</span>
										<span className="font-data text-(--color-foreground)">
											{formatSignedCny(vm.netSecurityTransfers)} 元
										</span>
									</div>
								)}
								{vm.cashIncome !== 0 && (
									<div className="flex justify-between gap-2">
										<span className="text-(--color-foreground-tertiary)">股息与现金收益</span>
										<span className="font-data text-(--color-foreground)">{formatSignedCny(vm.cashIncome)} 元</span>
									</div>
								)}
								<div className="flex justify-between gap-2 border-t border-(--color-border) pt-1.5 font-medium">
									<span className="text-(--color-foreground)">权益增量（不冒充持仓损益）</span>
									<span className="font-data text-(--color-foreground)">{formatSignedCny(vm.equityChange)} 元</span>
								</div>
								<div className="flex justify-between gap-2 pt-1 text-(--color-foreground-tertiary)">
									<span>前日权益 → 当日权益</span>
									<span className="font-data">
										{vm.prevEquity.toLocaleString("en-US", { minimumFractionDigits: 2 })} →{" "}
										{vm.currEquity.toLocaleString("en-US", { minimumFractionDigits: 2 })}
									</span>
								</div>
							</div>
						</div>
					</div>
				)}
			</div>
		</section>
	);
}
