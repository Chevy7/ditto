import { useQuery } from "@tanstack/react-query";
import { useQueryClockStore } from "@/features/shell";
import { isValidIsoCalendarDate } from "@/lib/iso-calendar-date";
import { type InstrumentIdentity, parseInstrumentId } from "../api/instrument-workspace";
import {
	queryTechnicalAnalysis,
	type TechnicalAnalysisQueryBody,
	type TechnicalAnalysisSpecRequest,
} from "../api/technical-analysis";
import { instrumentKeys, useInstrumentDetail } from "./use-instrument-workspace";

const V1_SPEC = {
	algorithm_version: "technical-analysis.v1",
	atr_window: 14,
	donchian_window: 20,
	macd_fast: 12,
	macd_signal: 9,
	macd_slow: 26,
	return_window: 20,
	rsi_window: 14,
	slope_window: 5,
	spec_id: "technical-analysis-core",
	spec_version: "1",
	support_resistance_window: 60,
	timeframes: ["daily", "weekly"],
	trend_window: 20,
	volatility_window: 20,
	volume_window: 20,
} as const satisfies TechnicalAnalysisSpecRequest;

function instrumentCode(identity: InstrumentIdentity): string {
	const exchangeSuffix = { BSE: "BJ", SSE: "SH", SZSE: "SZ" }[identity.exchange] ?? identity.exchange;
	return `${identity.ticker}.${exchangeSuffix}`;
}

export function useInstrumentTechnicalAnalysis(id: string, observeDate: string | undefined) {
	const identity = useInstrumentDetail(id);
	const clockMode = useQueryClockStore((state) => state.mode);
	const clockAsOfDate = useQueryClockStore((state) => state.asOfDate);
	const clockPhase = useQueryClockStore((state) => state.phase);
	const liveDate = useQueryClockStore((state) => state.liveDate);
	const livePhase = useQueryClockStore((state) => state.livePhase);

	const explicitDate = observeDate && isValidIsoCalendarDate(observeDate) ? observeDate : null;
	const validHistoricalDate =
		clockMode === "historical" && clockAsOfDate && isValidIsoCalendarDate(clockAsOfDate) ? clockAsOfDate : null;
	const validLiveDate = liveDate && isValidIsoCalendarDate(liveDate) ? liveDate : null;

	let effectiveDate: string | null = null;
	let effectivePhase: "PRE_OPEN" | "POST_CLOSE" = "POST_CLOSE";
	if (validHistoricalDate !== null) {
		// Active historical QueryClock is a hard PIT upper bound; never allow URL observeDate
		// to exceed clockAsOfDate or leak same-day POST_CLOSE under PRE_OPEN.
		effectiveDate = explicitDate !== null && explicitDate <= validHistoricalDate ? explicitDate : validHistoricalDate;
		effectivePhase = effectiveDate === validHistoricalDate ? clockPhase : "POST_CLOSE";
	} else if (validLiveDate !== null) {
		effectiveDate = explicitDate !== null && explicitDate <= validLiveDate ? explicitDate : validLiveDate;
		effectivePhase = effectiveDate === validLiveDate ? livePhase : "POST_CLOSE";
	} else if (explicitDate !== null) {
		effectiveDate = explicitDate;
		effectivePhase = "POST_CLOSE";
	}
	const cutoffIso = effectiveDate
		? `${effectiveDate}T${effectivePhase === "PRE_OPEN" ? "09:00:00" : "15:00:00"}+08:00`
		: null;

	let instrumentId: number | null = null;
	try {
		instrumentId = parseInstrumentId(id);
	} catch {
		instrumentId = null;
	}
	const body: TechnicalAnalysisQueryBody | null =
		identity.data && cutoffIso !== null && instrumentId !== null
			? {
					as_of: cutoffIso,
					instrument_code: instrumentCode(identity.data),
					instrument_id: instrumentId,
					instrument_name: identity.data.name,
					knowledge_cutoff: cutoffIso,
					portfolio_snapshot_id: null,
					publication_cutoff: cutoffIso,
					research_case_id: null,
					selection_run_id: null,
					// 空快照集由服务端解析 observed Lake v2 快照集。
					source_snapshot_ids: [],
					spec: V1_SPEC,
				}
			: null;

	const analysis = useQuery({
		queryKey: [...instrumentKeys.all, id, "technical-analysis", effectiveDate ?? "none", effectivePhase, body],
		queryFn: () => {
			if (!body) throw new Error("technical analysis requires an explicit observation date context");
			return queryTechnicalAnalysis(body);
		},
		enabled: body !== null,
		staleTime: Number.POSITIVE_INFINITY,
	});

	return { analysis, effectiveDate, effectivePhase, identity };
}
