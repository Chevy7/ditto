import { useQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { instrumentQueries } from "@/features/instruments";
import {
	type IncomingManualPlanDraft,
	type ReturnToReviewContext,
	UnifiedAccountsPage,
	type UnifiedAccountTab,
} from "@/features/portfolio";
import { paperDirectory, signalStrategiesQueryOptions, strategiesListQueryOptions } from "@/features/strategies";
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
	const term = searchQuery.trim();
	const catalogQuery = useQuery(
		instrumentQueries.catalog(
			{ limit: 40, ...(term ? { search: term } : {}) },
			{
				retry: false,
			},
		),
	);

	const strategiesQuery = useQuery(strategiesListQueryOptions(undefined, { staleTime: 60_000 }));
	const latest = useMemo(() => paperDirectory(strategiesQuery.data), [strategiesQuery.data]);
	const needsActive = strategiesQuery.isSuccess && latest.needsActive;
	const activeQuery = useQuery(signalStrategiesQueryOptions(needsActive));
	const directory = needsActive ? activeQuery : strategiesQuery;
	const followOptions = useMemo(
		() => (needsActive ? paperDirectory(activeQuery.data).follow : latest.follow),
		[needsActive, activeQuery.data, latest.follow],
	);
	const healthQuery = useSystemDataHealth();

	const instrumentOptions = useMemo(
		() =>
			(catalogQuery.data?.items ?? []).map((item) => ({
				matchedQuery: term,
				isActive: item.is_active,
				instrumentId: item.instrument_id,
				tsCode: item.ticker,
				name: item.name,
				exchange: item.exchange,
				assetClass: item.asset_class,
			})),
		[catalogQuery.data?.items, term],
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
			isSearchingInstruments={catalogQuery.isFetching}
			onRetryInstrumentSearch={catalogQuery.isError ? () => void catalogQuery.refetch() : undefined}
			onInstrumentSearchChange={setSearchQuery}
			strategyOptions={latest.onboarding}
			followOptions={followOptions}
			strategyDirectory={
				strategiesQuery.isFetching || directory.isPending || directory.isFetching
					? "loading"
					: directory.isError
						? { error: directory.error, retry: () => void directory.refetch() }
						: "ready"
			}
			availableDataVersionIds={availableDataVersionIds}
		/>
	);
}
