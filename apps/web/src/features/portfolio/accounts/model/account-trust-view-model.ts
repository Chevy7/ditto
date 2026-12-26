import type {
	AccountPerformanceSummaryDto,
	PendingCorporateActionDto,
	PendingCorporateActionListDto,
	SevenTermEquityConservationDto,
} from "../../api/account-trust";

export interface SevenTermConservationViewModel {
	readonly openingAsOf: string;
	readonly endingAsOf: string;
	readonly openingEquity: number;
	readonly netExternalInflow: number;
	readonly realizedPricePnl: number;
	readonly unrealizedPnlDelta: number;
	readonly pretaxCashDividends: number;
	readonly dividendAndWithholdingTaxes: number;
	readonly tradingFeesAndCharges: number;
	readonly endingEquity: number;
	readonly expectedEndingEquity: number;
	readonly residual: number;
	readonly isReconciled: boolean;
	readonly discrepancySources: readonly string[];
}

export interface AccountPerformanceSummaryViewModel {
	readonly accountId: string;
	readonly accountKind: string;
	readonly startDate: string;
	readonly endDate: string;
	readonly twrRate: number | null;
	readonly mwrXirrRate: number | null;
	readonly conservation: SevenTermConservationViewModel;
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
	readonly idempotencyKey: string;
	readonly explanation: string;
}

function toFiniteNumber(raw: string | number | null | undefined): number {
	const parsed = Number(raw);
	return Number.isFinite(parsed) ? parsed : 0;
}

export function mapSevenTermConservationDtoToViewModel(
	dto: SevenTermEquityConservationDto,
): SevenTermConservationViewModel {
	return {
		openingAsOf: dto.opening_as_of,
		endingAsOf: dto.ending_as_of,
		openingEquity: toFiniteNumber(dto.opening_equity),
		netExternalInflow: toFiniteNumber(dto.net_external_inflow),
		realizedPricePnl: toFiniteNumber(dto.realized_price_pnl),
		unrealizedPnlDelta: toFiniteNumber(dto.unrealized_pnl_delta),
		pretaxCashDividends: toFiniteNumber(dto.pretax_cash_dividends),
		dividendAndWithholdingTaxes: toFiniteNumber(dto.dividend_and_withholding_taxes),
		tradingFeesAndCharges: toFiniteNumber(dto.trading_fees_and_charges),
		endingEquity: toFiniteNumber(dto.ending_equity),
		expectedEndingEquity: toFiniteNumber(dto.expected_ending_equity),
		residual: toFiniteNumber(dto.residual),
		isReconciled: dto.is_reconciled,
		discrepancySources: dto.discrepancy_sources ?? [],
	};
}

export function mapAccountPerformanceDtoToViewModel(
	dto: AccountPerformanceSummaryDto,
): AccountPerformanceSummaryViewModel {
	return {
		accountId: dto.account_id,
		accountKind: dto.account_kind,
		startDate: dto.start_date,
		endDate: dto.end_date,
		twrRate: dto.twr_rate ?? null,
		mwrXirrRate: dto.mwr_xirr_rate ?? null,
		conservation: mapSevenTermConservationDtoToViewModel(dto.conservation),
	};
}

export function mapPendingCorporateActionDtoToViewModel(
	dto: PendingCorporateActionDto,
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
		idempotencyKey: dto.idempotency_key,
		explanation: dto.explanation,
	};
}

export function mapPendingCorporateActionListDtoToViewModels(
	dto: PendingCorporateActionListDto,
): readonly PendingCorporateActionViewModel[] {
	return (dto.items ?? []).map(mapPendingCorporateActionDtoToViewModel);
}
