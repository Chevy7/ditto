import {
	mapPendingCorporateActionDtoToViewModel,
	type PendingCorporateActionViewModel,
	positionValueCents,
} from "@/entities/account";
import { isValidIsoCalendarDate } from "@/lib/iso-calendar-date";
import type {
	AccountPerformanceSummaryDto,
	PendingCorporateActionListDto,
	SevenTermEquityConservationDto,
} from "../../api/account-trust";
import { isConsolidatedManualAccountId, type ManualAccountLedger } from "../../api/manual-accounts";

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

interface EndingValuation {
	readonly instrumentId: number;
	readonly marketValue: string;
	readonly quote: { readonly date: string; readonly price: string } | null;
}

export interface AccountPerformanceSummaryViewModel {
	readonly endingLedgerHash: string;
	readonly endingValuations: readonly EndingValuation[] | null;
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

function readEndingValuations(dto: AccountPerformanceSummaryDto): readonly EndingValuation[] | null {
	if (!Array.isArray(dto.ending_valuations) || !isValidIsoCalendarDate(dto.valuation_end_date)) return null;
	const rows: EndingValuation[] = [];
	for (const point of dto.ending_valuations) {
		if (!point || !Number.isSafeInteger(point.instrument_id) || point.instrument_id <= 0) return null;
		const { instrument_id: instrumentId, market_value: marketValue, close_date: date, close_price: price } = point;
		if (date === null && price === null) {
			rows.push({ instrumentId, marketValue, quote: null });
		} else if (
			typeof date === "string" &&
			isValidIsoCalendarDate(date) &&
			date <= dto.valuation_end_date &&
			date <= dto.end_date &&
			typeof price === "string" &&
			/^\d+(?:\.\d{1,4})?$/u.test(price) &&
			Number.isFinite(Number(price)) &&
			Number(price) > 0
		) {
			rows.push({ instrumentId, marketValue, quote: { date, price } });
		} else return null;
	}
	return rows;
}

export interface PositionPricing {
	readonly basis: string;
	readonly labels: ReadonlyMap<number, string>;
}

function positionPricing(
	snapshot: ManualAccountLedger["snapshot"],
	prices: readonly EndingValuation[] | null,
	difference: bigint,
): PositionPricing | null {
	if (!prices?.length || prices.length !== snapshot.positions.length) return null;
	const positions = new Map(snapshot.positions.map((p) => [p.instrument_id, p]));
	const consolidated = isConsolidatedManualAccountId(snapshot.account_id);
	const labels = new Map<number, string>();
	const dates = new Set<string>();
	let costCount = 0;
	let total = 0n;
	for (const { instrumentId, marketValue, quote } of prices) {
		const value = readLedgerAmount(marketValue);
		const holding = positions.get(instrumentId);
		if (!holding || labels.has(instrumentId) || !value || value.cents < 0n) return null;
		// Consolidation sums the cents already rounded in each individual account.
		if (quote && !consolidated && positionValueCents(holding.quantity, quote.price) !== value.cents) return null;
		if (!quote && (snapshot.valuation_complete || readLedgerAmount(holding.market_value)?.cents !== value.cents))
			return null;
		total += value.cents;
		if (quote) dates.add(quote.date);
		else costCount++;
		const basis = quote ? `${quote.date} 收盘 ${quote.price}` : "缺价按成本占位";
		labels.set(instrumentId, `${basis} · ${formatNonnegativeCents(value.cents)}`);
	}
	if (total !== difference) return null;
	const [date] = dates;
	const basis =
		dates.size === 1
			? `${date === snapshot.as_of ? "" : "沿用 "}${date} 收盘`
			: dates.size > 1
				? `${dates.size} 个收盘日，见持仓`
				: "";
	return { basis: [basis, costCount ? `${costCount} 只缺价按成本占位` : ""].filter(Boolean).join(" · "), labels };
}

export function manualEndingBalance(
	snapshot: ManualAccountLedger["snapshot"],
	summary: AccountPerformanceSummaryViewModel | undefined,
) {
	const conservation = summary?.conservation;
	if (!summary || !conservation?.isReconciled || snapshot.positions.length === 0) return null;
	const cash = readLedgerAmount(snapshot.cash.available);
	const ending = readLedgerAmount(conservation.endingEquity.toFixed(2));
	if (!cash || cash.cents < 0n || !ending || ending.cents < cash.cents) return null;
	return {
		equity: formatNonnegativeCents(ending.cents),
		cash: formatNonnegativeCents(cash.cents),
		difference: formatNonnegativeCents(ending.cents - cash.cents),
		pricing: positionPricing(snapshot, summary.endingValuations, ending.cents - cash.cents),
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
		endingLedgerHash: dto.ending_ledger_hash,
		endingValuations: readEndingValuations(dto),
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
