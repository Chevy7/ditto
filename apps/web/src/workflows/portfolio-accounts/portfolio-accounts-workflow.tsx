import { useQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { Button } from "@/components/ui/button";
import { instrumentQueries } from "@/features/instruments";
import {
	type IncomingManualPlanDraft,
	type ReturnToReviewContext,
	UnifiedAccountsPage,
	type UnifiedAccountTab,
} from "@/features/portfolio";
import { selectQueryClockKey, useQueryClockStore } from "@/features/shell";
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
	const clockReady = useQueryClockStore((state) => selectQueryClockKey(state).asOfDate !== null);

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

	// The editor is keyed by phase. Mounting it on a provisional phase can discard the first input.
	// Explicit Model stays on comparison with its own dates. An unpinned tab may auto-open Manual.
	if (!clockReady && tab !== "model") {
		if (healthQuery.isError) {
			return (
				<div role="alert" className="flex items-center gap-3 p-4 text-sm text-(--text-primary)">
					业务时钟同步失败，暂时无法读取或登记账本。
					<Button type="button" size="sm" onClick={() => void healthQuery.refetch()}>
						重试同步
					</Button>
				</div>
			);
		}
		return (
			<p role="status" className="p-4 text-sm text-(--text-secondary)">
				正在同步业务时钟，确认后读取账本。
			</p>
		);
	}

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
