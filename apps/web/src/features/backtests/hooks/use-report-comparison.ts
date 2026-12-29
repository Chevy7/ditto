import { useQueries, useQueryClient } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { useStore } from "zustand";
import { useQueryClockStore } from "@/features/shell";
import { CALIBER_AXIS_LABELS, partitionByComparability, type ReportReadOutcome } from "../lib/comparability";
import { isMissingReport, requiredReportReason } from "../lib/report-evidence";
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
			readonly reasons: ReadonlyMap<string, string>;
			readonly notice: string;
	  };

export function useRetryRequiredReport() {
	const client = useQueryClient();
	return async (runId: string) => {
		// A paused retry can still show success, and cancellation restores the old payload.
		// Require a new result for this run before reopening its NAV query.
		const key = backtestKeys.report(runId);
		const before = client.getQueryState(key)?.dataUpdateCount ?? 0;
		const report = await client.query({ ...backtestReportQueryOptions(runId), staleTime: 0 }).catch(() => null);
		const current = client.getQueryState(key);
		if (report?.runId !== runId || current?.status !== "success" || current.dataUpdateCount <= before) return;
		// The observers display any read failure and retain the retry action.
		await client.query(backtestNavQueryOptions(runId, { staleTime: 0 })).catch(() => null);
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
				: runs.slice(0, 2).map((run) => backtestNavQueryOptions(run.runId, { throwOnError: false, enabled: false })),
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
	const reasons = new Map<string, string>();
	pairNav.forEach((nav, index) => {
		const run = runs[index];
		if (run && isMissingReport(nav.error)) reasons.set(run.runId, requiredReportReason(reports[index]?.error));
	});
	if (reasons.size) {
		const reason = [...reasons].map(([id, message]) => `${id} ${message}`).join("、");
		return {
			state: "missing",
			members: [...new Set([...partition.members, ...reasons.keys()])],
			reasons,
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
