import { useQuery } from "@tanstack/react-query";
import type { components } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";

/** 策略创建表单消费的声明证券池目录（只读下拉候选，手动输入仍有效）。 */
export type UniverseResponse = components["schemas"]["UniverseResponse"];

export interface UniverseOption {
	readonly universeId: string;
	readonly name: string;
}

export const universeOptionKeys = {
	list: ["strategy", "universe-options"] as const,
};

export async function fetchUniverseOptions(): Promise<readonly UniverseOption[]> {
	const rows = await apiClient.get("/api/v1/universes");
	return rows.map((row) => ({ universeId: row.universe_id, name: row.name }));
}

export function useUniverseOptions() {
	return useQuery({
		queryKey: universeOptionKeys.list,
		queryFn: fetchUniverseOptions,
		staleTime: 300_000,
	});
}
