import type { FactorEvaluationRunSummary } from "../api/factor-evaluation-runs";

/**
 * 因子评价运行比较前的口径核对（票 750，移植回测比较的 #747 模式）。
 *
 * 全部事实直接来自各已保存 run 的既读 summary——不另发请求、不在前端重算
 * 金融规则：
 * - 池 = asset_class + universe；
 * - 时间样本 = 评估窗口（period_start → period_end）；
 * - 收益定义 = 持有期 + 分位数 + 复权；
 * - 标签版本 = label_definition（前向收益语义的版本化标识）；
 * - 成本口径 = cost_bps。
 *
 * 合并规则：六轴「同值」的 run 才并入同一比较（IC 叠加 + 汇总表）；
 * 任一轴不同即不兼容，分开解释逐轴原因。不合成跨窗口指标、不制造排名。
 */

export const RUN_CALIBER_AXES = [
	"dataVersion",
	"assetPool",
	"timeSample",
	"returnDefinition",
	"labelVersion",
	"costPolicy",
] as const;

export type RunCaliberAxis = (typeof RUN_CALIBER_AXES)[number];

export const RUN_CALIBER_AXIS_LABELS: Readonly<Record<RunCaliberAxis, string>> = {
	dataVersion: "规范数据版本",
	assetPool: "池（资产类/universe）",
	timeSample: "时间样本",
	returnDefinition: "收益定义（持有期/分位/复权）",
	labelVersion: "标签版本",
	costPolicy: "成本口径",
};

export type RunCaliberFacts = {
	readonly runId: string;
	/** 轴值统一为可展示字符串；保存时已强制非空（后端身份门禁）。 */
	readonly values: Readonly<Record<RunCaliberAxis, string>>;
};

export function runCaliberFacts(run: FactorEvaluationRunSummary): RunCaliberFacts {
	return {
		runId: run.runId,
		values: {
			dataVersion: run.inputIdentity.dataVersionId,
			assetPool: `${run.assetClass} · ${run.universe}`,
			timeSample: `${run.periodStart} → ${run.periodEnd}`,
			returnDefinition: `持有${run.holdingPeriod}日 · ${run.nQuantiles}分位 · ${run.adj}`,
			labelVersion: run.labelDefinition,
			costPolicy: `${run.costBps} bps`,
		},
	};
}

export type RunComparabilityExcluded = {
	readonly runId: string;
	readonly reasons: readonly string[];
};

export type RunComparabilityPartition = {
	/** 锚点：选择顺序中的首个 run。 */
	readonly anchorRunId: string | null;
	/** 与锚点六轴同值、并入同一比较的 run id（含锚点）。 */
	readonly members: readonly string[];
	/** 不并入比较的 run 及逐轴原因。 */
	readonly excluded: readonly RunComparabilityExcluded[];
	/** 逐 run 口径事实（表格展示与导出同源）。 */
	readonly facts: readonly RunCaliberFacts[];
};

export function partitionRunsByComparability(runs: readonly FactorEvaluationRunSummary[]): RunComparabilityPartition {
	const facts = runs.map((run) => runCaliberFacts(run));
	const members: string[] = [];
	const excluded: RunComparabilityExcluded[] = [];

	if (facts.length === 0) {
		return { anchorRunId: null, members, excluded, facts };
	}
	const anchor = facts[0]!;
	members.push(anchor.runId);
	for (const fact of facts.slice(1)) {
		const reasons: string[] = [];
		for (const axis of RUN_CALIBER_AXES) {
			const anchorValue = anchor.values[axis];
			const value = fact.values[axis];
			if (anchorValue === value) continue;
			reasons.push(`${RUN_CALIBER_AXIS_LABELS[axis]}不同：${anchorValue ?? "未记录"} ≠ ${value ?? "未记录"}`);
		}
		if (reasons.length > 0) {
			excluded.push({ runId: fact.runId, reasons });
		} else {
			members.push(fact.runId);
		}
	}

	return { anchorRunId: anchor.runId, members, excluded, facts };
}
