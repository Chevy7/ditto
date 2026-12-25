import { useQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { instrumentQueries } from "@/features/instruments";
import {
	type IncomingManualPlanDraft,
	type ReturnToReviewContext,
	UnifiedAccountsPage,
	type UnifiedAccountTab,
} from "@/features/portfolio";
import { strategiesListQueryOptions } from "@/features/strategies";
import { useSystemDataHealth } from "@/features/system";

export interface PortfolioAccountsWorkflowProps {
	readonly tab?: UnifiedAccountTab | undefined;
	readonly onTabChange?: ((tab: UnifiedAccountTab) => void) | undefined;
	readonly accountId?: string | undefined;
	readonly sessionId?: string | undefined;
	readonly initialOnboarding?: boolean | undefined;
	readonly returnToReview?: ReturnToReviewContext | undefined;
	readonly incomingPlanDraft?: IncomingManualPlanDraft | undefined;
	readonly onConsumeIncomingDraft?: (() => void) | undefined;
}

export function PortfolioAccountsWorkflow({
	tab,
	onTabChange,
	accountId,
	sessionId,
	initialOnboarding,
	returnToReview,
	incomingPlanDraft,
	onConsumeIncomingDraft,
}: PortfolioAccountsWorkflowProps) {
	const [searchQuery, setSearchQuery] = useState("");
	const isAsciiPinyin = /^[a-zA-Z]{2,12}$/u.test(searchQuery.trim());
	const serverSearch = searchQuery.trim() && !isAsciiPinyin ? searchQuery.trim() : undefined;

	const catalogQuery = useQuery(instrumentQueries.fullPinyinOrPagedCatalog(serverSearch, isAsciiPinyin));

	const strategiesQuery = useQuery(strategiesListQueryOptions(undefined, { staleTime: 60_000 }));
	const healthQuery = useSystemDataHealth();

	const instrumentOptions = useMemo(
		() =>
			(catalogQuery.data?.items ?? []).map((item) => ({
				instrumentId: item.instrument_id,
				tsCode: item.ticker,
				name: item.name,
				exchange: item.exchange,
				assetClass: item.asset_class,
			})),
		[catalogQuery.data?.items],
	);

	const strategyOptions = useMemo(
		() =>
			(strategiesQuery.data ?? [])
				.filter((spec) => spec.state !== "archived")
				.map((spec) => ({
					strategyId: spec.strategy_id,
					name: spec.name,
					version: spec.version,
				})),
		[strategiesQuery.data],
	);

	const availableDataVersionIds = useMemo(
		() =>
			(healthQuery.data?.datasets ?? [])
				.filter((ds) => ds.lake_generation_id > 0)
				.map((ds) => `${ds.dataset_key}:gen-${ds.lake_generation_id}`),
		[healthQuery.data?.datasets],
	);

	return (
		<UnifiedAccountsPage
			activeTab={tab}
			onTabChange={onTabChange}
			initialAccountId={accountId}
			initialSessionId={sessionId}
			initialOnboarding={initialOnboarding}
			returnToReview={returnToReview}
			incomingPlanDraft={incomingPlanDraft}
			onConsumeIncomingDraft={onConsumeIncomingDraft}
			instrumentOptions={instrumentOptions}
			isSearchingInstruments={catalogQuery.isLoading}
			onInstrumentSearchChange={setSearchQuery}
			strategyOptions={strategyOptions}
			availableDataVersionIds={availableDataVersionIds}
		/>
	);
}
