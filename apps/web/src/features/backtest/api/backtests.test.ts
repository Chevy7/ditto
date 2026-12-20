import { afterEach, describe, expect, it, vi } from "vitest";
import type { components } from "@/api/generated/schema";
import { mockBacktestReport, mockBacktestRuns } from "@/mocks/fixtures/backtest";
import { capturedRequest, requestPath } from "@/test/request";
import { backtestReportNotice } from "../types";
import type { BacktestReportResponse, RunResponse } from "./backtests";
import {
	cancelBacktestRun,
	createBacktestRun,
	fetchBacktestAudit,
	fetchBacktestBenchmark,
	fetchBacktestHistoricalPreview,
	fetchBacktestReport,
	fetchBacktestTradesByDate,
	mapBacktestReport,
	mapBacktestRun,
	pollBacktestRun,
} from "./backtests";

afterEach(() => vi.unstubAllGlobals());

describe("fixed backtest window transport", () => {
	const request = {
		strategyId: "momentum",
		strategyVersion: 1,
		dataVersionId: "a".repeat(64),
		startDate: "2026-11-30",
		endDate: "2026-12-07",
		historicalReconstruction: true,
		allowExperimental: false,
		preview: false,
	};
	const suggestion = {
		start_date: request.startDate,
		end_date: "2026-12-04",
		discarded_sessions: [request.endDate],
	};
	const refused: components["schemas"]["BacktestHistoricalCoverageResponse"] = {
		data_version_id: request.dataVersionId,
		start_date: request.startDate,
		end_date: suggestion.end_date,
		eligible: false,
		preview_only: false,
		reason: "缺 12 月 7 日开市日",
		alternatives: [],
		decision_dates: [],
		financial_coverage: [],
		limitations: [],
		missing_datasets: [],
		suggested_window: suggestion,
	};

	it("reads a fully checked shorter window and keeps the original dates and version in the check", async () => {
		const fetchMock = vi.fn<typeof fetch>(async () => Response.json({ data: refused }));
		vi.stubGlobal("fetch", fetchMock);
		await expect(fetchBacktestHistoricalPreview(request)).resolves.toMatchObject({ suggested_window: suggestion });
		const query = new URL(capturedRequest(fetchMock.mock.calls).url).searchParams;
		expect(Object.fromEntries(query)).toMatchObject({
			start_date: request.startDate,
			end_date: request.endDate,
			data_version_id: request.dataVersionId,
			preview: "false",
		});
	});

	it.each([
		{ eligible: true },
		{ preview_only: true },
		{ data_version_id: "b".repeat(64) },
		{ suggested_window: { ...suggestion, start_date: "2026-11-29" } },
		{ suggested_window: { ...suggestion, end_date: "2026-12-08" } },
		{ suggested_window: { ...suggestion, discarded_sessions: [] } },
		{ suggested_window: { ...suggestion, discarded_sessions: ["2026-12-01"] } },
		{ suggested_window: { ...suggestion, discarded_sessions: ["2026-12-08"] } },
	])("rejects an unverified or out-of-window suggestion: %j", async (override) => {
		vi.stubGlobal(
			"fetch",
			vi.fn<typeof fetch>(async () => Response.json({ data: { ...refused, ...override } })),
		);
		await expect(fetchBacktestHistoricalPreview(request)).rejects.toThrow("规范数据覆盖响应无效");
	});

	it("submits the confirmed interval with the fixed version, original dates, and retry key", async () => {
		const fetchMock = vi.fn<typeof fetch>(async () =>
			Response.json({ data: { run_id: "run-1", strategy_id: request.strategyId, status: "pending" } }, { status: 202 }),
		);
		vi.stubGlobal("fetch", fetchMock);
		await expect(
			createBacktestRun({
				...request,
				idempotencyKey: "request-key",
				initialCash: 1_000_000,
				confirmedWindow: { startDate: suggestion.start_date, endDate: suggestion.end_date },
			}),
		).resolves.toEqual({ runId: "run-1", status: "pending" });
		const sent = capturedRequest(fetchMock.mock.calls);
		expect(sent.headers.get("Idempotency-Key")).toBe("request-key");
		await expect(sent.json()).resolves.toMatchObject({
			start_date: request.startDate,
			end_date: request.endDate,
			data_version_id: request.dataVersionId,
			confirmed_window: { start_date: suggestion.start_date, end_date: suggestion.end_date },
		});
	});
});

it("reads a failed report's verified prefix and retains unknown fields in earlier reports", async () => {
	const days = ["2026-11-30", "2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04"];
	const coverage = {
		requested_start_date: "2026-11-30",
		requested_end_date: "2026-12-07",
		effective_start_date: "2026-11-30",
		effective_end_date: "2026-12-04",
		actual_start_date: "2026-11-30",
		actual_end_date: "2026-12-02",
		planned_trading_days: 5,
		planned_sessions: days,
		completed_trading_days: 2,
		last_trusted_nav: 998_000,
		warmup_sessions: 21,
		warmup_start_date: "2026-10-30",
		planned_decisions: 2,
		effective_decisions: 1,
		data_version_id: "a".repeat(64),
		information_cutoff: "2026-12-05T03:31:30Z",
		discarded_sessions: ["2026-12-07"],
		terminal_status: "failed",
		stop_reason: "持仓估值缺证",
		limitations: ["仅固定样本池"],
	};
	vi.stubGlobal(
		"fetch",
		vi.fn<typeof fetch>(async () =>
			Response.json({
				data: {
					...mockBacktestReport,
					coverage,
					decision_coverage: [
						{ trade_date: "2026-11-30", requested_top_k: 3, ranked_count: 2, selected_count: 2, target_count: 2 },
					],
					order_execution_gaps: [
						{
							trade_date: "2026-12-02",
							order_id: "ord-1",
							instrument_id: 600000,
							reason: "missing_quote",
							can_retry: true,
						},
					],
					skipped_sessions: ["2026-12-01"],
					financial_coverage: [
						{
							decision_date: "2026-11-30",
							knowledge_cutoff: "2026-11-29",
							candidate_count: 7,
							eligible_candidate_count: 5,
							common_count: 2,
							statement_qualification: ["income_statement 2/7"],
						},
					],
				},
			}),
		),
	);
	await expect(fetchBacktestReport("bt-001")).resolves.toMatchObject({
		coverage: {
			requestedStart: "2026-11-30",
			requestedEnd: "2026-12-07",
			effectiveStart: "2026-11-30",
			effectiveEnd: "2026-12-04",
			actualStart: "2026-11-30",
			actualEnd: "2026-12-02",
			plannedDays: 5,
			plannedSessions: days,
			completedDays: 2,
			lastTrustedNav: 998_000,
			warmupSessions: 21,
			warmupStart: "2026-10-30",
			plannedDecisions: 2,
			effectiveDecisions: 1,
			dataVersion: coverage.data_version_id,
			cutoff: coverage.information_cutoff,
			discardedSessions: ["2026-12-07"],
			terminalStatus: "failed",
			stopReason: "持仓估值缺证",
			limitations: ["仅固定样本池"],
		},
		decisionCoverage: [{ date: "2026-11-30", requestedTopK: 3, rankedCount: 2, selectedCount: 2, targetCount: 2 }],
		orderGaps: [
			{ date: "2026-12-02", orderId: "ord-1", instrumentId: 600000, reason: "missing_quote", canRetry: true },
		],
		skippedSessions: ["2026-12-01"],
		financialCoverage: [
			{
				decisionDate: "2026-11-30",
				knowledgeCutoff: "2026-11-29",
				members: 7,
				eligibleCandidates: 5,
				usable: 2,
				statementQualification: ["income_statement 2/7"],
			},
		],
	});
	expect(
		mapBacktestReport({
			...mockBacktestReport,
			coverage: { terminal_status: "completed" },
			decision_coverage: [{ trade_date: "2026-11-30", target_count: 0 }],
		}),
	).toMatchObject({
		coverage: {
			actualStart: null,
			actualEnd: null,
			plannedSessions: null,
			completedDays: null,
			discardedSessions: null,
		},
		decisionCoverage: [{ requestedTopK: null, rankedCount: null, selectedCount: null, targetCount: 0 }],
		orderGaps: null,
	});
});

it.each(["valid", "nav", "kind", "locked", "cost", "listing", "asset", "etfShares", "taxFree", "declaredNoBasis"])(
	"validates saved distribution evidence over HTTP: %s",
	async (field) => {
		const statement = {
			currency: "CNY",
			policy: "saved",
			events: [
				{
					event_id: "1:2020-06-02",
					asset_class: "stock",
					instrument_id: 1,
					source_ticker: "600000.SH",
					source_snapshot_id: "source:shares",
					announcement_date: "2020-05-28",
					record_date: "2020-06-02",
					ex_date: "2020-06-03",
					pay_date: null,
					gross_per_share: 0,
					share_ratio: 0.5,
					listing_date: "2020-06-05",
					taxable_share_income: 0,
					share_tax_basis: "issuer:premium-capital",
					registered_quantity: 100,
				},
			],
			entries: [
				{
					event_id: "1:2020-06-02",
					day: "2020-06-03",
					kind: "receivable",
					amount: 100,
					quantity: 100,
					acquired: "2020-06-01",
				},
			],
			balances: [
				{
					trade_date: "2020-06-03",
					cash: 1000,
					available_cash: 1000,
					receivable: 100,
					tax_payable: 0,
					market_value: 900,
					nav: 2000,
					positions: [
						{
							instrument_id: 1,
							source_ticker: "600000.SH",
							quantity: 150,
							available_quantity: 100,
							locked_quantity: 50,
							average_cost: 8,
							total_cost: 1200,
							market_value: 900,
						},
					],
				},
			],
		};
		if (field === "asset") statement.events[0]!.asset_class = "unknown";
		if (field === "etfShares") statement.events[0]!.asset_class = "etf";
		if (field === "nav") statement.balances[0]!.nav = 2100;
		if (field === "kind") statement.entries[0]!.kind = "unknown";
		if (field === "locked") statement.balances[0]!.positions[0]!.locked_quantity = 0;
		if (field === "cost") statement.balances[0]!.positions[0]!.total_cost = 800;
		if (field === "listing") statement.events[0]!.listing_date = "2020-06-01";
		// 票 local-029 裁决 A：无税假设送转（应税所得 0）可无发行商声明；
		// 申报了应税所得则声明文本仍必须（fail-closed 方向不回退）。
		if (field === "taxFree") statement.events[0]!.share_tax_basis = "";
		if (field === "declaredNoBasis") {
			statement.events[0]!.taxable_share_income = 0.1;
			statement.events[0]!.share_tax_basis = "";
		}
		vi.stubGlobal(
			"fetch",
			vi.fn<typeof fetch>(async () =>
				Response.json({ data: { ...mockBacktestReport, dividend_statement: statement } }),
			),
		);
		if (field === "valid" || field === "taxFree") {
			const report = await fetchBacktestReport("run-1");
			expect(report.dividendStatement?.events[0]).toMatchObject({
				pay: null,
				shareRatio: 0.5,
				listing: "2020-06-05",
				shareTaxBasis: field === "taxFree" ? "" : "issuer:premium-capital",
			});
			expect(report.dividendStatement?.balances[0]?.positions[0]).toMatchObject({
				quantity: 150,
				availableQuantity: 100,
				lockedQuantity: 50,
				totalCost: 1200,
			});
		} else await expect(fetchBacktestReport("run-1")).rejects.toThrow("分红账本金额或来源不一致");
	},
);

it.each(["valid", "ratio", "dates", "kind"])(
	"validates saved share-conversion evidence over HTTP: %s",
	async (field) => {
		const statement = {
			currency: "CNY",
			policy: "saved",
			events: [],
			conversions: [
				{
					event_id: "2000941:2022-07-05",
					instrument_id: 2000941,
					source_ticker: "159941.SZ",
					source_snapshot_id: "config:etf-share-conversions:snap1",
					announcement_date: "2022-06-29",
					effective_date: "2022-07-05",
					ratio: 4,
					rounding_note: "1:4 whole split",
				},
			],
			entries: [
				{
					event_id: "2000941:2022-07-05",
					day: "2022-07-05",
					kind: "share_conversion",
					amount: 0,
					quantity: 300,
					acquired: "",
				},
			],
			balances: [
				{
					trade_date: "2022-07-05",
					cash: 9761.6,
					available_cash: 9761.6,
					receivable: 0,
					tax_payable: 0,
					market_value: 238.4,
					nav: 10000,
					positions: [
						{
							instrument_id: 2000941,
							source_ticker: "159941.SZ",
							quantity: 400,
							available_quantity: 400,
							locked_quantity: 0,
							average_cost: 0.596,
							total_cost: 238.4,
							market_value: 238.4,
						},
					],
				},
			],
		};
		if (field === "ratio") statement.conversions[0]!.ratio = 1;
		if (field === "dates") statement.conversions[0]!.announcement_date = "2022-07-05";
		if (field === "kind") statement.entries[0]!.kind = "share_conversion_typo";
		vi.stubGlobal(
			"fetch",
			vi.fn<typeof fetch>(async () =>
				Response.json({ data: { ...mockBacktestReport, dividend_statement: statement } }),
			),
		);
		if (field === "valid") {
			const report = await fetchBacktestReport("run-1");
			expect(report.dividendStatement?.conversions[0]).toMatchObject({
				eventId: "2000941:2022-07-05",
				ratio: 4,
				announcement: "2022-06-29",
				effective: "2022-07-05",
				roundingNote: "1:4 whole split",
			});
			expect(report.dividendStatement?.entries[0]?.kind).toBe("share_conversion");
		} else await expect(fetchBacktestReport("run-1")).rejects.toThrow("分红账本金额或来源不一致");
	},
);

describe("backtest API view-model boundaries", () => {
	it("keeps report scope and original provenance through mapping, with conservative legacy defaults", () => {
		const provenance = { strategy_version: "7", data_catalog_identities: ["snapshot:retained"] };
		const report = mapBacktestReport({
			...mockBacktestReport,
			strategy_promotion: provenance,
			pit_policy: { policy: "knowledge_date_fail_closed" },
			engine_version: "0.2.0",
			usage_context: {
				intended_use: "limited_historical_research",
				historical_availability: "not_certified",
				sample_pool: "recorded_input_union",
				input_instrument_ids: [510300],
				limitations: ["仅固定样本池"],
			},
		});
		expect(report.usageContext).toMatchObject({ inputInstrumentIds: [510300], limitations: ["仅固定样本池"] });
		expect(report.strategyPromotion).toEqual(provenance);
		expect(report.pitPolicy).toEqual({ policy: "knowledge_date_fail_closed" });
		expect(report.engineVersion).toBe("0.2.0");
		// 旧报告未记录 usage context 与引擎版本：映射为 null（展示层各自回落 legacy 说明），
		// 不以 legacy 常量冒充已记录事实
		const legacy = mapBacktestReport(mockBacktestReport);
		expect(legacy.usageContext).toBeNull();
		expect(legacy.engineVersion).toBeNull();
	});

	it("maps an incomplete report to explicit empty periods and unavailable statistics", () => {
		const report = mapBacktestReport({
			...mockBacktestReport,
			period: null,
			alpha_stats: null,
			aggregated_trade_stats: null,
		} as unknown as BacktestReportResponse);
		expect(report).toMatchObject({ periodStart: "", periodEnd: "", alphaStats: null, tradeStats: null });

		const firstRun = mockBacktestRuns[0];
		if (!firstRun) throw new Error("expected a backtest run fixture");
		expect(mapBacktestRun({ ...firstRun, benchmark_return: null } as RunResponse).benchmarkReturn).toBeNull();
	});

	it("maps derived yearly rows and fails closed on malformed year facts", () => {
		const yearly = [
			{
				year: 2014,
				start_nav: 1.0,
				end_nav: 1.1,
				period_return_rate: 0.1,
				max_drawdown_rate: -0.0833,
				trade_count: 2,
				total_fees: 12.5,
			},
		];
		const report = mapBacktestReport({
			...mockBacktestReport,
			yearly_performance: yearly,
		} as unknown as BacktestReportResponse);
		expect(report.yearlyPerformance).toEqual([
			{
				year: 2014,
				startNav: 1.0,
				endNav: 1.1,
				periodReturnPct: 10.0,
				maxDrawdownPct: -8.33,
				tradeCount: 2,
				totalFees: 12.5,
			},
		]);
		expect(report.yearlyDroppedRows).toBe(0);
		// 旧报告/无净值产物：yearly_performance 缺失映射为 null，不造行。
		expect(mapBacktestReport(mockBacktestReport).yearlyPerformance).toBeNull();
		expect(mapBacktestReport(mockBacktestReport).yearlyDroppedRows).toBe(0);
	});

	it("degrades per row on non-positive yearly nav endpoints instead of failing the whole report", () => {
		const valid = {
			year: 2014,
			start_nav: 1.0,
			end_nav: 1.1,
			period_return_rate: 0.1,
			max_drawdown_rate: -0.0833,
			trade_count: 2,
			total_fees: 12.5,
		};
		const degraded = mapBacktestReport({
			...mockBacktestReport,
			yearly_performance: [valid, { ...valid, year: 2015, start_nav: 0 }],
		} as unknown as BacktestReportResponse);
		// 单行净值端点非正：跳过该行，其余行照常映射并计数提示，不抛错。
		expect(degraded.yearlyPerformance).toEqual([
			{
				year: 2014,
				startNav: 1.0,
				endNav: 1.1,
				periodReturnPct: 10.0,
				maxDrawdownPct: -8.33,
				tradeCount: 2,
				totalFees: 12.5,
			},
		]);
		expect(degraded.yearlyDroppedRows).toBe(1);
		// 其余畸形年度事实（非净值端点）仍整体 fail closed。
		expect(() =>
			mapBacktestReport({
				...mockBacktestReport,
				yearly_performance: [{ ...valid, max_drawdown_rate: 0.01 }],
			} as unknown as BacktestReportResponse),
		).toThrow("年度表现响应无效");
	});

	it("preserves unavailable optional alpha evidence as explicit nulls", () => {
		const report = mapBacktestReport({
			...mockBacktestReport,
			alpha_stats: {
				...mockBacktestReport.alpha_stats,
				information_ratio: null,
				tracking_error: null,
				beta: null,
				alpha_annualized: null,
			},
		} as BacktestReportResponse);

		expect(report.alphaStats).toMatchObject({
			informationRatio: null,
			trackingError: null,
			beta: null,
			alphaAnnualized: null,
		});
	});

	it("fails closed when benchmark arrays and audit payload identity are absent", async () => {
		const fetchMock = vi.fn<typeof fetch>(async (input, init) => {
			const path = requestPath(capturedRequest([[input, init]])).split("?")[0];
			if (path === "/api/v1/backtests/runs/run-1/benchmark") {
				return Response.json({ data: { run_id: "run-1", dates: null, navs: null, benchmark_return: null } });
			}
			if (path === "/api/v1/backtests/runs/run-1/audit") {
				return Response.json({
					data: [
						{
							id: 1,
							run_id: "run-1",
							trade_date: "2026-09-04",
							record_type: "backtest.completed",
							created_at: "2026-09-04T00:00:00Z",
						},
					],
				});
			}
			throw new Error(`Unhandled backtest request ${path}`);
		});
		vi.stubGlobal("fetch", fetchMock);

		await expect(fetchBacktestBenchmark("run-1")).resolves.toEqual({
			runId: "run-1",
			dates: [],
			navs: [],
			benchmarkReturn: null,
		});
		await expect(fetchBacktestAudit("run-1")).resolves.toEqual([
			{
				id: 1,
				runId: "run-1",
				tradeDate: "2026-09-04",
				recordType: "backtest.completed",
				instrumentId: null,
				payload: {},
				createdAt: "2026-09-04T00:00:00Z",
			},
		]);
	});
});

it.each(["currency", "direction", "identity", "quantity"])(
	"rejects a malformed saved fee bill over HTTP: %s",
	async (field) => {
		const bill = {
			currency: "CNY",
			policy: "saved",
			rules_observed_at: "2026-11-09",
			source_ref: "fees",
			final_cash: 8994.97,
			fills: [
				{
					fill_id: "f",
					order_id: "o",
					instrument_id: 1,
					symbol: "600000.SSE",
					trade_date: "2014-01-02",
					direction: "buy",
					quantity: 100,
					price: 10,
					commission: 5,
					stamp_duty: 0,
					transfer_fee: 0.03,
					total_fee: 5.03,
					schedule: {
						instrument_id: 1,
						as_of_date: "2014-01-01",
						commission_rate: 0.0003,
						min_commission: 5,
						stamp_duty_rate: 0.001,
						transfer_fee_rate: 0,
						transfer_fee_per_share: 0.0003,
					},
				},
			],
		};
		const fill = bill.fills[0];
		if (!fill) throw new Error("missing test fill");
		if (field === "currency") bill.currency = "USD";
		if (field === "direction") fill.direction = "unknown";
		if (field === "identity") fill.schedule.instrument_id = 2;
		if (field === "quantity") fill.quantity = -100;
		vi.stubGlobal(
			"fetch",
			vi.fn<typeof fetch>(async () => Response.json({ data: { ...mockBacktestReport, fee_statement: bill } })),
		);
		await expect(fetchBacktestReport("bt-001")).rejects.toThrow("费用账单响应无效");
	},
);

it("preserves other statistics when undefined optional ratios are omitted by HTTP", async () => {
	vi.stubGlobal(
		"fetch",
		vi.fn<typeof fetch>(async () =>
			Response.json({
				data: {
					...mockBacktestReport,
					aggregated_trade_stats: {
						...mockBacktestReport.aggregated_trade_stats,
						profit_factor: undefined,
						avg_win_loss_ratio: undefined,
						total_trades: 3,
					},
				},
			}),
		),
	);
	const report = await fetchBacktestReport("bt-001");
	expect(report.tradeStats).toMatchObject({ totalTrades: 3, profitFactor: null, avgWinLossRatio: null });
});

it("distinguishes audit-confirmed frequency mismatch, missing reports and zero fills", () => {
	const [saved] = mockBacktestRuns;
	const entry = saved as RunResponse;
	expect(
		backtestReportNotice(
			mapBacktestRun({
				...entry,
				report_state: "missing",
				frequency_issue: "monthly",
			}),
		),
	).toBe("已证实调仓频率错配（原声明月频） · 原报告缺失");
	expect(backtestReportNotice(mapBacktestRun({ ...entry, report_state: "no_trades" }))).toBe("报告完整，无成交");
});

describe("Batch 2B backtest API controls (costConfig, cancel, poll, trades-by-date, tearsheet)", () => {
	it("submits createBacktestRun with full costConfig, confirmedWindow, and dataVersionId and rejects malformed responses", async () => {
		let capturedBody: Record<string, unknown> | null = null;
		vi.stubGlobal(
			"fetch",
			vi.fn<typeof fetch>(async (input, init) => {
				if (input instanceof Request) {
					capturedBody = (await input.clone().json()) as Record<string, unknown>;
				} else {
					capturedBody = JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>;
				}
				return Response.json(
					{
						data: { run_id: "bt-cost-1", strategy_id: "strat-a", status: "pending" },
					},
					{ status: 202 },
				);
			}),
		);

		const created = await createBacktestRun({
			strategyId: "strat-a",
			strategyVersion: 2,
			startDate: "2024-01-01",
			endDate: "2024-12-31",
			initialCash: 1_000_000,
			allowExperimental: false,
			historicalReconstruction: true,
			idempotencyKey: "idem-cost-1",
			dataVersionId: "snap-1",
			confirmedWindow: { startDate: "2024-01-02", endDate: "2024-12-31" },
			costConfig: {
				commissionRate: 0.00025,
				commissionMin: 5,
				stampDutyRate: 0.0005,
				slippageBps: 5,
				impactModel: "square_root",
				impactY: 0.25,
				maxAdvParticipation: 0.05,
				priceMode: "next_open",
			},
		});
		expect(created).toEqual({ runId: "bt-cost-1", status: "pending" });
		expect(capturedBody).toMatchObject({
			data_version_id: "snap-1",
			confirmed_window: { start_date: "2024-01-02", end_date: "2024-12-31" },
			cost_config: {
				commission_rate: 0.00025,
				commission_min: 5,
				impact_model: "square_root",
				impact_y: 0.25,
				max_adv_participation: 0.05,
				price_mode: "next_open",
			},
		});

		vi.stubGlobal(
			"fetch",
			vi.fn<typeof fetch>(async () =>
				Response.json({ data: { run_id: "bad id!", strategy_id: "wrong", status: "weird" } }, { status: 202 }),
			),
		);
		await expect(
			createBacktestRun({
				strategyId: "strat-a",
				strategyVersion: 2,
				startDate: "2024-01-01",
				endDate: "2024-12-31",
				initialCash: 1_000_000,
				allowExperimental: false,
				idempotencyKey: "idem-cost-2",
			}),
		).rejects.toThrow("回测提交响应无效");
	});

	it("cancels, polls with progress & abort, fetches trades by tradeDate, and maps full tearsheet analytics", async () => {
		const calls: string[] = [];
		let pollCount = 0;
		vi.stubGlobal(
			"fetch",
			vi.fn<typeof fetch>(async (input) => {
				const url = typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
				calls.push(url);
				if (url.endsWith("/cancel")) {
					return Response.json({ data: { run_id: "bt-poll-1", status: "cancelled" } });
				}
				if (url.includes("/trades")) {
					return Response.json({
						data: [
							{
								trade_date: "2024-11-09",
								instrument_id: 600519,
								symbol: "600519.SH",
								direction: "buy",
								entry_date: "2024-11-09",
								exit_date: "2024-11-09",
								entry_price: 1500,
								exit_price: 1500,
								quantity: 100,
								pnl: 0,
								commission: 5,
								stamp_duty: 0,
								transfer_fee: 0,
								slippage: 1.5,
								total_fee: 5,
							},
						],
					});
				}
				pollCount += 1;
				return Response.json({
					data: {
						...mockBacktestRuns[0],
						run_id: "bt-poll-1",
						status: pollCount >= 2 ? "completed" : "running",
						progress_pct: pollCount >= 2 ? 100 : 40,
					},
				});
			}),
		);

		const cancelled = await cancelBacktestRun("bt-poll-1");
		expect(cancelled).toEqual({ runId: "bt-poll-1", status: "cancelled" });

		const progressSeen: number[] = [];
		const finalRun = await pollBacktestRun("bt-poll-1", {
			intervalMs: 0,
			onProgress: (r) => progressSeen.push(r.progressPct),
		});
		expect(finalRun.status).toBe("completed");
		expect(progressSeen).toEqual([40, 100]);

		const abortCtrl = new AbortController();
		abortCtrl.abort();
		await expect(pollBacktestRun("bt-poll-1", { signal: abortCtrl.signal })).rejects.toBeDefined();
		expect(calls.some((u) => u.endsWith("/cancel"))).toBe(true);

		const trades = await fetchBacktestTradesByDate("bt-poll-1", "2024-11-09");
		expect(trades).toHaveLength(1);
		expect(trades[0]).toMatchObject({ symbol: "600519.SH", totalFee: 5, slippage: 1.5 });

		const rich = mapBacktestReport({
			...mockBacktestReport,
			trial_count: 15,
			dsr: 0.94,
			pbo: 0.14,
			tearsheet_analytics: {
				top_drawdowns: [
					{
						rank: 1,
						peak_date: "2024-02-01",
						trough_date: "2024-03-01",
						recovery_date: null,
						depth_pct: -9.5,
						underwater_days: 30,
						top_drag_instrument: null,
					},
				],
				monthly_returns: [{ year: 2024, months: { "1": 2.1 }, ytd_pct: 2.1 }],
				rolling_metrics: [
					{
						trade_date: "2024-06-01",
						rolling_sharpe_60d: null,
						rolling_sharpe_120d: null,
						rolling_beta_60d: null,
						rolling_excess_60d_pct: null,
					},
				],
				regime_performance: [
					{
						regime: "高波震荡",
						days: 60,
						annual_return_pct: 8.1,
						annual_volatility_pct: 18.0,
						sharpe: 0.45,
						max_drawdown_pct: -7.2,
						win_rate_pct: 52.0,
					},
				],
				capacity_curve: undefined,
			},
		} as unknown as BacktestReportResponse);
		expect(rich.trialCount).toBe(15);
		expect(rich.dsr).toBeCloseTo(0.94);
		expect(rich.pbo).toBeCloseTo(0.14);
		expect(rich.tearsheetAnalytics?.topDrawdowns[0]?.recoveryDate).toBeNull();
		expect(rich.tearsheetAnalytics?.capacityCurve).toEqual([]);
	});

	it("paginates fetchBacktestTradesByDate across multiple pages without truncating >200 fills", async () => {
		const makeRow = (idx: number) => ({
			trade_date: "2024-11-09",
			instrument_id: idx + 1,
			symbol: `000${String(idx + 1).padStart(3, "0")}.SZ`,
			direction: "buy",
			entry_date: "2024-11-09",
			exit_date: "2024-11-09",
			entry_price: 10,
			exit_price: 10,
			quantity: 100,
			pnl: 0,
			commission: 5,
			stamp_duty: 0,
			transfer_fee: 0,
			slippage: 0,
			total_fee: 5,
		});
		const calls: string[] = [];
		vi.stubGlobal(
			"fetch",
			vi.fn<typeof fetch>(async (input) => {
				const url = input instanceof Request ? input.url : String(input);
				calls.push(url);
				const parsed = new URL(url, "http://ditto.local");
				const offset = Number(parsed.searchParams.get("offset") ?? 0);
				const count = offset === 0 ? 200 : 50;
				return Response.json({
					data: Array.from({ length: count }, (_, i) => makeRow(offset + i)),
					pagination: { total: 250, offset, limit: 200 },
				});
			}),
		);
		const all = await fetchBacktestTradesByDate("run-big-day", "2024-11-09");
		expect(all).toHaveLength(250);
		expect(calls).toHaveLength(2);
		expect(calls[1]).toContain("offset=200");
	});
});
