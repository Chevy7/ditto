import { useQuery } from "@tanstack/react-query";
import { useMemo } from "react";
import { instrumentQueries } from "@/features/instruments";
import {
	ReviewCockpitPage,
	type ReviewCockpitPageProps,
	type ReviewInstrumentLabel,
	type ReviewStrategyOption,
} from "@/features/portfolio";
import { strategiesListQueryOptions } from "@/features/strategies";

export type PortfolioReviewWorkflowProps = Omit<ReviewCockpitPageProps, "strategyOptions" | "instrumentLabelsById">;

export function PortfolioReviewWorkflow(props: PortfolioReviewWorkflowProps) {
	const strategiesQuery = useQuery(strategiesListQueryOptions(undefined, { staleTime: 60_000 }));
	const catalogQuery = useQuery(instrumentQueries.reviewCatalogLabels());

	const strategyOptions = useMemo<readonly ReviewStrategyOption[]>(
		() =>
			(strategiesQuery.data ?? []).map((spec) => ({
				strategyId: spec.strategy_id,
				name: spec.name,
				archived: spec.state === "archived",
			})),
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
