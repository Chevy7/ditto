import { queryOptions } from "@tanstack/react-query";
import { verifyBackendCompatibility } from "@/api/bootstrap";

export const shellQueries = {
	apiConnection: (params: { readonly mock: boolean }) =>
		queryOptions({
			queryKey: ["shell", "api-connection"] as const,
			queryFn: () => verifyBackendCompatibility(),
			enabled: !params.mock,
			retry: false,
			networkMode: "always",
			staleTime: 0,
			refetchInterval: 30_000,
			refetchOnWindowFocus: true,
			refetchOnReconnect: true,
		}),
};
