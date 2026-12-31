import { mapPendingCorporateActionDtoToViewModel, type PendingCorporateActionViewModel } from "@/entities/account";
import type {
	AccountPerformanceSummaryDto,
	PendingCorporateActionListDto,
	SevenTermEquityConservationDto,
} from "../../api/account-trust";
import type { ManualAccountLedger } from "../../api/manual-accounts";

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
	readonly conservation: SevenTermConservationViewModel | null;
}

// The ledger publishes cent amounts as Decimal strings. Reject values that
// would silently change by a cent when displayed as a browser number.
const displayedAmount = new Intl.NumberFormat("zh-CN", {
	useGrouping: false,
	minimumFractionDigits: 2,
	maximumFractionDigits: 2,
});

function readLedgerAmount(raw: string): { cents: bigint; amount: number } | null {
	if (typeof raw !== "string" || !/^-?\d+(?:\.\d{1,2})?$/u.test(raw)) return null;
	const [integer, fraction = ""] = raw.split(".");
	const digits = fraction.padEnd(2, "0");
	const amount = Number(raw);
	if (amount === 0) return { cents: 0n, amount: 0 };
	const original = `${integer}.${digits}`;
	if (!Number.isFinite(amount) || displayedAmount.format(amount) !== original || amount.toFixed(2) !== original)
		return null;
	return { cents: BigInt(`${integer}${digits}`), amount };
}

function formatNonnegativeCents(cents: bigint) {
	return `¥${(cents / 100n).toLocaleString("zh-CN")}.${String(cents % 100n).padStart(2, "0")}`;
}

// This ledger is read without mark_to_market. Its row amounts are booked at cost.
export function manualCostEquation(snapshot: ManualAccountLedger["snapshot"]) {
	const cash = readLedgerAmount(snapshot.cash.available);
	const total = readLedgerAmount(snapshot.total_value);
	if (!cash || cash.cents < 0n || !total) return null;
	let cost = 0n;
	for (const position of snapshot.positions) {
		const value = readLedgerAmount(position.market_value);
		if (!value || value.cents < 0n) return null;
		cost += value.cents;
	}
	if (cash.cents + cost !== total.cents) return null;
	return `可用现金 ${formatNonnegativeCents(cash.cents)} + 持仓成本 ${formatNonnegativeCents(cost)} = 成本合计 ${formatNonnegativeCents(total.cents)}`;
}

export function manualEndingBalance(
	snapshot: ManualAccountLedger["snapshot"],
	conservation: SevenTermConservationViewModel | null | undefined,
) {
	if (!conservation?.isReconciled || snapshot.positions.length === 0) return null;
	const cash = readLedgerAmount(snapshot.cash.available);
	const ending = readLedgerAmount(conservation.endingEquity.toFixed(2));
	if (!cash || cash.cents < 0n || !ending || ending.cents < cash.cents) return null;
	return {
		equity: formatNonnegativeCents(ending.cents),
		cash: formatNonnegativeCents(cash.cents),
		difference: formatNonnegativeCents(ending.cents - cash.cents),
	};
}

export function mapSevenTermConservationDtoToViewModel(
	dto: SevenTermEquityConservationDto,
): SevenTermConservationViewModel | null {
	const openingEquity = readLedgerAmount(dto.opening_equity);
	const netExternalInflow = readLedgerAmount(dto.net_external_inflow);
	const realizedPricePnl = readLedgerAmount(dto.realized_price_pnl);
	const unrealizedPnlDelta = readLedgerAmount(dto.unrealized_pnl_delta);
	const pretaxCashDividends = readLedgerAmount(dto.pretax_cash_dividends);
	const dividendAndWithholdingTaxes = readLedgerAmount(dto.dividend_and_withholding_taxes);
	const tradingFeesAndCharges = readLedgerAmount(dto.trading_fees_and_charges);
	const endingEquity = readLedgerAmount(dto.ending_equity);
	const expectedEndingEquity = readLedgerAmount(dto.expected_ending_equity);
	const residual = readLedgerAmount(dto.residual);
	if (
		openingEquity === null ||
		netExternalInflow === null ||
		realizedPricePnl === null ||
		unrealizedPnlDelta === null ||
		pretaxCashDividends === null ||
		dividendAndWithholdingTaxes === null ||
		tradingFeesAndCharges === null ||
		endingEquity === null ||
		expectedEndingEquity === null ||
		residual === null
	)
		return null;
	const expected =
		openingEquity.cents +
		netExternalInflow.cents +
		realizedPricePnl.cents +
		unrealizedPnlDelta.cents +
		pretaxCashDividends.cents -
		dividendAndWithholdingTaxes.cents -
		tradingFeesAndCharges.cents;
	if (
		expected !== expectedEndingEquity.cents ||
		endingEquity.cents - expected !== residual.cents ||
		dto.is_reconciled !== (residual.cents === 0n)
	)
		return null;
	return {
		openingAsOf: dto.opening_as_of,
		endingAsOf: dto.ending_as_of,
		openingEquity: openingEquity.amount,
		netExternalInflow: netExternalInflow.amount,
		realizedPricePnl: realizedPricePnl.amount,
		unrealizedPnlDelta: unrealizedPnlDelta.amount,
		pretaxCashDividends: pretaxCashDividends.amount,
		dividendAndWithholdingTaxes: dividendAndWithholdingTaxes.amount,
		tradingFeesAndCharges: tradingFeesAndCharges.amount,
		endingEquity: endingEquity.amount,
		expectedEndingEquity: expectedEndingEquity.amount,
		residual: residual.amount,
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
