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

function isAnomalyKind(value: unknown): value is DecisionContextAnomaly["kind"] {
	return (
		value === "invalid_date" ||
		value === "missing_phase" ||
		value === "duplicate_param_conflict" ||
		value === "invalid_return_to"
	);
}

function isDecisionContextAnomaly(raw: unknown): raw is DecisionContextAnomaly {
	if (typeof raw !== "object" || raw === null) return false;
	return (
		"kind" in raw &&
		isAnomalyKind(raw.kind) &&
		"field" in raw &&
		typeof raw.field === "string" &&
		"rawValue" in raw &&
		typeof raw.rawValue === "string" &&
		"message" in raw &&
		typeof raw.message === "string"
	);
}

function parsePriorAnomalies(raw: unknown): DecisionContextAnomaly[] {
	if (!Array.isArray(raw)) return [];
	return raw.filter(isDecisionContextAnomaly);
}

export interface RiskRouteSearch {
	readonly plan_id?: string | undefined;
	readonly account_id?: string | undefined;
	readonly signal_date?: string | undefined;
	readonly as_of_date?: string | undefined;
	readonly earliest_executable_date?: string | undefined;
	readonly lake_generation_id?: number | undefined;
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
		const ctx = parseDecisionContextSearch(search);
		const signalCtx =
			search["signal_date"] !== undefined
				? parseDecisionContextSearch({ as_of_date: search["signal_date"], phase: "POST_CLOSE" })
				: null;
		const signalAnomalies = signalCtx
			? signalCtx.anomalies
					.filter((a) => a.field === "as_of_date")
					.map((a) => ({
						...a,
						field: "signal_date",
						message: a.message.replace("as_of_date", "signal_date"),
					}))
			: [];
		const allAnomalies = [...ctx.anomalies, ...signalAnomalies];
		// TanStack Router may invoke validateSearch again on its already-sanitized output;
		// retain unresolved prior anomalies so stripped invalid/duplicate params stay visible.
		const priorAnomalies = parsePriorAnomalies(search["contextAnomalies"]).filter((a) => {
			if (a.field === "account_id" && ctx.accountId !== undefined) return false;
			if (a.field === "plan_id" && ctx.planId !== undefined) return false;
			if (a.field === "as_of_date" && a.kind === "invalid_date" && ctx.asOfDate !== undefined) return false;
			if (a.field === "basis_close_date" && ctx.basisCloseDate !== undefined) return false;
			if (a.field === "signal_date" && signalCtx?.asOfDate !== undefined) return false;
			if (a.field === "phase" && ctx.phase !== undefined) return false;
			if (a.field === "returnTo" && ctx.returnTo !== undefined) return false;
			if (a.field === "plan_version" && ctx.planVersion !== undefined) return false;
			return !allAnomalies.some((cur) => cur.field === a.field && cur.kind === a.kind);
		});
		const mergedAnomalies = [...allAnomalies, ...priorAnomalies];
		const hasPlanVersionAnomaly = mergedAnomalies.some((a) => a.field === "plan_version");
		return {
			plan_id: ctx.planId,
			account_id: ctx.accountId,
			signal_date: signalCtx?.asOfDate,
			as_of_date: ctx.asOfDate,
			basis_close_date: ctx.basisCloseDate,
			earliest_executable_date: ctx.earliestExecutableDate,
			lake_generation_id: ctx.lakeGenerationId,
			phase: ctx.phase,
			plan_version:
				ctx.planVersion ?? (hasPlanVersionAnomaly ? undefined : parseOptionalNumber(search["plan_version"])),
			shares: parseOptionalNumber(search["shares"]),
			price: parseOptionalNumber(search["price"]),
			scenario: parseScenarioMode(search["scenario"]),
			returnTo: ctx.returnTo,
			contextAnomalies: mergedAnomalies.length > 0 ? mergedAnomalies : undefined,
		};
	},
	component: PortfolioRiskRoute,
});

function PortfolioRiskRoute() {
	const search = Route.useSearch();
	const navigate = Route.useNavigate();
	return (
		<RiskPage
			key={JSON.stringify([
				search.plan_id,
				search.account_id,
				search.as_of_date,
				search.phase,
				search.signal_date,
				search.plan_version,
				search.lake_generation_id,
				search.returnTo,
			])}
			initialPlanId={search.plan_id}
			initialAccountId={search.account_id}
			initialSignalDate={search.signal_date}
			initialBasisCloseDate={search.basis_close_date}
			initialAsOfDate={search.as_of_date}
			initialPhase={search.phase}
			initialGeneration={search.lake_generation_id}
			initialExecutionDate={search.earliest_executable_date}
			initialPlanVersion={search.plan_version}
			initialDraftShares={search.shares}
			initialDraftPrice={search.price}
			initialScenarioMode={search.scenario ?? "single"}
			contextAnomalies={search.contextAnomalies}
			returnTo={search.returnTo}
			onSelectPlan={(plan, clock) => {
				void navigate({
					search: (prev: RiskRouteSearch) => ({
						...prev,
						plan_id: plan.plan_id,
						account_id: plan.account_id,
						signal_date: plan.signal_date,
						basis_close_date: plan.basis_close_date,
						earliest_executable_date: plan.earliest_executable_date,
						as_of_date: clock.asOf,
						phase: clock.phase,
						lake_generation_id: clock.generation,
						returnTo: clock.returnTo,
						plan_version: plan.plan_version,
						shares: undefined,
						price: undefined,
					}),
				});
			}}
			onScenarioModeChange={(scenario) => {
				void navigate({
					search: (prev: RiskRouteSearch) => ({ ...prev, scenario }),
					replace: true,
				});
			}}
		/>
	);
}
