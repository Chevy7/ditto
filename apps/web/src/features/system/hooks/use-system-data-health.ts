import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import { useQueryClockStore } from "@/features/shell";
import {
	type AlertPreferencesUpdateRequest,
	type BootstrapActionRequest,
	backupSystemSqlite,
	type FallbackSourceActionRequest,
	fetchAlertPreferences,
	fetchSystemBootstrapStatus,
	fetchSystemDataHealth,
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
} from "../api/system-v2";

export const systemDataHealthKeys = {
	all: ["system", "data-health"] as const,
	alertPreferences: ["system", "alerts", "preferences"] as const,
	bootstrapStatus: ["system", "bootstrap-status"] as const,
};

export function useSystemDataHealth() {
	const query = useQuery({
		queryKey: systemDataHealthKeys.all,
		queryFn: fetchSystemDataHealth,
		staleTime: 30_000,
		// The shell's alert capsule and live clock boundary sit on this query with no
		// navigation to refresh them: poll so a wave failing or a day rolling over is seen.
		refetchInterval: 60_000,
	});

	const asOfDate = query.data?.current_clock.as_of_date;
	const phase = query.data?.current_clock.phase;
	useEffect(() => {
		if (asOfDate && phase) {
			useQueryClockStore.getState().setLiveBoundary(asOfDate, phase);
		}
	}, [asOfDate, phase]);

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
	return useQuery({
		queryKey: systemDataHealthKeys.alertPreferences,
		queryFn: fetchAlertPreferences,
		staleTime: 30_000,
	});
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
	return useQuery({
		queryKey: systemDataHealthKeys.bootstrapStatus,
		queryFn: fetchSystemBootstrapStatus,
		refetchInterval: (query) => (query.state.data?.status === "running" ? 2_000 : false),
		staleTime: 10_000,
	});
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
