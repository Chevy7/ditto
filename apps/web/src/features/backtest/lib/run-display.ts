import type { BacktestRun } from "../types";

const KNOWN_STRATEGY_NAMES: Readonly<Record<string, string>> = {
	seed_etf_trend_following: "ETF 趋势追踪",
	seed_etf_industry_rotation: "ETF 行业轮动",
	seed_etf_momentum_rotation: "ETF 动量轮动",
	seed_a_share_multifactor: "A 股多因子选股",
	seed_a_share_mean_reversion: "A 股均值回归",
	etf_slope_r2: "ETF 斜率×R² 轮动",
	etf_trend_ma20: "ETF 均线趋势追踪",
};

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
	if (run.totalDays > 0) {
		return `${run.completedDays}/${run.totalDays} 交易日`;
	}
	return run.startedAt ? run.startedAt.slice(0, 10) : "—";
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
