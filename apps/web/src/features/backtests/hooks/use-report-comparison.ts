import { useQueries } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { useStore } from "zustand";
import { ApiError } from "@/api/errors";
import { useQueryClockStore } from "@/features/shell";
import { CALIBER_AXIS_LABELS, partitionByComparability, type ReportReadOutcome } from "../lib/comparability";
import { backtestReportQueryOptions } from "../queries/backtest-queries";
import { comparisonStoreFor } from "../stores/backtest-comparison-store";
import type { BacktestRun } from "../types";

export function useReportClock() {
	return useQueryClockStore((s) => (s.mode === "historical" ? `${s.asOfDate}:${s.phase}` : null));
}
export function useReportComparison() {
	const clock = useReportClock();
	return useStore(comparisonStoreFor(clock));
}

export type InlineComparison =
	| { readonly state: "pending" | "blocked"; readonly notice: ReactNode }
	| { readonly state: "ready"; readonly members: readonly string[]; readonly notice: string };

// Both catalog readings refer to the first two selections, never to a substitute pair.
export function useInlineComparison(runs: readonly BacktestRun[]): InlineComparison {
	const reports = useQueries({
		queries: runs.length < 2 ? [] : runs.map((run) => backtestReportQueryOptions(run.runId, { throwOnError: false })),
	});
	if (runs.length < 2 || reports.some((q) => q.isPending)) return { state: "pending", notice: "正在核对报告口径…" };
	const entries = runs.map((run, index) => {
		const query = reports[index];
		const reportOutcome: ReportReadOutcome =
			query?.isSuccess && query.data.runId === run.runId
				? { state: "published", report: query.data }
				: query?.error instanceof ApiError && query.error.status === 404
					? { state: "unpublished" }
					: { state: "failed" };
		return { run, reportOutcome };
	});
	const partition = partitionByComparability(entries);
	const conflict = partition.excluded.find((item) => item.runId === runs[0]?.runId || item.runId === runs[1]?.runId);
	if (conflict) {
		const reason = conflict.reasons
			.map((reason) => (reason.length > 50 ? `${reason.slice(0, 48)}…` : reason))
			.join("、")
			.replace(/^report /, "报告");
		return { state: "blocked", notice: `无法比较前两份报告（${reason}）。请在回测对比中核对口径。` };
	}
	const unknown = partition.unverifiedAxes.map((axis) => CALIBER_AXIS_LABELS[axis]).join("、");
	const excluded = partition.excluded.length;
	return {
		state: "ready",
		members: partition.members,
		notice: [unknown ? `未核对：${unknown}` : "", excluded ? `另有 ${excluded} 份报告未并入，详见回测对比。` : ""]
			.filter(Boolean)
			.join(" · "),
	};
}
