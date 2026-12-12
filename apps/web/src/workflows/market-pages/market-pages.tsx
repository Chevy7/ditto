import { useQuery } from "@tanstack/react-query";
import { closeReadinessKey, fetchCloseReadiness } from "@/features/home";
import {
	fetchInstrumentCatalog,
	fetchInstrumentCatalogSummary,
	fetchInstrumentIdentity,
	type InstrumentCatalogFilter,
} from "@/features/instruments";
import {
	ASharesPage as ASharesView,
	H10RatesPanel,
	type MarketAssetLatestDates,
	type MarketCatalog,
	type MarketCatalogInstrument,
	MarketsPage as MarketsView,
	WatchlistPage as WatchlistView,
} from "@/features/markets";
import { useCurrentMarketContext } from "@/workflows/market-context";
import { LinkedQuickChartWorkflow } from "@/workflows/quick-chart";
import { ETFCandidates } from "./etf-candidates";

const marketCatalogKeys = {
	all: ["market-page-catalog"] as const,
	list: (filter: InstrumentCatalogFilter) => [...marketCatalogKeys.all, filter] as const,
	summary: (filter: InstrumentCatalogFilter) => [...marketCatalogKeys.all, "summary", filter] as const,
};

function useMarketCatalog(filter: InstrumentCatalogFilter = {}) {
	return useQuery({
		queryKey: marketCatalogKeys.list(filter),
		queryFn: () => fetchInstrumentCatalog(filter),
		staleTime: 60_000,
	});
}

function useMarketCatalogSummary(filter: InstrumentCatalogFilter = {}) {
	return useQuery({
		queryKey: marketCatalogKeys.summary(filter),
		queryFn: () => fetchInstrumentCatalogSummary(filter),
		staleTime: 60_000,
	});
}

/**
 * Independent A-share and ETF latest publishable dates (closes local-129).
 * Never null-blocks when stock and ETF close dates diverge, and never reads
 * calendar's future tail date as a quote anchor.
 */
function useMarketObservationDates() {
	return useQuery({
		queryKey: closeReadinessKey(""),
		queryFn: () => fetchCloseReadiness(""),
		staleTime: 60_000,
		select: ({ workstationBaseline }): MarketAssetLatestDates => {
			const stock = workstationBaseline?.scope_through["csi_a_share"] ?? null;
			const etf = workstationBaseline?.scope_through["csi_etf_broad"] ?? null;
			const commonDate = stock && etf ? (stock <= etf ? stock : etf) : (stock ?? etf ?? null);
			return { stock, etf, commonDate };
		},
	});
}

function dateDaysBefore(date: string, days: number): string {
	const parsed = new Date(`${date}T00:00:00Z`);
	parsed.setUTCDate(parsed.getUTCDate() - days);
	return parsed.toISOString().slice(0, 10);
}

/** Cross-feature composition for the top-level Markets overview. */
export function MarketsPage() {
	const catalogQuery = useMarketCatalog({ limit: 100 });
	const summaryQuery = useMarketCatalogSummary();
	const contextQuery = useCurrentMarketContext();
	const observationQuery = useMarketObservationDates();
	const today = new Intl.DateTimeFormat("sv-SE", {
		timeZone: "Asia/Shanghai",
	}).format(new Date());
	return (
		<MarketsView
			catalogQuery={catalogQuery}
			summaryQuery={summaryQuery}
			contextQuery={contextQuery}
			etfCandidates={<ETFCandidates />}
			h10Rates={<H10RatesPanel startDate={dateDaysBefore(today, 27)} endDate={today} />}
			observationQuery={observationQuery}
		/>
	);
}

/** Cross-feature composition for the A-share identity catalog. */
export function ASharesPage() {
	const catalog = useMarketCatalog({ assetClass: "stock", isActive: true, limit: 100 });
	const summaryQuery = useMarketCatalogSummary({ assetClass: "stock", isActive: true });
	return <ASharesView catalog={catalog} summaryQuery={summaryQuery} />;
}

/** Cross-feature composition for the browser-local watchlist. */
export function WatchlistPage({
	sourceJudgmentId = "",
	returnReviewId = "",
}: {
	readonly sourceJudgmentId?: string;
	readonly returnReviewId?: string;
}) {
	const searchCatalog = async (term: string, offset: number): Promise<MarketCatalog> => {
		const catalog = await fetchInstrumentCatalog({ search: term, limit: 20, offset });
		return { items: catalog.items.map(toMarketInstrument), total: catalog.total };
	};
	const resolveEntry = async (instrumentId: number): Promise<MarketCatalogInstrument> => {
		const instrument = await fetchInstrumentIdentity(String(instrumentId));
		return toMarketInstrument(instrument);
	};
	const observationQuery = useMarketObservationDates();

	return (
		<WatchlistView
			observationQuery={observationQuery}
			resolveEntry={resolveEntry}
			searchCatalog={searchCatalog}
			sourceJudgmentId={sourceJudgmentId}
			returnReviewId={returnReviewId}
			renderQuickChartSplit={({ children, open, target, onClose, returnFocusEl }) => (
				<LinkedQuickChartWorkflow open={open} target={target} onClose={onClose} returnFocusEl={returnFocusEl}>
					{children}
				</LinkedQuickChartWorkflow>
			)}
		/>
	);
}

function toMarketInstrument(instrument: {
	readonly asset_class: string;
	readonly exchange: string;
	readonly instrument_id: number;
	readonly is_active: boolean;
	readonly name: string;
	readonly ticker: string;
}): MarketCatalogInstrument {
	return {
		asset_class: instrument.asset_class,
		exchange: instrument.exchange,
		instrument_id: instrument.instrument_id,
		is_active: instrument.is_active,
		name: instrument.name,
		ticker: instrument.ticker,
	};
}
