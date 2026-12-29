import { afterEach, describe, expect, it, vi } from "vitest";
import { mockBacktestReport, mockBacktestRuns } from "@/mocks/fixtures/backtest";
import { capturedRequest, requestPath } from "@/test/request";
import { backtestReportNotice } from "../types";
import type { BacktestReportResponse, RunResponse } from "./backtests";
import {
	cancelBacktestRun,
	createBacktestRun,
	fetchAllBacktestTrades,
	fetchBacktestAudit,
	fetchBacktestBenchmark,
	fetchBacktestReport,
	fetchBacktestTradesByDate,
	mapBacktestReport,
	mapBacktestRun,
} from "./backtests";

afterEach(() => vi.unstubAllGlobals());

describe("single-track 5-block backtest submission transport", () => {
	it("submits createBacktestRun with StrategySpec version, QueryClock, and retry key", async () => {
		const fetchMock = vi.fn<typeof fetch>(async () =>
			Response.json({ data: { run_id: "run-1", strategy_id: "momentum", status: "pending" } }, { status: 202 }),
		);
		vi.stubGlobal("fetch", fetchMock);
		await expect(
			createBacktestRun({
				strategyId: "momentum",
				strategyVersion: 2,
				idempotencyKey: "request-key",
				startDate: "2026-11-30",
				endDate: "2026-12-07",
				asOfDate: "2026-12-07",
				phase: "POST_CLOSE",
				initialCash: 1_000_000,
			}),
		).resolves.toEqual({ runId: "run-1", status: "pending" });
		const sent = capturedRequest(fetchMock.mock.calls);
		expect(sent.headers.get("Idempotency-Key")).toBe("request-key");
		await expect(sent.json()).resolves.toEqual({
			strategy_id: "momentum",
			strategy_version: 2,
			studio_validation: false,
			start_date: "2026-11-30",
			end_date: "2026-12-07",
			as_of_date: "2026-12-07",
			phase: "POST_CLOSE",
			initial_cash: 1_000_000,
		});
	});
});

it("keeps the private studio bundle out of the backtest report view", async () => {
	vi.stubGlobal(
		"fetch",
		vi.fn<typeof fetch>(async () =>
			Response.json({ data: { ...mockBacktestReport, studio_result: { run_id: "bt-001", engine_track: "track2" } } }),
		),
	);
	const report = await fetchBacktestReport("bt-001");
	expect(report.runId).toBe("bt-001");
	expect(report.validation).toBeNull();
	expect(report).not.toHaveProperty("studioResult");
	expect(report).not.toHaveProperty("studio_result");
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

it.each(["valid", "taxFree"])("maps saved distribution evidence over HTTP: %s", async (field) => {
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
	if (field === "taxFree") statement.events[0]!.share_tax_basis = "";
	vi.stubGlobal(
		"fetch",
		vi.fn<typeof fetch>(async () =>
			Response.json({ data: { ...mockBacktestReport, run_id: "run-1", dividend_statement: statement } }),
		),
	);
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
});

it("maps saved share-conversion evidence over HTTP", async () => {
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
	vi.stubGlobal(
		"fetch",
		vi.fn<typeof fetch>(async () =>
			Response.json({ data: { ...mockBacktestReport, run_id: "run-1", dividend_statement: statement } }),
		),
	);
	const report = await fetchBacktestReport("run-1");
	expect(report.dividendStatement?.conversions[0]).toMatchObject({
		eventId: "2000941:2022-07-05",
		ratio: 4,
		announcement: "2022-06-29",
		effective: "2022-07-05",
		roundingNote: "1:4 whole split",
	});
	expect(report.dividendStatement?.entries[0]?.kind).toBe("share_conversion");
});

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

it("maps a saved fee bill over HTTP into camelCase ViewModel", async () => {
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
				symbol: "600000.SH",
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
	vi.stubGlobal(
		"fetch",
		vi.fn<typeof fetch>(async () => Response.json({ data: { ...mockBacktestReport, fee_statement: bill } })),
	);
	const report = await fetchBacktestReport("bt-001");
	expect(report.feeStatement?.fills[0]).toMatchObject({
		fillId: "f",
		instrumentId: 1,
		symbol: "600000.SH",
		totalFee: 5.03,
	});
});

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

describe("Batch 2B backtest API controls (costConfig, cancel, trades-by-date, tearsheet)", () => {
	it("submits createBacktestRun with full costConfig and QueryClock and rejects malformed responses", async () => {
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
			asOfDate: "2024-12-31",
			phase: "PRE_OPEN",
			initialCash: 1_000_000,
			idempotencyKey: "idem-cost-1",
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
			as_of_date: "2024-12-31",
			phase: "PRE_OPEN",
			cost_config: {
				commission_rate: 0.00025,
				commission_min: 5,
				impact_model: "square_root",
				impact_y: 0.25,
				max_adv_participation: 0.05,
				price_mode: "next_open",
			},
		});
	});

	it("cancels explicitly, fetches trades by tradeDate, and maps full tearsheet analytics", async () => {
		const calls: string[] = [];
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
				throw new Error(url);
			}),
		);

		const cancelled = await cancelBacktestRun("bt-poll-1");
		expect(cancelled).toEqual({ runId: "bt-poll-1", status: "cancelled" });

		expect(calls.filter((u) => u.endsWith("/cancel"))).toHaveLength(1);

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

	it("stops the trade export when a nonempty result makes no progress", async () => {
		const read = vi
			.fn<typeof fetch>()
			.mockResolvedValueOnce(
				Response.json({ data: [], pagination: { offset: 0, limit: 100, total: 1, has_more: false } }),
			);
		vi.stubGlobal("fetch", read);
		await expect(fetchAllBacktestTrades("run-big-day", 1)).rejects.toThrow("不完整");
		expect(read).toHaveBeenCalledTimes(1);
	});

	describe("fetchBacktestTradesByDate", () => {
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
		function serveTrades(
			total: number,
			missingFrom = Number.POSITIVE_INFINITY,
			nextPage?: { total?: number; offset?: number },
		) {
			const offsets: number[] = [];
			vi.stubGlobal(
				"fetch",
				vi.fn<typeof fetch>(async (input) => {
					const url = new URL(input instanceof Request ? input.url : String(input), "http://ditto.local");
					const offset = Number(url.searchParams.get("offset"));
					const limit = Number(url.searchParams.get("limit"));
					if (limit < 1 || limit > 100) return Response.json({ detail: "query.limit" }, { status: 422 });
					expect(url.pathname).toBe("/api/v1/backtests/runs/run-big-day/trades");
					expect(url.searchParams.get("trade_date")).toBe("2024-11-09");
					offsets.push(offset);
					const count = offset >= missingFrom ? 0 : Math.min(total - offset, limit);
					return Response.json({
						data: Array.from({ length: count }, (_, i) => makeRow(offset + i)),
						pagination: { total, offset, limit, has_more: offset + limit < total, ...(offset === 0 ? {} : nextPage) },
					});
				}),
			);
			return offsets;
		}

		it.each([0, 99, 100, 101, 250, 5000])("reads all %i fills in order within the API page limit", async (total) => {
			const offsets = serveTrades(total);
			const all = await fetchBacktestTradesByDate("run-big-day", "2024-11-09");
			expect(all.map((row) => row.instrumentId)).toEqual(Array.from({ length: total }, (_, i) => i + 1));
			expect(offsets).toEqual(Array.from({ length: Math.max(1, Math.ceil(total / 100)) }, (_, i) => i * 100));
		});

		const finalPage = { offset: 0, limit: 100, total: 100, has_more: false };
		it.each([
			{ count: 0, pagination: { ...finalPage, total: "0" } },
			{ count: 0, pagination: { ...finalPage, total: -1 } },
			{ count: 0, pagination: { ...finalPage, total: 0.5 } },
			{ count: 0, pagination: { ...finalPage, total: Number.MAX_SAFE_INTEGER + 1 } },
			{ count: 100, pagination: { ...finalPage, has_more: true } },
			{ count: 100, pagination: { ...finalPage, total: 101 } },
			{ count: 100, pagination: { ...finalPage, limit: 99 } },
			{ count: 100, pagination: { offset: 0, limit: 100, total: 100 } },
			{ count: 101, pagination: { ...finalPage, total: 101 } },
			{ count: 100, pagination: null },
		])("rejects inconsistent trade pagination %o without another request", async ({ count, pagination }) => {
			const data = Array.from({ length: count }, (_, i) => makeRow(i));
			const read = vi.fn<typeof fetch>().mockResolvedValueOnce(Response.json({ data, pagination }));
			vi.stubGlobal("fetch", read);
			await expect(fetchBacktestTradesByDate("run-big-day", "2024-11-09")).rejects.toThrow("分页不一致");
			expect(read).toHaveBeenCalledTimes(1);
		});

		it.each([{ total: 102 }, { offset: 0 }])("rejects a mismatched next page %o", async (pagination) => {
			serveTrades(101, undefined, pagination);
			await expect(fetchBacktestTradesByDate("run-big-day", "2024-11-09")).rejects.toThrow("不一致");
		});

		it("rejects a page from another pinned day before counting fees", async () => {
			vi.stubGlobal("fetch", async () =>
				Response.json({ data: [makeRow(0)], pagination: { offset: 0, total: 1, limit: 100, has_more: false } }),
			);
			await expect(fetchBacktestTradesByDate("run-big-day", "2024-11-08")).rejects.toThrow("日期");
		});

		it("rejects incomplete pages instead of reporting partial fills", async () => {
			serveTrades(101, 100);
			await expect(fetchBacktestTradesByDate("run-big-day", "2024-11-09")).rejects.toThrow("不完整");
		});

		it("rejects days beyond the row cap without returning a truncated fee total", async () => {
			const offsets = serveTrades(5001);
			await expect(fetchBacktestTradesByDate("run-big-day", "2024-11-09")).rejects.toThrow("上限");
			expect(offsets).toEqual([0]);
		});
	});

	it("rejects non-CNY dividend and fee statement currencies in mapBacktestReport", () => {
		expect(() =>
			mapBacktestReport({
				...(mockBacktestReport as unknown as BacktestReportResponse),
				dividend_statement: {
					currency: "USD",
					balances: [],
					events: [],
					entries: [],
				} as unknown as NonNullable<BacktestReportResponse["dividend_statement"]>,
			}),
		).toThrow(/CNY/);
		expect(() =>
			mapBacktestReport({
				...(mockBacktestReport as unknown as BacktestReportResponse),
				fee_statement: {
					currency: "HKD",
					policy: "cn",
					rules_observed_at: "2026-11-09",
					source_ref: "fee",
					final_cash: 1_000_000,
					fills: [],
				} as unknown as NonNullable<BacktestReportResponse["fee_statement"]>,
			}),
		).toThrow(/CNY/);
	});
});
