import { createFileRoute } from "@tanstack/react-router";
import { type DecisionContextAnomaly, parseDecisionContextSearch } from "@/entities/query-clock";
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

function buildMultiValueSearchRecord(queryString: string): Record<string, unknown> {
	const params = new URLSearchParams(queryString);
	const out: Record<string, unknown> = {};
	for (const key of new Set(params.keys())) {
		const values = params.getAll(key);
		out[key] = values.length > 1 ? values : values[0];
	}
	return out;
}

export interface RiskRouteSearch {
	readonly plan_id?: string | undefined;
	readonly account_id?: string | undefined;
	readonly signal_date?: string | undefined;
	readonly as_of_date?: string | undefined;
	readonly basis_close_date?: string | undefined;
	readonly phase?: "PRE_OPEN" | "POST_CLOSE" | undefined;
	readonly plan_version?: number | undefined;
	readonly shares?: number | undefined;
	readonly price?: number | undefined;
	readonly scenario?: RiskScenarioMode | undefined;
	readonly returnTo?: string | undefined;
	readonly contextAnomalies?: readonly DecisionContextAnomaly[] | undefined;
}

export const Route = createFileRoute("/portfolio/risk")({
	validateSearch: (search: Record<string, unknown>): RiskRouteSearch => {
		const rawInput =
			typeof window !== "undefined" && window.location.search
				? { ...search, ...buildMultiValueSearchRecord(window.location.search) }
				: search;
		const ctx = parseDecisionContextSearch(rawInput);
		const signalCtx =
			rawInput["signal_date"] !== undefined
				? parseDecisionContextSearch({ as_of_date: rawInput["signal_date"], phase: "POST_CLOSE" })
				: null;
		const signalAnomalies = signalCtx
			? signalCtx.anomalies.filter((a) => a.field === "as_of_date").map((a) => ({ ...a, field: "signal_date" }))
			: [];
		const allAnomalies = [...ctx.anomalies, ...signalAnomalies];
		return {
			plan_id: ctx.planId,
			account_id: ctx.accountId,
			signal_date: signalCtx?.asOfDate,
			as_of_date: ctx.asOfDate,
			basis_close_date: ctx.basisCloseDate,
			phase: ctx.phase,
			plan_version: ctx.planVersion ?? parseOptionalNumber(rawInput["plan_version"]),
			shares: parseOptionalNumber(rawInput["shares"]),
			price: parseOptionalNumber(rawInput["price"]),
			scenario: parseScenarioMode(rawInput["scenario"]),
			returnTo: ctx.returnTo,
			contextAnomalies: allAnomalies.length > 0 ? allAnomalies : undefined,
		};
	},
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
			initialBasisCloseDate={search.basis_close_date ?? search.as_of_date}
			initialPlanVersion={search.plan_version}
			initialDraftShares={search.shares}
			initialDraftPrice={search.price}
			initialScenarioMode={search.scenario ?? "single"}
			contextAnomalies={search.contextAnomalies}
			returnTo={search.returnTo}
			onScenarioModeChange={(scenario) => {
				void navigate({
					search: (prev: RiskRouteSearch) => ({ ...prev, scenario }),
					replace: true,
				});
			}}
		/>
	);
}
