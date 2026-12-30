import { queryOptions } from "@tanstack/react-query";
import { fetchUniverseMembers, fetchUniverses } from "../api/universes";

const ISO_DATE = /^\d{4}-\d{2}-\d{2}$/u;

export const universeKeys = {
	all: ["universes"] as const,
	list: () => [...universeKeys.all, "list"] as const,
	members: (universeId: string, asOf: string) => [...universeKeys.all, universeId, "members", asOf] as const,
};

export const universeQueries = {
	list: () =>
		queryOptions({
			queryKey: universeKeys.list(),
			queryFn: fetchUniverses,
			staleTime: 0,
		}),
	members: (universeId: string, asOf: string) =>
		queryOptions({
			queryKey: universeKeys.members(universeId, asOf),
			queryFn: () => fetchUniverseMembers(universeId, asOf),
			staleTime: 0,
			enabled: universeId.length > 0 && ISO_DATE.test(asOf),
		}),
};
