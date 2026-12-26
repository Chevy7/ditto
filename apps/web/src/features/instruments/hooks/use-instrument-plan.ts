import { useQuery } from "@tanstack/react-query";
import { useSignalPlansProgress } from "@/entities/account";
import { useQueryClockStore } from "@/features/shell";
import { isValidIsoCalendarDate } from "@/lib/iso-calendar-date";
import { instrumentQueries } from "../queries/instrument-queries";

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
	const historical = useQueryClockStore((s) => s.mode === "historical");
	const date = useQueryClockStore((s) => (s.mode === "historical" ? s.asOfDate : s.liveDate));
	const phase = useQueryClockStore((s) => s.phase);
	const valid = Number.isSafeInteger(instrumentId) && instrumentId > 0;
	const anchor = observeDate && isValidIsoCalendarDate(observeDate) ? observeDate : undefined;
	const asOfDate = historical ? date : anchor;
	const { data: context } = useQuery(
		instrumentQueries.dualContext(
			valid ? instrumentId : 0,
			instrumentId,
			{ ...(asOfDate ? { asOfDate, phase } : {}), accountId },
			valid,
		),
	);
	const exact = source === "signals" || Boolean(planId);
	const linked = !exact || Boolean(planId && accountId && planVersion && (source !== "signals" || anchor));
	const owner = accountId ?? context?.today_plan_object?.account_id ?? undefined;
	const enabled = valid && linked && (!historical || Boolean(owner && date));
	const progress = useSignalPlansProgress({
		accountId: owner,
		instrumentId: valid ? instrumentId : undefined,
		...(owner && date ? { valuation: { asOfDate: date, phase } } : {}),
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
					(!historical || (date && plan.signal_date <= date)),
			)
		: [];
	const syncedPlan = rows.length === 1 ? rows[0] : undefined;
	const dualContext =
		context && exact && (!syncedPlan || context.today_plan_object?.plan_id !== syncedPlan.plan_id)
			? { ...context, today_plan_object: null, has_both_objects: false }
			: (context ?? null);
	return { syncedPlan, dualContext, fetching: enabled && progress.query.isFetching, clockDate: date ?? anchor };
}
