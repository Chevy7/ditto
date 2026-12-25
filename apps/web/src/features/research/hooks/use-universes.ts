import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { createUniverse, deleteUniverse, updateUniverse } from "../api/universes";
import { universeKeys, universeQueries } from "../queries/universe-queries";

export { universeKeys };

export function useUniverses() {
	return useQuery(universeQueries.list());
}

export function useUniverseMembers(universeId: string, asOf: string) {
	return useQuery(universeQueries.members(universeId, asOf));
}

export function useUniverseCommands() {
	const queryClient = useQueryClient();
	const invalidate = () => queryClient.invalidateQueries({ queryKey: universeKeys.list() });
	const create = useMutation({ mutationFn: createUniverse, onSuccess: invalidate });
	const update = useMutation({
		mutationFn: ({ universeId, ...input }: Parameters<typeof updateUniverse>[1] & { readonly universeId: string }) =>
			updateUniverse(universeId, input),
		onSuccess: invalidate,
	});
	const remove = useMutation({ mutationFn: deleteUniverse, onSuccess: invalidate });
	return { create, update, remove };
}
