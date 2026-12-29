import { createStore } from "zustand/vanilla";
import type { BarPeriod, ChartCockpitProps } from "@/components/chart";
import type { QueryClockKey } from "@/entities/query-clock";
import type { InstrumentChart } from "../api/instrument-workspace";
import type { InstrumentPlanSource } from "../hooks/use-instrument-plan";

interface Visit {
	readonly period: BarPeriod;
	readonly snapshot: string;
	readonly view: NonNullable<ChartCockpitProps["initialView"]>;
}

// A bounded history for this running tab. No bars, prices or account data go to disk.
const visits = createStore(() => new Map<string, Visit>());

export function chartVisitKey(
	source: InstrumentPlanSource & { readonly id: string; readonly returnTo?: string | undefined },
	clock: QueryClockKey,
): string | null {
	if (!source.source || !source.observeDate || !clock.asOfDate) return null;
	if ((source.source === "signals" || source.planId) && !(source.planId && source.accountId && source.planVersion))
		return null;
	return JSON.stringify([
		source.source,
		source.id,
		source.observeDate,
		source.accountId,
		source.planId,
		source.planVersion,
		source.returnTo,
		clock.mode,
		clock.asOfDate,
		clock.phase,
	]);
}

export function chartSnapshot(
	chart: InstrumentChart,
	minutes?: { readonly source: string; readonly fetched_at: string | null; readonly freshness_semantics: string },
) {
	if (!chart.source_snapshot_ids.length || !chart.calendar_snapshot_ids.length || (minutes && !minutes.fetched_at))
		return null;
	return JSON.stringify([
		chart.instrument_id,
		chart.period,
		chart.adjustment,
		chart.adjustment_anchor_date,
		chart.as_of,
		chart.knowledge_cutoff,
		chart.publication_cutoff,
		chart.data_version_id,
		chart.sources,
		chart.source_snapshot_ids,
		chart.calendar_snapshot_ids,
		minutes?.source,
		minutes?.fetched_at,
		minutes?.freshness_semantics,
	]);
}

export function previousChartVisit(key: string | null) {
	return key ? visits.getState().get(key) : undefined;
}

export function chartVisit(key: string, period: BarPeriod, snapshot: string) {
	const previous = previousChartVisit(key);
	const samePeriod = previous?.period === period;
	const changed = samePeriod && previous.snapshot !== snapshot;
	return {
		identity: JSON.stringify([key, period, snapshot]),
		changed,
		initialView: samePeriod && !changed ? previous.view : undefined,
		onViewClose(view: Visit["view"]) {
			const next = new Map(visits.getState());
			next.delete(key);
			next.set(key, { period, snapshot, view });
			const oldest = next.keys().next();
			if (next.size > 32 && !oldest.done) next.delete(oldest.value);
			visits.setState(next, true);
		},
	};
}
