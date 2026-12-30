import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useSignalPlansProgress } from "@/entities/account";
import { type ScreenerVisitSnapshot, screenerVisitKeys } from "@/entities/instrument";

import { isValidIsoCalendarDate } from "@/lib/iso-calendar-date";
import type { DualContextCandidateResponse } from "../api/dual-context";
import { instrumentQueries } from "../queries/instrument-queries";
import { useActiveQueryClockKey } from "./use-instrument-workspace";

export interface InstrumentPlanSource {
	readonly source?: "screener" | "signals" | "watchlist" | "calendar" | undefined;
	readonly accountId?: string | undefined;
	readonly planId?: string | undefined;
	readonly planVersion?: number | undefined;
	readonly visit?: string | undefined;
	readonly observeDate?: string | undefined;
}

// An immediate run may never be persisted. The latest saved hit has no run ID,
// so it cannot prove what the user selected, even for the same instrument and day.
function visitedCandidate(
	run: ScreenerVisitSnapshot | undefined,
	instrumentId: number,
	anchor: string | undefined,
	phase: ScreenerVisitSnapshot["as_of_phase"],
): DualContextCandidateResponse | null {
	if (
		!run?.run_id ||
		run.trade_date !== anchor ||
		run.as_of_phase !== phase ||
		run.temporal_context?.observation_date !== anchor
	)
		return null;
	const hit = run.candidates.find((row) => row.instrument_id === instrumentId);
	if (!hit) return null;
	return {
		source: "screener",
		screener_id: run.screener_id,
		screener_name: run.screener_name,
		screening_phase: run.as_of_phase,
		temporal_context: run.temporal_context,
		rank: hit.rank,
		score: hit.score,
		prev_rank: hit.prev_rank ?? null,
		stay_days: hit.stay_days,
		entry_rank_threshold: hit.entry_rank_threshold ?? run.entry_rank_threshold ?? null,
		exit_rank_threshold: hit.exit_rank_threshold ?? run.exit_rank_threshold ?? null,
		thesis: "",
		invalidation_condition: "",
	};
}

// The observation fixes the chart window. Project ledger progress at the business clock,
// including when a previous signal is being reconciled on a later trading day.
export function useInstrumentPlan(
	instrumentId: number,
	{ source, accountId, planId, planVersion, observeDate, visit }: InstrumentPlanSource,
) {
	const client = useQueryClient();
	const { mode, asOfDate: date, phase } = useActiveQueryClockKey();
	const runVisit = source === "screener" ? visit : undefined;
	const historical = mode === "historical";
	const valid = Number.isSafeInteger(instrumentId) && instrumentId > 0;
	const anchor = observeDate && isValidIsoCalendarDate(observeDate) ? observeDate : undefined;
	const asOfDate = (historical && !runVisit) || (date && anchor && date < anchor) ? date : (anchor ?? date);
	const observationPhase = asOfDate && date && asOfDate < date ? "POST_CLOSE" : phase;
	const contextQuery = useQuery(
		instrumentQueries.dualContext(
			valid ? instrumentId : 0,
			instrumentId,
			{ ...(asOfDate ? { asOfDate, phase: observationPhase } : {}), accountId },
			valid && !!date,
		),
	);
	const stored = contextQuery.isSuccess ? contextQuery.data : undefined;
	const record =
		runVisit && anchor && date && anchor <= date
			? client.getQueryState<{ snapshot: ScreenerVisitSnapshot }>(
					screenerVisitKeys.visit(runVisit, instrumentId, screenerVisitKeys.clock(mode, date, phase)),
				)
			: undefined;
	const candidate = record?.isInvalidated
		? null
		: visitedCandidate(record?.data?.snapshot, instrumentId, anchor, observationPhase);
	const unresolvedRun = Boolean(runVisit && !candidate);
	const context =
		stored && runVisit
			? { ...stored, candidate_object: candidate, has_both_objects: Boolean(candidate && stored.today_plan_object) }
			: stored;
	const exact = source === "signals" || Boolean(planId);
	const linked = !exact || Boolean(planId && accountId && planVersion && (source !== "signals" || anchor));
	const owner = accountId ?? context?.today_plan_object?.account_id ?? undefined;
	const enabled = valid && linked && Boolean(date) && (!!owner || (!historical && contextQuery.isSuccess));
	const progress = useSignalPlansProgress({
		isReopening: exact || historical,
		accountId: owner,
		instrumentId: valid ? instrumentId : undefined,
		...(date ? { valuation: { asOfDate: date, phase, historical } } : {}),
		enabled,
	});
	const wanted = planId ?? context?.today_plan_object?.plan_id;
	const rows = enabled
		? progress.plans.filter(
				(plan) =>
					plan.instrument_id === instrumentId &&
					(!owner || plan.account_id === owner) &&
					(!wanted || plan.plan_id === wanted) &&
					(planVersion === undefined || plan.plan_version === planVersion) &&
					(source !== "signals" || plan.signal_date === anchor) &&
					(!date ||
						(plan.signal_date <= date &&
							(plan.basis_close_date < date || (phase === "POST_CLOSE" && plan.basis_close_date === date)))),
			)
		: [];
	const failures = [];
	if (contextQuery.isError)
		failures.push({ label: "图上计划与候选", date: asOfDate, phase: observationPhase, query: contextQuery });
	if (enabled && progress.query.isError) failures.push({ label: "账户进度", date, phase, query: progress.query });
	const failed = failures.length > 0;
	const fetching = contextQuery.isFetching || (enabled && progress.query.isFetching);
	const due = rows.filter((row) => row.earliest_executable_date === date);
	const choices = due.length ? due : rows;
	const syncedPlan = !failed && choices.length === 1 ? choices[0] : undefined;
	const dualContext =
		context &&
		(failed || exact || historical) &&
		(!syncedPlan || context.today_plan_object?.plan_id !== syncedPlan.plan_id)
			? { ...context, today_plan_object: null, has_both_objects: false }
			: (context ?? null);
	return { syncedPlan, dualContext, fetching, failures, unresolvedRun, clockDate: date ?? anchor };
}
