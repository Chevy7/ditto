import { useQueries, useQueryClient } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { useStore } from "zustand";
import { ApiError } from "@/api/errors";
import { useQueryClockStore } from "@/features/shell";
import { CALIBER_AXIS_LABELS, partitionByComparability, type ReportReadOutcome } from "../lib/comparability";
import { backtestKeys, backtestNavQueryOptions, backtestReportQueryOptions } from "../queries/backtest-queries";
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
	| { readonly state: "ready"; readonly members: readonly string[]; readonly notice: string }
	| {
			readonly state: "missing";
			readonly members: readonly string[];
			readonly failedReportIds: readonly string[];
			readonly notice: string;
	  };

// The comparison NAV endpoint requires a published report. An empty series is a successful [].
export function isMissingReport(error: unknown) {
	return error instanceof ApiError && error.status === 404;
}

export function useRetryRequiredReport() {
	const client = useQueryClient();
	return async (runId: string) => {
		// Keep the missing-report gate closed until the same report has been rechecked.
		await client.refetchQueries({ queryKey: backtestKeys.report(runId), exact: true, type: "active" });
		if (client.getQueryState(backtestKeys.report(runId))?.status === "success") {
			await client.refetchQueries({ queryKey: backtestKeys.nav(runId), exact: true, type: "active" });
		}
	};
}

// Both catalog readings refer to the first two selections, never to a substitute pair.
export function useInlineComparison(runs: readonly BacktestRun[]): InlineComparison {
	const reports = useQueries({
		queries: runs.length < 2 ? [] : runs.map((run) => backtestReportQueryOptions(run.runId, { throwOnError: false })),
	});
	// Observe the chart's two existing reads without fetching incompatible or unselected NAVs.
	const pairNav = useQueries({
		queries:
			runs.length < 2
				? []
				: runs.slice(0, 2).map((run) => ({
						...backtestNavQueryOptions(run.runId, { throwOnError: false }),
						enabled: false,
					})),
	});
	if (runs.length < 2 || reports.some((q) => q.isPending)) return { state: "pending", notice: "正在核对报告口径…" };
	const entries = runs.map((run, index) => {
		const query = reports[index];
		const reportOutcome: ReportReadOutcome =
			query?.isSuccess && query.data.runId === run.runId
				? { state: "published", report: query.data }
				: isMissingReport(query?.error)
					? { state: "unpublished" }
					: { state: "failed" };
		return { run, reportOutcome };
	});
	const partition = partitionByComparability(entries);
	const missing = entries.filter((_, index) => isMissingReport(pairNav[index]?.error));
	if (missing.length) {
		const failedReportIds = missing
			.filter(({ reportOutcome }) => reportOutcome.state === "failed")
			.map(({ run }) => run.runId);
		const reason = failedReportIds.length ? "报告读取失败" : "报告缺失";
		return {
			state: "missing",
			members: [...new Set([...partition.members, ...missing.map(({ run }) => run.runId)])],
			failedReportIds,
			notice: `${reason}，暂不显示首分歧。请在净值对比中重试。`,
		};
	}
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
