import { useQuery } from "@tanstack/react-query";
import { useMemo } from "react";
import { combinedAccountOptionsQueryOptions } from "@/features/portfolio";
import { SystemSettingsPage } from "@/features/system";

export function SystemSettingsWorkflow() {
	const accountsQuery = useQuery(combinedAccountOptionsQueryOptions("system-settings"));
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
