import { BACKTEST_EXECUTION_STAGES } from "@/components/data";
import { type BacktestRun, backtestReportNotice, isBacktestInProgress } from "../types";

const KNOWN_STRATEGY_NAMES: Readonly<Record<string, string>> = {
	seed_etf_trend_following: "ETF 趋势追踪",
	seed_etf_industry_rotation: "ETF 行业轮动",
	seed_etf_momentum_rotation: "ETF 动量轮动",
	seed_a_share_multifactor: "A 股多因子选股",
	seed_a_share_mean_reversion: "A 股均值回归",
	etf_slope_r2: "ETF 斜率×R² 轮动",
	etf_trend_ma20: "ETF 均线趋势追踪",
};

export function strategyRevision(run: BacktestRun): string {
	return `${run.strategyId || run.runId}@${run.strategyVersion || "修订未记录"}`;
}

export function backtestStatusLabel(status: string): string {
	switch (status.toLowerCase()) {
		case "completed":
			return "已完成";
		case "running":
			return "运行中";
		case "pending":
			return "排队中";
		case "failed":
			return "失败";
		case "cancelled":
			return "已取消";
		default:
			return status;
	}
}

export function backtestStatusVariant(status: string): "healthy" | "warning" | "critical" | "idle" {
	switch (status.toLowerCase()) {
		case "completed":
			return "healthy";
		case "running":
		case "pending":
			return "warning";
		case "failed":
		case "cancelled":
			return "critical";
		default:
			return "idle";
	}
}

export function backtestTrackLabel(run: BacktestRun): string {
	if (run.engineTrack === "track1" || run.mode === "fast_screen" || run.mode === "track1") {
		return "Track 1 极速";
	}
	return "Track 2 写实";
}

export function backtestDisplayTitle(run: BacktestRun): string {
	if (run.strategyName?.trim()) return run.strategyName.trim();
	const known = KNOWN_STRATEGY_NAMES[run.strategyId];
	if (known) return known;
	if (run.strategyId) {
		return run.strategyId.replace(/^seed_/, "").replaceAll("_", " ");
	}
	return "未命名策略";
}

export function backtestShortId(runId: string): string {
	if (runId.length <= 12) return runId;
	return `${runId.slice(0, 8)}…`;
}

export function formatRunWindow(run: BacktestRun): string {
	if (run.startDate && run.endDate) {
		return `${run.startDate.slice(2)} ~ ${run.endDate.slice(2)}`;
	}
	return "区间未记录";
}

export function formatSignedRatePct(rate: number | null | undefined): string {
	if (rate === null || rate === undefined || !Number.isFinite(rate)) return "—";
	const pct = rate * 100;
	if (pct === 0) return "0.00%";
	return `${pct > 0 ? "+" : "−"}${Math.abs(pct).toFixed(2)}%`;
}

export function formatDrawdownRatePct(rate: number | null | undefined): string {
	if (rate === null || rate === undefined || !Number.isFinite(rate)) return "—";
	const pct = Math.abs(rate * 100);
	return `−${pct.toFixed(2)}%`;
}

export function formatSharpe(value: number | null | undefined): string {
	if (value === null || value === undefined || !Number.isFinite(value)) return "—";
	return value.toFixed(2);
}

export function formatTurnoverCost(run: BacktestRun): string {
	const parts: string[] = [];
	if (run.turnover !== null && run.turnover !== undefined && Number.isFinite(run.turnover)) {
		parts.push(`${(run.turnover * 100).toFixed(0)}%`);
	}
	if (run.totalCost !== null && run.totalCost !== undefined && Number.isFinite(run.totalCost)) {
		parts.push(`¥${Math.round(run.totalCost).toLocaleString("zh-CN")}`);
	}
	return parts.length > 0 ? parts.join(" / ") : "—";
}

const runTimeFormatter = new Intl.DateTimeFormat("sv-SE", {
	timeZone: "Asia/Shanghai",
	year: "numeric",
	month: "2-digit",
	day: "2-digit",
	hour: "2-digit",
	minute: "2-digit",
	hour12: false,
});

export function formatRunTime(raw: string): string {
	if (!raw) return "未记录";
	const stamp = Date.parse(raw);
	if (!Number.isFinite(stamp)) return "时间待核";
	return /(?:Z|[+-]\d\d:\d\d)$/i.test(raw)
		? `${runTimeFormatter.format(stamp)} 上海`
		: `${raw.replace("T", " ").slice(0, 16)} 时区未记`;
}

export function runProgress(run: BacktestRun) {
	if (!isBacktestInProgress(run.status)) return null;
	const { completedDays: done, totalDays: total, currentStep } = run;
	const stage =
		BACKTEST_EXECUTION_STAGES.find((s) => s.id === currentStep)?.label ||
		currentStep ||
		(run.status === "pending" ? "等待调度" : "阶段未记录");
	if (
		!Number.isSafeInteger(done) ||
		!Number.isSafeInteger(total) ||
		done < 0 ||
		total < 0 ||
		(total > 0 && done > total)
	)
		return { stage, detail: "进度待核", percent: null };
	if (total === 0)
		return { stage, detail: done > 0 ? `已处理 ${done} 个交易日 · 总数未定` : "等待进度回报", percent: null };
	return {
		stage,
		detail: `${done} / ${total} 交易日`,
		percent: done < total ? Math.floor((100 * done) / total) : null,
	};
}

export function runOutcome(run: BacktestRun): string {
	if (run.status !== "completed") return backtestStatusLabel(run.status);
	const notice = backtestReportNotice(run);
	if (notice) return notice;
	if (run.reportAvailability === "ready" && run.reportState === "available") return "报告与净值已归档";
	return run.reportState === "available" ? "报告可读 · 净值待核" : "产物待核";
}
