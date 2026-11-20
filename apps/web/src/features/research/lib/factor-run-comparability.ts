import type { FactorEvaluationRunSummary } from "../api/factor-evaluation-runs";

export const RUN_CALIBER_AXES = [
	"dataVersion",
	"assetPool",
	"timeSample",
	"returnDefinition",
	"labelVersion",
	"knowledgeCutoff",
] as const;

export type RunCaliberAxis = (typeof RUN_CALIBER_AXES)[number];

export const RUN_CALIBER_AXIS_LABELS: Readonly<Record<RunCaliberAxis, string>> = {
	dataVersion: "规范数据版本",
	assetPool: "实际证券池",
	timeSample: "时间样本",
	returnDefinition: "收益定义（持有期/分位/复权）",
	labelVersion: "标签版本",
	knowledgeCutoff: "信息截止",
};

export type RunCaliberFacts = {
	readonly runId: string;
	readonly verified: boolean;
	readonly values: Readonly<Record<RunCaliberAxis, string>>;
};

export function runCaliberFacts(run: FactorEvaluationRunSummary): RunCaliberFacts {
	return {
		runId: run.runId,
		verified: Boolean(run.sample),
		values: {
			dataVersion: run.inputIdentity.dataVersionId,
			assetPool: run.sample
				? `${run.assetClass} · ${run.sample.scope_key} · ${run.sample.sample_hash}`
				: "未知（历史人工标签）",
			timeSample: `${run.periodStart} → ${run.periodEnd}`,
			returnDefinition: `${run.sample ? "收盘到收盘毛收益 · " : ""}持有${run.holdingPeriod}日 · ${run.nQuantiles}分位 · ${run.adj}`,
			labelVersion: run.labelDefinition,
			knowledgeCutoff: run.sample?.knowledge_cutoff ?? "未知",
		},
	};
}

export type RunComparabilityExcluded = {
	readonly runId: string;
	readonly reasons: readonly string[];
};

export type RunComparabilityPartition = {
	/** 选择顺序中首个具有可核对样本证据的运行。 */
	readonly anchorRunId: string | null;
	/** 与锚点具有相同样本及收益口径的运行。 */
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

	const anchor = facts.find((fact) => fact.verified);
	for (const fact of facts) {
		if (!fact.verified || !anchor) {
			excluded.push({ runId: fact.runId, reasons: ["历史记录缺少可核对的样本及信息截止"] });
			continue;
		}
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

	return { anchorRunId: anchor?.runId ?? null, members, excluded, facts };
}
