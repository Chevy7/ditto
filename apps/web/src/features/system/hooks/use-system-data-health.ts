import { type QueryClient, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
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
	type TriggerWaveActionRequest,
	toggleFallbackSource,
	triggerSystemRefetch,
	triggerSystemWave,
	updateAlertPreferences,
} from "../api/system";
import type { DataHealthSyncState } from "../model/dataset-cache-invalidation";
import { systemDataHealthKeys, systemQueries } from "../queries/system-queries";

export { systemDataHealthKeys };

const syncStateByClient = new WeakMap<QueryClient, DataHealthSyncState>();

function getSyncState(queryClient: QueryClient): DataHealthSyncState {
	let state = syncStateByClient.get(queryClient);
	if (!state) {
		state = {
			committedClock: null,
			committedGenerations: null,
			pendingFailedDatasets: new Set<string>(),
			lastProcessedUpdatedAt: 0,
			syncToken: 0,
		};
		syncStateByClient.set(queryClient, state);
	}
	return state;
}

function buildGenMap(
	datasets: readonly Pick<DatasetHealthEntry, "dataset_key" | "lake_generation_id">[],
): Record<string, number> {
	const map: Record<string, number> = {};
	for (const entry of datasets) {
		map[entry.dataset_key] = entry.lake_generation_id;
	}
	return map;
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

	const asOfDate = query.data?.current_clock.as_of_date;
	const phase = query.data?.current_clock.phase;
	const datasets = query.data?.datasets;
	const dataUpdatedAt = query.dataUpdatedAt;

	useEffect(() => {
		if (!asOfDate || !phase || dataUpdatedAt <= 0) return;
		const sync = getSyncState(queryClient);
		if (sync.lastProcessedUpdatedAt === dataUpdatedAt) return;
		sync.lastProcessedUpdatedAt = dataUpdatedAt;

		const nextGenerations = buildGenMap(datasets ?? []);
		const prevClock = sync.committedClock;
		if (prevClock === null) {
			sync.committedClock = { date: asOfDate, phase };
			sync.committedGenerations = nextGenerations;
			useQueryClockStore.getState().setLiveBoundary(asOfDate, phase);
			return;
		}

		const clockChanged = prevClock.date !== asOfDate || prevClock.phase !== phase;
		const prevGens = sync.committedGenerations;
		const changed = new Set<string>(sync.pendingFailedDatasets);
		if (prevGens) {
			for (const [k, nextGen] of Object.entries(nextGenerations)) {
				const prevGen = prevGens[k];
				if (prevGen !== undefined && nextGen > prevGen) changed.add(k);
			}
		}
		if (!clockChanged && changed.size === 0) return;

		const token = ++sync.syncToken;
		void import("../model/dataset-cache-invalidation").then(({ syncLiveHealthTransition }) =>
			syncLiveHealthTransition({
				queryClient,
				sync,
				token,
				asOfDate,
				phase,
				previousDate: prevClock.date,
				previousPhase: prevClock.phase,
				clockChanged,
				changedDatasets: Array.from(changed),
				nextGenerations,
				calendarQueryKey: systemDataHealthKeys.tradingCalendar,
			}),
		);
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
