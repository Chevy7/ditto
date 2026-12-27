import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { describeApiError } from "@/lib/api-error-text";
import { CONSOLIDATED_MANUAL_ACCOUNT_ID, recordManualAccountEvent } from "../../api/manual-accounts";
import { tradingKeys } from "../../api/query-keys";
import type { PendingCorporateActionViewModel } from "../model/account-trust-view-model";
import { formatMoney, formatQuantity } from "./manual-account-positions-table";

const KIND_LABEL: Readonly<Record<PendingCorporateActionViewModel["actionKind"], string>> = {
	cash_dividend: "100% 税前派息",
	stock_distribution: "送转股登记",
	dividend_tax_withholding: "FIFO 红利税补扣",
	dividend_tax_manual_verify: "红利税基待人工核实",
};

const BUCKET_LABEL: Readonly<Record<NonNullable<PendingCorporateActionViewModel["holdingPeriodBucket"]>, string>> = {
	le_1m: "≤1个月 (20%)",
	gt_1m_le_1y: "1个月~1年 (10%)",
	gt_1y: ">1年 (免税)",
};

function pendingAmount(item: PendingCorporateActionViewModel) {
	if (item.actionKind === "dividend_tax_manual_verify") return "实扣金额待核";
	if (item.suggestedEventType === "split") return `+${formatQuantity(item.suggestedQuantity)} 股`;
	const sign = item.actionKind === "dividend_tax_withholding" ? "−" : "";
	return `${sign}¥${formatMoney(item.suggestedGrossAmount)}`;
}

/**
 * Actionable confirmation card for unbooked Manual ex-date dividends/splits
 * and sell-date `财税〔2015〕101号` FIFO dividend tax deductions.
 * One-click booking submits directly to the idempotent Manual event journal.
 */
export function PendingCorporateActionsCard({
	items,
	asOfDate,
	compact = false,
	onBooked,
}: {
	readonly items: readonly PendingCorporateActionViewModel[];
	readonly asOfDate: string;
	readonly compact?: boolean;
	readonly onBooked?: (() => void) | undefined;
}) {
	const queryClient = useQueryClient();
	const [busyId, setBusyId] = useState<string | null>(null);
	const [errorText, setErrorText] = useState<string | null>(null);
	const [manualTaxAmounts, setManualTaxAmounts] = useState<Readonly<Record<string, string>>>({});

	const bookMutation = useMutation({
		mutationFn: async ({
			item,
			overrideGrossAmount,
		}: {
			readonly item: PendingCorporateActionViewModel;
			readonly overrideGrossAmount?: string;
		}) => {
			setBusyId(item.actionId);
			setErrorText(null);
			const receipt = await recordManualAccountEvent(item.accountId, {
				actor: "local-user",
				attachment_refs: [],
				event_type: item.suggestedEventType,
				trade_date: item.eventDate,
				settlement_date: item.eventDate,
				idempotency_key: item.idempotencyKey,
				instrument_id: item.instrumentId,
				quantity: item.suggestedQuantity,
				price: "0.0000",
				gross_amount: overrideGrossAmount ?? item.suggestedGrossAmount,
				fees: "0.00",
				tax: "0.00",
				note: overrideGrossAmount === "0.00" ? `${item.explanation}（人工确认实扣 0.00 元核销）` : item.explanation,
			});
			return { item, receipt };
		},
		onSuccess: async ({ item }) => {
			await Promise.all([
				queryClient.invalidateQueries({ queryKey: ["pending-corporate-actions"] }),
				queryClient.invalidateQueries({ queryKey: ["account-performance-summary"] }),
				queryClient.invalidateQueries({ queryKey: tradingKeys.manualLedger(item.accountId, asOfDate) }),
				queryClient.invalidateQueries({
					queryKey: tradingKeys.manualLedger(CONSOLIDATED_MANUAL_ACCOUNT_ID, asOfDate),
				}),
				queryClient.invalidateQueries({ queryKey: ["today", "summary"] }),
			]);
			onBooked?.();
		},
		onError: (err) => {
			setErrorText(describeApiError(err));
		},
		onSettled: () => {
			setBusyId(null);
		},
	});

	const posted = bookMutation.data;
	const first = items[0];
	if (!first && !posted) return null;
	return (
		<>
			{posted && (
				<div
					data-testid="pending-ca-receipt"
					className="flex flex-wrap items-center gap-x-3 border-b border-(--border-subtle) px-4 py-1.5 text-sm"
				>
					<p role="status" className="font-tabular">
						{posted.receipt.status === "replayed" ? "此前已入账，本次未重复记账" : "已入账"} · {posted.item.accountName}{" "}
						· {posted.item.instrumentName} {posted.item.ticker} · {KIND_LABEL[posted.item.actionKind]}
						{posted.receipt.event?.net_cash != null
							? ` · 净现金 ¥${formatMoney(posted.receipt.event.net_cash)}`
							: " · 净现金待核"}
						{posted.item.suggestedEventType === "split" && posted.receipt.event?.quantity != null
							? ` · 数量 ${formatQuantity(posted.receipt.event.quantity)} 股`
							: ""}
					</p>
					<details className="break-all text-(--text-secondary)">
						<summary className="cursor-pointer">审计编号</summary>事件 {posted.receipt.event?.event_id ?? "待核"} ·
						公司行为 {posted.item.actionId}
					</details>
					<Button type="button" variant="outline" size="xs" onClick={() => bookMutation.reset()}>
						收起回执
					</Button>
				</div>
			)}
			{first && (
				<details
					aria-label="待确认派息与红利税"
					data-testid="pending-corporate-actions-card"
					className={
						compact
							? "border-b border-(--border-subtle) bg-(--risk-medium-bg)/40 px-4 py-1 text-sm"
							: "mx-4 my-1 rounded-(--radius-3) border border-(--risk-medium-fg)/30 bg-(--risk-medium-bg)/30 px-3 py-1 text-sm"
					}
				>
					<summary className="flex cursor-pointer list-none flex-wrap items-center justify-between gap-2 select-none">
						<span className="font-semibold text-(--text-primary)">
							待确认公司行为与红利税 ({items.length}) · {first.instrumentName} {first.ticker} ·{" "}
							{KIND_LABEL[first.actionKind]} {pendingAmount(first)}
							{items.length > 1 ? ` · 另 ${items.length - 1} 笔` : ""}
						</span>
						<span className="text-(--text-tertiary)">派息日 100% 税前入账 · 卖出按 FIFO 补扣</span>
					</summary>

					{errorText && (
						<p role="alert" data-testid="pending-ca-error" className="mt-1 text-(--risk-critical-fg)">
							入账失败：{errorText}
						</p>
					)}

					<div className="mt-2 divide-y divide-(--border-subtle)">
						{items.map((item) => (
							<div
								key={item.actionId}
								data-testid={`pending-ca-row-${item.actionKind}`}
								className="flex flex-wrap items-center justify-between gap-2 py-1.5"
							>
								<div className="min-w-0 space-y-0.5">
									<div className="flex flex-wrap items-center gap-1.5 font-data">
										<span className="rounded-(--radius-2) border border-(--border-default) bg-(--surface-panel-base) px-1.5 py-0.5 text-xs font-medium text-(--text-primary)">
											{KIND_LABEL[item.actionKind]}
										</span>
										<span className="font-semibold text-(--text-primary)">
											{item.ticker} {item.instrumentName}
										</span>
										<span className="font-tabular text-(--text-tertiary)">{item.eventDate}</span>
										<span className="text-(--text-tertiary)">· {item.accountName}</span>
										{item.holdingPeriodBucket && (
											<span className="rounded-(--radius-2) bg-(--surface-panel-base) px-1.5 py-0.5 font-tabular text-xs text-(--risk-medium-fg)">
												{BUCKET_LABEL[item.holdingPeriodBucket]}
											</span>
										)}
									</div>
									<p className="text-(--text-secondary)">{item.explanation}</p>
								</div>

								<div className="flex shrink-0 flex-wrap items-center gap-2">
									{item.actionKind === "dividend_tax_manual_verify" ? (
										(() => {
											const rawVal = (manualTaxAmounts[item.actionId] ?? "").trim();
											const parsedNum = Number(rawVal);
											const roundedNum = Number.isFinite(parsedNum) ? Number(parsedNum.toFixed(2)) : 0;
											const canBookPositive = rawVal !== "" && roundedNum > 0;
											return (
												<>
													<input
														aria-label="交割单实扣红利税额"
														data-testid={`pending-ca-manual-tax-input-${item.actionId}`}
														type="number"
														step="0.01"
														min="0.01"
														placeholder="实扣税额"
														value={manualTaxAmounts[item.actionId] ?? ""}
														onChange={(e) => {
															const val = e.currentTarget.value;
															setManualTaxAmounts((prev) => ({ ...prev, [item.actionId]: val }));
														}}
														className="h-7 w-24 rounded-(--radius-2) border border-(--border-subtle) bg-(--surface-panel-base) px-2 font-tabular text-xs text-(--text-primary)"
													/>
													<Button
														type="button"
														size="xs"
														variant="outline"
														data-testid={`pending-ca-book-${item.actionId}`}
														disabled={busyId !== null || !canBookPositive}
														onClick={() =>
															bookMutation.mutate({
																item,
																overrideGrossAmount: parsedNum.toFixed(2),
															})
														}
													>
														{busyId === item.actionId ? "入账中…" : "按实扣入账"}
													</Button>
													<Button
														type="button"
														size="xs"
														variant="ghost"
														data-testid={`pending-ca-zero-close-${item.actionId}`}
														disabled={busyId !== null}
														onClick={() => bookMutation.mutate({ item, overrideGrossAmount: "0.00" })}
													>
														确认实扣 0 元核销
													</Button>
												</>
											);
										})()
									) : (
										<>
											<span className="font-tabular font-semibold text-(--text-primary)">{pendingAmount(item)}</span>
											<Button
												type="button"
												size="xs"
												variant="outline"
												data-testid={`pending-ca-book-${item.actionId}`}
												disabled={busyId !== null}
												onClick={() => bookMutation.mutate({ item })}
											>
												{busyId === item.actionId ? "入账中…" : "一键确认入账"}
											</Button>
										</>
									)}
								</div>
							</div>
						))}
					</div>
				</details>
			)}
		</>
	);
}
