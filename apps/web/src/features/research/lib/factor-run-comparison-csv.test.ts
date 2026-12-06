import type { components } from "@/api/generated/schema";
import {
	type FactorEvaluationRunDetail,
	type FactorEvaluationRunSummary,
	toFactorEvaluationRunDetail,
} from "../api/factor-evaluation-runs";
import { partitionRunsByComparability } from "./factor-run-comparability";
import { factorRunMetricsRow, toFactorRunComparisonCsv, toFactorRunSeriesCsv } from "./factor-run-comparison-csv";

type RunDetailDTO = components["schemas"]["FactorEvaluationRunDetailResponse"];

function summary(overrides: Partial<FactorEvaluationRunSummary> = {}): FactorEvaluationRunSummary {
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
			scopeKey: "equities",
			source: "test",
			sourceObservations: ["test-source"],
			knowledgeCutoff: "2027-01-01T00:00:00Z",
			sampleHash: "e".repeat(64),
			instrumentCount: 2,
			candidateCount: 60,
			validValueCount: 59,
			labeledCount: 49,
			nullValueCount: 0,
			nonfiniteValueCount: 1,
			unalignedCount: 2,
		},
		...overrides,
	};
}

function detail(mean: number, seriesDates: number): RunDetailDTO {
	return {
		run_id: "irrelevant",
		factor_id: "fx-momentum-20",
		factor_version: 1,
		input_identity: {
			data_version_id: "1".repeat(64),
			factor_run_id: "factor-run",
			factor_manifest_hash: "2".repeat(64),
			data_limitations: ["historical reconstruction"],
		},
		period_start: "2026-01-05",
		period_end: "2026-02-13",
		holding_period: 5,
		n_quantiles: 5,
		rolling_ir_window: 20,
		asset_class: "etf",
		adj: "none",
		dataset_id: "dataset-fx",
		catalog_snapshot_id: "snap-fx",
		universe: "etf-fixture",
		cost_bps: 0,
		label_definition: "factor-evaluation.label.available_cross_section.close_to_close.v3",
		n_dates: 30,
		created_at: "2026-11-12T09:30:00Z",
		ic_summary: {
			mean,
			std: 0.21,
			icir: 0.24,
			t_stat: 0.34,
			p_value: 0.79,
			win_rate: 0.5,
		},
		series: {
			factor_id: "fx-momentum-20",
			factor_version: 1,
			input_identity: {
				data_version_id: "1".repeat(64),
				factor_run_id: "factor-run",
				factor_manifest_hash: "2".repeat(64),
				data_limitations: ["historical reconstruction"],
			},
			holding_period: 5,
			n_quantiles: 5,
			rolling_ir_window: 20,
			period_start: "2026-01-05",
			period_end: "2026-02-13",
			n_dates: 30,
			dates: Array.from({ length: seriesDates }, (_, index) => `2026-01-${index + 1}`),
			ic: Array.from({ length: seriesDates }, () => 0.1),
			rolling_ir: Array.from({ length: seriesDates }, () => null),
			quantile_nav: [],
			ls_nav: Array.from({ length: seriesDates }, () => 1.0),
			monthly_ic: [],
		},
	};
}

describe("factor run comparison csv", () => {
	it("exports the same strings the metrics table renders", () => {
		const first = summary();
		const second = summary({ runId: "b".repeat(64), holdingPeriod: 10 });
		const details = new Map<FactorEvaluationRunSummary["runId"], RunDetailDTO>([
			[first.runId, detail(0.1, 25)],
			[second.runId, detail(-0.05, 20)],
		]);
		const partition = partitionRunsByComparability([first, second]);
		const rows = [first, second].map((run) =>
			factorRunMetricsRow(
				toFactorEvaluationRunDetail({ ...(details.get(run.runId) as RunDetailDTO), run_id: run.runId }),
			),
		);

		const csv = toFactorRunComparisonCsv(rows, partition);
		const lines = csv.split("\r\n");
		expect(lines[0]).toBe(`# factor_run_comparison=${first.runId},${second.runId}`);
		expect(lines[4]).toContain("run_id,period,holding_period,n_quantiles,ic_mean");
		const firstRow = lines[5]!;
		expect(firstRow).toContain(first.runId);
		expect(firstRow).toContain("0.1000");
		expect(firstRow).toContain("并入比较");
		const secondRow = lines[6]!;
		expect(secondRow).toContain(second.runId);
		expect(secondRow).toContain("-0.0500");
		expect(secondRow).toContain("未并入比较");
		expect(secondRow).toContain("收益定义");
	});

	it("carries identity, caliber conclusion, and honest metric provenance in the footer", () => {
		const first = summary();
		const partition = partitionRunsByComparability([first]);
		const csv = toFactorRunComparisonCsv(
			[factorRunMetricsRow(toFactorEvaluationRunDetail({ ...detail(0.1, 25), run_id: first.runId }))],
			partition,
		);
		const headerLines = csv.split("\r\n").slice(0, 4);
		expect(headerLines[1]).toContain("实际证券池/时间样本/收益定义（持有期/分位/复权）/标签版本/信息截止");
		expect(headerLines[2]).toBe("# label_identity=factor-evaluation.label.available_cross_section.close_to_close.v3");
		expect(headerLines[3]).toContain("保存工件的 ICSummary");
	});
});

it("retains the full source manifest once in a full-window series CSV", () => {
	const count = 3122;
	const dates = Array.from({ length: count }, (_, index) =>
		new Date(Date.UTC(2013, 0, index + 1)).toISOString().slice(0, 10),
	);
	const sourceObservations = Array.from(
		{ length: 7620 },
		(_, index) => `snapshot:tushare:stock_daily:sha256:${String(index).padStart(64, "0")}`,
	);
	const dto = detail(0.1, count);
	const run = toFactorEvaluationRunDetail(dto);
	const sample = summary().sample;
	if (!sample) throw new Error("missing fixture");
	const saved: FactorEvaluationRunDetail = {
		...run,
		sample: { ...sample, sourceObservations },
		series: {
			...run.series,
			dates,
			grossForwardReturns: {
				labelEndDates: dates,
				quantiles: [{ quantile: 1, returns: dates.map((_, index) => index / count) }],
				spread: dates.map(() => null),
				instruments: [],
			},
		},
	};
	const csv = toFactorRunSeriesCsv(saved);
	const [header = "", ...rows] = csv.split("\r\n");
	const columns = header.split(",");
	const sampleColumn = columns.indexOf("sample_hash");
	const typeColumn = columns.indexOf("record_type");
	const sourceColumn = columns.indexOf("source_observation");
	expect(rows).toHaveLength(count + sourceObservations.length);
	expect(rows.slice(0, count).map((row) => row.split(",").slice(0, 5))).toEqual(
		dates.map((date, index) => [date, date, "0.1", "", String(index / count)]),
	);
	expect(rows.slice(count).map((row) => row.split(",")[sourceColumn])).toEqual(sourceObservations);
	expect(rows.every((row) => row.split(",")[sampleColumn] === sample.sampleHash)).toBe(true);
	expect(rows.slice(0, count).every((row) => row.split(",")[typeColumn] === "observation")).toBe(true);
	expect(rows.slice(count).every((row) => row.split(",")[typeColumn] === "source_observation")).toBe(true);
	expect(new Blob([csv]).size).toBeLessThan(4_000_000);
});

it("keeps scarce IC days descriptive and exports measured quantile sample counts", () => {
	const original = toFactorEvaluationRunDetail(detail(0, 2));
	expect(original.icSummary).toMatchObject({ mean: 0, validDays: 2, tStat: null, pValue: null });
	const dates = original.series.dates;
	const sample = summary().sample;
	if (!sample) throw new Error("missing fixture");
	const saved: FactorEvaluationRunDetail = {
		...original,
		sample: { ...sample, eligibleCount: 61, missingRowCount: 1, immatureLabelCount: 10 },
		dailyCoverage: [
			{
				tradeDate: dates[0] ?? "",
				eligibleCount: 4,
				candidateCount: 3,
				validValueCount: 3,
				labeledCount: 2,
				immatureLabelCount: 0,
				unpricedLabelCount: 1,
				nontradableLabelCount: 1,
			},
		],
		icSummary: { ...original.icSummary, mean: null, pValue: null, validDays: 0 },
		series: {
			...original.series,
			ic: dates.map(() => null),
			grossForwardReturns: {
				labelEndDates: ["2026-01-08", "2026-01-09"],
				quantiles: [{ quantile: 1, returns: [0, 0], sampleCounts: [2, 3] }],
				spread: [null, null],
				instruments: ["1", "2", "3"],
				labelExclusions: [
					{ tradeDate: "2026-01-05", exitDate: "2026-01-08", instrumentIds: [113, 114], reason: "exit_suspended" },
				],
			},
		},
	};
	expect(factorRunMetricsRow(saved).icMean).toBe("—");
	expect(factorRunMetricsRow(saved).pValue).toBe("—");
	const [header, row, ...remaining] = toFactorRunSeriesCsv(saved).split("\r\n");
	const columns = header?.split(",") ?? [];
	const values = row?.split(",") ?? [];
	expect(values[columns.indexOf("q_1_sample_count")]).toBe("2");
	expect(values[columns.indexOf("candidate_count")]).toBe("60");
	expect(values[columns.indexOf("eligible_count")]).toBe("61");
	expect(values[columns.indexOf("missing_row_count")]).toBe("1");
	const exclusions = remaining
		.map((line) => line.split(","))
		.filter((fields) => fields[columns.indexOf("record_type")] === "label_exclusion");
	expect(exclusions.map((fields) => fields[columns.indexOf("excluded_instrument_id")])).toEqual(["113", "114"]);
	expect(exclusions.every((fields) => fields[columns.indexOf("label_exclusion_reason")] === "exit_suspended")).toBe(
		true,
	);
	const coverage = remaining
		.map((line) => line.split(","))
		.find((fields) => fields[columns.indexOf("record_type")] === "daily_coverage");
	expect(coverage?.[columns.indexOf("daily_candidate_count")]).toBe("3");
	expect(coverage?.[columns.indexOf("rank_ic_unavailable_reason")]).toBe("insufficient_labeled_samples");
});

it("exports each group's decision-day members next to its priced labels", () => {
	const original = toFactorEvaluationRunDetail(detail(0, 2));
	const sample = summary().sample;
	if (!sample) throw new Error("missing fixture");
	const gross = {
		labelEndDates: ["2026-01-08", "2026-01-09"],
		// Day 1: the low group keeps five assigned members although one lacks a price.
		quantiles: [
			{ quantile: 1, returns: [0, 0.01], sampleCounts: [4, 5], expectedCounts: [5, 5] },
			{ quantile: 2, returns: [0.02, 0.03], sampleCounts: [5, 5], expectedCounts: [5, 5] },
		],
		spread: [0.02, 0.02],
		instruments: ["1", "2"],
	};
	const saved: FactorEvaluationRunDetail = {
		...original,
		// Two days of ten assigned members; one lacks a price on day 1.
		sample: { ...sample, eligibleCount: 20, validValueCount: 20, labeledCount: 19, unpricedLabelCount: 1 },
		series: { ...original.series, grossForwardReturns: gross },
	};
	const [header = "", first = "", second = ""] = toFactorRunSeriesCsv(saved).split("\r\n");
	const columns = header.split(",");
	const column = (name: string) => columns.indexOf(name);
	const firstValues = first.split(",");
	const secondValues = second.split(",");
	expect(firstValues[column("q_1_sample_count")]).toBe("4");
	expect(firstValues[column("q_1_expected_count")]).toBe("5");
	expect(firstValues[column("q_2_sample_count")]).toBe("5");
	expect(secondValues[column("q_1_expected_count")]).toBe("5");

	// Reports saved by the former ex-post grouping carry no expected members.
	const former = toFactorRunSeriesCsv({
		...saved,
		series: {
			...saved.series,
			grossForwardReturns: {
				...gross,
				quantiles: gross.quantiles.map(({ expectedCounts: _unused, ...group }) => group),
			},
		},
	});
	expect(former.split("\r\n")[0]).not.toContain("expected_count");
});
