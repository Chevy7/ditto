import { formatPct } from "@/lib/format-market";
import type { readBacktestReport } from "../api/report";

type BacktestReportResponse = Awaited<ReturnType<typeof readBacktestReport>>;

type StudioReport = NonNullable<BacktestReportResponse["studio_result"]>;

function walkForwardSummary(wf: StudioReport["walk_forward"]) {
	if (!wf) return null;
	if (wf.verification_status === "verified") {
		return {
			notice: null,
			sharpe: wf.oos_sharpe_mean.toFixed(2),
			positiveRatio: formatPct(wf.oos_positive_fold_ratio, 0),
		};
	}
	const details = [
		wf.observed_days == null ? null : `已观测 ${wf.observed_days} 个交易日`,
		wf.required_min_days == null ? null : `至少需要 ${wf.required_min_days} 个交易日方可滚动样本外检验`,
	]
		.filter(Boolean)
		.join("，");
	const reason = wf.verification_status === "insufficient_window" ? "样本不足 · 未验证" : "缺少验证状态";
	return { notice: `Walk-Forward：${reason}${details ? `（${details}）` : ""}`, sharpe: null, positiveRatio: null };
}

function ruleLabels(rules: StudioReport["rule_triggers"]) {
	if (!rules) return null;
	return [
		`单票裁剪 ${rules.single_weight_cap_clips}`,
		`宽度降仓 ${rules.breadth_de_risk_days} 天`,
		`四月空仓 ${rules.april_empty_days} 天`,
		`一字拦截 ${rules.one_word_limit_blocks}`,
		`涨跌停拦截 ${rules.limit_blocks}`,
		`停牌顺延 ${rules.suspension_deferrals}`,
		`移动止损 ${rules.trailing_stop_exits}`,
		`目标波动降仓 ${rules.vol_target_de_risk_days ?? "—"} 天`,
		`ADV限流 ${rules.adv_capped_orders}`,
	];
}

/** Bind the persisted screen to its own report before offering it to the studio. */
export function studioValidation({
	run_id: runId,
	studio_result: result,
}: Pick<BacktestReportResponse, "run_id" | "studio_result">) {
	const screen = result?.screen;
	const inputs = screen?.inputs;
	if (
		!result ||
		!screen ||
		!inputs ||
		result.run_id !== runId ||
		result.engine_track !== "track2" ||
		result.strategy_id !== screen.strategy_family ||
		result.strategy_id !== inputs.strategy_id ||
		result.strategy_version !== inputs.strategy_version ||
		result.spec_hash !== inputs.spec_hash ||
		result.verified_spec_hash !== inputs.spec_hash
	)
		return null;
	return {
		runId,
		trades: result.total_trades,
		inputs: {
			strategyId: inputs.strategy_id,
			version: inputs.strategy_version,
			specHash: inputs.spec_hash,
			start: inputs.start_date,
			end: inputs.end_date,
			asOf: inputs.as_of_date,
			phase: inputs.phase,
			effectiveStart: inputs.effective_start_date,
			effectiveEnd: inputs.effective_end_date,
			generation: inputs.data_generation,
			capital: inputs.initial_cash,
			costHash: inputs.cost_hash,
			priceMode: inputs.price_mode,
		},
		annualReturn: screen.annual_return_rate,
		sharpe: screen.sharpe,
		drawdown: screen.max_drawdown_rate,
		totalReturn: screen.total_return_rate,
		turnover: screen.total_turnover,
		significant: screen.dsr.is_statistically_significant,
		probability: screen.dsr.deflated_sharpe_prob,
		trials: screen.dsr.n_trials,
		trialNote: screen.dsr.trial_note,
		trialIncremented: screen.dsr.trial_incremented,
		nav: screen.nav_series,
		rules: ruleLabels(result.rule_triggers),
		walkForward: walkForwardSummary(result.walk_forward),
		capacity: result.capacity?.points
			.map((pt) => `${(pt.capital_cny / 10_000).toFixed(0)}万→${formatPct(pt.annual_return_rate, 1)}`)
			.join(" / "),
	} as const;
}
