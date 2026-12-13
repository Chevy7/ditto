/**
 * Review query-key factory（research 域，供策略治理与审核包读取复用）。
 */
export const reviewKeys = {
	all: ["research", "reviews"] as const,
	packet: (experimentId: string) => [...reviewKeys.all, "packet", experimentId] as const,
} as const;
