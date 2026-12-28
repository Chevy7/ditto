import { queryOptions } from "@tanstack/react-query";
import { getLatestCompatibilityResult, lastConnectionCheck, verifyBackendCompatibility } from "@/api/bootstrap";

export const shellQueries = {
	apiConnection: (params: { readonly mock: boolean }) =>
		queryOptions({
			queryKey: ["shell", "api-connection"] as const,
			queryFn: () => verifyBackendCompatibility(),
			enabled: !params.mock,
			retry: false,
			networkMode: "always",
			initialData: () => (lastConnectionCheck() === undefined ? undefined : getLatestCompatibilityResult()),
			initialDataUpdatedAt: lastConnectionCheck,
			staleTime: 30_000,
			refetchInterval: 30_000,
			refetchOnWindowFocus: "always",
			refetchOnReconnect: "always",
		}),
};
