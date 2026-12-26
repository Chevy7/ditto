import { useStore } from "zustand";
import { useQueryClockStore } from "@/features/shell";
import { comparisonStoreFor } from "../stores/backtest-comparison-store";

export function useReportClock() {
	return useQueryClockStore((s) => (s.mode === "historical" ? `${s.asOfDate}:${s.phase}` : null));
}
export function useReportComparison() {
	const clock = useReportClock();
	return useStore(comparisonStoreFor(clock));
}
