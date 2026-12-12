import { useQuery } from "@tanstack/react-query";
import { useMemo } from "react";
import { type HomeAccountOption, HomePage as HomeView } from "@/features/home";
import { fetchManualAccounts, fetchPaperAccounts } from "@/features/portfolio";
import { LinkedQuickChartWorkflow } from "@/workflows/quick-chart";

async function fetchHomeAccountOptions(): Promise<readonly HomeAccountOption[]> {
	const [manualResult, paperResult] = await Promise.allSettled([fetchManualAccounts(), fetchPaperAccounts()]);
	const options: HomeAccountOption[] = [];
	if (manualResult.status === "fulfilled") {
		for (const acc of manualResult.value) {
			options.push({ accountId: acc.account_id, name: acc.account_name, kind: "manual" });
		}
	}
	if (paperResult.status === "fulfilled") {
		for (const acc of paperResult.value) {
			options.push({ accountId: acc.account_id, name: acc.account_name, kind: "paper" });
		}
	}
	return options;
}

/** App composition for Today v2: binds available manual/paper accounts & LinkedQuickChartSplit. */
export function HomePage() {
	const accountsQuery = useQuery({
		queryKey: ["home-dashboard", "accounts"] as const,
		queryFn: fetchHomeAccountOptions,
		staleTime: 60_000,
	});
	const availableAccounts = useMemo(() => accountsQuery.data ?? [], [accountsQuery.data]);

	return (
		<HomeView
			availableAccounts={availableAccounts}
			renderQuickChartSplit={({ children, open, target, onClose, returnFocusEl }) => (
				<LinkedQuickChartWorkflow open={open} target={target} onClose={onClose} returnFocusEl={returnFocusEl ?? null}>
					{children}
				</LinkedQuickChartWorkflow>
			)}
		/>
	);
}
