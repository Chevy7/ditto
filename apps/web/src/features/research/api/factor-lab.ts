import type { components } from "@/api/generated/schema";
import { apiClient, LONG_API_TIMEOUT_MS } from "@/api/transport";

export type AssetClassParam = components["schemas"]["AssetClassParam"];
export type CombineMethodParam = components["schemas"]["CombineMethodParam"];
export type NeutralizationModeParam = components["schemas"]["NeutralizationModeParam"];
export type MacroRegimeDimensionParam = components["schemas"]["MacroRegimeDimensionParam"];
export type RegimeSourceParam = components["schemas"]["FactorEvaluateResponse"]["regime_source"];

export type FactorSchemaField = {
	readonly name: string;
	readonly namespace: string;
	readonly label: string;
	readonly unit: string;
	readonly dataset: string;
	readonly wave: string;
	readonly pitRule: string;
};

export type FactorOperatorDoc = {
	readonly name: string;
	readonly category: string;
	readonly signature: string;
	readonly description: string;
	readonly minArgs: number;
	readonly maxArgs: number;
};

export type FactorSchemaDictionary = {
	readonly fields: readonly FactorSchemaField[];
	readonly operators: readonly FactorOperatorDoc[];
};

export type FactorLabPreset = {
	readonly presetId: string;
	readonly name: string;
	readonly expression: string;
	readonly description: string;
	readonly assetClass: AssetClassParam;
	readonly holdingPeriod: number;
	readonly nQuantiles: number;
};

export type FactorMaskConfig = {
	readonly allowedBoards: readonly string[];
	readonly excludeOneWordLimit: boolean;
	readonly excludeRecentEarningsLoss30d: boolean;
	readonly excludeRecentHolderReduce30d: boolean;
	readonly excludeRecentUnlock30d: boolean;
	readonly excludeSt: boolean;
	readonly excludeSuspended: boolean;
	readonly minAdv20d: number;
	readonly minListingDays: number;
};

export type FactorPreprocessConfig = {
	readonly fillIndustryMedian: boolean;
	readonly madMultiplier: number;
	readonly neutralizationMode: NeutralizationModeParam;
	readonly neutralizeIndustrySize: boolean;
	readonly standardize: boolean;
	readonly winsorizeMad: boolean;
};

export const DEFAULT_FACTOR_MASK: FactorMaskConfig = {
	allowedBoards: ["MAIN", "CHINEXT", "STAR", "BSE"],
	excludeOneWordLimit: true,
	excludeRecentEarningsLoss30d: false,
	excludeRecentHolderReduce30d: false,
	excludeRecentUnlock30d: false,
	excludeSt: true,
	excludeSuspended: true,
	minAdv20d: 0,
	minListingDays: 60,
};

export const DEFAULT_FACTOR_PREPROCESS: FactorPreprocessConfig = {
	winsorizeMad: true,
	madMultiplier: 3.0,
	fillIndustryMedian: true,
	neutralizationMode: "none",
	neutralizeIndustrySize: false,
	standardize: true,
};

export type TradableMaskSummary = {
	readonly totalRows: number;
	readonly eligibleRows: number;
	readonly excludedSt: number;
	readonly excludedSuspended: number;
	readonly excludedNewListing: number;
	readonly excludedOneWordLimit: number;
	readonly excludedBoard: number;
	readonly excludedLowAdv: number;
	readonly excludedUnlock: number;
	readonly excludedHolderReduce: number;
	readonly excludedEarningsLoss: number;
};

export type FactorIcPoint = {
	readonly tradeDate: string;
	readonly ic: number | null;
	readonly rollingIr: number | null;
};

export type FactorMonthlyIcPoint = {
	readonly year: number;
	readonly month: number;
	readonly days: number;
	readonly meanIc: number;
	readonly benchmarkCode?: string | null | undefined;
	readonly ruleVersion?: string | null | undefined;
	readonly regime?: string | null | undefined;
	readonly regimeReason?: string | null | undefined;
	readonly benchmarkReturn?: number | null | undefined;
	readonly benchmarkMaxDrawdown?: number | null | undefined;
	readonly q4Return?: number | null | undefined;
	readonly q5Return?: number | null | undefined;
};

export type FactorQuantileSummary = {
	readonly quantile: number;
	readonly annualReturn: number;
	readonly meanPeriodReturn: number;
	readonly avgCount: number;
};

export type FactorHorizonDecayPoint = {
	readonly horizon: number;
	readonly meanIc: number;
	readonly icIr: number;
	readonly longOnlyExcessAnnual: number;
};

export type FactorRankAutocorrPoint = {
	readonly lag: number;
	readonly autocorr: number;
};

export type FactorRegimeIcPoint = {
	readonly regime: string;
	readonly meanIc: number;
	readonly icIr: number;
	readonly longOnlyExcessAnnual: number;
	readonly days: number;
};

export type FactorCrossSectionEntry = {
	readonly instrumentId: number;
	readonly tsCode: string;
	readonly name: string;
	readonly industry: string;
	readonly factorValue: number;
	readonly close: number | null;
	readonly circMv: number | null;
	readonly pctChange: number | null;
};

export type FactorDeviationItem = {
	readonly label: string;
	readonly topWeight: number;
	readonly universeWeight: number;
	readonly deviation: number;
};

export type FamaMacBethSummary = {
	readonly meanSlope: number;
	readonly nwTStat: number;
	readonly pValue: number;
	readonly periods: number;
	readonly nwLags: number;
	readonly rSquaredAvg: number;
};

export type AnnualIcRow = {
	readonly year: number;
	readonly meanIc: number;
	readonly icIr: number;
	readonly hitRate: number;
	readonly days: number;
};

export type RollingRidgeFold = {
	readonly effectiveDate: string;
	readonly trainStartDate: string;
	readonly trainEndDate: string;
	readonly alpha: number;
	readonly weights: Readonly<Record<string, number>>;
};

export const EVALUATION_COST_BPS = 15;
export type FactorEvaluateResult = {
	readonly expression: string;
	readonly dependencies: readonly string[];
	readonly lookback: number;
	readonly elapsedMs: number;
	readonly nDates: number;
	readonly avgCrossSection: number;
	readonly latestDate: string | null;
	readonly maskSummary: TradableMaskSummary;
	readonly meanRankIc: number;
	readonly icStd: number;
	readonly icIr: number;
	readonly icTStat: number;
	readonly icWinRate: number;
	readonly meanPearsonIc: number;
	readonly longOnlyTopAnnualReturn: number;
	readonly longOnlyExcessAnnual: number;
	readonly longOnlyNetExcessAnnual: number;
	readonly longOnlyExcessSharpe: number;
	readonly avgTopTurnover: number;
	readonly monotonicity: number;
	readonly dates: readonly string[];
	readonly icSeries: readonly FactorIcPoint[];
	readonly monthlyIc: readonly FactorMonthlyIcPoint[];
	readonly annualIcMatrix: readonly AnnualIcRow[];
	readonly famaMacbeth: FamaMacBethSummary | null;
	readonly quantiles: readonly FactorQuantileSummary[];
	readonly quantileNav: Readonly<Record<string, readonly (number | null)[]>>;
	readonly longOnlyExcessNav: readonly (number | null)[];
	readonly longOnlyNetExcessNav: readonly (number | null)[];
	readonly horizonDecay: readonly FactorHorizonDecayPoint[];
	/** Horizons the numbers were computed over (a 1-day open-entry request is 2 sessions). */
	readonly holdingPeriod: number;
	readonly decayHorizons: readonly number[];
	readonly rankAutocorrelation: readonly FactorRankAutocorrPoint[];
	readonly regimeIc: readonly FactorRegimeIcPoint[];
	readonly regimeDimension: string | null;
	readonly regimeSource: RegimeSourceParam;
	readonly regimeFallbackReason: string | null;
	readonly topHoldings: readonly FactorCrossSectionEntry[];
	readonly bottomHoldings: readonly FactorCrossSectionEntry[];
	readonly industryDeviations: readonly FactorDeviationItem[];
	readonly mcapDeviations: readonly FactorDeviationItem[];
};

export type FactorCorrelationResult = {
	readonly factorNames: readonly string[];
	readonly matrix: readonly (readonly number[])[];
	readonly nDates: number;
};

export type DropOneContribution = {
	readonly factorName: string;
	readonly weight: number;
	readonly fullIc: number;
	readonly withoutIc: number;
	readonly deltaIc: number;
	readonly fullIr: number;
	readonly withoutIr: number;
	readonly deltaIr: number;
	readonly fullLongOnlyExcess: number;
	readonly withoutLongOnlyExcess: number;
	readonly deltaLongOnlyExcess: number;
};

export type StrategyBlock2Draft = {
	readonly combineMethod: CombineMethodParam;
	readonly assetClass: AssetClassParam;
	readonly factors: readonly { readonly name: string; readonly expression: string; readonly weight: number }[];
	readonly holdingPeriod: number;
	readonly compositeExpression: string;
};

export type FactorCombineResult = {
	readonly method: CombineMethodParam;
	readonly weights: Readonly<Record<string, number>>;
	readonly compositeIc: number;
	readonly compositeIr: number;
	readonly compositeLongOnlyExcess: number;
	readonly nDates: number;
	readonly dropOne: readonly DropOneContribution[];
	readonly rollingWeights: readonly RollingRidgeFold[];
	readonly block2Draft: StrategyBlock2Draft;
};

function toMaskBody(mask: FactorMaskConfig): components["schemas"]["FactorMaskConfigRequest"] {
	return {
		allowed_boards: [...mask.allowedBoards],
		exclude_one_word_limit: mask.excludeOneWordLimit,
		exclude_recent_earnings_loss_30d: mask.excludeRecentEarningsLoss30d,
		exclude_recent_holder_reduce_30d: mask.excludeRecentHolderReduce30d,
		exclude_recent_unlock_30d: mask.excludeRecentUnlock30d,
		exclude_st: mask.excludeSt,
		exclude_suspended: mask.excludeSuspended,
		min_adv_20d: mask.minAdv20d,
		min_listing_days: mask.minListingDays,
	};
}

function toPreprocessBody(preprocess: FactorPreprocessConfig): components["schemas"]["FactorPreprocessConfigRequest"] {
	const mode = preprocess.neutralizationMode;
	return {
		fill_industry_median: preprocess.fillIndustryMedian,
		mad_multiplier: preprocess.madMultiplier,
		neutralization_mode: mode,
		neutralize_industry_size: mode === "industry_size",
		standardize: preprocess.standardize,
		winsorize_mad: preprocess.winsorizeMad,
	};
}

export async function fetchFactorSchemaDictionary(): Promise<FactorSchemaDictionary> {
	const dto = await apiClient.get("/api/v1/research/factors/schema-dictionary");
	return {
		fields: dto.fields.map((f) => ({
			name: f.name,
			namespace: f.namespace,
			label: f.label,
			unit: f.unit,
			dataset: f.dataset,
			wave: f.wave,
			pitRule: f.pit_rule,
		})),
		operators: dto.operators.map((op) => ({
			name: op.name,
			category: op.category,
			signature: op.signature,
			description: op.description,
			minArgs: op.min_args,
			maxArgs: op.max_args,
		})),
	};
}

export async function fetchFactorPresets(): Promise<readonly FactorLabPreset[]> {
	const rows = await apiClient.get("/api/v1/research/factors/presets");
	return rows.map((row) => ({
		presetId: row.preset_id,
		name: row.name,
		expression: row.expression,
		description: row.description,
		assetClass: row.asset_class,
		holdingPeriod: row.holding_period,
		nQuantiles: row.n_quantiles,
	}));
}

export interface EvaluateFactorInput {
	readonly expression: string;
	readonly startDate: string;
	readonly endDate: string;
	readonly asOfDate?: string | null;
	readonly assetClass: AssetClassParam;
	readonly holdingPeriod: number;
	readonly nQuantiles?: number;
	readonly rollingIrWindow?: number;
	readonly costBpsOneWay?: number;
	readonly topK?: number;
	readonly instrumentIds?: readonly number[] | null;
	readonly benchmarkCode?: string | null;
	readonly regimeDimension?: MacroRegimeDimensionParam;
	readonly mask?: FactorMaskConfig;
	readonly preprocess?: FactorPreprocessConfig;
}

export async function evaluateFactorExpression(
	input: EvaluateFactorInput,
	signal?: AbortSignal,
): Promise<FactorEvaluateResult> {
	const dto = await apiClient.post("/api/v1/research/factors/evaluate", {
		body: {
			expression: input.expression,
			start_date: input.startDate,
			end_date: input.endDate,
			asset_class: input.assetClass,
			holding_period: input.holdingPeriod,
			n_quantiles: input.nQuantiles ?? 5,
			rolling_ir_window: input.rollingIrWindow ?? 60,
			cost_bps_one_way: input.costBpsOneWay ?? EVALUATION_COST_BPS,
			top_k: input.topK ?? 20,
			regime_dimension: input.regimeDimension ?? "erp",
			ridge_alphas: [0.1, 1.0, 10.0, 100.0],
			ridge_rebalance_step: 20,
			ridge_train_window: 60,
			...(input.asOfDate ? { as_of_date: input.asOfDate } : {}),
			...(input.instrumentIds && input.instrumentIds.length > 0 ? { instrument_ids: [...input.instrumentIds] } : {}),
			...(input.benchmarkCode ? { benchmark_code: input.benchmarkCode } : {}),
			...(input.mask ? { mask: toMaskBody(input.mask) } : {}),
			...(input.preprocess ? { preprocess: toPreprocessBody(input.preprocess) } : {}),
		},
		timeoutMs: LONG_API_TIMEOUT_MS,
		...(signal ? { signal } : {}),
	});

	// With next-open entry the engine can promote one requested day to two sessions.
	const validPeriod =
		dto.holding_period === input.holdingPeriod || (input.holdingPeriod === 1 && dto.holding_period === 2);
	if (!validPeriod || dto.expression?.trim() !== input.expression.trim())
		throw new Error("评估回执的公式或持有期不符，请重新评估");

	return {
		expression: dto.expression,
		dependencies: dto.dependencies,
		lookback: dto.lookback,
		elapsedMs: dto.elapsed_ms,
		nDates: dto.n_dates,
		avgCrossSection: dto.avg_cross_section,
		latestDate: dto.latest_date ?? null,
		maskSummary: {
			totalRows: dto.mask_summary.total_rows,
			eligibleRows: dto.mask_summary.eligible_rows,
			excludedSt: dto.mask_summary.excluded_st,
			excludedSuspended: dto.mask_summary.excluded_suspended,
			excludedNewListing: dto.mask_summary.excluded_new_listing,
			excludedOneWordLimit: dto.mask_summary.excluded_one_word_limit,
			excludedBoard: dto.mask_summary.excluded_board,
			excludedLowAdv: dto.mask_summary.excluded_low_adv,
			excludedUnlock: dto.mask_summary.excluded_unlock,
			excludedHolderReduce: dto.mask_summary.excluded_holder_reduce,
			excludedEarningsLoss: dto.mask_summary.excluded_earnings_loss,
		},
		meanRankIc: dto.mean_rank_ic,
		icStd: dto.ic_std,
		icIr: dto.ic_ir,
		icTStat: dto.ic_t_stat,
		icWinRate: dto.ic_win_rate,
		meanPearsonIc: dto.mean_pearson_ic,
		longOnlyTopAnnualReturn: dto.long_only_top_annual_return,
		longOnlyExcessAnnual: dto.long_only_excess_annual,
		longOnlyNetExcessAnnual: dto.long_only_net_excess_annual,
		longOnlyExcessSharpe: dto.long_only_excess_sharpe,
		avgTopTurnover: dto.avg_top_turnover,
		monotonicity: dto.monotonicity,
		dates: dto.dates,
		icSeries: dto.ic_series.map((p) => ({
			tradeDate: p.trade_date,
			ic: p.ic ?? null,
			rollingIr: p.rolling_ir ?? null,
		})),
		monthlyIc: dto.monthly_ic.map((p) => ({
			year: p.year,
			month: p.month,
			days: p.days,
			meanIc: p.mean_ic,
			benchmarkCode: p.benchmark_code ?? null,
			ruleVersion: p.rule_version ?? null,
			regime: p.regime ?? null,
			regimeReason: p.regime_reason ?? null,
			benchmarkReturn: p.benchmark_return ?? null,
			benchmarkMaxDrawdown: p.benchmark_max_drawdown ?? null,
			q4Return: p.q4_return ?? null,
			q5Return: p.q5_return ?? null,
		})),
		annualIcMatrix: (dto.annual_ic_matrix ?? []).map((row) => ({
			year: row.year,
			meanIc: row.mean_ic,
			icIr: row.ic_ir,
			hitRate: row.hit_rate,
			days: row.days,
		})),
		famaMacbeth: dto.fama_macbeth
			? {
					meanSlope: dto.fama_macbeth.mean_slope,
					nwTStat: dto.fama_macbeth.nw_t_stat,
					pValue: dto.fama_macbeth.p_value,
					periods: dto.fama_macbeth.periods,
					nwLags: dto.fama_macbeth.nw_lags,
					rSquaredAvg: dto.fama_macbeth.r_squared_avg,
				}
			: null,
		quantiles: dto.quantiles.map((q) => ({
			quantile: q.quantile,
			annualReturn: q.annual_return,
			meanPeriodReturn: q.mean_period_return,
			avgCount: q.avg_count,
		})),
		quantileNav: dto.quantile_nav,
		longOnlyExcessNav: dto.long_only_excess_nav,
		longOnlyNetExcessNav: dto.long_only_net_excess_nav,
		horizonDecay: dto.horizon_decay.map((h) => ({
			horizon: h.horizon,
			meanIc: h.mean_ic,
			icIr: h.ic_ir,
			longOnlyExcessAnnual: h.long_only_excess_annual,
		})),
		holdingPeriod: dto.holding_period,
		decayHorizons: dto.decay_horizons,
		rankAutocorrelation: dto.rank_autocorrelation.map((r) => ({
			lag: r.lag,
			autocorr: r.autocorr,
		})),
		regimeIc: dto.regime_ic.map((r) => ({
			regime: r.regime,
			meanIc: r.mean_ic,
			icIr: r.ic_ir,
			longOnlyExcessAnnual: r.long_only_excess_annual,
			days: r.days,
		})),
		regimeDimension: dto.regime_dimension ?? null,
		regimeSource: dto.regime_source ?? "return_20d_fallback",
		regimeFallbackReason: dto.regime_fallback_reason ?? null,
		topHoldings: dto.top_holdings.map((h) => ({
			instrumentId: h.instrument_id,
			tsCode: h.ticker,
			name: h.name,
			industry: h.industry,
			factorValue: h.factor_value,
			close: h.close ?? null,
			circMv: h.circ_mv ?? null,
			pctChange: h.change_rate ?? null,
		})),
		bottomHoldings: dto.bottom_holdings.map((h) => ({
			instrumentId: h.instrument_id,
			tsCode: h.ticker,
			name: h.name,
			industry: h.industry,
			factorValue: h.factor_value,
			close: h.close ?? null,
			circMv: h.circ_mv ?? null,
			pctChange: h.change_rate ?? null,
		})),
		industryDeviations: dto.industry_deviations.map((d) => ({
			label: d.label,
			topWeight: d.top_weight,
			universeWeight: d.universe_weight,
			deviation: d.deviation,
		})),
		mcapDeviations: dto.mcap_deviations.map((d) => ({
			label: d.label,
			topWeight: d.top_weight,
			universeWeight: d.universe_weight,
			deviation: d.deviation,
		})),
	};
}

export async function computeFactorCorrelationMatrix(
	input: {
		readonly factors: readonly { readonly name: string; readonly expression: string }[];
		readonly startDate: string;
		readonly endDate: string;
		readonly asOfDate?: string | null;
		readonly assetClass: AssetClassParam;
		readonly instrumentIds?: readonly number[] | null;
		readonly mask?: FactorMaskConfig;
		readonly preprocess?: FactorPreprocessConfig;
	},
	signal?: AbortSignal,
): Promise<FactorCorrelationResult> {
	const dto = await apiClient.post("/api/v1/research/factors/correlation-matrix", {
		body: {
			factors: input.factors.map((f) => ({ name: f.name, expression: f.expression })),
			start_date: input.startDate,
			end_date: input.endDate,
			asset_class: input.assetClass,
			...(input.asOfDate ? { as_of_date: input.asOfDate } : {}),
			...(input.instrumentIds && input.instrumentIds.length > 0 ? { instrument_ids: [...input.instrumentIds] } : {}),
			...(input.mask ? { mask: toMaskBody(input.mask) } : {}),
			...(input.preprocess ? { preprocess: toPreprocessBody(input.preprocess) } : {}),
		},
		timeoutMs: LONG_API_TIMEOUT_MS,
		...(signal ? { signal } : {}),
	});
	return {
		factorNames: dto.factor_names,
		matrix: dto.matrix,
		nDates: dto.n_dates,
	};
}

export async function combineFactors(
	input: {
		readonly factors: readonly { readonly name: string; readonly expression: string }[];
		readonly startDate: string;
		readonly endDate: string;
		readonly asOfDate?: string | null;
		readonly method: CombineMethodParam;
		readonly assetClass: AssetClassParam;
		readonly holdingPeriod: number;
		readonly nQuantiles?: number;
		readonly instrumentIds?: readonly number[] | null;
		readonly mask?: FactorMaskConfig;
		readonly preprocess?: FactorPreprocessConfig;
		readonly ridgeAlphas?: readonly number[];
		readonly ridgeTrainWindow?: number;
		readonly ridgeRebalanceStep?: number;
	},
	signal?: AbortSignal,
): Promise<FactorCombineResult> {
	const dto = await apiClient.post("/api/v1/research/factors/combine", {
		body: {
			factors: input.factors.map((f) => ({ name: f.name, expression: f.expression })),
			start_date: input.startDate,
			end_date: input.endDate,
			method: input.method,
			asset_class: input.assetClass,
			holding_period: input.holdingPeriod,
			n_quantiles: input.nQuantiles ?? 5,
			ridge_alphas: input.ridgeAlphas ? [...input.ridgeAlphas] : [0.1, 1.0, 10.0, 100.0],
			ridge_rebalance_step: input.ridgeRebalanceStep ?? 20,
			ridge_train_window: input.ridgeTrainWindow ?? 60,
			...(input.asOfDate ? { as_of_date: input.asOfDate } : {}),
			...(input.instrumentIds && input.instrumentIds.length > 0 ? { instrument_ids: [...input.instrumentIds] } : {}),
			...(input.mask ? { mask: toMaskBody(input.mask) } : {}),
			...(input.preprocess ? { preprocess: toPreprocessBody(input.preprocess) } : {}),
		},
		timeoutMs: LONG_API_TIMEOUT_MS,
		...(signal ? { signal } : {}),
	});
	return {
		method: dto.method,
		weights: dto.weights,
		compositeIc: dto.composite_ic,
		compositeIr: dto.composite_ir,
		compositeLongOnlyExcess: dto.composite_long_only_excess,
		nDates: dto.n_dates,
		dropOne: dto.drop_one.map((item) => ({
			factorName: item.factor_name,
			weight: item.weight,
			fullIc: item.full_ic,
			withoutIc: item.without_ic,
			deltaIc: item.delta_ic,
			fullIr: item.full_ir,
			withoutIr: item.without_ir,
			deltaIr: item.delta_ir,
			fullLongOnlyExcess: item.full_long_only_excess,
			withoutLongOnlyExcess: item.without_long_only_excess,
			deltaLongOnlyExcess: item.delta_long_only_excess,
		})),
		rollingWeights: (dto.rolling_weights ?? []).map((fold) => ({
			effectiveDate: fold.effective_date,
			trainStartDate: fold.train_start_date,
			trainEndDate: fold.train_end_date,
			alpha: fold.alpha,
			weights: fold.weights,
		})),
		block2Draft: {
			combineMethod: dto.block2_draft.combine_method,
			assetClass: dto.block2_draft.asset_class,
			factors: dto.block2_draft.factors.map((f) => ({
				name: f.name,
				expression: f.expression,
				weight: f.weight,
			})),
			holdingPeriod: dto.block2_draft.holding_period,
			compositeExpression: dto.block2_draft.composite_expression,
		},
	};
}

export type CustomFactorLibraryItem = components["schemas"]["CustomFactorLibraryItemResponse"];
export type CustomFactorUpsertInput = components["schemas"]["CustomFactorUpsertRequest"];
export type ExternalAlphaSignalItem = components["schemas"]["ExternalAlphaSignalResponse"];
export type ExternalAlphaSignalRegisterInput = components["schemas"]["ExternalAlphaSignalRegisterRequest"];

export async function fetchCustomFactors(
	assetClass?: AssetClassParam,
	signal?: AbortSignal,
): Promise<readonly CustomFactorLibraryItem[]> {
	return apiClient.get("/api/v1/research/custom-factors", {
		...(assetClass ? { params: { query: { asset_class: assetClass } } } : {}),
		...(signal ? { signal } : {}),
	});
}

export async function upsertCustomFactor(
	body: CustomFactorUpsertInput,
	signal?: AbortSignal,
): Promise<CustomFactorLibraryItem> {
	return apiClient.post("/api/v1/research/custom-factors", {
		body,
		...(signal ? { signal } : {}),
	});
}

export async function deleteCustomFactor(factorId: string, signal?: AbortSignal): Promise<{ deleted: boolean }> {
	return apiClient.delete("/api/v1/research/custom-factors/{factor_id}", {
		params: { path: { factor_id: factorId } },
		...(signal ? { signal } : {}),
	});
}

export async function fetchExternalSignals(signal?: AbortSignal): Promise<readonly ExternalAlphaSignalItem[]> {
	return apiClient.get("/api/v1/research/external-signals", {
		...(signal ? { signal } : {}),
	});
}

export async function registerExternalSignal(
	body: ExternalAlphaSignalRegisterInput,
	signal?: AbortSignal,
): Promise<ExternalAlphaSignalItem> {
	return apiClient.post("/api/v1/research/external-signals", {
		body,
		...(signal ? { signal } : {}),
	});
}

export async function deleteExternalSignal(signalName: string, signal?: AbortSignal): Promise<{ deleted: boolean }> {
	return apiClient.delete("/api/v1/research/external-signals/{signal_name}", {
		params: { path: { signal_name: signalName } },
		...(signal ? { signal } : {}),
	});
}
