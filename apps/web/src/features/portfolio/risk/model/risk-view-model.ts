import type { SignalPlanDetailResponse } from "@/entities/account";
import type { ExposureBarItemResponse, FactorHealthLightResponse, PortfolioRiskOverviewResponse } from "../../api/risk";

export function riskPlanQuantity(plan: SignalPlanDetailResponse) {
	const side = plan.side === "buy" ? "买入" : "卖出";
	const { confirmed_pending_shares, actionable_remaining_shares, stopped_remaining_shares, booked_shares } =
		plan.progress;
	if (confirmed_pending_shares > 0) return `${side} · 待登记 ${confirmed_pending_shares} 股`;
	if (stopped_remaining_shares > 0 && actionable_remaining_shares === 0) return `${side} · 余量已停止`;
	if (booked_shares === plan.planned_shares) return `${side} · 已全部登记`;
	if (booked_shares > 0 || stopped_remaining_shares > 0) return `${side} · 余 ${actionable_remaining_shares} 股`;
	return `${side} ${plan.planned_shares} 股`;
}

export function riskPlanTrade(plan: SignalPlanDetailResponse, shares?: number, price?: number) {
	if (plan.confirmed_pending)
		return { shares: plan.confirmed_pending.shares, price: Number(plan.confirmed_pending.price), confirmed: true };
	const remaining = plan.progress.actionable_remaining_shares ?? plan.progress.remaining_shares;
	return {
		shares: shares == null ? remaining : Math.max(0, Math.min(shares, remaining)),
		price: price != null && price > 0 ? price : Number(plan.plan_price),
		confirmed: false,
	};
}

export type RiskScenarioMode = "current" | "single" | "all_pending";

export const RISK_SCENARIO_OPTIONS: readonly {
	readonly value: RiskScenarioMode;
	readonly label: string;
	readonly testId: string;
}[] = [
	{ value: "current", label: "仅当前", testId: "risk-scenario-current" },
	{ value: "single", label: "单笔情景", testId: "risk-scenario-single" },
	{ value: "all_pending", label: "全部待办", testId: "risk-scenario-all-pending" },
];

export interface RiskConstraintRow {
	readonly id: string;
	readonly label: string;
	readonly currentText: string;
	readonly scenarioText: string;
	readonly limitText: string;
	readonly status: "ok" | "warn" | "breach" | "unknown";
	readonly verdictText: string;
}

export const EVALUATION_BADGE: Readonly<
	Record<
		FactorHealthLightResponse["evaluation_status"],
		{ readonly label: string; readonly symbol: string; readonly cls: string }
	>
> = {
	healthy: {
		label: "健康 Healthy",
		symbol: "●",
		cls: "border-(--model-stable-fg)/40 bg-(--model-stable-bg) text-(--model-stable-fg)",
	},
	warning: {
		label: "衰减预警 Degrading",
		symbol: "▲",
		cls: "border-(--model-degrading-fg)/40 bg-(--model-degrading-bg) text-(--model-degrading-fg)",
	},
	decay: {
		label: "失效 Broken",
		symbol: "■",
		cls: "border-(--model-invalid-fg)/40 bg-(--model-invalid-bg) text-(--model-invalid-fg)",
	},
	insufficient_sample: {
		label: "样本不足 · 暂不评价长期状态",
		symbol: "○",
		cls: "border-(--border-subtle) bg-(--surface-canvas) text-(--text-secondary)",
	},
};

export function riskEvidence(overview: PortfolioRiskOverviewResponse) {
	const sim = overview.current_holdings_simulated_120d_risk;
	const missing = overview.account_state === "missing_account";
	const empty = overview.account_state === "empty_positions";
	const count = overview.realized_account_observation_days;
	const min = overview.realized_drawdown_min_days;
	const short = Number.isFinite(min) && count < min;
	const real = !missing && !short && Number.isFinite(overview.realized_account_max_drawdown_rate);
	const simulated = !missing && !empty && sim.sample_days >= sim.min_days && Number.isFinite(sim.max_drawdown_rate);
	return {
		drawdown: real ? overview.realized_account_max_drawdown_rate : null,
		title: missing ? "账户不存在 · 风险指标不可计算" : real ? "实绩可算" : short ? "实绩样本不足" : "实绩回撤未提供",
		detail: missing
			? "请选择或建立手工账户"
			: empty
				? "真实空仓 · 无现仓模拟"
				: simulated
					? "现仓模拟可算"
					: sim.sample_days < sim.min_days
						? "现仓收益不足"
						: "模拟回撤未提供",
		tone:
			missing || (!real && !empty)
				? "border-(--risk-medium-fg)/40 bg-(--risk-medium-bg) text-(--risk-medium-fg)"
				: "border-(--border-subtle) bg-(--surface-canvas) text-(--text-secondary)",
	};
}

export function fmtRatePctOrDash(val: number | null | undefined, digits = 2): string {
	return val !== null && val !== undefined && Number.isFinite(val) ? `${(val * 100).toFixed(digits)}%` : "—";
}

export function fmtOpt(val: number | null, digits = 3): string {
	return val !== null ? val.toFixed(digits) : "—";
}

export function fmtRiskMoney(val: number): string {
	return new Intl.NumberFormat("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(val);
}

export function buildRiskConstraintRows(params: {
	readonly overview: PortfolioRiskOverviewResponse;
	readonly scenarioCashWeight?: number | null;
	readonly scenarioIndustryWeight?: number | null;
	readonly focusSector?: { readonly industry: string; readonly pre_batch_weight: number } | null | undefined;
}): readonly RiskConstraintRow[] {
	const { overview, scenarioCashWeight, scenarioIndustryWeight } = params;
	const noPositions = overview.account_state === "missing_account" || overview.account_state === "empty_positions";
	const missing = overview.account_state === "missing_account";

	const cashPct = !missing && overview.cash_weight != null ? overview.cash_weight * 100 : null;
	const scenCashPct = scenarioCashWeight != null ? scenarioCashWeight * 100 : null;
	const cashEval = params.focusSector !== undefined ? scenCashPct : cashPct;

	const maxSector: ExposureBarItemResponse | undefined = [...overview.industry_exposures].sort(
		(a, b) => b.weight - a.weight,
	)[0];
	const sectorPct =
		params.focusSector !== undefined
			? params.focusSector
				? params.focusSector.pre_batch_weight * 100
				: null
			: !noPositions && maxSector
				? maxSector.weight * 100
				: null;
	const scenSectorPct = scenarioIndustryWeight != null ? scenarioIndustryWeight * 100 : null;
	const sectorEval = scenSectorPct ?? sectorPct;

	const top1Pct = !noPositions && overview.top1_weight != null ? overview.top1_weight * 100 : null;
	const sim = overview.current_holdings_simulated_120d_risk;
	const var95 = sim.sample_days < sim.min_days ? null : sim.var_95_daily_rate;
	const missingValuation = !missing && overview.is_valuation_complete === false;
	const emptyVerdict = missing ? "未建账" : emptyPositionsVerdict(overview.account_state);

	const rows: RiskConstraintRow[] = [
		{
			id: "cash_floor",
			label: "现金安全垫下限",
			currentText: cashPct !== null ? `当前 ${cashPct.toFixed(1)}%` : "—",
			scenarioText: scenCashPct !== null ? `${scenCashPct.toFixed(1)}%` : "—",
			limitText: "≥ 15.0%",
			status: cashEval === null ? "unknown" : cashEval < 15 ? "breach" : cashEval < 20 ? "warn" : "ok",
			verdictText:
				cashEval === null
					? missing
						? "未建账"
						: params.focusSector !== undefined
							? "估值待核"
							: "无样本"
					: cashEval < 15
						? "低于下限"
						: "合规",
		},
		{
			id: "sector_cap",
			label: params.focusSector?.industry ? `${params.focusSector.industry}暴露上限` : "单行业暴露上限",
			currentText: sectorPct !== null ? `${sectorPct.toFixed(1)}%` : "—",
			scenarioText: scenSectorPct !== null ? `${scenSectorPct.toFixed(1)}%` : "—",
			limitText: "≤ 30.0%",
			status: sectorEval === null ? "unknown" : sectorEval > 30 ? "breach" : sectorEval > 25 ? "warn" : "ok",
			verdictText:
				sectorEval === null
					? missing
						? "未建账"
						: params.focusSector === null
							? "行业待核"
							: overview.unclassified_industry_count > 0
								? "行业待核"
								: emptyVerdict
					: sectorEval > 30
						? "超 30% 上限"
						: "可控",
		},
		{
			id: "top1_cap",
			label: "单票 Top-1 集中度",
			currentText: top1Pct !== null ? `${top1Pct.toFixed(1)}%` : "—",
			scenarioText: "—",
			limitText: "≤ 25.0%",
			status: top1Pct === null ? "unknown" : top1Pct > 25 ? "breach" : top1Pct > 20 ? "warn" : "ok",
			verdictText:
				top1Pct === null
					? missing
						? "未建账"
						: missingValuation
							? "待核"
							: emptyVerdict
					: top1Pct > 25
						? "偏高集中"
						: "均衡",
		},
		{
			id: "var95_daily",
			label: "120 日模拟 95% 日 VaR",
			currentText: fmtRatePctOrDash(var95, 2),
			scenarioText: "未重算",
			limitText: "|VaR| ≤ 2.50%",
			status:
				var95 === null || var95 === undefined
					? "unknown"
					: Math.abs(var95) * 100 > 2.5
						? "breach"
						: Math.abs(var95) * 100 > 1.8
							? "warn"
							: "ok",
			verdictText: missing
				? "未建账"
				: var95 === null || var95 === undefined
					? sim.sample_days < sim.min_days
						? `样本不足 · 需 ${sim.min_days} 日`
						: "分位值未提供"
					: Math.abs(var95) * 100 > 2.5
						? "尾险偏高"
						: "常态",
		},
	];
	if (missingValuation)
		return rows.map((row) => ({
			...row,
			currentText: "—",
			scenarioText: "—",
			status: "unknown",
			verdictText: "估值待核",
		}));
	return rows;
}

function emptyPositionsVerdict(state: PortfolioRiskOverviewResponse["account_state"]): string {
	return state === "empty_positions" ? "空仓" : "待核";
}
