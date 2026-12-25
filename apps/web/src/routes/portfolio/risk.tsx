import { createFileRoute } from "@tanstack/react-router";
import { RiskPage, type RiskScenarioMode } from "@/features/portfolio";

function parseOptionalNumber(raw: unknown): number | undefined {
	if (typeof raw === "number" && Number.isFinite(raw)) return raw;
	if (typeof raw === "string" && raw.trim() !== "") {
		const n = Number(raw);
		if (Number.isFinite(n)) return n;
	}
	return undefined;
}

function parseScenarioMode(raw: unknown): RiskScenarioMode | undefined {
	return raw === "current" || raw === "single" || raw === "all_pending" ? raw : undefined;
}

export interface RiskRouteSearch {
	readonly plan_id?: string | undefined;
	readonly account_id?: string | undefined;
	readonly signal_date?: string | undefined;
	readonly plan_version?: number | undefined;
	readonly shares?: number | undefined;
	readonly price?: number | undefined;
	readonly scenario?: RiskScenarioMode | undefined;
}

export const Route = createFileRoute("/portfolio/risk")({
	validateSearch: (search: Record<string, unknown>): RiskRouteSearch => ({
		plan_id: typeof search["plan_id"] === "string" ? search["plan_id"] : undefined,
		account_id: typeof search["account_id"] === "string" ? search["account_id"] : undefined,
		signal_date: typeof search["signal_date"] === "string" ? search["signal_date"] : undefined,
		plan_version: parseOptionalNumber(search["plan_version"]),
		shares: parseOptionalNumber(search["shares"]),
		price: parseOptionalNumber(search["price"]),
		scenario: parseScenarioMode(search["scenario"]),
	}),
	component: PortfolioRiskRoute,
});

function PortfolioRiskRoute() {
	const search = Route.useSearch();
	const navigate = Route.useNavigate();
	return (
		<RiskPage
			initialPlanId={search.plan_id}
			initialAccountId={search.account_id}
			initialSignalDate={search.signal_date}
			initialPlanVersion={search.plan_version}
			initialDraftShares={search.shares}
			initialDraftPrice={search.price}
			initialScenarioMode={search.scenario ?? "single"}
			onScenarioModeChange={(scenario) => {
				void navigate({
					search: (prev: RiskRouteSearch) => ({ ...prev, scenario }),
					replace: true,
				});
			}}
		/>
	);
}
