import { useQuery } from "@tanstack/react-query";
import { useMemo } from "react";
import { ReviewCockpitPage, type ReviewCockpitPageProps, type ReviewStrategyOption } from "@/features/portfolio";
import { strategiesListQueryOptions } from "@/features/strategies";
import { useSystemDataHealth } from "@/features/system";

export type PortfolioReviewWorkflowProps = Omit<
	ReviewCockpitPageProps,
	"strategyOptions" | "instrumentLabelsById" | "clockSyncFailed"
>;

export function PortfolioReviewWorkflow(props: PortfolioReviewWorkflowProps) {
	const health = useSystemDataHealth();
	const strategiesQuery = useQuery(strategiesListQueryOptions(undefined, { staleTime: 60_000 }));

	const strategyOptions = useMemo<readonly ReviewStrategyOption[]>(
		() =>
			(strategiesQuery.data ?? []).map((spec) => ({
				strategyId: spec.strategy_id,
				name: spec.name,
				archived: spec.state === "archived",
			})),
		[strategiesQuery.data],
	);

	const readyOptions = strategiesQuery.isSuccess ? strategyOptions : undefined;
	return <ReviewCockpitPage {...props} strategyOptions={readyOptions} clockSyncFailed={health.isError} />;
}
