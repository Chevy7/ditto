import { useIsMutating } from "@tanstack/react-query";
import { universeKeys } from "../queries/universe-queries";
import type { useUniverseMembers, useUniverses } from "./use-universes";

/** A membership PUT replaces the entire set. Cached rows alone cannot authorize another write. */
export function useUniverseReadIssue(
	id: string | null,
	directory: ReturnType<typeof useUniverses>,
	members: ReturnType<typeof useUniverseMembers>,
) {
	const pending = useIsMutating({ mutationKey: universeKeys.all });
	if (!id) return null;
	if (pending) return "正在核对资产池变更";
	if (directory.isFetching || directory.isLoading) return "正在重查资产池目录";
	if (directory.isError || directory.isPaused || !directory.data) return "资产池目录读取失败";
	if (!directory.data.some((pool) => pool.universeId === id)) return `原资产池 ${id} 尚未匹配`;
	if (members.isFetching || members.isLoading) return "正在核对截止日成员";
	if (members.isError || members.isPaused || !members.data) return "截止日成员读取失败";
	return null;
}
