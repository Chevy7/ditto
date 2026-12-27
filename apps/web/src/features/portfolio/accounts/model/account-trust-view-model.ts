import { mapPendingCorporateActionDtoToViewModel, type PendingCorporateActionViewModel } from "@/entities/account";
import type {
	AccountPerformanceSummaryDto,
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
	readonly valuationEndDate: string;
	readonly dataGeneration: number;
	readonly ledgerHash: string;
	readonly twrRate: number | null;
	readonly mwrXirrRate: number | null;
	readonly conservation: SevenTermConservationViewModel;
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
		valuationEndDate: dto.valuation_end_date,
		dataGeneration: dto.data_generation,
		ledgerHash: dto.ledger_hash,
		twrRate: dto.twr_rate ?? null,
		mwrXirrRate: dto.mwr_xirr_rate ?? null,
		conservation: mapSevenTermConservationDtoToViewModel(dto.conservation),
	};
}

export function mapPendingCorporateActionListDtoToViewModels(
	dto: PendingCorporateActionListDto,
): readonly PendingCorporateActionViewModel[] {
	if (!Array.isArray(dto.items)) throw new Error("待办列表缺失，请重试");
	return dto.items.map(mapPendingCorporateActionDtoToViewModel);
}
