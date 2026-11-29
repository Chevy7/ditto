import { afterEach, describe, expect, it, vi } from "vitest";
import { capturedRequest, requestJson, requestPath } from "@/test/request";
import {
	createFactorEvaluationRun,
	fetchFactorEvaluationRun,
	fetchFactorEvaluationRuns,
} from "./factor-evaluation-runs";

const RUN_ID = `factor-evaluation:sha256:${"a".repeat(64)}`;
const FACTOR_ID = "fx-momentum-20";

function jsonResponse(value: unknown, status = 200): Response {
	return new Response(JSON.stringify(value), {
		status,
		headers: { "content-type": "application/json" },
	});
}

function summaryDto(overrides: Record<string, unknown> = {}): Record<string, unknown> {
	return {
		run_id: RUN_ID,
		factor_id: FACTOR_ID,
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
		label_definition: "factor-evaluation.label.available_cross_section.close_to_close.v2",
		n_dates: 30,
		created_at: "2026-11-12T09:30:00Z",
		...overrides,
	};
}

afterEach(() => vi.unstubAllGlobals());

describe("factor evaluation run api client", () => {
	it("creates a run with the idempotency header and maps the summary", async () => {
		const fetchMock = vi.fn<typeof fetch>(async () => jsonResponse({ data: summaryDto() }, 201));
		vi.stubGlobal("fetch", fetchMock);

		const created = await createFactorEvaluationRun(
			FACTOR_ID,
			{
				startDate: "2026-01-05",
				endDate: "2026-02-13",
				datasetId: "dataset-fx",
				catalogSnapshotId: "snap-fx",
				universe: "etf-fixture",
			},
			"key-1",
		);
		expect(created.runId).toBe(RUN_ID);
		expect(created.universe).toBe("etf-fixture");
		expect(created.labelDefinition).toBe("factor-evaluation.label.available_cross_section.close_to_close.v2");

		const request = capturedRequest(fetchMock.mock.calls);
		expect(request.method).toBe("POST");
		expect(requestPath(request)).toBe(`/api/v1/research/factors/${FACTOR_ID}/evaluation-runs`);
		expect(request.headers.get("Idempotency-Key")).toBe("key-1");
		const body = (await requestJson(request)) as Record<string, unknown>;
		expect(body["dataset_id"]).toBe("dataset-fx");
		expect(body["holding_period"]).toBe(5);
		expect(body["adj"]).toBe("hfq");
		expect("version" in body).toBe(false);
	});

	it("lists saved runs and maps every summary", async () => {
		const fetchMock = vi.fn<typeof fetch>(async () =>
			jsonResponse({ data: [summaryDto()], pagination: { total: 21, limit: 20, offset: 0, has_more: true } }),
		);
		vi.stubGlobal("fetch", fetchMock);

		const runs = await fetchFactorEvaluationRuns(FACTOR_ID);
		expect(runs.items).toHaveLength(1);
		expect(runs.total).toBe(21);
		expect(runs.items[0]?.periodStart).toBe("2026-01-05");
		expect(runs.items[0]?.rollingIrWindow).toBe(20);
		expect(requestPath(capturedRequest(fetchMock.mock.calls))).toBe(
			`/api/v1/research/factors/${FACTOR_ID}/evaluation-runs?limit=20`,
		);
	});

	it("fetches one saved run detail and rejects a mismatched identity", async () => {
		const detail = {
			...summaryDto({ run_id: `factor-evaluation:sha256:${"b".repeat(64)}` }),
			ic_summary: {
				mean: 0.1,
				std: 0.2,
				icir: 0.5,
				t_stat: 1.0,
				p_value: 0.3,
				win_rate: 0.6,
			},
			series: {
				factor_id: FACTOR_ID,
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
				dates: ["2026-01-05"],
				ic: [0.2],
				rolling_ir: [null],
				quantile_nav: [{ quantile: 1, nav: [1.0] }],
				ls_nav: [1.0],
				monthly_ic: [{ year: 2026, month: 1, mean_ic: 0.2, days: 1 }],
			},
		};
		const fetchMock = vi.fn<typeof fetch>(async () => jsonResponse({ data: detail }));
		vi.stubGlobal("fetch", fetchMock);

		await expect(fetchFactorEvaluationRun(FACTOR_ID, RUN_ID)).rejects.toThrow("评价运行响应身份不匹配");
	});

	it("rejects a create response without a content-addressed identity", async () => {
		const fetchMock = vi.fn<typeof fetch>(async () => jsonResponse({ data: summaryDto({ run_id: "not-a-run" }) }, 201));
		vi.stubGlobal("fetch", fetchMock);

		await expect(
			createFactorEvaluationRun(FACTOR_ID, { datasetId: "d", catalogSnapshotId: "s", universe: "u" }, "key-2"),
		).rejects.toThrow("评价运行响应身份无效");
	});
});

it("rejects a result without exact canonical input evidence", async () => {
	vi.stubGlobal(
		"fetch",
		vi.fn<typeof fetch>(async () =>
			jsonResponse({ data: [summaryDto({ input_identity: { data_version_id: "latest" } })] }),
		),
	);
	await expect(fetchFactorEvaluationRuns(FACTOR_ID)).rejects.toThrow("评价输入身份或数据限制无效");
});
