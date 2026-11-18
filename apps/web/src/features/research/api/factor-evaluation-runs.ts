import type { components } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";

type RunSummaryDTO = components["schemas"]["FactorEvaluationRunSummaryResponse"];
export type FactorEvaluationRunDetail = components["schemas"]["FactorEvaluationRunDetailResponse"];
export type FactorEvaluationSeries = FactorEvaluationRunDetail["series"];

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
	readonly nDates: number;
	readonly createdAt: string;
};

export type FactorEvaluationRunCreateRequest = {
	readonly version?: number;
	readonly startDate?: string;
	readonly endDate?: string;
	readonly holdingPeriod?: number;
	readonly nQuantiles?: number;
	readonly rollingIrWindow?: number;
	readonly assetClass?: "stock" | "etf";
	readonly adj?: "none" | "qfq" | "hfq";
	readonly datasetId: string;
	readonly catalogSnapshotId: string;
	readonly universe: string;
	readonly costBps?: number;
};

function toInput(value: components["schemas"]["FactorEvaluationInputResponse"]): FactorEvaluationInput {
	if (
		!value ||
		!/^[a-f0-9]{64}$/u.test(value.data_version_id) ||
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
		nDates: value.n_dates,
		createdAt: value.created_at,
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
		...(request.startDate !== undefined ? { start_date: request.startDate } : {}),
		...(request.endDate !== undefined ? { end_date: request.endDate } : {}),
		holding_period: request.holdingPeriod ?? 5,
		n_quantiles: request.nQuantiles ?? 5,
		rolling_ir_window: request.rollingIrWindow ?? 20,
		asset_class: request.assetClass ?? "etf",
		adj: request.adj ?? "none",
		dataset_id: request.datasetId,
		catalog_snapshot_id: request.catalogSnapshotId,
		universe: request.universe,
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
export async function fetchFactorEvaluationRuns(factorId: string, limit = 20): Promise<FactorEvaluationRunSummary[]> {
	const result = await apiClient.get("/api/v1/research/factors/{factor_id}/evaluation-runs", {
		params: { path: { factor_id: factorId }, query: { limit } },
	});
	return result.map((item: RunSummaryDTO) => toSummary(item));
}

/** 读取单个已保存运行的序列与汇总（按存储原样，不重算）。 */
export async function fetchFactorEvaluationRun(factorId: string, runId: string): Promise<FactorEvaluationRunDetail> {
	const result = await apiClient.get("/api/v1/research/factors/{factor_id}/evaluation-runs/{run_id}", {
		params: { path: { factor_id: factorId, run_id: runId } },
	});
	if (result.run_id !== runId) throw new Error("评价运行响应身份不匹配");
	const input = toInput(result.input_identity);
	const seriesInput = toInput(result.series.input_identity);
	if (JSON.stringify(input) !== JSON.stringify(seriesInput)) throw new Error("评价序列输入身份不匹配");
	return result;
}
