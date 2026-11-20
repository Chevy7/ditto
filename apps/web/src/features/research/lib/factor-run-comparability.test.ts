import type { FactorEvaluationRunSummary } from "../api/factor-evaluation-runs";
import { partitionRunsByComparability, RUN_CALIBER_AXES, runCaliberFacts } from "./factor-run-comparability";

function run(overrides: Partial<FactorEvaluationRunSummary> = {}): FactorEvaluationRunSummary {
	return {
		runId: `factor-evaluation:sha256:${overrides.runId ?? "a".repeat(64)}`,
		factorId: "fx-momentum-20",
		factorVersion: 1,
		inputIdentity: {
			dataVersionId: "1".repeat(64),
			factorRunId: "factor-run",
			factorManifestHash: "2".repeat(64),
			dataLimitations: ["historical reconstruction"],
		},
		periodStart: "2026-01-05",
		periodEnd: "2026-02-13",
		holdingPeriod: 5,
		nQuantiles: 5,
		rollingIrWindow: 20,
		assetClass: "etf",
		adj: "none",
		datasetId: "dataset-fx",
		catalogSnapshotId: "snap-fx",
		universe: "etf-fixture",
		costBps: 0,
		labelDefinition: "factor-evaluation.label.available_cross_section.close_to_close.v3",
		nDates: 30,
		createdAt: "2026-11-12T09:30:00Z",
		sample: {
			asset_class: "etf",
			scope_key: "equities",
			source: "test",
			source_observations: ["test-source"],
			knowledge_cutoff: "2027-01-01T00:00:00Z",
			sample_hash: "e".repeat(64),
			instrument_count: 2,
			candidate_count: 60,
			valid_value_count: 59,
			labeled_count: 49,
			null_value_count: 0,
			nonfinite_value_count: 1,
			unaligned_count: 2,
		},
		...overrides,
	};
}

describe("factor run comparability", () => {
	it("exposes the ticket 750 caliber axes", () => {
		expect(RUN_CALIBER_AXES).toEqual([
			"dataVersion",
			"assetPool",
			"timeSample",
			"returnDefinition",
			"labelVersion",
			"knowledgeCutoff",
		]);
	});

	it("keeps five-axis identical runs as members anchored on selection order", () => {
		const first = run();
		const second = run({ runId: "b".repeat(64), universe: "人工备注", costBps: 100 });
		const partition = partitionRunsByComparability([first, second]);
		expect(partition.anchorRunId).toBe(first.runId);
		expect(partition.members).toEqual([first.runId, second.runId]);
		expect(partition.excluded).toEqual([]);
	});

	it("splits runs differing on return definition and pool with per-axis reasons", () => {
		const anchor = run();
		const otherHolding = run({ runId: "b".repeat(64), holdingPeriod: 10 });
		const otherUniverse = run({ runId: "c".repeat(64), sample: { ...anchor.sample!, sample_hash: "f".repeat(64) } });
		const partition = partitionRunsByComparability([anchor, otherHolding, otherUniverse]);
		expect(partition.members).toEqual([anchor.runId]);
		expect(partition.excluded).toHaveLength(2);
		const holdingExcluded = partition.excluded[0]!;
		expect(holdingExcluded.runId).toBe(otherHolding.runId);
		expect(holdingExcluded.reasons[0]).toContain("收益定义");
		expect(partition.excluded[1]?.reasons[0]).toContain("池");
	});

	it("treats different evaluation windows as incompatible time samples", () => {
		const anchor = run();
		const later = run({ runId: "b".repeat(64), periodStart: "2026-03-02", periodEnd: "2026-04-10" });
		const partition = partitionRunsByComparability([anchor, later]);
		expect(partition.members).toEqual([anchor.runId]);
		expect(partition.excluded[0]?.reasons[0]).toContain("时间样本");
	});

	it("returns an honest empty partition without an anchor", () => {
		const partition = partitionRunsByComparability([]);
		expect(partition.anchorRunId).toBeNull();
		expect(partition.members).toEqual([]);
		expect(partition.facts).toEqual([]);
	});

	it("carries the label version axis explicitly from the saved identity", () => {
		const facts = runCaliberFacts(run());
		expect(facts.values.labelVersion).toBe("factor-evaluation.label.available_cross_section.close_to_close.v3");
		expect(facts.values.assetPool).toBe(`etf · equities · ${"e".repeat(64)}`);
		expect(facts.values.knowledgeCutoff).toBe("2027-01-01T00:00:00Z");
	});
});

it("keeps different canonical versions out of the same comparison", () => {
	const first = run();
	const changed = run({
		runId: "b".repeat(64),
		inputIdentity: { ...first.inputIdentity, dataVersionId: "2".repeat(64) },
	});
	const partition = partitionRunsByComparability([first, changed]);
	expect(partition.members).toEqual([first.runId]);
	expect(partition.excluded[0]?.reasons[0]).toContain("规范数据版本不同");
});

it("excludes legacy evidence even when old self-reported labels match", () => {
	const legacy = run({ sample: null });
	const verified = run({ runId: "b".repeat(64) });
	const partition = partitionRunsByComparability([legacy, verified]);
	expect(partition.members).toEqual([verified.runId]);
	expect(partition.excluded[0]?.reasons).toEqual(["历史记录缺少可核对的样本及信息截止"]);
});
