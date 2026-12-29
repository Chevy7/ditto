import { useQuery } from "@tanstack/react-query";
import { useSignalPlansProgress } from "@/entities/account";
import { isValidIsoCalendarDate } from "@/lib/iso-calendar-date";
import { instrumentQueries } from "../queries/instrument-queries";
import { useActiveQueryClockKey } from "./use-instrument-workspace";

export interface InstrumentPlanSource {
	readonly source?: "screener" | "signals" | "watchlist" | "calendar" | undefined;
	readonly accountId?: string | undefined;
	readonly planId?: string | undefined;
	readonly planVersion?: number | undefined;
	readonly observeDate?: string | undefined;
}

// The observation fixes the chart window. Project ledger progress at the business clock,
// including when a previous signal is being reconciled on a later trading day.
export function useInstrumentPlan(
	instrumentId: number,
	{ source, accountId, planId, planVersion, observeDate }: InstrumentPlanSource,
) {
	const { mode, asOfDate: date, phase } = useActiveQueryClockKey();
	const historical = mode === "historical";
	const valid = Number.isSafeInteger(instrumentId) && instrumentId > 0;
	const anchor = observeDate && isValidIsoCalendarDate(observeDate) ? observeDate : undefined;
	const asOfDate = historical || (date && anchor && date < anchor) ? date : (anchor ?? date);
	const observationPhase = asOfDate && date && asOfDate < date ? "POST_CLOSE" : phase;
	const contextQuery = useQuery(
		instrumentQueries.dualContext(
			valid ? instrumentId : 0,
			instrumentId,
			{ ...(asOfDate ? { asOfDate, phase: observationPhase } : {}), accountId },
			valid && !!date,
		),
	);
	const context = contextQuery.data;
	const exact = source === "signals" || Boolean(planId);
	const linked = !exact || Boolean(planId && accountId && planVersion && (source !== "signals" || anchor));
	const owner = accountId ?? context?.today_plan_object?.account_id ?? undefined;
	const enabled = valid && linked && Boolean(date) && (!historical || !!owner);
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
	const failed = contextQuery.isError || (enabled && progress.query.isError);
	const fetching = contextQuery.isFetching || (enabled && progress.query.isFetching);
	const retry = () => {
		if (contextQuery.isError) void contextQuery.refetch();
		if (enabled && progress.query.isError) void progress.query.refetch();
	};
	const due = rows.filter((row) => row.earliest_executable_date === date);
	const choices = due.length ? due : rows;
	const syncedPlan = !failed && choices.length === 1 ? choices[0] : undefined;
	const dualContext =
		context &&
		(failed || exact || historical) &&
		(!syncedPlan || context.today_plan_object?.plan_id !== syncedPlan.plan_id)
			? { ...context, today_plan_object: null, has_both_objects: false }
			: (context ?? null);
	return { syncedPlan, dualContext, fetching, failed, retry, clockDate: date ?? anchor };
}
