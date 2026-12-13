import { useQuery } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import { recordNextDayPlan } from "@/features/markets";
import { fetchManualAccounts } from "@/features/portfolio";
import { ScreenerV2Page } from "@/features/selection";
import { LinkedQuickChartWorkflow } from "@/workflows/quick-chart";

export function ScreenerWorkflow() {
	const navigate = useNavigate();
	const accountsQuery = useQuery({
		queryKey: ["screener-manual-accounts"],
		queryFn: fetchManualAccounts,
		staleTime: 60_000,
	});

	return (
		<ScreenerV2Page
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
