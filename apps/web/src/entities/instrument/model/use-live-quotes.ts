import { useQuery } from "@tanstack/react-query";
import { useMemo } from "react";
import {
	type ClockModeLiteral,
	detectAshareMarketSession,
	isTradingSessionActive,
	type LiveQuoteItemResponse,
	type MarketSessionLiteral,
} from "../api/intraday";
import {
	instrumentEntityQueries,
	LIVE_PULSE_POLL_INTERVAL_MS,
	LIVE_QUOTES_POLL_INTERVAL_MS,
} from "../queries/instrument-entity-queries";

export { LIVE_PULSE_POLL_INTERVAL_MS, LIVE_QUOTES_POLL_INTERVAL_MS };

export interface UseLiveQuotesOptions {
	readonly instrumentIds: readonly number[];
	readonly clockMode: ClockModeLiteral;
	readonly asOfDate: string | null;
	readonly enabled?: boolean | undefined;
	/** Optional injected clock timestamp (ms) for deterministic unit/E2E testing. */
	readonly nowMs?: number | undefined;
}

export interface UseLiveQuotesResult {
	readonly session: MarketSessionLiteral;
	readonly isActive: boolean;
	readonly isLiveFetching: boolean;
	readonly fetchedAt: string | null;
	readonly shortCircuited: boolean;
	readonly degradedReason: string | null;
	readonly quoteByInstrumentId: ReadonlyMap<number, LiveQuoteItemResponse>;
	readonly items: readonly LiveQuoteItemResponse[];
}

export function useLiveQuotes({
	instrumentIds,
	clockMode,
	asOfDate,
	enabled = true,
	nowMs,
}: UseLiveQuotesOptions): UseLiveQuotesResult {
	const dedupedIds = useMemo(() => {
		const seen = new Set<number>();
		const out: number[] = [];
		for (const id of instrumentIds) {
			if (Number.isInteger(id) && id > 0 && !seen.has(id)) {
				seen.add(id);
				out.push(id);
				if (out.length >= 120) break;
			}
		}
		return out;
	}, [instrumentIds]);

	const session = detectAshareMarketSession(clockMode, nowMs);
	const isActive = enabled && clockMode === "live" && isTradingSessionActive(session) && dedupedIds.length > 0;

	const query = useQuery(
		instrumentEntityQueries.liveQuotes({
			ids: dedupedIds,
			clockMode,
			asOfDate,
			isActive,
		}),
	);

	const items = useMemo<readonly LiveQuoteItemResponse[]>(
		() => (isActive && !query.data?.short_circuited ? (query.data?.items ?? []) : []),
		[isActive, query.data],
	);

	const quoteByInstrumentId = useMemo(() => {
		const map = new Map<number, LiveQuoteItemResponse>();
		for (const item of items) {
			if (item.instrument_id != null) {
				map.set(item.instrument_id, item);
			}
		}
		return map;
	}, [items]);

	return {
		session: query.data?.market_session ?? session,
		isActive: isActive && !query.data?.short_circuited,
		isLiveFetching: query.isFetching,
		fetchedAt: query.data?.fetched_at ?? null,
		shortCircuited: query.data?.short_circuited ?? !isActive,
		degradedReason: query.data?.degraded_reason ?? null,
		quoteByInstrumentId,
		items,
	};
}

export interface UseTodayLivePulseOptions {
	readonly clockMode: ClockModeLiteral;
	readonly asOfDate: string | null;
	readonly enabled?: boolean | undefined;
	readonly nowMs?: number | undefined;
}

export function useTodayLivePulse({ clockMode, asOfDate, enabled = true, nowMs }: UseTodayLivePulseOptions) {
	const session = detectAshareMarketSession(clockMode, nowMs);
	const isActive = enabled && clockMode === "live" && isTradingSessionActive(session);

	const query = useQuery(
		instrumentEntityQueries.livePulse({
			clockMode,
			asOfDate,
			isActive,
		}),
	);

	return {
		query,
		session: query.data?.market_session ?? session,
		isActive: isActive && !query.data?.short_circuited,
	};
}

export interface UseLiveMicrostructureOptions {
	readonly instrumentIds: readonly number[];
	readonly clockMode: ClockModeLiteral;
	readonly asOfDate: string | null;
	readonly plannedOrderCnyById?: Readonly<Record<string, number>> | undefined;
	readonly sideById?: Readonly<Record<string, "buy" | "sell">> | undefined;
	readonly enabled?: boolean | undefined;
	readonly nowMs?: number | undefined;
}

export function useLiveMicrostructure({
	instrumentIds,
	clockMode,
	asOfDate,
	plannedOrderCnyById,
	sideById,
	enabled = true,
	nowMs,
}: UseLiveMicrostructureOptions) {
	const ids = useMemo(() => instrumentIds.filter((id) => Number.isInteger(id) && id > 0).slice(0, 30), [instrumentIds]);
	const session = detectAshareMarketSession(clockMode, nowMs);
	const isActive = enabled && clockMode === "live" && isTradingSessionActive(session) && ids.length > 0;

	const query = useQuery(
		instrumentEntityQueries.microstructure({
			ids,
			clockMode,
			asOfDate,
			plannedOrderCnyById,
			sideById,
			isActive,
		}),
	);

	return {
		query,
		session: query.data?.market_session ?? session,
		isActive: isActive && !query.data?.short_circuited,
	};
}
