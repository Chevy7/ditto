import { HttpResponse, http } from "msw";
import { afterEach, describe, expect, it } from "vitest";
import { server } from "@/test/setup-msw";
import {
	CONSOLIDATED_MANUAL_ACCOUNT_ID,
	fetchManualAccountHistory,
	fetchManualAccountLedger,
	fetchManualAccounts,
	fetchManualAccountsCatalog,
	importManualStatement,
	isConsolidatedManualAccountId,
	previewManualStatementImport,
} from "../manual-accounts";
import {
	exportReviewMarkdownReport,
	fetchLiveBacktestDrift,
	fetchReviewCockpit,
	reviewCockpitKeys,
} from "../review-cockpit";
import { fetchPortfolioRiskOverview, recomputeRiskScenario, riskKeys } from "../risk";

afterEach(() => {
	server.resetHandlers();
});

describe("Stage N4 Portfolio APIs & MSW Handlers", () => {
	it("detects ALL_MANUAL virtual consolidated identifier accurately", () => {
		expect(CONSOLIDATED_MANUAL_ACCOUNT_ID).toBe("ALL_MANUAL");
		expect(isConsolidatedManualAccountId("ALL_MANUAL")).toBe(true);
		expect(isConsolidatedManualAccountId(" ALL_MANUAL ")).toBe(true);
		expect(isConsolidatedManualAccountId("manual-a")).toBe(false);
		expect(isConsolidatedManualAccountId("all_manual")).toBe(true);
		expect(isConsolidatedManualAccountId("all_manual-1")).toBe(false);
		expect(isConsolidatedManualAccountId(undefined)).toBe(false);
		expect(isConsolidatedManualAccountId(null)).toBe(false);
	});

	it("rejects imports into the reserved view regardless of case before transport", async () => {
		const sent: string[] = [];
		server.use(
			http.post("/api/v1/portfolio/accounts/:id/import-csv", ({ request }) => {
				sent.push(request.url);
				return HttpResponse.json({});
			}),
		);
		await expect(importManualStatement("all_Manual", { csv_text: "day,amount" })).rejects.toThrow("只读");
		expect(sent).toHaveLength(0);
	});

	it("supports consolidated ALL_MANUAL queries on manual accounts, ledger, and history", async () => {
		const seenUrls: string[] = [];
		server.use(
			http.get("/api/v1/portfolio/accounts", ({ request }) => {
				seenUrls.push(request.url);
				const sp = new URL(request.url).searchParams;
				const include = sp.get("include_consolidated") === "true";
				const base = [
					{
						account_id: "manual-a",
						account_name: "实盘账户A",
						account_kind: "manual",
						currency: "CNY",
						opened_at: "2026-08-01T00:00:00+08:00",
					},
				];
				return HttpResponse.json({
					data: {
						accounts: include
							? [
									{
										account_id: "ALL_MANUAL",
										account_name: "全部实盘合并 (ALL_MANUAL)",
										account_kind: "manual",
										currency: "CNY",
										opened_at: "2026-08-01T00:00:00+08:00",
									},
									...base,
								]
							: base,
					},
				});
			}),
			http.get("/api/v1/portfolio/accounts/:accountId/history", ({ request, params }) => {
				seenUrls.push(request.url);
				return HttpResponse.json({
					data: {
						data_version_ids: ["lake:eq_bar_daily:g1"],
						data_limitations: [],
						result_id: "manual-history:sha256:all-manual-1",
						account_id: String(params["accountId"]),
						currency: "CNY",
						start_date: "2026-08-01",
						end_date: "2026-08-31",
						knowledge_cutoff: "2026-08-31T15:00:00+08:00",
						publication_cutoff: "2026-08-31T15:00:00+08:00",
						source_snapshot_ids: [],
						ledger_revision: { event_count: 2, ledger_hash: "account-ledger:sha256:all" },
						method: "twr",
						valuation_policy_version: "v1",
						points: [],
						segments: [],
						risk: {
							risk_policy_version: "v1",
							point_count: 0,
							valued_point_count: 0,
							gap_day_count: 0,
							gap_day_ratio: null,
							segment_count: 0,
							window_twr: null,
							window_twr_reason: null,
							segments: [],
						},
					},
				});
			}),
		);

		const defaultList = await fetchManualAccounts();
		expect(defaultList).toHaveLength(1);
		expect(seenUrls[0]).not.toContain("include_consolidated=true");

		const catalogDefault = await fetchManualAccountsCatalog();
		expect(catalogDefault).toHaveLength(1);
		expect(seenUrls[1]).not.toContain("include_consolidated=true");

		const consolidatedList = await fetchManualAccountsCatalog({ includeConsolidated: true });
		expect(consolidatedList[0]?.account_id).toBe("ALL_MANUAL");
		expect(seenUrls[2]).toContain("include_consolidated=true");

		const ledgerById = await fetchManualAccountLedger("ALL_MANUAL", "2026-08-31");
		expect(ledgerById.account.account_id).toBe("ALL_MANUAL");
		expect(ledgerById.snapshot.positions.length).toBeGreaterThanOrEqual(2);

		const ledgerByFlag = await fetchManualAccountLedger("manual-a", "2026-08-31", undefined, {
			consolidatedManual: true,
		});
		expect(ledgerByFlag.account.account_id).toBe("ALL_MANUAL");

		const history = await fetchManualAccountHistory(
			"ALL_MANUAL",
			{
				start_date: "2026-08-01",
				end_date: "2026-08-31",
				knowledge_cutoff: "2026-08-31T15:00:00+08:00",
				publication_cutoff: "2026-08-31T15:00:00+08:00",
				data_version_ids: ["lake:eq_bar_daily:g1"],
				ledger_event_count: 2,
				ledger_hash: "account-ledger:sha256:all",
			},
			{ consolidatedManual: true },
		);
		expect(history.account_id).toBe("ALL_MANUAL");
		expect(seenUrls.at(-1)).toContain("consolidated_manual=true");
	});

	it("supports Risk overview ALL_MANUAL / consolidated_manual, 120d correlation, DTL, and scenario-recompute", async () => {
		const seenUrls: string[] = [];
		const origHandler = http.get("/api/v1/portfolio/risk/overview", ({ request }) => {
			seenUrls.push(request.url);
			return undefined;
		});
		void origHandler;

		const defaultOverview = await fetchPortfolioRiskOverview({ asOfDate: "2026-10-15", accountId: "manual-a" });
		expect(defaultOverview.correlation_matrix_120d?.instrument_ids.length).toBeGreaterThanOrEqual(2);
		expect(defaultOverview.correlation_matrix_120d?.top_pairs.length).toBeGreaterThanOrEqual(1);
		expect(defaultOverview.liquidity_days_to_liquidate?.by_industry.length).toBeGreaterThanOrEqual(1);
		expect(defaultOverview.liquidity_days_to_liquidate?.holdings.length).toBeGreaterThanOrEqual(1);

		const consolidatedById = await fetchPortfolioRiskOverview({
			asOfDate: "2026-10-15",
			accountId: "ALL_MANUAL",
		});
		expect(consolidatedById.account_id).toBe("ALL_MANUAL");

		const consolidatedByFlag = await fetchPortfolioRiskOverview({
			asOfDate: "2026-10-15",
			consolidatedManual: true,
		});
		expect(consolidatedByFlag.account_id).toBe("ALL_MANUAL");
		expect(riskKeys.overview("2026-10-15", undefined, true)).toEqual([
			"portfolio-risk-v2",
			"overview",
			"2026-10-15",
			"ALL_MANUAL",
		]);
		expect(riskKeys.overview("2026-10-15", "manual-a", false)).toEqual([
			"portfolio-risk-v2",
			"overview",
			"2026-10-15",
			"manual-a",
		]);

		const recomputed = await recomputeRiskScenario({
			phase: "POST_CLOSE",
			account_id: "manual-a",
			as_of_date: "2026-10-15",
			covariance_method: "cne6_lite",
			window_days: 120,
			trades: [{ instrument_id: 1000001, side: "buy", amount_cny: 30_000 }],
		});
		expect(recomputed.status).toBe("computed");
		expect(recomputed.scenario?.var_95_daily_rate).toBeGreaterThan(0);
		expect(recomputed.scenario?.stress_shocks).toHaveLength(3);
		expect(recomputed.covariance_method_used).toBe("cne6_lite");
	});

	it("supports Review cockpit style_attribution, live-backtest-drift, and report-markdown export", async () => {
		const cockpit = await fetchReviewCockpit({
			accountId: "manual-a",
			startDate: "2026-10-01",
			endDate: "2026-10-15",
		});
		expect(cockpit.style_attribution).toBeTruthy();
		expect(cockpit.style_attribution?.styles).toHaveLength(6);

		const driftMinimal = await fetchLiveBacktestDrift({ paperAccountId: "paper-1" });
		expect(driftMinimal.paper_account_id).toBe("paper-1");
		expect(driftMinimal.report.daily_points.length).toBeGreaterThanOrEqual(2);
		expect(driftMinimal.report.identity_error).toBe(0);

		const controller = new AbortController();
		const driftFull = await fetchLiveBacktestDrift(
			{
				paperAccountId: "paper-1",
				strategyId: "strat-v3-1",
				startDate: "2026-10-01",
				endDate: "2026-10-15",
				backtestRunId: "bt-run-1",
			},
			controller.signal,
		);
		expect(driftFull.strategy_id).toBe("strat-v3-1");

		const reportMinimal = await exportReviewMarkdownReport({
			accountId: "manual-a",
			startDate: "2026-10-01",
			endDate: "2026-10-15",
		});
		expect(reportMinimal.filename).toMatch(/\.md$/);
		expect(reportMinimal.markdown).toContain("## 1.");
		expect(reportMinimal.sections_included.length).toBeGreaterThanOrEqual(5);

		const reportFull = await exportReviewMarkdownReport(
			{
				accountId: "manual-a",
				startDate: "2026-10-01",
				endDate: "2026-10-15",
				paperAccountId: "paper-1",
				strategyId: "strat-v3-1",
				benchmarkIndexCode: "000300.SH",
			},
			controller.signal,
		);
		expect(reportFull.account_id).toBe("manual-a");

		expect(reviewCockpitKeys.liveBacktestDrift({ paperAccountId: "paper-1" })).toHaveLength(3);
		expect(
			reviewCockpitKeys.markdownReport({
				accountId: "manual-a",
				startDate: "2026-10-01",
				endDate: "2026-10-15",
			}),
		).toHaveLength(3);
	});

	it("supports pluggable statement import preview and extended importManualStatement with base64/parser_format/merge_same_order", async () => {
		const seenPayloads: unknown[] = [];
		server.use(
			http.post("/api/v1/portfolio/accounts/:accountId/statement-imports/preview", async ({ request, params }) => {
				const body = (await request.json()) as Record<string, unknown>;
				seenPayloads.push(body);
				if (params["accountId"] === "ALL_MANUAL") {
					return HttpResponse.json(
						{ detail: "ALL_MANUAL is read-only", error_code: "CONSOLIDATED_ACCOUNT_READ_ONLY" },
						{ status: 422 },
					);
				}
				return HttpResponse.json({
					data: {
						account_id: String(params["accountId"]),
						parser_format_used: body["parser_format"] === "ditto_csv" ? "ditto_csv" : "tonghuashun",
						detected_encoding: body["content_base64"] ? "gb18030" : "utf-8",
						delimiter: "\t",
						total_rows: 3,
						merged_order_groups: body["merge_same_order"] ? 1 : 0,
						new_count: 2,
						duplicate_count: 1,
						conflict_count: 0,
						failed_count: 0,
						can_commit: true,
						before_cash_available: "80885.00",
						after_cash_available: "75575.00",
						cash_delta: "-5310.00",
						warnings: ["检测到 1 笔重复业务指纹将自动跳过"],
						errors: [],
						items: [
							{
								row_numbers: [2, 3],
								event_type: "buy",
								trade_date: "2026-10-14",
								executed_at: "09:35:00",
								instrument_id: 1000001,
								raw_symbol: "600519",
								raw_security_name: "贵州茅台",
								raw_operation: "证券买入",
								quantity: "500",
								price: "10.60",
								gross_amount: "5300.00",
								fees: "10.00",
								tax: "0.00",
								order_id: "HT8801",
								merged_fill_count: 2,
								business_fingerprint: "ths:buy:600519:HT8801:500",
								idempotency_key: "stmt:ths:buy:600519:HT8801:500",
								status: "new",
								warnings: [],
							},
						],
					},
				});
			}),
		);

		const previewDefault = await previewManualStatementImport("manual-a", {
			content_base64: "Z2JrLXRocw==",
		});
		expect(previewDefault.parser_format_used).toBe("tonghuashun");
		expect(previewDefault.detected_encoding).toBe("gb18030");
		expect(previewDefault.merged_order_groups).toBe(1);

		const previewExplicit = await previewManualStatementImport("manual-a", {
			csv_text: "event_type,trade_date,gross_amount\ndeposit,2026-10-14,1000",
			parser_format: "ditto_csv",
			merge_same_order: false,
			actor: "ops",
			batch_id: "b-1",
		});
		expect(previewExplicit.parser_format_used).toBe("ditto_csv");
		expect(seenPayloads[1]).toMatchObject({
			parser_format: "ditto_csv",
			merge_same_order: false,
			actor: "ops",
			batch_id: "b-1",
		});

		await expect(previewManualStatementImport("ALL_MANUAL", { csv_text: "event_type,trade_date\n" })).rejects.toThrow();

		const imported = await importManualStatement("manual-a", {
			content_base64: "Z2JrLXRocw==",
			parser_format: "tonghuashun",
			merge_same_order: true,
			actor: "trader",
			batch_id: "ths-batch-1",
		});
		expect(imported.parser_format_used).toBe("tonghuashun");
		expect(imported.imported_count).toBeGreaterThanOrEqual(1);

		const importedMinimal = await importManualStatement("manual-a", {
			csv_text: "event_type,trade_date,gross_amount\ndeposit,2026-10-14,1000",
		});
		expect(importedMinimal.account_id).toBe("manual-a");

		await expect(importManualStatement("ALL_MANUAL", { content_base64: "Z2JrLXRocw==" })).rejects.toThrow();
	});
});
