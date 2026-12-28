import { hashKey, type QueryKey, useIsMutating, useQueryClient } from "@tanstack/react-query";
import { useLayoutEffect, useRef } from "react";

import { paperBindingKeys } from "../queries/paper-binding";

export const paperBindingWrite = { mutationKey: ["paper-binding-write"] as const };

export const paperTargetWrite = { mutationKey: [...paperBindingWrite.mutationKey, "targets"] as const };

/** A mutation callback outlives its observer. Only the editor still on screen
 * can publish its receipt. A detached editor may only request a fresh read. */
export function usePaperBindingWriter(owner: string) {
	const client = useQueryClient();
	const pending = useIsMutating(paperBindingWrite) > 0;
	const targetsPending = useIsMutating(paperTargetWrite) > 0;
	const overlaps = () => client.isMutating(paperBindingWrite) > 1;
	const current = useRef<string | null>(null);
	useLayoutEffect(() => {
		current.current = owner;
		return () => {
			current.current = null;
		};
	}, [owner]);
	function ownsEditor() {
		return current.current === owner;
	}
	function refresh(receipt?: QueryKey) {
		const attached = ownsEditor();
		const keep = attached ? receipt : undefined;
		const retained = keep && hashKey(keep);
		if (keep) void client.cancelQueries({ queryKey: keep, exact: true });
		for (const queryKey of [
			paperBindingKeys.lists,
			paperBindingKeys.details,
			paperBindingKeys.accounts,
			paperBindingKeys.autoFollow,
		]) {
			void client.resetQueries({ queryKey, predicate: (query) => query.queryHash !== retained });
		}
		return attached;
	}
	return { refresh, ownsEditor, pending, targetsPending, writes: paperBindingWrite, overlaps };
}
