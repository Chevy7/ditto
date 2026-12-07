import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { createElement, type ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { server } from "@/mocks/server";
import { downloadTextBlob } from "../lib/download";
import { FactorEvaluationWorkbench } from "./factor-evaluation-workbench";

// jsdom 无法承载 fancy-canvas：stub 图表 shell。
vi.mock("@/components/chart", () => ({
	ChartCockpit: () => createElement("div", { "data-testid": "cockpit-stub" }),
}));

vi.mock("../lib/download", () => ({
	downloadTextBlob: vi.fn(),
}));

const downloadMock = vi.mocked(downloadTextBlob);

const FACTOR_ID = "fx-momentum-20";
const SCOPE = {
	snapshotId: "snap-fx",
	startDate: "2026-01-05",
	endDate: "2026-02-13",
	registryHash: "f".repeat(64),
} as const;

function summaryDto(runId: string, overrides: Record<string, unknown> = {}) {
	return {
		run_id: `factor-evaluation:sha256:${runId.repeat(64)}`,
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
		label_definition: "factor-evaluation.label.available_cross_section.close_to_close.v3",
		n_dates: 30,
		created_at: "2026-11-12T09:30:00Z",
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

function detailDto(runId: string, mean: number) {
	return {
		...summaryDto(runId),
		ic_summary: {
			mean,
			std: 0.21,
			icir: 0.24,
			t_stat: 0.34,
			p_value: 0.79,
			win_rate: 0.5,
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
			dates: ["2026-01-05", "2026-01-06"],
			ic: [0.2, 0.1],
			rolling_ir: [null, 1.5],
			quantile_nav: [
				{ quantile: 1, nav: [1.0, 0.99] },
				{ quantile: 5, nav: [1.0, 1.02] },
			],
			ls_nav: [1.0, 1.03],
			monthly_ic: [{ year: 2026, month: 1, mean_ic: 0.15, days: 2 }],
			gross_forward_returns: {
				label_end_dates: ["2026-01-12", "2026-01-13"],
				quantiles: [
					{ quantile: 1, returns: [0.01, 0.1] },
					{ quantile: 5, returns: [0.05, 0.2] },
				],
				spread: [0.04, 0.1],
				instruments: ["A", "B"],
			},
		},
	};
}

function wrapper() {
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	return ({ children }: { children: ReactNode }) => (
		<QueryClientProvider client={client}>{children}</QueryClientProvider>
	);
}

function renderWorkbench() {
	return render(<FactorEvaluationWorkbench factorId={FACTOR_ID} scope={SCOPE} />, {
		wrapper: wrapper(),
	});
}

beforeEach(() => {
	downloadMock.mockClear();
});

describe("FactorEvaluationWorkbench", () => {
	it("shows the honest no-artifact empty state with the explicit create entry", async () => {
		server.use(
			http.get(`/api/v1/research/factors/${FACTOR_ID}/evaluation-runs`, () => HttpResponse.json({ data: [] })),
		);
		renderWorkbench();
		const empty = await screen.findByTestId("create-evaluation-run-entry");
		expect(empty).toBeTruthy();
		const emptyState = document.querySelector("[data-state='runs-empty']");
		expect(emptyState?.textContent).toContain("缺失原因");
		expect(emptyState?.textContent).toContain("不会即时计算前向收益");
	});

	it("creates a run through the real POST journey and reads the saved series back", async () => {
		const user = userEvent.setup();
		const posted: { body: unknown; key: string | null }[] = [];
		let saved: unknown[] = [];
		server.use(
			http.get(`/api/v1/research/factors/${FACTOR_ID}/evaluation-runs`, () => HttpResponse.json({ data: saved })),
			http.post(`/api/v1/research/factors/${FACTOR_ID}/evaluation-runs`, async ({ request }) => {
				posted.push({
					body: await request.json(),
					key: request.headers.get("Idempotency-Key"),
				});
				const created = summaryDto("a");
				saved = [created];
				return HttpResponse.json({ data: created }, { status: 201 });
			}),
			http.get(`/api/v1/research/factors/${FACTOR_ID}/evaluation-runs/:runId`, ({ params }) =>
				HttpResponse.json({ data: detailDto(String(params["runId"]).slice(-1), 0.12) }),
			),
		);
		renderWorkbench();

		await user.click(await screen.findByTestId("create-evaluation-run-entry"));
		await user.type(screen.getByLabelText("人工备注（可选）"), "对照");
		await user.click(screen.getByRole("button", { name: "评估并保存运行" }));

		const success = await screen.findByText(/已保存评价运行/);
		expect(success).toBeTruthy();
		expect(posted).toHaveLength(1);
		expect(posted[0]!.key).toMatch(/^[0-9a-f-]{36}$/);
		const body = posted[0]!.body as Record<string, unknown>;
		expect(body["dataset_id"]).toBeUndefined();
		expect(body["catalog_snapshot_id"]).toBeUndefined();
		expect(body["universe"]).toBe("对照");

		await user.click(screen.getByRole("button", { name: "读取该运行序列" }));
		// 完成态读取：真实 GET 重读已保存工件，序列图表 + 汇总同值呈现。
		const table = await screen.findByTestId("factor-evaluation-runs-table");
		expect(table.textContent).toContain("2026-01-05 → 2026-02-13");
		const summaryTable = await screen.findByTestId("factor-run-ic-summary");
		expect(summaryTable.textContent).toContain("0.1200");
		expect(screen.getByText(/信息截止 2027-01-01T00:00:00Z/)).toHaveTextContent("标签终点 2026-01-12 → 2026-01-13");
		await user.click(screen.getByRole("button", { name: "导出评价明细 CSV" }));
		await waitFor(() => expect(downloadMock).toHaveBeenCalledTimes(1));
		const [csv] = downloadMock.mock.calls[0]!;
		expect(csv).toContain("2026-01-05,2026-01-12,0.2,,0.01,0.05,0.04");
		expect(csv).toContain("2027-01-01T00:00:00Z,2026-01-05,2026-02-13,5");
	});

	it("reopens a legacy run with the original labels and an unknown cutoff", async () => {
		server.use(
			http.get(`/api/v1/research/factors/${FACTOR_ID}/evaluation-runs`, () =>
				HttpResponse.json({ data: [summaryDto("a", { sample: null })] }),
			),
			http.get(`/api/v1/research/factors/${FACTOR_ID}/evaluation-runs/:runId`, () => {
				const detail = detailDto("a", 0.12);
				return HttpResponse.json({
					data: {
						...detail,
						sample: null,
						series: { ...detail.series, gross_forward_returns: null },
					},
				});
			}),
		);
		renderWorkbench();
		expect(await screen.findByText(/历史记录仅有人工样本标签/)).toHaveTextContent("dataset-fx · snap-fx · etf-fixture");
		expect(screen.getByText(/评估窗口.*信息截止 未知/)).toBeInTheDocument();
	});

	it("reports zero observed IC dates separately from an IC of zero", async () => {
		const stored = detailDto("a", 0);
		server.use(
			http.get(`/api/v1/research/factors/${FACTOR_ID}/evaluation-runs`, () =>
				HttpResponse.json({ data: [summaryDto("a")] }),
			),
			http.get(`/api/v1/research/factors/${FACTOR_ID}/evaluation-runs/:runId`, () =>
				HttpResponse.json({ data: { ...stored, series: { ...stored.series, ic: [null, null] } } }),
			),
		);
		renderWorkbench();
		expect(await screen.findByText(/Rank IC 有效交易日 0/)).toBeInTheDocument();
		const summary = screen.getByTestId("factor-run-ic-summary");
		expect(summary).toHaveTextContent("—");
		expect(summary).not.toHaveTextContent("0.0000");
	});

	it("keeps the failure reason honest and leaves no fake completed artifact", async () => {
		const user = userEvent.setup();
		server.use(
			http.get(`/api/v1/research/factors/${FACTOR_ID}/evaluation-runs`, () => HttpResponse.json({ data: [] })),
			http.post(`/api/v1/research/factors/${FACTOR_ID}/evaluation-runs`, () =>
				HttpResponse.json(
					{
						success: false,
						error: "UnprocessableEntityError",
						status_code: 422,
						detail: "无物化输入可评估",
						error_code: "MATERIALIZED_INPUT_MISSING",
					},
					{ status: 422 },
				),
			),
		);
		renderWorkbench();

		await user.click(await screen.findByTestId("open-create-evaluation-run"));
		await user.type(screen.getByLabelText("人工备注（可选）"), "对照");
		await user.click(screen.getByRole("button", { name: "评估并保存运行" }));

		const failure = await screen.findByRole("alert");
		expect(failure.textContent).toContain("MATERIALIZED_INPUT_MISSING");
		expect(failure.textContent).toContain("重试按钮会重发上一次请求");
		// 失败后列表仍为空（无假产物）。
		expect(document.querySelector("[data-state='runs-empty']")).not.toBeNull();
	});

	it("keeps the qualified detail available when the newest run is withdrawn", async () => {
		const opened: string[] = [];
		server.use(
			http.get(`/api/v1/research/factors/${FACTOR_ID}/evaluation-runs`, () =>
				HttpResponse.json({
					data: [
						summaryDto("a", { unavailable_reason: "canonical version revoked: withdrawn", sample: null }),
						summaryDto("b"),
					],
				}),
			),
			http.get(`/api/v1/research/factors/${FACTOR_ID}/evaluation-runs/:runId`, ({ params }) => {
				const last = String(params["runId"]).slice(-1);
				opened.push(last);
				return HttpResponse.json({ data: detailDto(last, 0.8) });
			}),
		);
		renderWorkbench();
		expect(await screen.findByText(/canonical version revoked: withdrawn/)).toBeInTheDocument();
		expect(await screen.findByTestId("factor-run-ic-summary")).toHaveTextContent("0.8000");
		const [withdrawn, qualified] = screen.getAllByRole("checkbox", { name: /选择运行/ });
		expect(withdrawn).toBeDisabled();
		expect(qualified).toBeEnabled();
		expect(opened).toEqual(["b"]);
	});

	it.each([
		["导出评价明细 CSV", false],
		["导出比较 CSV（与表同值）", true],
	] as const)("verifies download eligibility when cached details exist for %s", async (exportName, compare) => {
		const user = userEvent.setup();
		let withdrawn = false;
		server.use(
			http.get(`/api/v1/research/factors/${FACTOR_ID}/evaluation-runs`, () =>
				HttpResponse.json({ data: [summaryDto("a"), summaryDto("b")] }),
			),
			http.get(`/api/v1/research/factors/${FACTOR_ID}/evaluation-runs/:runId`, ({ params }) => {
				const last = String(params["runId"]).slice(-1);
				if (last === "a" && withdrawn) {
					return HttpResponse.json(
						{
							detail: "canonical version revoked: withdrawn",
							error_code: "EVALUATION_INPUT_REFUSED",
						},
						{ status: 422 },
					);
				}
				return HttpResponse.json({ data: detailDto(last, 0.1) });
			}),
		);
		renderWorkbench();
		await screen.findByTestId("factor-run-ic-summary");
		if (compare) {
			const checkboxes = screen.getAllByRole("checkbox", { name: /选择运行/ });
			await user.click(checkboxes[0]!);
			await user.click(checkboxes[1]!);
			await screen.findByTestId(`factor-run-ic-overlay-${FACTOR_ID}`);
		}
		withdrawn = true;
		await user.click(screen.getByRole("button", { name: exportName }));
		expect(
			(await screen.findAllByRole("alert")).some((alert) =>
				alert.textContent?.includes("canonical version revoked: withdrawn"),
			),
		).toBe(true);
		expect(downloadMock).not.toHaveBeenCalled();
	});

	it("partitions compatible runs for comparison and explains incompatible ones", async () => {
		const user = userEvent.setup();
		const compatible = summaryDto("a");
		const compatibleTwo = summaryDto("b");
		const incompatible = summaryDto("c", { holding_period: 10 });
		server.use(
			http.get(`/api/v1/research/factors/${FACTOR_ID}/evaluation-runs`, () =>
				HttpResponse.json({ data: [compatible, compatibleTwo, incompatible] }),
			),
			http.get(`/api/v1/research/factors/${FACTOR_ID}/evaluation-runs/:runId`, ({ params }) => {
				const last = String(params["runId"]).slice(-1);
				const mean = last === "a" ? 0.1 : last === "b" ? 0.08 : -0.05;
				return HttpResponse.json({ data: detailDto(last, mean) });
			}),
		);
		renderWorkbench();

		const checkboxes = await screen.findAllByRole("checkbox", { name: /选择运行/ });
		expect(checkboxes).toHaveLength(3);
		await user.click(checkboxes[0]!);
		await user.click(checkboxes[1]!);
		await user.click(checkboxes[2]!);

		const incompatibleList = await screen.findByTestId("factor-run-incompatible");
		expect(incompatibleList.textContent).toContain("不并入比较");
		expect(incompatibleList.textContent).toContain("收益定义");

		const metrics = await screen.findByTestId("factor-run-compare-metrics");
		expect(metrics.textContent).toContain("0.1000");
		expect(metrics.textContent).toContain("-0.0500");
		// 相容成员两个 → 叠加图（stub）。
		expect(await screen.findByTestId(`factor-run-ic-overlay-${FACTOR_ID}`)).toBeTruthy();
	});

	it("exports the comparison CSV with the same values as the table", async () => {
		const user = userEvent.setup();
		const compatible = summaryDto("a");
		const incompatible = summaryDto("c", { holding_period: 10 });
		server.use(
			http.get(`/api/v1/research/factors/${FACTOR_ID}/evaluation-runs`, () =>
				HttpResponse.json({ data: [compatible, incompatible] }),
			),
			http.get(`/api/v1/research/factors/${FACTOR_ID}/evaluation-runs/:runId`, ({ params }) => {
				const last = String(params["runId"]).slice(-1);
				return HttpResponse.json({ data: detailDto(last, last === "a" ? 0.1 : -0.05) });
			}),
		);
		renderWorkbench();

		const checkboxes = await screen.findAllByRole("checkbox", { name: /选择运行/ });
		await user.click(checkboxes[0]!);
		await user.click(checkboxes[1]!);
		await screen.findByTestId("factor-run-compare-metrics");
		await user.click(screen.getByRole("button", { name: /导出比较 CSV/ }));

		await waitFor(() => expect(downloadMock).toHaveBeenCalledTimes(1));
		const [content, filename] = downloadMock.mock.calls[0]!;
		expect(filename).toBe(`factor-evaluation-runs-${FACTOR_ID}.csv`);
		const csv = content as string;
		// 与表同值：同一格式化串出现在导出与表格中。
		expect(csv).toContain("0.1000");
		expect(csv).toContain("-0.0500");
		expect(csv).toContain("未并入比较");
		expect(csv.split("\r\n")[0]).toContain(compatible.run_id);
		expect(csv.split("\r\n")[0]).toContain(incompatible.run_id);
	});

	const DECISION_DAY = "factor-evaluation.label.decision_day_quantiles.close_to_close.v8";
	const FORMER = "factor-evaluation.label.priced_decision_section.close_to_close.v7";

	function groupedDetail(mean: number) {
		const stored = detailDto("a", mean);
		return {
			...stored,
			label_definition: DECISION_DAY,
			daily_coverage: [
				{
					trade_date: "2026-01-05",
					eligible_count: 5,
					candidate_count: 5,
					valid_value_count: 5,
					labeled_count: 4,
					immature_label_count: 0,
					unpriced_label_count: 1,
					nontradable_label_count: 0,
				},
				{
					trade_date: "2026-01-06",
					eligible_count: 5,
					candidate_count: 5,
					valid_value_count: 5,
					labeled_count: 5,
					immature_label_count: 0,
					unpriced_label_count: 0,
					nontradable_label_count: 0,
				},
				// Labels still growing: five valid values, none mature.
				{
					trade_date: "2026-01-07",
					eligible_count: 5,
					candidate_count: 5,
					valid_value_count: 5,
					labeled_count: 0,
					immature_label_count: 5,
					unpriced_label_count: 0,
					nontradable_label_count: 0,
				},
				// An eligible session with nothing to group.
				{
					trade_date: "2026-01-08",
					eligible_count: 0,
					candidate_count: 0,
					valid_value_count: 0,
					labeled_count: 0,
					immature_label_count: 0,
					unpriced_label_count: 0,
					nontradable_label_count: 0,
				},
			],
			series: {
				...stored.series,
				gross_forward_returns: {
					label_end_dates: ["2026-01-12", "2026-01-13"],
					// Day 1: the low group keeps three members although one has no price.
					quantiles: [
						{ quantile: 1, returns: [0, 0.01], sample_counts: [2, 3], expected_counts: [3, 3] },
						{ quantile: 5, returns: [0.05, 0.06], sample_counts: [2, 2], expected_counts: [2, 2] },
					],
					spread: [0.05, 0.05],
					instruments: ["A", "B"],
				},
			},
		};
	}

	it("names the decision-day grouping and lists each group's priced and expected members", async () => {
		const user = userEvent.setup();
		server.use(
			http.get(`/api/v1/research/factors/${FACTOR_ID}/evaluation-runs`, () =>
				HttpResponse.json({ data: [summaryDto("a", { label_definition: DECISION_DAY })] }),
			),
			http.get(`/api/v1/research/factors/${FACTOR_ID}/evaluation-runs/:runId`, () =>
				HttpResponse.json({ data: groupedDetail(0.12) }),
			),
		);
		renderWorkbench();

		expect(await screen.findByText(/分位在决策日按当日全部有限因子值固定分组/)).toBeInTheDocument();
		expect(screen.getByText(/分组应有 10 · 可定价 9 · 到期缺价 1/)).toBeInTheDocument();
		expect(screen.queryByText(/历史口径/)).toBeNull();
		await user.click(screen.getByText("查看逐日 Rank IC 样本与分组人数"));
		const rows = [...document.querySelectorAll("details table tbody tr")].map((row) => row.textContent);
		expect(rows[0]).toContain("2026-01-05");
		expect(rows[0]).toContain("2/3");
		expect(rows[0]).toContain("2/2");
		expect(rows[1]).toContain("2026-01-06");
		expect(rows[1]).toContain("3/3");
		// Off the mature axis, a day reads as growing labels or as nothing to group.
		expect(rows[2]).toContain("2026-01-07");
		expect(rows[2]).toContain("未到期");
		expect(rows[3]).toContain("2026-01-08");
		expect(rows[3]).toContain("—");
		expect(rows[3]).not.toContain("未到期");
	});

	it("marks reports saved by the former ex-post grouping", async () => {
		server.use(
			http.get(`/api/v1/research/factors/${FACTOR_ID}/evaluation-runs`, () =>
				HttpResponse.json({ data: [summaryDto("a", { label_definition: FORMER })] }),
			),
			http.get(`/api/v1/research/factors/${FACTOR_ID}/evaluation-runs/:runId`, () =>
				HttpResponse.json({ data: detailDto("a", 0.12) }),
			),
		);
		renderWorkbench();

		expect(await screen.findByText(/历史口径：分位按有可用未来收益标签的样本事后分组/)).toBeInTheDocument();
	});

	it("keeps reports grouped by different methods out of one comparison", async () => {
		const user = userEvent.setup();
		server.use(
			http.get(`/api/v1/research/factors/${FACTOR_ID}/evaluation-runs`, () =>
				HttpResponse.json({
					data: [summaryDto("a", { label_definition: FORMER }), summaryDto("b", { label_definition: DECISION_DAY })],
				}),
			),
			http.get(`/api/v1/research/factors/${FACTOR_ID}/evaluation-runs/:runId`, ({ params }) =>
				HttpResponse.json({ data: detailDto(String(params["runId"]).slice(-1), 0.1) }),
			),
		);
		renderWorkbench();

		const checkboxes = await screen.findAllByRole("checkbox", { name: /选择运行/ });
		await user.click(checkboxes[0]!);
		await user.click(checkboxes[1]!);

		const incompatibleList = await screen.findByTestId("factor-run-incompatible");
		expect(incompatibleList.textContent).toContain("标签版本不同");
		expect(incompatibleList.textContent).toContain("priced_decision_section.close_to_close.v7");
		expect(incompatibleList.textContent).toContain("decision_day_quantiles.close_to_close.v8");
	});
});
