import type { components } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";
import { useQueryClockStore } from "@/entities/query-clock";
import { type ManualEventRequest, matchesEvent } from "../model/manual-posting";

export const CONSOLIDATED_MANUAL_ACCOUNT_ID = "ALL_MANUAL" as const;

export function isConsolidatedManualAccountId(accountId: string | null | undefined): boolean {
	return typeof accountId === "string" && accountId.trim().toUpperCase() === CONSOLIDATED_MANUAL_ACCOUNT_ID;
}

export function requireLiveManualAccount(accountId?: string) {
	if (useQueryClockStore.getState().mode === "historical" || isConsolidatedManualAccountId(accountId)) {
		throw new Error("当前账本只读，请返回实时单户后操作");
	}
}

export interface PendingCorporateActionViewModel {
	readonly actionId: string;
	readonly accountId: string;
	readonly accountName: string;
	readonly actionKind:
		| "cash_dividend"
		| "stock_distribution"
		| "dividend_tax_withholding"
		| "dividend_tax_manual_verify";
	readonly instrumentId: number;
	readonly ticker: string;
	readonly instrumentName: string;
	readonly assetClass: "stock" | "etf" | "cb";
	readonly eventDate: string;
	readonly suggestedEventType: "dividend" | "split" | "tax";
	readonly suggestedQuantity: string;
	readonly suggestedGrossAmount: string;
	readonly taxRate: number | null;
	readonly holdingPeriodBucket: "le_1m" | "gt_1m_le_1y" | "gt_1y" | null;
	readonly taxableBaseCny: string | null;
	readonly ledgerHash: string;
	readonly idempotencyKey: string;
	readonly explanation: string;
}

export function mapPendingCorporateActionDtoToViewModel(
	dto: components["schemas"]["PendingCorporateActionResponse"],
): PendingCorporateActionViewModel {
	const parsedTaxRate =
		dto.tax_rate !== null && dto.tax_rate !== undefined && Number.isFinite(Number(dto.tax_rate))
			? Number(dto.tax_rate)
			: null;
	return {
		actionId: dto.action_id,
		accountId: dto.account_id,
		accountName: dto.account_name,
		actionKind: dto.action_kind,
		instrumentId: dto.instrument_id,
		ticker: dto.ticker,
		instrumentName: dto.instrument_name,
		assetClass: dto.asset_class,
		eventDate: dto.event_date,
		suggestedEventType: dto.suggested_event_type,
		suggestedQuantity: String(dto.suggested_quantity),
		suggestedGrossAmount: String(dto.suggested_gross_amount),
		taxRate: parsedTaxRate,
		holdingPeriodBucket: dto.holding_period_bucket ?? null,
		taxableBaseCny:
			dto.taxable_base_cny !== null && dto.taxable_base_cny !== undefined ? String(dto.taxable_base_cny) : null,
		ledgerHash: dto.ledger_hash,
		idempotencyKey: dto.idempotency_key,
		explanation: dto.explanation,
	};
}

export async function bookManualCorporateAction(item: PendingCorporateActionViewModel, overrideGrossAmount?: string) {
	requireLiveManualAccount(item.accountId);
	if (!item.ledgerHash?.trim() || !item.idempotencyKey?.trim())
		throw new Error("缺少公司行动的账本版本或登记标识，请刷新后重试");
	if (item.actionKind === "dividend_tax_manual_verify" && !overrideGrossAmount) throw new Error("请先人工核对代扣金额");
	const body: Omit<ManualEventRequest, "idempotency_key"> = {
		actor: "local-user",
		attachment_refs: [],
		expected_ledger_hash: item.ledgerHash,
		event_type: item.suggestedEventType,
		trade_date: item.eventDate,
		settlement_date: item.eventDate,
		instrument_id: item.instrumentId,
		quantity: item.suggestedQuantity,
		price: "0.0000",
		gross_amount: overrideGrossAmount ?? item.suggestedGrossAmount,
		fees: "0.00",
		tax: "0.00",
		note: overrideGrossAmount === "0.00" ? `${item.explanation}（人工确认实扣 0.00 元核销）` : item.explanation,
	};
	const receipt = await apiClient.post("/api/v1/portfolio/accounts/{account_id}/events", {
		body,
		params: {
			path: { account_id: item.accountId },
			header: { "Idempotency-Key": item.idempotencyKey },
		},
	});
	const event = receipt.event;
	if (
		!matchesEvent(item.accountId, event, { ...body, idempotency_key: item.idempotencyKey }) ||
		receipt.account?.account_id !== item.accountId ||
		receipt.account.kind !== "manual" ||
		receipt.account.currency !== "CNY" ||
		(receipt.status !== "created" && receipt.status !== "replayed")
	) {
		throw new Error("公司行动回执待核对，请刷新账本");
	}
	return receipt;
}
