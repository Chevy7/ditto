import { useQuery } from "@tanstack/react-query";
import { useMemo } from "react";
import { fetchManualAccounts, fetchPaperAccounts } from "@/features/portfolio";
import { type SettingsAccountOption, SystemSettingsPage } from "@/features/system";

interface SettingsAccountsCatalogResult {
	readonly options: readonly SettingsAccountOption[];
	readonly degraded: boolean;
}

async function fetchSettingsAccountOptions(): Promise<SettingsAccountsCatalogResult> {
	const [manualResult, paperResult] = await Promise.allSettled([fetchManualAccounts(), fetchPaperAccounts()]);
	const options: SettingsAccountOption[] = [];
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

export function SystemSettingsWorkflow() {
	const accountsQuery = useQuery({
		queryKey: ["system-settings", "accounts"] as const,
		queryFn: fetchSettingsAccountOptions,
		staleTime: 60_000,
	});
	const availableAccounts = useMemo(() => accountsQuery.data?.options ?? [], [accountsQuery.data]);
	const accountsDegraded = Boolean(accountsQuery.data?.degraded || accountsQuery.isError);

	return (
		<SystemSettingsPage
			availableAccounts={availableAccounts}
			accountsLoading={accountsQuery.isLoading}
			accountsDegraded={accountsDegraded}
		/>
	);
}
