import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { fetchInstrumentCatalog } from "@/features/instruments";
import { UnifiedAccountsPage, type UnifiedAccountTab } from "@/features/portfolio";
import { listStrategiesV3, strategyV3Keys } from "@/features/strategy";

export interface PortfolioAccountsWorkflowProps {
	readonly tab?: UnifiedAccountTab | undefined;
	readonly onTabChange?: ((tab: UnifiedAccountTab) => void) | undefined;
	readonly accountId?: string | undefined;
	readonly sessionId?: string | undefined;
}

export function PortfolioAccountsWorkflow({
	tab = "manual",
	onTabChange,
	accountId,
	sessionId,
}: PortfolioAccountsWorkflowProps) {
	const [searchQuery, setSearchQuery] = useState("");
	const isAsciiPinyin = /^[a-zA-Z]{2,12}$/u.test(searchQuery.trim());
	const serverSearch = searchQuery.trim() && !isAsciiPinyin ? searchQuery.trim() : undefined;

	const catalogQuery = useQuery({
		queryKey: ["portfolio-accounts-instruments", serverSearch ?? "", isAsciiPinyin ? "pinyin" : "default"],
		queryFn: () =>
			fetchInstrumentCatalog({
				limit: isAsciiPinyin ? 100 : 40,
				...(serverSearch ? { search: serverSearch } : {}),
			}),
		staleTime: 60_000,
	});

	const strategiesQuery = useQuery({
		queryKey: strategyV3Keys.list("active"),
		queryFn: () => listStrategiesV3("active"),
		staleTime: 60_000,
	});

	const instrumentOptions = (catalogQuery.data?.items ?? []).map((item) => ({
		instrumentId: item.instrument_id,
		tsCode: item.ticker,
		name: item.name,
		exchange: item.exchange,
		assetClass: item.asset_class,
	}));

	const strategyOptions = (strategiesQuery.data ?? []).map((spec) => ({
		strategyId: spec.strategy_id,
		name: spec.name,
	}));

	return (
		<UnifiedAccountsPage
			activeTab={tab}
			onTabChange={onTabChange}
			initialAccountId={accountId}
			initialSessionId={sessionId}
			instrumentOptions={instrumentOptions}
			isSearchingInstruments={catalogQuery.isLoading}
			onInstrumentSearchChange={setSearchQuery}
			strategyOptions={strategyOptions}
		/>
	);
}
