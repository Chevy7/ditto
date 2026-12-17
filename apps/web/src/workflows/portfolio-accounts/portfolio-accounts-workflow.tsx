import { useQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { fetchInstrumentCatalog, type InstrumentCatalog } from "@/features/instruments";
import {
	type IncomingManualPlanDraft,
	type ReturnToReviewContext,
	UnifiedAccountsPage,
	type UnifiedAccountTab,
} from "@/features/portfolio";
import { listStrategiesV3, strategyV3Keys } from "@/features/strategy";
import { useSystemDataHealth } from "@/features/system";

export interface PortfolioAccountsWorkflowProps {
	readonly tab?: UnifiedAccountTab | undefined;
	readonly onTabChange?: ((tab: UnifiedAccountTab) => void) | undefined;
	readonly accountId?: string | undefined;
	readonly sessionId?: string | undefined;
	readonly returnToReview?: ReturnToReviewContext | undefined;
	readonly incomingPlanDraft?: IncomingManualPlanDraft | undefined;
	readonly onConsumeIncomingDraft?: (() => void) | undefined;
}

const PINYIN_CATALOG_PAGE_LIMIT = 100;
const PINYIN_CATALOG_MAX_PAGES = 60;

async function fetchFullPinyinCatalog(): Promise<readonly InstrumentCatalog["items"][number][]> {
	const collected: InstrumentCatalog["items"][number][] = [];
	for (let page = 0; page < PINYIN_CATALOG_MAX_PAGES; page += 1) {
		const offset = page * PINYIN_CATALOG_PAGE_LIMIT;
		const res = await fetchInstrumentCatalog({ limit: PINYIN_CATALOG_PAGE_LIMIT, offset });
		collected.push(...res.items);
		if (res.items.length < PINYIN_CATALOG_PAGE_LIMIT || collected.length >= res.total) {
			break;
		}
	}
	return collected;
}

export function PortfolioAccountsWorkflow({
	tab = "manual",
	onTabChange,
	accountId,
	sessionId,
	returnToReview,
	incomingPlanDraft,
	onConsumeIncomingDraft,
}: PortfolioAccountsWorkflowProps) {
	const [searchQuery, setSearchQuery] = useState("");
	const isAsciiPinyin = /^[a-zA-Z]{2,12}$/u.test(searchQuery.trim());
	const serverSearch = searchQuery.trim() && !isAsciiPinyin ? searchQuery.trim() : undefined;

	const catalogQuery = useQuery({
		queryKey: ["portfolio-accounts-instruments", serverSearch ?? "", isAsciiPinyin ? "pinyin-full" : "default"],
		queryFn: async () => {
			if (isAsciiPinyin) {
				const items = await fetchFullPinyinCatalog();
				return { items, total: items.length };
			}
			return fetchInstrumentCatalog({
				limit: 40,
				...(serverSearch ? { search: serverSearch } : {}),
			});
		},
		staleTime: isAsciiPinyin ? 5 * 60_000 : 60_000,
	});

	const strategiesQuery = useQuery({
		queryKey: strategyV3Keys.list(),
		queryFn: () => listStrategiesV3(),
		staleTime: 60_000,
	});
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
