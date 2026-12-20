import type { components } from "@/api/generated/schema";
import { apiClient, LONG_API_TIMEOUT_MS } from "@/api/transport";
import type { CapacityCurvePoint, TearsheetAnalytics } from "../types";
import { mapTearsheetAnalytics } from "./backtests";

export type ClassicBacktestRecipe = {
	readonly recipeId: string;
	readonly title: string;
	readonly description: string;
	readonly expression: string;
	readonly expressionTemplate: string;
	readonly assetClass: components["schemas"]["AssetClassParam"];
	readonly rebalanceFreq: components["schemas"]["RebalanceFreqParam"];
	readonly priceMode: components["schemas"]["PriceModeParam"];
	readonly topK: number;
	readonly impactY: number;
	readonly maxAdvParticipation: number;
	readonly sweepParamXName: string;
	readonly sweepParamXValues: readonly number[];
	readonly sweepParamYName: string;
	readonly sweepParamYValues: readonly number[];
};

export type DeflatedSharpeSummary = {
	readonly observedSharpe: number;
	readonly expectedMaxSharpe: number;
	readonly sharpeStdError: number;
	readonly deflatedSharpeProb: number;
	readonly nTrials: number;
	readonly nObservations: number;
	readonly skewness: number;
	readonly excessKurtosis: number;
	readonly isStatisticallySignificant: boolean;
};

export type CscvPboSummary = {
	readonly pbo: number;
	readonly logitMean: number;
	readonly logitMedian: number;
	readonly oosRankMean: number;
	readonly oosSharpeMean: number;
	readonly isOosRankCorr: number;
	readonly nPartitions: number;
	readonly nCombinations: number;
	readonly nTrials: number;
	readonly degradationSlope: number;
};

export type FastScreenResult = {
	readonly strategyFamily: string;
	readonly trialCount: number;
	readonly elapsedMs: number;
	readonly totalReturnPct: number;
	readonly annualReturnPct: number;
	readonly annualVolatilityPct: number;
	readonly sharpe: number;
	readonly calmar: number;
	readonly maxDrawdownPct: number;
	readonly totalTurnover: number;
	readonly totalFees: number;
	readonly totalSlippage: number;
	readonly costDragPct: number;
	readonly advCappedOrders: number;
	readonly blockedOrders: number;
	readonly navSeries: readonly { readonly tradeDate: string; readonly nav: number }[];
	readonly dsr: DeflatedSharpeSummary;
	readonly tearsheet: TearsheetAnalytics;
};

export type ParameterSweepCell = {
	readonly xIndex: number;
	readonly yIndex: number;
	readonly paramX: number;
	readonly paramY: number;
	readonly sharpe: number;
	readonly annualReturnPct: number;
	readonly maxDrawdownPct: number;
	readonly calmar: number;
	readonly totalTurnover: number;
	readonly navPreview: readonly number[];
};

export type ParameterSweepResult = {
	readonly strategyFamily: string;
	readonly paramXName: string;
	readonly paramYName: string;
	readonly paramXValues: readonly number[];
	readonly paramYValues: readonly number[];
	readonly trialCount: number;
	readonly plateauSmoothnessScore: number;
	readonly elapsedMs: number;
	readonly bestXIndex: number | null;
	readonly bestYIndex: number | null;
	readonly sharpeGrid: readonly (readonly number[])[];
	readonly cells: readonly ParameterSweepCell[];
	readonly dsr: DeflatedSharpeSummary | null;
	readonly pbo: CscvPboSummary | null;
};

export type WalkForwardFold = {
	readonly foldIndex: number;
	readonly trainStart: string;
	readonly trainEnd: string;
	readonly testStart: string;
	readonly testEnd: string;
	readonly bestParams: Readonly<Record<string, number | string>>;
	readonly inSampleSharpe: number;
	readonly outOfSampleSharpe: number;
	readonly outOfSampleAnnualReturnPct: number;
	readonly outOfSampleMaxDrawdownPct: number;
};

export type WalkForwardResult = {
	readonly folds: readonly WalkForwardFold[];
	readonly oosSharpeMean: number;
	readonly oosSharpeMedian: number;
	readonly oosPositiveFoldRatio: number;
	readonly isOosSharpeRatio: number;
	readonly combinedOosReturnPct: number;
	readonly combinedOosSharpe: number;
	readonly elapsedMs: number;
	readonly dsr: DeflatedSharpeSummary;
};

export type CapacityCurveResult = {
	readonly points: readonly CapacityCurvePoint[];
	readonly elapsedMs: number;
};

function mapDsr(dto: components["schemas"]["DeflatedSharpeResponse"]): DeflatedSharpeSummary {
	return {
		observedSharpe: dto.observed_sharpe,
		expectedMaxSharpe: dto.expected_max_sharpe,
		sharpeStdError: dto.sharpe_std_error,
		deflatedSharpeProb: dto.deflated_sharpe_prob,
		nTrials: dto.n_trials,
		nObservations: dto.n_observations,
		skewness: dto.skewness,
		excessKurtosis: dto.excess_kurtosis,
		isStatisticallySignificant: dto.is_statistically_significant,
	};
}

function mapPbo(dto: components["schemas"]["CscvPboResponse"]): CscvPboSummary {
	return {
		pbo: dto.pbo,
		logitMean: dto.logit_mean,
		logitMedian: dto.logit_median,
		oosRankMean: dto.oos_rank_mean,
		oosSharpeMean: dto.oos_sharpe_mean,
		isOosRankCorr: dto.is_oos_rank_corr,
		nPartitions: dto.n_partitions,
		nCombinations: dto.n_combinations,
		nTrials: dto.n_trials,
		degradationSlope: dto.degradation_slope,
	};
}

function mapTearsheet(dto: components["schemas"]["TearsheetAnalyticsResponse"]): TearsheetAnalytics {
	return (
		mapTearsheetAnalytics(dto) ?? {
			topDrawdowns: [],
			monthlyReturns: [],
			rollingMetrics: [],
			regimePerformance: [],
			capacityCurve: [],
		}
	);
}

export async function fetchClassicBacktestRecipes(): Promise<readonly ClassicBacktestRecipe[]> {
	const rows = await apiClient.get("/api/v1/backtests/recipes");
	return rows.map((row) => ({
		recipeId: row.recipe_id,
		title: row.title,
		description: row.description,
		expression: row.expression,
		expressionTemplate: row.expression_template,
		assetClass: row.asset_class,
		rebalanceFreq: row.rebalance_freq,
		priceMode: row.price_mode,
		topK: row.top_k,
		impactY: row.impact_y,
		maxAdvParticipation: row.max_adv_participation,
		sweepParamXName: row.sweep_param_x_name,
		sweepParamXValues: row.sweep_param_x_values,
		sweepParamYName: row.sweep_param_y_name,
		sweepParamYValues: row.sweep_param_y_values,
	}));
}

export async function runFastScreen(
	input: {
		readonly expression: string;
		readonly startDate: string;
		readonly endDate: string;
		readonly asOfDate?: string | null;
		readonly assetClass: components["schemas"]["AssetClassParam"];
		readonly strategyFamily: string;
		readonly initialCash?: number;
		readonly rebalanceFreq: components["schemas"]["RebalanceFreqParam"];
		readonly priceMode: components["schemas"]["PriceModeParam"];
		readonly topK: number;
		readonly commissionRate?: number;
		readonly stampDutyRate?: number;
		readonly transferFeeRate?: number;
		readonly baseSlippageBps?: number;
		readonly impactY?: number;
		readonly maxAdvParticipation?: number;
		readonly recordTrial?: boolean;
	},
	signal?: AbortSignal,
): Promise<FastScreenResult> {
	const dto = await apiClient.post("/api/v1/backtests/fast-screen", {
		body: {
			expression: input.expression,
			start_date: input.startDate,
			end_date: input.endDate,
			asset_class: input.assetClass,
			strategy_family: input.strategyFamily,
			initial_cash: input.initialCash ?? 1_000_000,
			rebalance_freq: input.rebalanceFreq,
			price_mode: input.priceMode,
			top_k: input.topK,
			commission_rate: input.commissionRate ?? 0.00025,
			stamp_duty_rate: input.stampDutyRate ?? (input.assetClass === "etf" ? 0 : 0.0005),
			transfer_fee_rate: input.transferFeeRate ?? (input.assetClass === "etf" ? 0 : 0.00001),
			base_slippage_bps: input.baseSlippageBps ?? 2,
			impact_y: input.impactY ?? 0.25,
			max_adv_participation: input.maxAdvParticipation ?? 0.05,
			record_trial: input.recordTrial ?? true,
			...(input.asOfDate ? { as_of_date: input.asOfDate } : {}),
		},
		timeoutMs: LONG_API_TIMEOUT_MS,
		...(signal ? { signal } : {}),
	});

	return {
		strategyFamily: dto.strategy_family,
		trialCount: dto.trial_count,
		elapsedMs: dto.elapsed_ms,
		totalReturnPct: dto.total_return_rate * 100,
		annualReturnPct: dto.annual_return_rate * 100,
		annualVolatilityPct: dto.annual_volatility_rate * 100,
		sharpe: dto.sharpe,
		calmar: dto.calmar,
		maxDrawdownPct: dto.max_drawdown_rate * 100,
		totalTurnover: dto.total_turnover,
		totalFees: dto.total_fees,
		totalSlippage: dto.total_slippage,
		costDragPct: dto.cost_drag_rate * 100,
		advCappedOrders: dto.adv_capped_orders,
		blockedOrders: dto.blocked_orders,
		navSeries: dto.nav_series.map(([tradeDate, nav]) => ({ tradeDate, nav })),
		dsr: mapDsr(dto.dsr),
		tearsheet: mapTearsheet(dto.tearsheet),
	};
}

export async function runParameterSweep(
	input: {
		readonly expressionTemplate: string;
		readonly startDate: string;
		readonly endDate: string;
		readonly asOfDate?: string | null;
		readonly paramXName: string;
		readonly paramXValues: readonly number[];
		readonly paramYName: string;
		readonly paramYValues: readonly number[];
		readonly assetClass: components["schemas"]["AssetClassParam"];
		readonly strategyFamily: string;
		readonly initialCash?: number;
		readonly rebalanceFreq: components["schemas"]["RebalanceFreqParam"];
		readonly priceMode: components["schemas"]["PriceModeParam"];
		readonly topK: number;
		readonly impactY?: number;
		readonly maxAdvParticipation?: number;
		readonly recordTrials?: boolean;
	},
	signal?: AbortSignal,
): Promise<ParameterSweepResult> {
	const dto = await apiClient.post("/api/v1/backtests/parameter-sweep", {
		body: {
			expression_template: input.expressionTemplate,
			start_date: input.startDate,
			end_date: input.endDate,
			param_x_name: input.paramXName,
			param_x_values: [...input.paramXValues],
			param_y_name: input.paramYName,
			param_y_values: [...input.paramYValues],
			asset_class: input.assetClass,
			strategy_family: input.strategyFamily,
			initial_cash: input.initialCash ?? 1_000_000,
			rebalance_freq: input.rebalanceFreq,
			price_mode: input.priceMode,
			top_k: input.topK,
			impact_y: input.impactY ?? 0.25,
			max_adv_participation: input.maxAdvParticipation ?? 0.05,
			record_trials: input.recordTrials ?? true,
			...(input.asOfDate ? { as_of_date: input.asOfDate } : {}),
		},
		timeoutMs: LONG_API_TIMEOUT_MS,
		...(signal ? { signal } : {}),
	});

	return {
		strategyFamily: dto.strategy_family,
		paramXName: dto.param_x_name,
		paramYName: dto.param_y_name,
		paramXValues: dto.param_x_values,
		paramYValues: dto.param_y_values,
		trialCount: dto.trial_count,
		plateauSmoothnessScore: dto.plateau_smoothness_score,
		elapsedMs: dto.elapsed_ms,
		bestXIndex: dto.best_x_index ?? null,
		bestYIndex: dto.best_y_index ?? null,
		sharpeGrid: dto.sharpe_grid,
		cells: dto.cells.map((cell) => ({
			xIndex: cell.x_index,
			yIndex: cell.y_index,
			paramX: cell.param_x,
			paramY: cell.param_y,
			sharpe: cell.sharpe,
			annualReturnPct: cell.annual_return_rate * 100,
			maxDrawdownPct: cell.max_drawdown_rate * 100,
			calmar: cell.calmar,
			totalTurnover: cell.total_turnover,
			navPreview: cell.nav_preview,
		})),
		dsr: dto.dsr ? mapDsr(dto.dsr) : null,
		pbo: dto.pbo ? mapPbo(dto.pbo) : null,
	};
}

export async function runWalkForward(
	input: {
		readonly expressionTemplate: string;
		readonly startDate: string;
		readonly endDate: string;
		readonly asOfDate?: string | null;
		readonly paramName: string;
		readonly paramValues?: readonly (number | string)[];
		readonly assetClass: components["schemas"]["AssetClassParam"];
		readonly strategyFamily: string;
		readonly trainDays?: number;
		readonly testDays?: number;
		readonly purgeDays?: number;
		readonly embargoDays?: number;
		readonly expanding?: boolean;
		readonly initialCash?: number;
		readonly rebalanceFreq: components["schemas"]["RebalanceFreqParam"];
		readonly priceMode: components["schemas"]["PriceModeParam"];
		readonly topK: number;
		readonly impactY?: number;
		readonly maxAdvParticipation?: number;
	},
	signal?: AbortSignal,
): Promise<WalkForwardResult> {
	const dto = await apiClient.post("/api/v1/backtests/walk-forward", {
		body: {
			expression_template: input.expressionTemplate,
			start_date: input.startDate,
			end_date: input.endDate,
			param_name: input.paramName,
			asset_class: input.assetClass,
			strategy_family: input.strategyFamily,
			train_days: input.trainDays ?? 244,
			test_days: input.testDays ?? 122,
			purge_days: input.purgeDays ?? 5,
			embargo_days: input.embargoDays ?? 5,
			expanding: input.expanding ?? false,
			initial_cash: input.initialCash ?? 1_000_000,
			rebalance_freq: input.rebalanceFreq,
			price_mode: input.priceMode,
			top_k: input.topK,
			impact_y: input.impactY ?? 0.25,
			max_adv_participation: input.maxAdvParticipation ?? 0.05,
			...(input.asOfDate ? { as_of_date: input.asOfDate } : {}),
			...(input.paramValues ? { param_values: [...input.paramValues] } : {}),
		},
		timeoutMs: LONG_API_TIMEOUT_MS,
		...(signal ? { signal } : {}),
	});

	return {
		folds: dto.folds.map((f) => ({
			foldIndex: f.fold_index,
			trainStart: f.train_start,
			trainEnd: f.train_end,
			testStart: f.test_start,
			testEnd: f.test_end,
			bestParams: f.best_params,
			inSampleSharpe: f.in_sample_sharpe,
			outOfSampleSharpe: f.out_of_sample_sharpe,
			outOfSampleAnnualReturnPct: f.out_of_sample_annual_return_rate * 100,
			outOfSampleMaxDrawdownPct: f.out_of_sample_max_drawdown_rate * 100,
		})),
		oosSharpeMean: dto.oos_sharpe_mean,
		oosSharpeMedian: dto.oos_sharpe_median,
		oosPositiveFoldRatio: dto.oos_positive_fold_ratio,
		isOosSharpeRatio: dto.is_oos_sharpe_ratio,
		combinedOosReturnPct: dto.combined_oos_return_rate * 100,
		combinedOosSharpe: dto.combined_oos_sharpe,
		elapsedMs: dto.elapsed_ms,
		dsr: mapDsr(dto.dsr),
	};
}

export async function computeCapacityCurve(
	input: {
		readonly expression: string;
		readonly startDate: string;
		readonly endDate: string;
		readonly asOfDate?: string | null;
		readonly assetClass: components["schemas"]["AssetClassParam"];
		readonly rebalanceFreq: components["schemas"]["RebalanceFreqParam"];
		readonly priceMode: components["schemas"]["PriceModeParam"];
		readonly topK: number;
		readonly impactY?: number;
		readonly maxAdvParticipation?: number;
		readonly capitalLevels?: readonly number[];
	},
	signal?: AbortSignal,
): Promise<CapacityCurveResult> {
	const dto = await apiClient.post("/api/v1/backtests/capacity-curve", {
		body: {
			expression: input.expression,
			start_date: input.startDate,
			end_date: input.endDate,
			asset_class: input.assetClass,
			rebalance_freq: input.rebalanceFreq,
			price_mode: input.priceMode,
			top_k: input.topK,
			impact_y: input.impactY ?? 0.25,
			max_adv_participation: input.maxAdvParticipation ?? 0.05,
			...(input.asOfDate ? { as_of_date: input.asOfDate } : {}),
			...(input.capitalLevels ? { capital_levels: [...input.capitalLevels] } : {}),
		},
		timeoutMs: LONG_API_TIMEOUT_MS,
		...(signal ? { signal } : {}),
	});

	return {
		points: dto.points.map((pt) => ({
			capitalCny: pt.capital_cny,
			annualReturnPct: pt.annual_return_rate * 100,
			sharpe: pt.sharpe,
			maxDrawdownPct: pt.max_drawdown_rate * 100,
			costDragPct: pt.cost_drag_rate * 100,
			advCappedOrders: pt.adv_capped_orders,
		})),
		elapsedMs: dto.elapsed_ms,
	};
}
