import type { components } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";
import { isValidDataVersionId } from "@/lib/data-version";

type RunSummaryDTO = components["schemas"]["FactorEvaluationRunSummaryResponse"];
type RunDetailDTO = components["schemas"]["FactorEvaluationRunDetailResponse"];

export type FactorEvaluationSample = {
	readonly scopeKey: string;
	readonly source: string;
	readonly sourceObservations: readonly string[];
	readonly knowledgeCutoff: string;
	readonly sampleHash: string;
	readonly instrumentCount: number;
	readonly candidateCount: number;
	readonly validValueCount: number;
	readonly labeledCount: number;
	readonly nullValueCount: number;
	readonly nonfiniteValueCount: number;
	readonly unalignedCount: number;
	readonly eligibleCount?: number | null;
	readonly missingRowCount?: number | null;
	readonly immatureLabelCount?: number | null;
	readonly unpricedLabelCount?: number | null;
};

type EvaluationValues = ReadonlyArray<number | null>;
export type FactorEvaluationSeries = {
	readonly nQuantiles: number;
	readonly rollingIrWindow: number;
	readonly dates: readonly string[];
	readonly ic: EvaluationValues;
	readonly rollingIr: EvaluationValues;
	readonly quantileNav: ReadonlyArray<{ readonly quantile: number; readonly nav: EvaluationValues }>;
	readonly lsNav: EvaluationValues;
	readonly monthlyIc: ReadonlyArray<{
		readonly year: number;
		readonly month: number;
		readonly meanIc: number | null;
		readonly days: number;
	}>;
	readonly grossForwardReturns: {
		readonly labelEndDates: readonly string[];
		readonly quantiles: ReadonlyArray<{
			readonly quantile: number;
			readonly returns: EvaluationValues;
			readonly sampleCounts?: readonly number[] | null;
			/** Members assigned on the decision date; absent on reports saved before that grouping. */
			readonly expectedCounts?: readonly number[] | null;
		}>;
		readonly spread: EvaluationValues;
		readonly instruments: readonly string[];
		readonly labelExclusions?: ReadonlyArray<{
			readonly tradeDate: string;
			readonly exitDate: string | null;
			readonly reason: string;
			readonly instrumentIds: readonly number[];
		}> | null;
	} | null;
};

export type FactorEvaluationRunDetail = FactorEvaluationRunSummary & {
	readonly dailyCoverage?: ReadonlyArray<{
		readonly tradeDate: string;
		readonly eligibleCount: number;
		readonly candidateCount: number;
		readonly validValueCount: number;
		readonly labeledCount: number;
		readonly immatureLabelCount: number;
		readonly unpricedLabelCount: number;
		readonly nontradableLabelCount: number;
	}> | null;
	readonly icSummary: {
		readonly mean: number | null;
		readonly std: number | null;
		readonly icir: number | null;
		readonly tStat: number | null;
		readonly pValue: number | null;
		readonly winRate: number | null;
		readonly validDays?: number | null;
	};
	readonly series: FactorEvaluationSeries;
};

type CreateRunBody = components["schemas"]["CreateFactorEvaluationRunBody"];

export type FactorEvaluationInput = {
	readonly dataVersionId: string;
	readonly factorRunId: string;
	readonly factorManifestHash: string;
	readonly dataLimitations: readonly string[];
};

export type FactorEvaluationRunSummary = {
	readonly inputIdentity: FactorEvaluationInput;
	readonly runId: string;
	readonly factorId: string;
	readonly factorVersion: number;
	readonly periodStart: string;
	readonly periodEnd: string;
	readonly holdingPeriod: number;
	readonly nQuantiles: number;
	readonly rollingIrWindow: number;
	readonly assetClass: "stock" | "etf";
	readonly adj: "none" | "qfq" | "hfq";
	readonly datasetId: string;
	readonly catalogSnapshotId: string;
	readonly universe: string;
	readonly costBps: number;
	readonly labelDefinition: string;
	readonly correctsRunId?: string | null;
	readonly nDates: number;
	readonly createdAt: string;
	readonly sample?: FactorEvaluationSample | null;
	readonly unavailableReason?: string | null;
};

export type FactorEvaluationRunCreateRequest = {
	readonly version?: number;
	readonly correctsRunId?: string;
	readonly startDate?: string;
	readonly endDate?: string;
	readonly holdingPeriod?: number;
	readonly nQuantiles?: number;
	readonly rollingIrWindow?: number;
	readonly assetClass?: "stock" | "etf";
	readonly adj?: "none" | "qfq" | "hfq";
	readonly datasetId?: string;
	readonly catalogSnapshotId?: string;
	readonly universe?: string;
	readonly costBps?: number;
};

function toInput(value: components["schemas"]["FactorEvaluationInputResponse"]): FactorEvaluationInput {
	if (
		!value ||
		!isValidDataVersionId(value.data_version_id) ||
		!/^[a-f0-9]{64}$/u.test(value.factor_manifest_hash) ||
		typeof value.factor_run_id !== "string" ||
		!value.factor_run_id.trim() ||
		!Array.isArray(value.data_limitations) ||
		value.data_limitations.some((item) => typeof item !== "string" || !item.trim())
	) {
		throw new Error("评价输入身份或数据限制无效");
	}
	return {
		dataVersionId: value.data_version_id,
		factorRunId: value.factor_run_id,
		factorManifestHash: value.factor_manifest_hash,
		dataLimitations: [...value.data_limitations],
	};
}

function toSample(value: RunSummaryDTO): FactorEvaluationSample | null {
	const sample = value.sample;
	if (!sample) return null;
	if (
		sample.asset_class !== value.asset_class ||
		!/^[a-f0-9]{64}$/u.test(sample.sample_hash) ||
		!sample.scope_key ||
		!Number.isFinite(Date.parse(sample.knowledge_cutoff)) ||
		!Array.isArray(sample.source_observations) ||
		sample.source_observations.length === 0
	) {
		throw new Error("评价样本证据无效");
	}
	return {
		scopeKey: sample.scope_key,
		source: sample.source,
		sourceObservations: sample.source_observations,
		knowledgeCutoff: sample.knowledge_cutoff,
		sampleHash: sample.sample_hash,
		instrumentCount: sample.instrument_count,
		candidateCount: sample.candidate_count,
		validValueCount: sample.valid_value_count,
		labeledCount: sample.labeled_count,
		nullValueCount: sample.null_value_count,
		nonfiniteValueCount: sample.nonfinite_value_count,
		unalignedCount: sample.unaligned_count,
		eligibleCount: sample.eligible_count ?? null,
		missingRowCount: sample.missing_row_count ?? null,
		immatureLabelCount: sample.immature_label_count ?? null,
		unpricedLabelCount: sample.unpriced_label_count ?? null,
	};
}

function toSummary(value: RunSummaryDTO): FactorEvaluationRunSummary {
	return {
		runId: value.run_id,
		inputIdentity: toInput(value.input_identity),
		factorId: value.factor_id,
		factorVersion: value.factor_version,
		periodStart: value.period_start,
		periodEnd: value.period_end,
		holdingPeriod: value.holding_period,
		nQuantiles: value.n_quantiles,
		rollingIrWindow: value.rolling_ir_window,
		assetClass: value.asset_class,
		adj: value.adj,
		datasetId: value.dataset_id,
		catalogSnapshotId: value.catalog_snapshot_id,
		universe: value.universe,
		costBps: value.cost_bps,
		labelDefinition: value.label_definition,
		correctsRunId: value.corrects_run_id ?? null,
		nDates: value.n_dates,
		createdAt: value.created_at,
		sample: toSample(value),
		unavailableReason: value.unavailable_reason ?? null,
	};
}

/**
 * 显式生成一次因子评价运行：真实评估 + 完整序列工件落盘。
 * 同一 Idempotency-Key + 同一请求 → 同一 run（内容寻址收敛）。
 */
export async function createFactorEvaluationRun(
	factorId: string,
	request: FactorEvaluationRunCreateRequest,
	idempotencyKey: string,
): Promise<FactorEvaluationRunSummary> {
	const body: CreateRunBody = {
		...(request.version !== undefined ? { version: request.version } : {}),
		...(request.correctsRunId ? { corrects_run_id: request.correctsRunId } : {}),
		...(request.startDate !== undefined ? { start_date: request.startDate } : {}),
		...(request.endDate !== undefined ? { end_date: request.endDate } : {}),
		holding_period: request.holdingPeriod ?? 5,
		n_quantiles: request.nQuantiles ?? 5,
		rolling_ir_window: request.rollingIrWindow ?? 20,
		asset_class: request.assetClass ?? "etf",
		adj: request.adj ?? "hfq",
		...(request.datasetId ? { dataset_id: request.datasetId } : {}),
		...(request.catalogSnapshotId ? { catalog_snapshot_id: request.catalogSnapshotId } : {}),
		...(request.universe ? { universe: request.universe } : {}),
		cost_bps: request.costBps ?? 0,
	};
	const result = await apiClient.post("/api/v1/research/factors/{factor_id}/evaluation-runs", {
		body,
		params: {
			path: { factor_id: factorId },
			header: { "Idempotency-Key": idempotencyKey },
		},
	});
	if (!result.run_id.startsWith("factor-evaluation:sha256:")) {
		throw new Error("评价运行响应身份无效");
	}
	return toSummary(result);
}

/** 列出已保存评价运行（只读，不触发计算）；空列表 = 无工件的诚实空态。 */
export async function fetchFactorEvaluationRuns(
	factorId: string,
	limit = 20,
): Promise<{ items: FactorEvaluationRunSummary[]; total: number | null }> {
	const result = await apiClient.getPayload("/api/v1/research/factors/{factor_id}/evaluation-runs", {
		params: { path: { factor_id: factorId }, query: { limit } },
	});
	return {
		items: result.data.map((item: RunSummaryDTO) => toSummary(item)),
		total: result.pagination?.total ?? null,
	};
}

/** 读取单个已保存运行的序列与汇总（按存储原样，不重算）。 */
export async function fetchFactorEvaluationRun(factorId: string, runId: string): Promise<FactorEvaluationRunDetail> {
	const result = await apiClient.get("/api/v1/research/factors/{factor_id}/evaluation-runs/{run_id}", {
		params: { path: { factor_id: factorId, run_id: runId } },
	});
	if (result.run_id !== runId || result.factor_id !== factorId || result.series.factor_id !== factorId) {
		throw new Error("评价运行响应身份不匹配");
	}
	const input = toInput(result.input_identity);
	const seriesInput = toInput(result.series.input_identity);
	if (JSON.stringify(input) !== JSON.stringify(seriesInput)) throw new Error("评价序列输入身份不匹配");
	return toFactorEvaluationRunDetail(result);
}

export function toFactorEvaluationRunDetail(value: RunDetailDTO): FactorEvaluationRunDetail {
	const summary = toSummary(value);
	const { series } = value;
	const gross = series.gross_forward_returns;
	if (Boolean(gross) !== Boolean(summary.sample) || (gross && gross.label_end_dates.length !== series.dates.length)) {
		throw new Error("评价序列标签证据无效");
	}
	const statistics = value.ic_statistics === undefined ? value.ic_summary : value.ic_statistics;
	const validDays = value.ic_summary.valid_days ?? series.ic.filter(Number.isFinite).length;
	const descriptive = validDays > 0 ? value.ic_summary : null;
	const inference = validDays > 2 ? statistics : null;
	return {
		...summary,
		dailyCoverage:
			value.daily_coverage?.map((day) => ({
				tradeDate: day.trade_date,
				eligibleCount: day.eligible_count,
				candidateCount: day.candidate_count,
				validValueCount: day.valid_value_count,
				labeledCount: day.labeled_count,
				immatureLabelCount: day.immature_label_count,
				unpricedLabelCount: day.unpriced_label_count,
				nontradableLabelCount: day.nontradable_label_count,
			})) ?? null,
		icSummary: {
			mean: descriptive?.mean ?? null,
			std: descriptive?.std ?? null,
			icir: descriptive?.icir ?? null,
			tStat: inference?.t_stat ?? null,
			pValue: inference?.p_value ?? null,
			winRate: descriptive?.win_rate ?? null,
			validDays,
		},
		series: {
			nQuantiles: series.n_quantiles,
			rollingIrWindow: series.rolling_ir_window,
			dates: series.dates,
			ic: series.ic,
			rollingIr: series.rolling_ir,
			quantileNav: series.quantile_nav,
			lsNav: series.ls_nav,
			monthlyIc: series.monthly_ic.map(({ year, month, mean_ic, days }) => ({ year, month, meanIc: mean_ic, days })),
			grossForwardReturns: gross
				? {
						labelEndDates: gross.label_end_dates,
						quantiles: gross.quantiles.map(({ quantile, returns, sample_counts, expected_counts }) => ({
							quantile,
							returns,
							sampleCounts: sample_counts ?? null,
							expectedCounts: expected_counts ?? null,
						})),
						spread: gross.spread,
						instruments: gross.instruments,
						labelExclusions:
							gross.label_exclusions?.map(({ trade_date, exit_date, reason, instrument_ids }) => ({
								tradeDate: trade_date,
								exitDate: exit_date,
								reason,
								instrumentIds: instrument_ids,
							})) ?? null,
					}
				: null,
		},
	};
}
