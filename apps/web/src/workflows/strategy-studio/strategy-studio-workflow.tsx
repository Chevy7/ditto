import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo } from "react";
import { fetchPaperAccounts, tradingKeys } from "@/features/portfolio";
import { type StrategyStudioPaperAccountOption, StrategyStudioV3Page } from "@/features/strategy";

export interface StrategyStudioWorkflowProps {
	readonly strategyId: string;
}

export function StrategyStudioWorkflow({ strategyId }: StrategyStudioWorkflowProps) {
	const queryClient = useQueryClient();
	const paperAccountsQuery = useQuery({
		queryKey: tradingKeys.paperAccounts(),
		queryFn: fetchPaperAccounts,
		staleTime: 30_000,
	});

	const paperAccounts = useMemo<readonly StrategyStudioPaperAccountOption[]>(
		() =>
			(paperAccountsQuery.data ?? []).map((acc) => ({
				accountId: acc.account_id,
				accountName: acc.account_name,
				boundStrategyId: acc.bound_strategy_id ?? null,
				boundStrategyName: acc.bound_strategy_name ?? null,
			})),
		[paperAccountsQuery.data],
	);

	return (
		<StrategyStudioV3Page
			key={strategyId}
			strategyId={strategyId}
			paperAccounts={paperAccounts}
			onActivated={() => {
				void queryClient.invalidateQueries({ queryKey: tradingKeys.paperAccounts() });
			}}
		/>
	);
}
