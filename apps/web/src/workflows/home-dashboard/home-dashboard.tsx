import { useQuery } from "@tanstack/react-query";
import { useMemo } from "react";
import { fetchManualAccounts, fetchPaperAccounts } from "@/features/portfolio";
import { type HomeAccountOption, HomePage as HomeView } from "@/features/today";
import { LinkedQuickChartWorkflow } from "@/workflows/quick-chart";

interface HomeAccountsCatalogResult {
	readonly options: readonly HomeAccountOption[];
	readonly degraded: boolean;
}

async function fetchHomeAccountOptions(): Promise<HomeAccountsCatalogResult> {
	const [manualResult, paperResult] = await Promise.allSettled([fetchManualAccounts(), fetchPaperAccounts()]);
	const options: HomeAccountOption[] = [];
	let degraded = false;
	if (manualResult.status === "fulfilled") {
		for (const acc of manualResult.value) {
			options.push({ accountId: acc.account_id, name: acc.account_name, kind: "manual" });
		}
	} else {
		degraded = true;
	}
	if (paperResult.status === "fulfilled") {
		for (const acc of paperResult.value) {
			options.push({ accountId: acc.account_id, name: acc.account_name, kind: "paper" });
		}
	} else {
		degraded = true;
	}
	return { options, degraded };
}

/** App composition for Today cockpit: binds available manual/paper accounts & LinkedQuickChartSplit. */
export function HomePage({
	initialSortMode = "risk",
	onSortModeChange,
}: {
	readonly initialSortMode?: "risk" | "pnl";
	readonly onSortModeChange?: (mode: "risk" | "pnl") => void;
} = {}) {
	const accountsQuery = useQuery({
		queryKey: ["home-dashboard", "accounts"] as const,
		queryFn: fetchHomeAccountOptions,
		staleTime: 60_000,
	});
	const availableAccounts = useMemo(() => accountsQuery.data?.options ?? [], [accountsQuery.data]);
	const accountsDegraded = Boolean(accountsQuery.data?.degraded || accountsQuery.isError);

	return (
		<HomeView
			availableAccounts={availableAccounts}
			accountsDegraded={accountsDegraded}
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
