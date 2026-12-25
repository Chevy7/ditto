import { useQuery } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import { recordNextDayPlan } from "@/features/markets";
import { manualAccountsQueryOptions } from "@/features/portfolio";
import { type ScreenerChangeFilter, ScreenerPage, type ScreenerViewTab } from "@/features/screener";
import { LinkedQuickChartWorkflow } from "@/workflows/quick-chart";

export function ScreenerWorkflow({
	initialFilter = "all",
	onFilterChange,
	initialTab = "changes",
	onTabChange,
}: {
	readonly initialFilter?: ScreenerChangeFilter;
	readonly onFilterChange?: (filter: ScreenerChangeFilter) => void;
	readonly initialTab?: ScreenerViewTab;
	readonly onTabChange?: (tab: ScreenerViewTab) => void;
} = {}) {
	const navigate = useNavigate();
	const accountsQuery = useQuery(
		manualAccountsQueryOptions({
			queryKey: ["screener-manual-accounts"],
			staleTime: 60_000,
		}),
	);

	return (
		<ScreenerPage
			initialFilter={initialFilter}
			{...(onFilterChange ? { onFilterChange } : {})}
			initialTab={initialTab}
			{...(onTabChange ? { onTabChange } : {})}
			manualAccounts={(accountsQuery.data ?? []).map((acc) => ({
				accountId: acc.account_id,
				accountName: acc.account_name,
			}))}
			onRecordNextDayPlan={async (payload) => {
				const plan = await recordNextDayPlan(payload);
				return { planId: plan.planId };
			}}
			onNavigateToStrategyDraft={(strategyId) => {
				void navigate({ to: "/research/strategies/$id", params: { id: strategyId } });
			}}
			renderQuickChartSplit={({ children, open, target, onClose, returnFocusEl }) => (
				<LinkedQuickChartWorkflow open={open} target={target} onClose={onClose} returnFocusEl={returnFocusEl}>
					{children}
				</LinkedQuickChartWorkflow>
			)}
		/>
	);
}
