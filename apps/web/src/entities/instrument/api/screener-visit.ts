import type { components } from "@/api/generated/schema";

export type ScreenerVisitSnapshot = components["schemas"]["ScreenerRunSnapshotResponse"];

const all = ["screener-v2"] as const;
export const screenerVisitKeys = {
	all,
	clock: (mode: "live" | "historical", day: string, phase: ScreenerVisitSnapshot["as_of_phase"]) =>
		JSON.stringify([mode, day, phase]),
	visit: (key: string, row: number, clock: string) => [...all, "visit", key, row, clock] as const,
};
