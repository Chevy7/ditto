import { type QueryClient, useIsMutating, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import { isRejectedWrite } from "@/api/errors";
import { useQueryClockStore } from "@/features/shell";
import {
	type AlertPreferencesUpdateRequest,
	type BootstrapActionRequest,
	backupSystemSqlite,
	type DatasetHealthEntry,
	type FallbackSourceActionRequest,
	type IntradayCachePruneRequest,
	pruneIntradayCache,
	type RefetchActionRequest,
	runSystemDoctor,
	sendTestAlert,
	startSystemBootstrap,
	type TestAlertRequest,
	toggleFallbackSource,
	triggerSystemRefetch,
	triggerSystemWave,
	updateAlertPreferences,
} from "../api/system";
import type { DataHealthSyncState } from "../model/dataset-cache-invalidation";
import type { WaveAttempt } from "../model/wave-evidence";
import { systemDataHealthKeys, systemQueries } from "../queries/system-queries";
import { useUnconfirmedWaveStore } from "../stores/wave-inspection-store";

export { systemDataHealthKeys };

const syncStateByClient = new WeakMap<QueryClient, DataHealthSyncState>();

function getSyncState(queryClient: QueryClient): DataHealthSyncState {
	let state = syncStateByClient.get(queryClient);
	if (!state) {
		state = {
			committedClock: null,
			observedSources: null,
			refreshingClock: null,
			pendingDatasets: new Set<string>(),
			lastProcessedUpdatedAt: 0,
			syncToken: 0,
		};
		syncStateByClient.set(queryClient, state);
	}
	return state;
}

/** Unpublished failures retain their last generation, but change what the UI may claim. */
function changedSources(
	previous: ReadonlyMap<string, DatasetHealthEntry>,
	current: ReadonlyMap<string, DatasetHealthEntry>,
) {
	const changed = new Set<string>();
	for (const key of previous.keys()) if (!current.has(key)) changed.add(key);
	for (const [key, next] of current) {
		const prior = previous.get(key);
		if (
			!prior ||
			prior.lake_generation_id !== next.lake_generation_id ||
			prior.status !== next.status ||
			prior.optional_skip !== next.optional_skip ||
			prior.latest_business_date !== next.latest_business_date ||
			prior.row_count !== next.row_count ||
			prior.source !== next.source
		)
			changed.add(key);
	}
	return changed;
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

export function useSystemDataHealth(options?: { readonly refetchOnMount: "always" }) {
	const queryClient = useQueryClient();
	const query = useQuery(systemQueries.dataHealth(options));
	useSystemTradingCalendar();

	const asOfDate = query.data?.current_clock.as_of_date;
	const phase = query.data?.current_clock.phase;
	const datasets = query.data?.datasets;
	const dataUpdatedAt = query.dataUpdatedAt;

	useEffect(() => {
		if (!asOfDate || !phase || dataUpdatedAt <= 0) return;
		const sync = getSyncState(queryClient);
		if (sync.lastProcessedUpdatedAt === dataUpdatedAt) return;
		sync.lastProcessedUpdatedAt = dataUpdatedAt;

		const nextSources = new Map(datasets?.map((entry) => [entry.dataset_key, entry] as const));
		const previousSources = sync.observedSources;
		sync.observedSources = nextSources;
		const prevClock = sync.committedClock;
		if (prevClock === null) {
			sync.committedClock = { date: asOfDate, phase };
			useQueryClockStore.getState().setLiveBoundary(asOfDate, phase);
			return;
		}

		const sameTarget = sync.refreshingClock?.date === asOfDate && sync.refreshingClock.phase === phase;
		// A second transition can return to the committed boundary before the first settles.
		const clockChanged =
			prevClock.date !== asOfDate || prevClock.phase !== phase || (sync.refreshingClock !== null && !sameTarget);
		const changed = changedSources(previousSources ?? new Map(), nextSources);
		// Keep an unresolved scope until its latest refresh succeeds. A fast reversal
		// (ready → failed → ready) must fence off the in-flight failed snapshot.
		if (!changed.size && sameTarget) return;
		for (const key of changed) sync.pendingDatasets.add(key);
		if (!clockChanged && !sync.pendingDatasets.size) return;
		sync.refreshingClock = { date: asOfDate, phase };
		const token = ++sync.syncToken;
		void import("../model/dataset-cache-invalidation")
			.then(({ syncLiveHealthTransition }) =>
				syncLiveHealthTransition({
					queryClient,
					sync,
					token,
					asOfDate,
					phase,
					previousDate: prevClock.date,
					previousPhase: prevClock.phase,
					clockChanged,
					sameTarget,
					changedDatasets: Array.from(sync.pendingDatasets),
					calendarQueryKey: systemDataHealthKeys.tradingCalendar,
				}),
			)
			.finally(() => {
				if (sync.syncToken === token) sync.refreshingClock = null;
			});
	}, [asOfDate, dataUpdatedAt, datasets, phase, queryClient]);

	return query;
}

const manualWave = { mutationKey: ["system", "trigger-wave"] as const };

export function useSystemTriggerWaveMutation() {
	const queryClient = useQueryClient();
	const isPending = useIsMutating(manualWave) > 0;
	const { mutate } = useMutation({
		...manualWave,
		// An inspection data date (e.g. yesterday for wave4) is never an execution date.
		mutationFn: ({ wave }: WaveAttempt) => triggerSystemWave({ wave }),
		onError: (error, attempt) => {
			if (!isRejectedWrite(error)) {
				useUnconfirmedWaveStore.setState((pending) => [...pending, attempt], true);
			}
		},
		onSuccess: () => {
			void queryClient.invalidateQueries({ queryKey: systemDataHealthKeys.all });
		},
	});
	return { mutate, isPending };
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

const bootstrapStart = { mutationKey: systemDataHealthKeys.bootstrapStatus };

export function useSystemBootstrapStatus() {
	const queryClient = useQueryClient();
	// Pending starts reconcile their own receipts.
	return useQuery(systemQueries.bootstrapStatus(() => (queryClient.isMutating(bootstrapStart) ? false : "always")));
}

export function useSystemBootstrapMutation() {
	const queryClient = useQueryClient();
	// A start can outlive its page. Keep the lock until the client finishes checking a lost receipt.
	const isPending = useIsMutating(bootstrapStart) > 0;
	const { mutate } = useMutation({
		...bootstrapStart,
		mutationFn: (request: BootstrapActionRequest) => startSystemBootstrap(request),
		// The action may have started even when the POST receipt was lost.
		onError: () => queryClient.invalidateQueries({ queryKey: systemDataHealthKeys.bootstrapStatus }),
		onSuccess: (status) => {
			queryClient.setQueryData(systemDataHealthKeys.bootstrapStatus, status);
			void queryClient.invalidateQueries({ queryKey: systemDataHealthKeys.all });
		},
	});
	return { mutate, isPending };
}
