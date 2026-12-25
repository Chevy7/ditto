import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { describeApiError } from "@/lib/api-error-text";
import { CONSOLIDATED_MANUAL_ACCOUNT_ID, recordManualAccountEvent } from "../../api/manual-accounts";
import { tradingKeys } from "../../api/query-keys";
import type { PendingCorporateActionViewModel } from "../model/account-trust-view-model";

const KIND_LABEL: Readonly<Record<PendingCorporateActionViewModel["actionKind"], string>> = {
	cash_dividend: "100% 税前派息",
	stock_distribution: "送转股登记",
	dividend_tax_withholding: "FIFO 红利税补扣",
};

const BUCKET_LABEL: Readonly<Record<NonNullable<PendingCorporateActionViewModel["holdingPeriodBucket"]>, string>> = {
	le_1m: "≤1个月 (20%)",
	gt_1m_le_1y: "1个月~1年 (10%)",
	gt_1y: ">1年 (免税)",
};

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

	const bookMutation = useMutation({
		mutationFn: async (item: PendingCorporateActionViewModel) => {
			setBusyId(item.actionId);
			setErrorText(null);
			await recordManualAccountEvent(item.accountId, {
				actor: "local-user",
				attachment_refs: [],
				event_type: item.suggestedEventType,
				trade_date: item.eventDate,
				settlement_date: item.eventDate,
				idempotency_key: item.idempotencyKey,
				instrument_id: item.instrumentId,
				quantity: item.suggestedQuantity,
				price: "0.0000",
				gross_amount: item.suggestedGrossAmount,
				fees: "0.00",
				tax: "0.00",
				note: item.explanation,
			});
			return item;
		},
		onSuccess: async (item) => {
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

	if (items.length === 0) return null;

	return (
		<details
			aria-label="待确认派息与红利税"
			data-testid="pending-corporate-actions-card"
			className={
				compact
					? "border-b border-(--border-subtle) bg-(--risk-medium-bg)/40 px-4 py-1.5 text-xs"
					: "mx-4 my-1.5 rounded-(--radius-3) border border-(--risk-medium-fg)/30 bg-(--risk-medium-bg)/30 px-3 py-1.5 text-xs"
			}
		>
			<summary className="flex cursor-pointer list-none flex-wrap items-center justify-between gap-2 select-none">
				<span className="font-semibold text-(--text-primary)">
					待确认公司行为与红利税 ({items.length}) · 点击展开逐项确认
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

						<div className="flex shrink-0 items-center gap-2">
							<span className="font-tabular font-semibold text-(--text-primary)">
								{item.suggestedEventType === "split"
									? `+${Number(item.suggestedQuantity).toLocaleString("zh-CN")} 股`
									: `¥${Number(item.suggestedGrossAmount).toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`}
							</span>
							<Button
								type="button"
								size="xs"
								variant="outline"
								data-testid={`pending-ca-book-${item.actionId}`}
								disabled={busyId !== null}
								onClick={() => bookMutation.mutate(item)}
							>
								{busyId === item.actionId ? "入账中…" : "一键确认入账"}
							</Button>
						</div>
					</div>
				))}
			</div>
		</details>
	);
}
