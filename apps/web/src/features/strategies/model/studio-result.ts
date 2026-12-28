import { formatPct } from "@/lib/format-market";
import { isValidIsoCalendarDate } from "@/lib/iso-calendar-date";
import type { FastScreenResponse, StrategyFullBacktestResponse, StrategySpecResponse } from "../api/strategy";

type Inputs = NonNullable<FastScreenResponse["inputs"]>;

export interface StudioWindow {
	readonly start_date: string;
	readonly end_date: string;
	readonly as_of_date: string;
	readonly phase: Inputs["phase"];
	readonly initial_cash: number;
}

export interface StudioValidationInputs extends StudioWindow {
	readonly strategy_version: number;
	readonly expected_spec_hash: string;
}

export type StudioResult = ReturnType<typeof bindStudioResult>;

function resultInputs(raw: Inputs) {
	if (
		raw.data_generation == null ||
		!Number.isSafeInteger(raw.data_generation) ||
		raw.data_generation <= 0 ||
		!raw.cost_hash.trim()
	) {
		throw new Error("数据代际或成本依据无效，请重新计算。");
	}
	return {
		strategyId: raw.strategy_id,
		version: raw.strategy_version,
		specHash: raw.spec_hash,
		start: raw.start_date,
		end: raw.end_date,
		asOf: raw.as_of_date,
		phase: raw.phase,
		effectiveStart: raw.effective_start_date,
		effectiveEnd: raw.effective_end_date,
		generation: raw.data_generation,
		capital: raw.initial_cash,
		costHash: raw.cost_hash,
		priceMode: raw.price_mode,
	} as const;
}

type ResultInputs = ReturnType<typeof resultInputs>;

export function matchesStudioInputs(inputs: ResultInputs, spec: StrategySpecResponse, request: StudioWindow) {
	return (
		inputs.strategyId === spec.strategy_id &&
		inputs.version === spec.version &&
		inputs.specHash === spec.spec_hash &&
		inputs.priceMode === spec.execution.price_mode &&
		inputs.start === request.start_date &&
		inputs.end === request.end_date &&
		inputs.asOf === request.as_of_date &&
		inputs.phase === request.phase &&
		inputs.capital === request.initial_cash
	);
}

function navChart(inputs: ResultInputs, nav: FastScreenResponse["nav_series"], name: string, track: string) {
	if (
		(nav[0]?.[0] ?? null) !== inputs.effectiveStart ||
		(nav.at(-1)?.[0] ?? null) !== inputs.effectiveEnd ||
		nav.some(
			([day, value], i) =>
				!isValidIsoCalendarDate(day) ||
				!Number.isFinite(value) ||
				day < inputs.start ||
				day > inputs.end ||
				day > inputs.asOf ||
				(inputs.phase === "PRE_OPEN" && day === inputs.asOf) ||
				day <= (nav[i - 1]?.[0] ?? ""),
		)
	) {
		throw new Error("净值日期与本次有效区间不符，已停止展示。");
	}
	if (nav.length < 2) return null;
	const snapshotId = [
		inputs.strategyId,
		inputs.version,
		inputs.specHash,
		inputs.start,
		inputs.end,
		inputs.asOf,
		inputs.phase,
		inputs.effectiveStart,
		inputs.effectiveEnd,
		inputs.capital,
		inputs.generation,
		inputs.costHash,
		inputs.priceMode,
		track,
	].join(":");
	return {
		id: `strategy-v3-nav-${snapshotId}`,
		label: `${name} 净值曲线`,
		bars: nav.map(([day, close]) => ({ time: Date.parse(`${day}T00:00:00Z`) / 1000, close, volume: null })),
		identity: {
			dataSourceName: `StrategyV3 ${inputs.strategyId}@v${inputs.version}`,
			asOfIso: inputs.effectiveEnd ?? inputs.asOf,
			snapshotId,
		},
	};
}

function walkForwardSummary(wf: StrategyFullBacktestResponse["walk_forward"]) {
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

function ruleLabels(rules: StrategyFullBacktestResponse["rule_triggers"]) {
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

function performance(screen: FastScreenResponse, full: StrategyFullBacktestResponse | null) {
	const annual = formatPct(screen.annual_return_rate);
	const sharpe = screen.sharpe.toFixed(2);
	const drawdown = formatPct(screen.max_drawdown_rate);
	const mode = full
		? `Track 2 写实终验完成（成交 ${full.total_trades} 笔）`
		: `极速初筛完成（${screen.elapsed_ms.toFixed(0)}ms）`;
	const dsr = screen.dsr;
	return {
		feedback: `${mode} · 年化 ${annual} · Sharpe ${sharpe} · 回撤 ${drawdown}`,
		metrics: [
			["累计收益", formatPct(screen.total_return_rate)],
			["年化收益", annual],
			["夏普比率", sharpe],
			["最大回撤", drawdown],
			["总换手", `${screen.total_turnover.toFixed(2)}x`],
		] as const,
		dsr: {
			significant: dsr.is_statistically_significant,
			probability: formatPct(dsr.deflated_sharpe_prob, 1),
			trials: dsr.n_trials,
			note:
				dsr.trial_note ??
				(dsr.trial_incremented === undefined
					? "试验计数变化未知"
					: dsr.trial_incremented
						? "新参数假设 · 试验计数 +1"
						: "同参数复跑 · 计数不变"),
		},
	};
}

export function bindStudioResult(
	spec: StrategySpecResponse,
	request: StudioWindow,
	submitted: "fast" | "full",
	response: FastScreenResponse | StrategyFullBacktestResponse,
) {
	if ((submitted === "full") !== "screen" in response) {
		throw new Error("返回的计算模式与本次请求不符，请重新核对。");
	}
	const full = "screen" in response ? response : null;
	const screen = "screen" in response ? response.screen : response;
	const inputs = screen.inputs && resultInputs(screen.inputs);
	if (
		!inputs ||
		!matchesStudioInputs(inputs, spec, request) ||
		screen.strategy_family !== spec.strategy_id ||
		(full &&
			((full.engine_track !== "track1" && full.engine_track !== "track2") ||
				full.strategy_id !== spec.strategy_id ||
				full.strategy_version !== spec.version ||
				full.spec_hash !== spec.spec_hash ||
				(full.engine_track === "track2" && full.verified_spec_hash !== spec.spec_hash)))
	) {
		throw new Error("无法核对策略版本或运行条件，请重新读取策略后计算。");
	}
	const report = full?.engine_track === "track2" ? full : null;
	return {
		name: spec.name,
		inputs,
		full: report ? { runId: report.run_id, trades: report.total_trades } : null,
		...performance(screen, report),
		rules: ruleLabels(report?.rule_triggers),
		walkForward: walkForwardSummary(report?.walk_forward ?? null),
		capacity: report?.capacity?.points
			.map((pt) => `${(pt.capital_cny / 10_000).toFixed(0)}万→${formatPct(pt.annual_return_rate, 1)}`)
			.join(" / "),
		chart: navChart(inputs, screen.nav_series, spec.name, report?.run_id ?? (report ? "track2" : "track1")),
	} as const;
}
