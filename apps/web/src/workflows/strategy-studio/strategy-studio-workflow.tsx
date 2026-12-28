import { useQuery } from "@tanstack/react-query";
import { useRouter } from "@tanstack/react-router";
import { useEffect, useMemo, useState } from "react";
import { paperAccountsQueryOptions } from "@/features/portfolio";
import type { StrategyStudioPaperAccountOption } from "@/features/strategies";
import { parseFactorLabRouteSearch } from "@/lib/recent-research";
import { StrategyStudioSession } from "./studio-validation-session";

export interface StrategyStudioWorkflowProps {
	readonly strategyId: string;
	readonly initialStudyId?: string | undefined;
	readonly initialMonth?: string | undefined;
}

function readStudySearch() {
	if (typeof window === "undefined" || !window.location.search) return {};
	return parseFactorLabRouteSearch(Object.fromEntries(new URLSearchParams(window.location.search).entries()));
}

export function StrategyStudioWorkflow({ strategyId, initialStudyId, initialMonth }: StrategyStudioWorkflowProps) {
	const router = useRouter({ warn: false });
	const [urlSearch, setUrlSearch] = useState(() => readStudySearch());

	useEffect(() => {
		setUrlSearch(readStudySearch());
		if (!router || typeof router.subscribe !== "function") return;
		return router.subscribe("onResolved", () => {
			setUrlSearch(readStudySearch());
		});
	}, [router]);

	const paperAccountsQuery = useQuery(paperAccountsQueryOptions({ staleTime: 30_000 }));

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
		<StrategyStudioSession
			key={strategyId}
			strategyId={strategyId}
			paperAccounts={paperAccounts}
			initialStudyId={initialStudyId ?? urlSearch.studyId}
			initialMonth={initialMonth ?? urlSearch.month}
		/>
	);
}
