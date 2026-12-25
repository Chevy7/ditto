import { useQuery } from "@tanstack/react-query";
import { systemDataHealthKeys, systemQueries } from "../queries/system-queries";

export const systemSettingsKeys = {
	all: ["system", "settings"] as const,
	runtime: () => systemDataHealthKeys.runtimeStatus,
};

export function useSystemSettings() {
	return {
		runtime: useQuery(systemQueries.runtimeStatus()),
	};
}
