import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { describe, expect, it, vi } from "vitest";
import { server } from "@/test/setup-msw";
import type { FactorEvaluateResult } from "../api/factor-lab";
import { buildFactorEvaluationCsv, FactorOpenResearchPanel } from "./factor-open-research-panel";

function createWrapper() {
	const client = new QueryClient({
		defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
	});
	return function Wrapper({ children }: { readonly children: ReactNode }) {
		return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
	};
}

describe("Stage A4A FactorOpenResearchPanel (SQLite Custom Factors, External Alpha Signals & CSV Export)", () => {
	it("saves/loads/deletes SQLite custom factors and registers/inserts external alpha signals", async () => {
		const user = userEvent.setup();
		const savedFactors: Array<{
			factor_id: string;
			name: string;
			expression: string;
			asset_class: "stock" | "etf";
			category: string;
			description: string;
			tags: string[];
			last_ic: number | null;
			last_icir: number | null;
			created_at: string;
			updated_at: string;
		}> = [];
		const registeredSignals: Array<{
			signal_name: string;
			storage_path: string;
			file_format: "parquet" | "csv";
			asset_class: "stock" | "etf";
			description: string;
			row_count: number;
			instrument_count: number;
			min_trade_date: string;
			max_trade_date: string;
			has_available_at: boolean;
			checksum_sha256: string;
			registered_at: string;
			updated_at: string;
		}> = [];

		server.use(
			http.get("/api/v1/research/custom-factors", () => HttpResponse.json({ data: savedFactors })),
			http.post("/api/v1/research/custom-factors", async ({ request }) => {
				const body = (await request.json()) as { name: string; expression: string; category?: string };
				const item = {
					factor_id: `cf_${savedFactors.length + 1}`,
					name: body.name,
					expression: body.expression,
					asset_class: "stock" as const,
					category: body.category ?? "custom",
					description: "",
					tags: [],
					last_ic: 0.052,
					last_icir: 0.81,
					created_at: "2026-10-15T00:00:00Z",
					updated_at: "2026-10-15T00:00:00Z",
				};
				savedFactors.push(item);
				return HttpResponse.json({ data: item });
			}),
			http.delete("/api/v1/research/custom-factors/:id", ({ params }) => {
				const idx = savedFactors.findIndex((f) => f.factor_id === params["id"]);
				if (idx >= 0) savedFactors.splice(idx, 1);
				return HttpResponse.json({ data: { deleted: true, item_id: String(params["id"]) } });
			}),
			http.get("/api/v1/research/external-signals", () => HttpResponse.json({ data: registeredSignals })),
			http.post("/api/v1/research/external-signals", async ({ request }) => {
				const body = (await request.json()) as { signal_name: string; file_path: string };
				const item = {
					signal_name: body.signal_name,
					storage_path: body.file_path,
					file_format: "parquet" as const,
					asset_class: "stock" as const,
					description: "LightGBM alpha",
					row_count: 5000,
					instrument_count: 300,
					min_trade_date: "2024-01-02",
					max_trade_date: "2026-10-15",
					has_available_at: true,
					checksum_sha256: "deadbeef",
					registered_at: "2026-10-15T00:00:00Z",
					updated_at: "2026-10-15T00:00:00Z",
				};
				registeredSignals.push(item);
				return HttpResponse.json({ data: item });
			}),
			http.delete("/api/v1/research/external-signals/:name", ({ params }) => {
				const idx = registeredSignals.findIndex((s) => s.signal_name === params["name"]);
				if (idx >= 0) registeredSignals.splice(idx, 1);
				return HttpResponse.json({ data: { deleted: true, item_id: String(params["name"]) } });
			}),
		);

		const onLoadExpression = vi.fn();
		const onInsertSnippet = vi.fn();
		render(
			<FactorOpenResearchPanel
				currentExpression="cs_rank(eq.close / ts_delay(eq.close, 20) - 1)"
				assetClass="stock"
				evalResult={null}
				legacyScratchpad={[]}
				onLoadExpression={onLoadExpression}
				onInsertSnippet={onInsertSnippet}
			/>,
			{ wrapper: createWrapper() },
		);

		await user.type(screen.getByTestId("factor-library-name-input"), "mom_20d_sqlite");
		await user.click(screen.getByTestId("factor-library-save-btn"));

		expect(await screen.findByTestId("factor-library-load-cf_1")).toBeInTheDocument();
		await user.click(screen.getByTestId("factor-library-load-cf_1"));
		expect(onLoadExpression).toHaveBeenCalledWith("cs_rank(eq.close / ts_delay(eq.close, 20) - 1)", "stock");

		await user.type(screen.getByTestId("ext-signal-name-input"), "lgbm_alpha_v1");
		await user.type(screen.getByTestId("ext-signal-path-input"), "/data/lgbm_alpha_v1.parquet");
		await user.click(screen.getByTestId("ext-signal-register-btn"));

		const insertBtn = await screen.findByTestId("ext-signal-insert-lgbm_alpha_v1");
		await user.click(insertBtn);
		expect(onInsertSnippet).toHaveBeenCalledWith("cs_zscore(ext.lgbm_alpha_v1)");

		await user.click(screen.getByTestId("ext-signal-delete-lgbm_alpha_v1"));
		await waitFor(() => expect(screen.queryByTestId("ext-signal-insert-lgbm_alpha_v1")).not.toBeInTheDocument());
	});

	it("formats Factor Lab daily Rank IC diagnostics into valid CSV", () => {
		const csv = buildFactorEvaluationCsv({
			icSeries: [
				{ tradeDate: "2026-10-14", ic: 0.042, rollingIr: 0.61 },
				{ tradeDate: "2026-10-15", ic: -0.015, rollingIr: 0.55 },
			],
		} as unknown as FactorEvaluateResult);
		expect(csv).toBe("trade_date,rank_ic,rolling_ir\n2026-10-14,0.042000,0.610000\n2026-10-15,-0.015000,0.550000");
	});

	it("migrates legacy Scratchpad entries into SQLite and surfaces API errors cleanly", async () => {
		const user = userEvent.setup();
		let failFactorSave = true;
		let failSignalRegister = true;
		const savedFactors: unknown[] = [];

		server.use(
			http.get("/api/v1/research/custom-factors", () => HttpResponse.json({ data: savedFactors })),
			http.post("/api/v1/research/custom-factors", async ({ request }) => {
				if (failFactorSave) {
					return HttpResponse.json({ detail: "表达式语法无效" }, { status: 422 });
				}
				const body = (await request.json()) as { name: string; expression: string; category?: string };
				const item = {
					factor_id: `cf_mig_${savedFactors.length + 1}`,
					name: body.name,
					expression: body.expression,
					asset_class: "stock",
					category: body.category ?? "migrated",
					description: "",
					tags: [],
					last_ic: 0.03,
					last_icir: 0.5,
					created_at: "2026-10-15T00:00:00Z",
					updated_at: "2026-10-15T00:00:00Z",
				};
				savedFactors.push(item);
				return HttpResponse.json({ data: item });
			}),
			http.get("/api/v1/research/external-signals", () => HttpResponse.json({ data: [] })),
			http.post("/api/v1/research/external-signals", () => {
				if (failSignalRegister) {
					return HttpResponse.json({ detail: "缺少 available_at 列" }, { status: 422 });
				}
				return HttpResponse.json({ data: {} });
			}),
		);

		render(
			<FactorOpenResearchPanel
				currentExpression="cs_rank(eq.close)"
				assetClass="stock"
				evalResult={null}
				legacyScratchpad={[
					{
						id: "legacy-000001",
						expression: "cs_rank(eq.close / ts_delay(eq.close, 5) - 1)",
						assetClass: "stock",
						holdingPeriod: 5,
						meanRankIc: 0.03,
						icIr: 0.5,
						longOnlyNetExcessAnnual: 0.08,
						avgTopTurnover: 0.25,
						elapsedMs: 120,
						timestamp: "2026-10-15T00:00:00Z",
					},
				]}
				onLoadExpression={vi.fn()}
				onInsertSnippet={vi.fn()}
			/>,
			{ wrapper: createWrapper() },
		);

		// Error path on custom factor save + category edit
		await user.clear(screen.getByLabelText("因子分类"));
		await user.type(screen.getByLabelText("因子分类"), "momentum");
		await user.type(screen.getByTestId("factor-library-name-input"), "bad_factor");
		await user.click(screen.getByTestId("factor-library-save-btn"));
		expect(await screen.findByRole("status")).toHaveTextContent(/表达式语法无效|失败/);

		// Error path on external signal registration + description input
		await user.type(screen.getByTestId("ext-signal-name-input"), "bad_sig");
		await user.type(screen.getByTestId("ext-signal-path-input"), "/tmp/bad.parquet");
		await user.type(screen.getByLabelText("外部信号备注"), "测试信号说明");
		await user.click(screen.getByTestId("ext-signal-register-btn"));
		expect(await screen.findByRole("status")).toHaveTextContent(/缺少 available_at 列|失败/);

		// Migrate legacy Scratchpad into SQLite
		failFactorSave = false;
		failSignalRegister = false;
		await user.click(screen.getByTestId("factor-library-migrate-btn"));
		expect(await screen.findByRole("status")).toHaveTextContent("已迁移 1 条历史 Scratchpad 配方至 SQLite 因子库");
	});

	it("handles custom factor and external signal delete rejections without unhandled promises", async () => {
		const user = userEvent.setup();
		server.use(
			http.get("/api/v1/research/custom-factors", () =>
				HttpResponse.json({
					data: [
						{
							factor_id: "cf_err_1",
							name: "locked_factor",
							expression: "cs_rank(eq.close)",
							asset_class: "stock",
							category: "custom",
							description: "",
							tags: [],
							last_ic: null,
							last_icir: null,
							created_at: "2026-10-15T00:00:00Z",
							updated_at: "2026-10-15T00:00:00Z",
						},
					],
				}),
			),
			http.delete("/api/v1/research/custom-factors/cf_err_1", () =>
				HttpResponse.json({ detail: "因子被策略引用无法删除" }, { status: 409 }),
			),
			http.get("/api/v1/research/external-signals", () =>
				HttpResponse.json({
					data: [
						{
							signal_name: "locked_sig",
							storage_path: "/tmp/locked.parquet",
							file_format: "parquet",
							asset_class: "stock",
							description: "",
							row_count: 100,
							instrument_count: 10,
							min_trade_date: "2026-01-02",
							max_trade_date: "2026-10-15",
							has_available_at: true,
							checksum_sha256: "abc",
							registered_at: "2026-10-15T00:00:00Z",
							updated_at: "2026-10-15T00:00:00Z",
						},
					],
				}),
			),
			http.delete("/api/v1/research/external-signals/locked_sig", () =>
				HttpResponse.json({ detail: "外部信号移除失败" }, { status: 500 }),
			),
		);

		render(
			<FactorOpenResearchPanel
				currentExpression="cs_rank(eq.close)"
				assetClass="stock"
				evalResult={null}
				legacyScratchpad={[]}
				onLoadExpression={vi.fn()}
				onInsertSnippet={vi.fn()}
			/>,
			{ wrapper: createWrapper() },
		);

		await user.click(await screen.findByTestId("factor-library-delete-cf_err_1"));
		expect(await screen.findByTestId("factor-open-research-feedback")).toHaveTextContent(/因子被策略引用|失败/);

		await user.click(await screen.findByTestId("ext-signal-delete-locked_sig"));
		expect(await screen.findByTestId("factor-open-research-feedback")).toHaveTextContent(/外部信号移除失败|失败/);
	});
});
