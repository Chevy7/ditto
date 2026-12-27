import { useQuery } from "@tanstack/react-query";
import { useMemo } from "react";
import { combinedAccountOptionsQueryOptions } from "@/features/portfolio";
import { HomePage as HomeView } from "@/features/today";
import { LinkedQuickChartWorkflow } from "@/workflows/quick-chart";

/** App composition for Today cockpit: binds available manual/paper accounts & LinkedQuickChartSplit. */
export function HomePage({
	initialSortMode = "risk",
	onSortModeChange,
}: {
	readonly initialSortMode?: "risk" | "pnl";
	readonly onSortModeChange?: (mode: "risk" | "pnl") => void;
} = {}) {
	const accountsQuery = useQuery(combinedAccountOptionsQueryOptions());
	const availableAccounts = useMemo(() => accountsQuery.data?.options ?? [], [accountsQuery.data]);
	const accountsDegraded = Boolean(accountsQuery.data?.degraded || accountsQuery.isError);

	return (
		<HomeView
			availableAccounts={availableAccounts}
			accountsDegraded={accountsDegraded}
			accountsLoading={accountsQuery.isPending}
			initialSortMode={initialSortMode}
			{...(onSortModeChange ? { onSortModeChange } : {})}
			renderQuickChartSplit={({ children, open, target, onClose, returnFocusEl }) => (
				<LinkedQuickChartWorkflow open={open} target={target} onClose={onClose} returnFocusEl={returnFocusEl ?? null}>
					{children}
				</LinkedQuickChartWorkflow>
			)}
		/>
	);
}
