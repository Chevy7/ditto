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
	// A failed acknowledgement may follow a committed replacement or deletion.
	const reconcile = () => queryClient.invalidateQueries({ queryKey: universeKeys.all });
	const update = useMutation({
		mutationKey: universeKeys.all,
		mutationFn: ({ universeId, ...input }: Parameters<typeof updateUniverse>[1] & { readonly universeId: string }) =>
			updateUniverse(universeId, input),
		onSettled: reconcile,
	});
	const remove = useMutation({ mutationKey: universeKeys.all, mutationFn: deleteUniverse, onSettled: reconcile });
	return { create, update, remove };
}
