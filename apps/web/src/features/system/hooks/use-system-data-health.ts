import { type Query, type QueryClient, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { type QueryClockPhase, useQueryClockStore } from "@/features/shell";
import {
	type AlertPreferencesUpdateRequest,
	type BootstrapActionRequest,
	backupSystemSqlite,
	type FallbackSourceActionRequest,
	type IntradayCachePruneRequest,
	pruneIntradayCache,
	type RefetchActionRequest,
	runSystemDoctor,
	sendTestAlert,
	startSystemBootstrap,
	type TestAlertRequest,
	type TriggerWaveActionRequest,
	toggleFallbackSource,
	triggerSystemRefetch,
	triggerSystemWave,
	updateAlertPreferences,
} from "../api/system";
import {
	ALL_LIVE_DOMAIN_QUERY_PREFIXES,
	buildDatasetGenerationMap,
	diffDatasetGenerations,
	type QueryKeyPrefix,
	queryKeyMatchesPrefix,
	resolveAffectedQueryPrefixes,
} from "../model/dataset-cache-invalidation";
import { systemDataHealthKeys, systemQueries } from "../queries/system-queries";

export { systemDataHealthKeys };

function isLiveDomainQuery(query: Query, prefixes: readonly QueryKeyPrefix[]): boolean {
	const key = query.queryKey;
	if (!prefixes.some((prefix) => queryKeyMatchesPrefix(key, prefix))) {
		return false;
	}
	// Never invalidate a query explicitly pinned to historical mode.
	for (const segment of key) {
		if (
			typeof segment === "object" &&
			segment !== null &&
			"mode" in segment &&
			(segment as { readonly mode?: unknown }).mode === "historical"
		) {
			return false;
		}
	}
	return true;
}

async function refetchActivePrefixesAndCountErrors(
	queryClient: QueryClient,
	prefixes: readonly QueryKeyPrefix[],
): Promise<number> {
	if (prefixes.length === 0) return 0;
	const activeQueries = queryClient
		.getQueryCache()
		.findAll({ type: "active" })
		.filter((query) => isLiveDomainQuery(query, prefixes));
	if (activeQueries.length === 0) return 0;

	await Promise.allSettled(
		activeQueries.map((query) =>
			queryClient.refetchQueries({
				queryKey: query.queryKey,
				exact: true,
				type: "active",
			}),
		),
	);
	let failed = 0;
	for (const query of activeQueries) {
		const latest = queryClient.getQueryCache().find({ queryKey: query.queryKey, exact: true });
		if (latest?.state.status === "error") {
			failed += 1;
		}
	}
	return failed;
}

export function useSystemTradingCalendar(exchange = "SSE") {
	const query = useQuery(systemQueries.tradingCalendar(exchange));
	const openDates = query.data?.open_dates;
	useEffect(() => {
		if (openDates && openDates.length > 0) {
			useQueryClockStore.getState().setTradingCalendar(openDates);
		}
	}, [openDates]);
	return query;
}

export function useSystemDataHealth() {
	const queryClient = useQueryClient();
	const query = useQuery(systemQueries.dataHealth());
	useSystemTradingCalendar();

	const prevClockRef = useRef<{ readonly date: string; readonly phase: QueryClockPhase } | null>(null);
	const prevGenerationsRef = useRef<Record<string, number> | null>(null);
	const syncTokenRef = useRef(0);

	const asOfDate = query.data?.current_clock.as_of_date;
	const phase = query.data?.current_clock.phase;
	const datasets = query.data?.datasets;
	const dataUpdatedAt = query.dataUpdatedAt;

	useEffect(() => {
		if (!asOfDate || !phase || dataUpdatedAt <= 0) return;
		const store = useQueryClockStore.getState();
		const nextGenerations = buildDatasetGenerationMap(datasets ?? []);
		const prevClock = prevClockRef.current;
		const prevGenerations = prevGenerationsRef.current;

		const clockChanged = prevClock !== null && (prevClock.date !== asOfDate || prevClock.phase !== phase);
		const changedDatasets = prevGenerations ? diffDatasetGenerations(prevGenerations, nextGenerations) : [];

		prevGenerationsRef.current = nextGenerations;

		// Initial boot or historical mode: update upper live boundary without forcing historical refetch.
		if (prevClock === null || store.mode === "historical") {
			prevClockRef.current = { date: asOfDate, phase };
			store.setLiveBoundary(asOfDate, phase);
			if (prevClock !== null && prevClock.date !== asOfDate) {
				void queryClient.invalidateQueries({ queryKey: systemDataHealthKeys.tradingCalendar });
			}
			return;
		}

		// Live mode cross-day / phase advance:
		if (clockChanged) {
			const token = ++syncTokenRef.current;
			const previousDate = prevClock.date;
			const previousPhase = prevClock.phase;
			if (previousDate !== asOfDate) {
				void queryClient.invalidateQueries({ queryKey: systemDataHealthKeys.tradingCalendar });
			}

			// Advance live boundary so active live queries anchored on (liveDate, livePhase) fetch the new day.
			store.setLiveBoundary(asOfDate, phase);

			// Wait a microtask for React subscribers to mount the new query keys, then verify their fetches.
			void Promise.resolve().then(async () => {
				if (syncTokenRef.current !== token) return;
				const activeNewQueries = queryClient
					.getQueryCache()
					.findAll({ type: "active" })
					.filter((q) => isLiveDomainQuery(q, ALL_LIVE_DOMAIN_QUERY_PREFIXES));
				await Promise.allSettled(
					activeNewQueries.map((q) => {
						if (q.state.fetchStatus === "fetching" && q.promise) {
							return q.promise;
						}
						return queryClient.refetchQueries({ queryKey: q.queryKey, exact: true, type: "active" });
					}),
				);
				if (syncTokenRef.current !== token) return;

				const currentState = useQueryClockStore.getState();
				if (currentState.mode !== "live") return;

				const failedCount = activeNewQueries.filter((q) => {
					const latest = queryClient.getQueryCache().find({ queryKey: q.queryKey, exact: true });
					return latest?.state.status === "error";
				}).length;

				if (failedCount > 0) {
					// Fail closed: revert liveDate back to previousDate so cached old snapshot stays visible
					// with its original business date badge and an explicit refresh-failure notice.
					currentState.setLiveBoundary(previousDate, previousPhase);
					currentState.setLiveRefreshError({
						targetDate: asOfDate,
						targetPhase: phase,
						failedCount,
						message: `刷新至 ${asOfDate} 失败，已保留 ${previousDate} 快照`,
					});
					return;
				}
				prevClockRef.current = { date: asOfDate, phase };
				currentState.setLiveRefreshError(null);
			});
			return;
		}

		// Live mode same-day dataset lake_generation_id increment: selective invalidation only.
		if (changedDatasets.length > 0) {
			const affectedPrefixes = resolveAffectedQueryPrefixes(changedDatasets);
			if (affectedPrefixes.length === 0) return;
			const token = ++syncTokenRef.current;
			void refetchActivePrefixesAndCountErrors(queryClient, affectedPrefixes).then((failedCount) => {
				if (syncTokenRef.current !== token) return;
				const currentState = useQueryClockStore.getState();
				if (currentState.mode !== "live") return;
				if (failedCount > 0) {
					currentState.setLiveRefreshError({
						targetDate: asOfDate,
						targetPhase: phase,
						failedCount,
						message: `数据湖新代际刷新失败（${changedDatasets.join(", ")}），当前仍显示旧快照`,
					});
				} else {
					currentState.setLiveRefreshError(null);
				}
			});
		}
	}, [asOfDate, dataUpdatedAt, datasets, phase, queryClient]);

	return query;
}

export function useSystemTriggerWaveMutation() {
	const queryClient = useQueryClient();
	return useMutation({
		mutationFn: (request: TriggerWaveActionRequest) => triggerSystemWave(request),
		onSuccess: () => {
			void queryClient.invalidateQueries({ queryKey: systemDataHealthKeys.all });
		},
	});
}

export function useSystemRefetchMutation() {
	const queryClient = useQueryClient();
	return useMutation({
		mutationFn: (request: RefetchActionRequest) => triggerSystemRefetch(request),
		onSuccess: () => {
			void queryClient.invalidateQueries({ queryKey: systemDataHealthKeys.all });
		},
	});
}

export function useSystemDoctorMutation() {
	const queryClient = useQueryClient();
	return useMutation({
		mutationFn: () => runSystemDoctor(),
		onSuccess: () => {
			void queryClient.invalidateQueries({ queryKey: systemDataHealthKeys.all });
		},
	});
}

export function useSystemBackupSqliteMutation() {
	const queryClient = useQueryClient();
	return useMutation({
		mutationFn: () => backupSystemSqlite(),
		onSuccess: () => {
			void queryClient.invalidateQueries({ queryKey: systemDataHealthKeys.all });
		},
	});
}

export function useSystemFallbackSourceMutation() {
	const queryClient = useQueryClient();
	return useMutation({
		mutationFn: (request: FallbackSourceActionRequest) => toggleFallbackSource(request),
		onSuccess: () => {
			void queryClient.invalidateQueries({ queryKey: systemDataHealthKeys.all });
		},
	});
}

export function usePruneIntradayCacheMutation() {
	const queryClient = useQueryClient();
	return useMutation({
		mutationFn: (request?: IntradayCachePruneRequest) => pruneIntradayCache(request),
		onSuccess: () => {
			void queryClient.invalidateQueries({ queryKey: systemDataHealthKeys.all });
		},
	});
}

export function useAlertPreferences() {
	return useQuery(systemQueries.alertPreferences());
}

export function useUpdateAlertPreferencesMutation() {
	const queryClient = useQueryClient();
	return useMutation({
		mutationFn: (request: AlertPreferencesUpdateRequest) => updateAlertPreferences(request),
		onSuccess: (updated) => {
			queryClient.setQueryData(systemDataHealthKeys.alertPreferences, updated);
		},
	});
}

export function useSendTestAlertMutation() {
	return useMutation({
		mutationFn: (request: TestAlertRequest) => sendTestAlert(request),
	});
}

export function useSystemBootstrapStatus() {
	return useQuery(systemQueries.bootstrapStatus());
}

export function useSystemBootstrapMutation() {
	const queryClient = useQueryClient();
	return useMutation({
		mutationFn: (request: BootstrapActionRequest) => startSystemBootstrap(request),
		onSuccess: (status) => {
			queryClient.setQueryData(systemDataHealthKeys.bootstrapStatus, status);
			void queryClient.invalidateQueries({ queryKey: systemDataHealthKeys.all });
		},
	});
}
