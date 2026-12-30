import { QueryClient, QueryObserver } from "@tanstack/react-query";
import { describe, expect, it } from "vitest";
import { ApiError } from "@/api/errors";
import {
	backtestDisplayTitle,
	backtestShortId,
	backtestStatusLabel,
	backtestStatusVariant,
	backtestTrackLabel,
	formatDrawdownRatePct,
	formatRunWindow,
	formatSharpe,
	formatSignedRatePct,
	formatTurnoverCost,
} from "../lib/run-display";
import type { BacktestRun } from "../types";
import {
	backtestBenchmarkQueryOptions,
	backtestClassicRecipesQueryOptions,
	backtestNavQueryOptions,
	backtestReportQueryOptions,
	backtestRunDetailQueryOptions,
	backtestRunsQueryOptions,
	observedBacktestRunQueryOptions,
} from "./backtest-queries";

const BASE_RUN: BacktestRun = {
	runId: "bt-0123456789abcdef",
	strategyId: "seed_etf_trend_following",
	strategyVersion: "v1.0",
	strategyName: null,
	status: "completed",
	mode: "realistic",
	engineTrack: "track2",
	completedDays: 240,
	totalDays: 240,
	parentRunId: "",
	benchmarkReturn: null,
	progressPct: 100,
	currentStep: "done",
	startedAt: "2026-06-05T08:00:00Z",
	completedAt: "2026-06-05T08:00:12Z",
	errorMessage: "",
	startDate: "2025-01-02",
	endDate: "2026-06-05",
	annualizedReturn: 0.184,
	sharpeRatio: 1.62,
	maxDrawdown: -0.095,
	turnover: 1.45,
	totalCost: 1280,
};

describe("backtestQueries & run-display helpers", () => {
	it("advances the second check only for a studio run still in the queue, then resumes normal polling", () => {
		const client = new QueryClient();
		const studio = observedBacktestRunQueryOptions("queued", "studio");
		const status = new QueryObserver(client, studio).getCurrentQuery();
		for (const ms of [500, 1250, 2000, 2000]) {
			client.setQueryData(studio.queryKey, { ...BASE_RUN, status: "pending" });
			expect(typeof studio.refetchInterval === "function" && studio.refetchInterval(status)).toBe(ms);
		}
	});

	it("adds one early studio check without missing the two-second check, shares the cache, and stops on completion", () => {
		const client = new QueryClient();
		const studio = observedBacktestRunQueryOptions("bt-1", "studio");
		const original = observedBacktestRunQueryOptions("bt-1", "follow");
		const status = new QueryObserver(client, studio).getCurrentQuery();
		const interval = () => typeof studio.refetchInterval === "function" && studio.refetchInterval(status);
		expect(studio.queryKey).toEqual(original.queryKey);
		expect(interval()).toBe(false);
		for (const ms of [500, 1500, 2000, 2000]) {
			client.setQueryData(studio.queryKey, { ...BASE_RUN, status: "running" });
			expect(interval()).toBe(ms);
			expect(typeof original.refetchInterval === "function" && original.refetchInterval(status)).toBe(2000);
		}
		for (const terminal of ["failed", "cancelled", "completed"] as const) {
			client.setQueryData(studio.queryKey, { ...BASE_RUN, status: terminal });
			expect(interval()).toBe(false);
		}
		client.clear();
	});

	it("constructs queryOptions factories with deterministic keys and enabled guards", () => {
		expect(backtestRunsQueryOptions().queryKey).toEqual(["backtests", "runs"]);
		expect(backtestClassicRecipesQueryOptions().queryKey).toEqual(["backtest", "classic-recipes"]);
		expect(backtestRunDetailQueryOptions("bt-1").enabled).toBe(true);
		expect(backtestRunDetailQueryOptions("").enabled).toBe(false);
		const client = new QueryClient();
		for (const id of ["bt-1", ""]) {
			const observer = new QueryObserver(client, backtestNavQueryOptions(id));
			expect(observer.getCurrentResult().isEnabled).toBe(Boolean(id));
			observer.destroy();
		}
		client.clear();
		expect(backtestReportQueryOptions("bt-1").enabled).toBe(true);
		expect(backtestBenchmarkQueryOptions("bt-1", false).enabled).toBe(false);
		expect(backtestBenchmarkQueryOptions("bt-1", true).enabled).toBe(true);
	});

	it("preserves a missing required report across changes of membership and ordinary observers", async () => {
		const client = new QueryClient();
		const options = backtestNavQueryOptions("bt-1");
		let calls = 0;
		const queryFn = async () => {
			calls++;
			throw new ApiError({ status: 404, message: "missing", payload: null });
		};
		await client.prefetchQuery({ ...options, queryFn });
		const observer = new QueryObserver(client, { ...options, queryFn, enabled: false });
		const unsubscribe = observer.subscribe(() => {});
		try {
			observer.setOptions({ ...options, queryFn });
			client.getQueryCache().onOnline();
			expect(observer.getCurrentResult().isError).toBe(true);
			expect(calls).toBe(1);
		} finally {
			unsubscribe();
			client.clear();
		}
	});
	it("formats Chinese labels, statuses, tracks, windows, and performance figures", () => {
		expect(backtestStatusLabel("completed")).toBe("已完成");
		expect(backtestStatusLabel("running")).toBe("运行中");
		expect(backtestStatusLabel("pending")).toBe("排队中");
		expect(backtestStatusLabel("failed")).toBe("失败");
		expect(backtestStatusLabel("cancelled")).toBe("已取消");
		expect(backtestStatusLabel("custom")).toBe("custom");

		expect(backtestStatusVariant("completed")).toBe("healthy");
		expect(backtestStatusVariant("running")).toBe("warning");
		expect(backtestStatusVariant("failed")).toBe("critical");
		expect(backtestStatusVariant("other")).toBe("idle");

		expect(backtestTrackLabel(BASE_RUN)).toBe("Track 2 写实");
		expect(backtestTrackLabel({ ...BASE_RUN, engineTrack: "track1" })).toBe("Track 1 极速");

		expect(backtestDisplayTitle(BASE_RUN)).toBe("ETF 趋势追踪");
		expect(backtestDisplayTitle({ ...BASE_RUN, strategyName: "自定义沪深轮动" })).toBe("自定义沪深轮动");
		expect(backtestDisplayTitle({ ...BASE_RUN, strategyId: "seed_custom_alpha" })).toBe("custom alpha");
		expect(backtestDisplayTitle({ ...BASE_RUN, strategyId: "" })).toBe("未命名策略");

		expect(backtestShortId("bt-1")).toBe("bt-1");
		expect(backtestShortId(BASE_RUN.runId)).toBe("bt-01234…");

		expect(formatRunWindow(BASE_RUN)).toBe("25-01-02 ~ 26-06-05");
		expect(formatRunWindow({ ...BASE_RUN, startDate: null, endDate: null })).toBe("区间未记录");
		expect(formatRunWindow({ ...BASE_RUN, startDate: null, endDate: null, totalDays: 0 })).toBe("区间未记录");

		expect(formatSignedRatePct(0.184)).toBe("+18.40%");
		expect(formatSignedRatePct(-0.05)).toBe("−5.00%");
		expect(formatSignedRatePct(0)).toBe("0.00%");
		expect(formatSignedRatePct(null)).toBe("—");

		expect(formatDrawdownRatePct(-0.095)).toBe("−9.50%");
		expect(formatDrawdownRatePct(null)).toBe("—");

		expect(formatSharpe(1.62)).toBe("1.62");
		expect(formatSharpe(undefined)).toBe("—");

		expect(formatTurnoverCost(BASE_RUN)).toBe("145% / ¥1,280");
		expect(formatTurnoverCost({ ...BASE_RUN, turnover: null, totalCost: null })).toBe("—");
	});
});
