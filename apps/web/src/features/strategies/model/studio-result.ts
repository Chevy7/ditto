import { formatPct } from "@/lib/format-market";
import { isValidIsoCalendarDate } from "@/lib/iso-calendar-date";
import type { FastScreenResponse, StrategySpecResponse } from "../api/strategy";

type Inputs = NonNullable<FastScreenResponse["inputs"]>;

export interface StudioWindow {
	readonly start_date: string;
	readonly end_date: string;
	readonly as_of_date: string;
	readonly phase: Inputs["phase"];
	readonly initial_cash: number;
}

export interface StudioValidationInputs {
	readonly startDate: string;
	readonly endDate: string;
	readonly asOfDate: string;
	readonly phase: Inputs["phase"];
	readonly initialCash: number;
	readonly strategyVersion: number;
	readonly expectedSpecHash: string;
}

export function studioValidationInputs(spec: StrategySpecResponse, request: StudioWindow): StudioValidationInputs {
	return {
		startDate: request.start_date,
		endDate: request.end_date,
		asOfDate: request.as_of_date,
		phase: request.phase,
		initialCash: request.initial_cash,
		strategyVersion: spec.version,
		expectedSpecHash: spec.spec_hash,
	};
}

export type StudioResult = ReturnType<typeof bindStudioResult>;

function resultInputs(raw: Inputs) {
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

function fastScreen(screen: FastScreenResponse) {
	if (!screen.inputs || screen.strategy_family !== screen.inputs.strategy_id || "screen" in screen)
		throw new Error("返回的计算模式或策略与本次请求不符，请重新核对。");
	return {
		inputs: resultInputs(screen.inputs),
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
	} as const;
}

type Screen = ReturnType<typeof fastScreen>;

export interface StudioValidationResult extends Screen {
	readonly runId: string;
	readonly trades: number;
	readonly rules: readonly string[] | null;
	readonly walkForward: {
		readonly notice: string | null;
		readonly sharpe: string | null;
		readonly positiveRatio: string | null;
	} | null;
	readonly capacity: string | undefined;
}

function performance(screen: Screen, mode: string) {
	const annual = formatPct(screen.annualReturn);
	const sharpe = screen.sharpe.toFixed(2);
	const drawdown = formatPct(screen.drawdown);
	return {
		feedback: `${mode} · 年化 ${annual} · Sharpe ${sharpe} · 回撤 ${drawdown}`,
		metrics: [
			["累计收益", formatPct(screen.totalReturn)],
			["年化收益", annual],
			["夏普比率", sharpe],
			["最大回撤", drawdown],
			["总换手", `${screen.turnover.toFixed(2)}x`],
		] as const,
		dsr: {
			significant: screen.significant,
			probability: formatPct(screen.probability, 1),
			trials: screen.trials,
			note:
				screen.trialNote ??
				(screen.trialIncremented === undefined
					? "试验计数变化未知"
					: screen.trialIncremented
						? "新参数假设 · 试验计数 +1"
						: "同参数复跑 · 计数不变"),
		},
	};
}

function bindResult(
	spec: StrategySpecResponse,
	request: StudioWindow,
	screen: StudioValidationResult | (Screen & { readonly elapsedMs: number }),
) {
	const { inputs } = screen;
	if (
		inputs.generation == null ||
		!Number.isSafeInteger(inputs.generation) ||
		inputs.generation <= 0 ||
		!inputs.costHash.trim()
	) {
		throw new Error("数据代际或成本依据无效，请重新计算。");
	}
	if (!matchesStudioInputs(inputs, spec, request)) {
		throw new Error("无法核对策略版本或运行条件，请重新读取策略后计算。");
	}
	const report = "runId" in screen ? screen : null;
	const mode =
		"runId" in screen
			? `Track 2 写实终验完成（成交 ${screen.trades} 笔）`
			: `极速初筛完成（${screen.elapsedMs.toFixed(0)}ms）`;
	return {
		name: spec.name,
		inputs,
		full: report ? { runId: report.runId, trades: report.trades } : null,
		...performance(screen, mode),
		rules: report?.rules ?? null,
		walkForward: report?.walkForward ?? null,
		capacity: report?.capacity,
		chart: navChart(inputs, screen.nav, spec.name, report?.runId ?? "track1"),
	} as const;
}

export function bindStudioResult(spec: StrategySpecResponse, request: StudioWindow, screen: FastScreenResponse) {
	return bindResult(spec, request, { ...fastScreen(screen), elapsedMs: screen.elapsed_ms });
}

export function bindValidationResult(
	spec: StrategySpecResponse,
	inputs: StudioValidationInputs,
	report: StudioValidationResult,
) {
	if (spec.version !== inputs.strategyVersion || spec.spec_hash !== inputs.expectedSpecHash)
		throw new Error("该终验属于其他策略版本，请打开原任务核对。");
	return bindResult(
		spec,
		{
			start_date: inputs.startDate,
			end_date: inputs.endDate,
			as_of_date: inputs.asOfDate,
			phase: inputs.phase,
			initial_cash: inputs.initialCash,
		},
		report,
	);
}
