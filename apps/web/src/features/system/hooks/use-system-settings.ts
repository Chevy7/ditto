import { useQuery } from "@tanstack/react-query";
import { fetchSystemRuntimeStatus } from "../api/system-settings";

const SETTINGS_STALE_TIME_MS = 60_000;

export const systemSettingsKeys = {
	all: ["system", "settings"] as const,
	runtime: () => [...systemSettingsKeys.all, "runtime-status"] as const,
};

export function useSystemSettings() {
	return {
		runtime: useQuery({
			queryKey: systemSettingsKeys.runtime(),
			queryFn: fetchSystemRuntimeStatus,
			staleTime: SETTINGS_STALE_TIME_MS,
		}),
	};
}
