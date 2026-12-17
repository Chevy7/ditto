import { useQuery } from "@tanstack/react-query";
import { useMemo } from "react";
import { fetchInstrumentCatalog, type InstrumentCatalog } from "@/features/instruments";
import {
	ReviewCockpitPage,
	type ReviewCockpitPageProps,
	type ReviewInstrumentLabel,
	type ReviewStrategyOption,
} from "@/features/portfolio";
import { listStrategiesV3, strategyV3Keys } from "@/features/strategy";

export type PortfolioReviewWorkflowProps = Omit<ReviewCockpitPageProps, "strategyOptions" | "instrumentLabelsById">;

const REVIEW_CATALOG_PAGE_LIMIT = 100;
const REVIEW_CATALOG_MAX_PAGES = 10;

async function fetchReviewInstrumentLabels(): Promise<readonly InstrumentCatalog["items"][number][]> {
	const items: InstrumentCatalog["items"][number][] = [];
	for (let page = 0; page < REVIEW_CATALOG_MAX_PAGES; page += 1) {
		const res = await fetchInstrumentCatalog({
			limit: REVIEW_CATALOG_PAGE_LIMIT,
			offset: page * REVIEW_CATALOG_PAGE_LIMIT,
		});
		items.push(...res.items);
		if (res.items.length < REVIEW_CATALOG_PAGE_LIMIT || items.length >= res.total) {
			break;
		}
	}
	return items;
}

export function PortfolioReviewWorkflow(props: PortfolioReviewWorkflowProps) {
	const strategiesQuery = useQuery({
		queryKey: strategyV3Keys.list(),
		queryFn: () => listStrategiesV3(),
		staleTime: 60_000,
	});
	const catalogQuery = useQuery({
		queryKey: ["portfolio-review-instruments"],
		queryFn: fetchReviewInstrumentLabels,
		staleTime: 5 * 60_000,
	});

	const strategyOptions = useMemo<readonly ReviewStrategyOption[]>(
		() =>
			(strategiesQuery.data ?? [])
				.filter((spec) => spec.state !== "archived")
				.map((spec) => ({ strategyId: spec.strategy_id, name: spec.name })),
		[strategiesQuery.data],
	);

	const instrumentLabelsById = useMemo<Readonly<Record<number, ReviewInstrumentLabel>>>(() => {
		const record: Record<number, ReviewInstrumentLabel> = {};
		for (const item of catalogQuery.data ?? []) {
			record[item.instrument_id] = { tsCode: item.ticker, name: item.name };
		}
		return record;
	}, [catalogQuery.data]);

	// ``undefined`` while the catalog loads or fails: the page must not read an empty list as "no strategy".
	const readyOptions = strategiesQuery.isSuccess ? strategyOptions : undefined;
	return <ReviewCockpitPage {...props} strategyOptions={readyOptions} instrumentLabelsById={instrumentLabelsById} />;
}
