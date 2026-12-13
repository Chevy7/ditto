import { createFileRoute } from "@tanstack/react-router";
import type { UnifiedAccountTab } from "@/features/portfolio";
import { PortfolioAccountsWorkflow } from "@/workflows/portfolio-accounts";

function parseTab(raw: unknown): UnifiedAccountTab {
	if (raw === "model" || raw === "paper" || raw === "manual") return raw;
	return "manual";
}

export const Route = createFileRoute("/portfolio/accounts")({
	validateSearch: (search: Record<string, unknown>) => ({
		tab: parseTab(search["tab"]),
		account_id: typeof search["account_id"] === "string" ? search["account_id"] : undefined,
		session_id: typeof search["session_id"] === "string" ? search["session_id"] : undefined,
	}),
	component: PortfolioAccountsRoute,
	staticData: { title: "三账户账本" },
});

function PortfolioAccountsRoute() {
	const search = Route.useSearch();
	const navigate = Route.useNavigate();
	return (
		<PortfolioAccountsWorkflow
			tab={search.tab}
			accountId={search.account_id}
			sessionId={search.session_id}
			onTabChange={(nextTab) => {
				void navigate({
					replace: true,
					search: { tab: nextTab, account_id: search.account_id, session_id: search.session_id },
				});
			}}
		/>
	);
}
