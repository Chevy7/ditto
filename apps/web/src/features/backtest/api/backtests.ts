import type { components } from "@/api/generated/schema";
import { pollAsyncTask } from "@/api/long-task";
import { apiClient } from "@/api/transport";
import { isValidDataVersionId } from "@/lib/data-version";
import { isValidIsoCalendarDate } from "@/lib/iso-calendar-date";

export async function fetchBacktestHistoricalPreview(input: {
	readonly strategyId: string;
	readonly strategyVersion: number;
	readonly dataVersionId: string;
	readonly startDate: string;
	readonly endDate: string;
	readonly historicalReconstruction: boolean;
	readonly allowExperimental: boolean;
	readonly preview?: boolean;
}) {
	const coverage = await apiClient.get("/api/v1/backtests/historical-coverage", {
		params: {
			query: {
				preview: input.preview ?? true,
				strategy_id: input.strategyId,
				strategy_version: input.strategyVersion,
				historical_reconstruction: input.historicalReconstruction,
				allow_experimental_data: input.allowExperimental,
				...(input.startDate && input.endDate ? { start_date: input.startDate, end_date: input.endDate } : {}),
				...(input.dataVersionId ? { data_version_id: input.dataVersionId } : {}),
			},
		},
	});
	const effectiveStart = coverage?.effective_start_date;
	const effectiveEnd = coverage?.effective_end_date;
	const suggestion = coverage?.suggested_window;
	if (
		!coverage ||
		!isValidIsoCalendarDate(coverage.end_date) ||
		!isValidDataVersionId(coverage.data_version_id) ||
		(coverage.start_date && !isValidIsoCalendarDate(coverage.start_date)) ||
		((effectiveStart != null || effectiveEnd != null) &&
			(!effectiveStart ||
				!effectiveEnd ||
				!isValidIsoCalendarDate(effectiveStart) ||
				!isValidIsoCalendarDate(effectiveEnd) ||
				effectiveStart > effectiveEnd ||
				effectiveStart < input.startDate ||
				effectiveEnd > input.endDate)) ||
		(input.preview === false && coverage.preview_only === true) ||
		(input.dataVersionId && coverage.data_version_id !== input.dataVersionId) ||
		(suggestion != null &&
			(coverage.eligible ||
				coverage.preview_only ||
				!isValidIsoCalendarDate(suggestion.start_date) ||
				!isValidIsoCalendarDate(suggestion.end_date) ||
				suggestion.start_date < input.startDate ||
				suggestion.end_date > input.endDate ||
				suggestion.start_date > suggestion.end_date ||
				!suggestion.discarded_sessions.length ||
				suggestion.discarded_sessions.some(
					(day) =>
						!isValidIsoCalendarDate(day) ||
						day < input.startDate ||
						day > input.endDate ||
						(day >= suggestion.start_date && day <= suggestion.end_date),
				)))
	) {
		throw new Error("规范数据覆盖响应无效。");
	}
	return coverage;
}

export async function createBacktestRun(input: {
	readonly strategyId: string;
	readonly strategyVersion: number;
	readonly idempotencyKey: string;
	readonly startDate: string;
	readonly endDate: string;
	readonly initialCash: number;
	readonly allowExperimental: boolean;
	readonly historicalReconstruction?: boolean;
	readonly dataVersionId?: string;
	readonly confirmedWindow?: { readonly startDate: string; readonly endDate: string };
	readonly costConfig?: BacktestCostConfigInput;
}) {
	const result = await apiClient.post("/api/v1/backtests/runs", {
		params: { header: { "Idempotency-Key": input.idempotencyKey } },
		body: {
			strategy_version: input.strategyVersion,
			strategy_id: input.strategyId,
			start_date: input.startDate,
			end_date: input.endDate,
			initial_cash: input.initialCash,
			allow_experimental_data: input.allowExperimental,
			historical_reconstruction: input.historicalReconstruction ?? false,
			...(input.dataVersionId ? { data_version_id: input.dataVersionId } : {}),
			...(input.confirmedWindow
				? {
						confirmed_window: {
							start_date: input.confirmedWindow.startDate,
							end_date: input.confirmedWindow.endDate,
						},
					}
				: {}),
			...(input.costConfig
				? {
						cost_config: {
							commission_rate: input.costConfig.commissionRate,
							commission_min: input.costConfig.commissionMin,
							stamp_duty_rate: input.costConfig.stampDutyRate,
							slippage_bps: input.costConfig.slippageBps,
							impact_model: input.costConfig.impactModel,
							...(input.costConfig.impactY !== undefined ? { impact_y: input.costConfig.impactY } : {}),
							...(input.costConfig.maxAdvParticipation !== undefined
								? { max_adv_participation: input.costConfig.maxAdvParticipation }
								: {}),
							...(input.costConfig.priceMode !== undefined ? { price_mode: input.costConfig.priceMode } : {}),
						},
					}
				: {}),
		},
	});
	if (
		!result ||
		typeof result.run_id !== "string" ||
		!/^[A-Za-z0-9._:-]+$/u.test(result.run_id) ||
		result.strategy_id !== input.strategyId ||
		!["pending", "running", "completed", "failed", "cancelled"].includes(result.status)
	) {
		throw new Error("回测提交响应无效；请重试以核对同一次提交。");
	}
	return { runId: result.run_id, status: result.status };
}

import type {
	BacktestAuditRecord,
	BacktestBenchmark,
	BacktestCostConfigInput,
	BacktestNavPoint,
	BacktestReport,
	BacktestRequest,
	BacktestRun,
	BacktestTradeRecord,
	BacktestYearlyRow,
	TearsheetAnalytics,
} from "../types";
import { legacyBacktestUsage } from "../types";

export type RunResponse = components["schemas"]["RunResponse"];
export type BacktestReportResponse = components["schemas"]["BacktestReportResponse"];
export type YearlyPerformanceResponse = components["schemas"]["YearlyPerformanceResponse"];
export type NavPointResponse = components["schemas"]["NavPointResponse"];
export type BenchmarkNavResponse = components["schemas"]["BenchmarkNavResponse"];
export type TradeResponse = components["schemas"]["TradeResponse"];
export type AuditRecordResponse = components["schemas"]["AuditRecordResponse"];

export function mapBacktestRun(dto: RunResponse): BacktestRun {
	return {
		runId: dto.run_id,
		strategyId: dto.strategy_id,
		strategyName: dto.strategy_name ?? null,
		strategyVersion: dto.strategy_version,
		mode: dto.mode,
		engineTrack: dto.engine_track ?? null,
		specHash: dto.spec_hash ?? null,
		status: dto.status,
		startedAt: dto.started_at,
		completedAt: dto.completed_at,
		startDate: dto.start_date ?? null,
		endDate: dto.end_date ?? null,
		errorMessage: dto.error_message,
		parentRunId: dto.parent_run_id,
		benchmarkReturn:
			dto.benchmark_return !== null && dto.benchmark_return !== undefined
				? Number((dto.benchmark_return * 100).toFixed(4))
				: null,
		annualizedReturn: dto.annualized_return ?? null,
		sharpeRatio: dto.sharpe_ratio ?? null,
		maxDrawdown: dto.max_drawdown ?? null,
		turnover: dto.turnover ?? null,
		totalCost: dto.total_cost ?? null,
		progressPct: dto.progress_pct,
		currentStep: dto.current_step,
		completedDays: dto.completed_days,
		totalDays: dto.total_days,
		...(dto.report_state ? { reportState: dto.report_state } : {}),
		...(dto.frequency_issue ? { frequencyIssue: dto.frequency_issue } : {}),
	};
}

export async function fetchBacktestRuns(): Promise<BacktestRun[]> {
	const rows = await apiClient.get("/api/v1/backtests/runs");
	return rows.map(mapBacktestRun);
}

export async function fetchBacktestRun(runId: string, signal?: AbortSignal): Promise<BacktestRun> {
	const dto = await apiClient.get("/api/v1/backtests/runs/{run_id}", {
		params: { path: { run_id: runId } },
		...(signal ? { signal } : {}),
	});
	return mapBacktestRun(dto);
}

export async function cancelBacktestRun(runId: string): Promise<{ readonly runId: string; readonly status: string }> {
	const dto = await apiClient.post("/api/v1/backtests/runs/{run_id}/cancel", {
		params: { path: { run_id: runId } },
	});
	return { runId: dto.run_id, status: dto.status };
}

export async function deleteBacktestRun(runId: string): Promise<boolean> {
	const receipt = await apiClient.delete("/api/v1/backtests/runs/{run_id}", {
		params: { path: { run_id: runId } },
	});
	return receipt.deleted;
}

export function pollBacktestRun(
	runId: string,
	options: {
		readonly signal?: AbortSignal;
		readonly intervalMs?: number;
		readonly onProgress?: (run: BacktestRun) => void;
		readonly cancelOnAbort?: boolean;
	} = {},
): Promise<BacktestRun> {
	const cancelOnAbort = options.cancelOnAbort ?? true;
	return pollAsyncTask<BacktestRun>({
		fetchStatus: (signal) => fetchBacktestRun(runId, signal),
		isTerminal: (run) => !["pending", "running"].includes(run.status),
		...(cancelOnAbort
			? {
					onCancel: async () => {
						await cancelBacktestRun(runId);
					},
				}
			: {}),
		...(options.onProgress ? { onProgress: options.onProgress } : {}),
		...(options.signal ? { signal: options.signal } : {}),
		intervalMs: options.intervalMs ?? 500,
	});
}

export function mapTearsheetAnalytics(
	dto: components["schemas"]["TearsheetAnalyticsResponse"] | null | undefined,
): TearsheetAnalytics | null {
	if (!dto) return null;
	return {
		topDrawdowns: dto.top_drawdowns.map((item) => ({
			rank: item.rank,
			peakDate: item.peak_date,
			troughDate: item.trough_date,
			recoveryDate: item.recovery_date ?? null,
			depthPct: item.depth_rate * 100,
			underwaterDays: item.underwater_days,
			topDragInstrument: item.top_drag_instrument ?? null,
		})),
		monthlyReturns: dto.monthly_returns.map((row) => ({
			year: row.year,
			months: Object.fromEntries(Object.entries(row.months).map(([k, v]) => [k, v == null ? null : v * 100])),
			ytdPct: row.ytd_rate * 100,
		})),
		rollingMetrics: dto.rolling_metrics.map((pt) => ({
			tradeDate: pt.trade_date,
			rollingSharpe60d: pt.rolling_sharpe_60d ?? null,
			rollingSharpe120d: pt.rolling_sharpe_120d ?? null,
			rollingBeta60d: pt.rolling_beta_60d ?? null,
			rollingExcess60dPct: pt.rolling_excess_60d_rate != null ? pt.rolling_excess_60d_rate * 100 : null,
		})),
		regimePerformance: dto.regime_performance.map((row) => ({
			regime: row.regime,
			days: row.days,
			annualReturnPct: row.annual_return_rate * 100,
			annualVolatilityPct: row.annual_volatility_rate * 100,
			sharpe: row.sharpe,
			maxDrawdownPct: row.max_drawdown_rate * 100,
			winRatePct: row.win_rate * 100,
		})),
		capacityCurve: (dto.capacity_curve ?? []).map((pt) => ({
			capitalCny: pt.capital_cny,
			annualReturnPct: pt.annual_return_rate * 100,
			sharpe: pt.sharpe,
			maxDrawdownPct: pt.max_drawdown_rate * 100,
			costDragPct: pt.cost_drag_rate * 100,
			advCappedOrders: pt.adv_capped_orders,
		})),
	};
}

function mapFinancialCoverage(
	rows: readonly components["schemas"]["BacktestFinancialCoverage"][] | null | undefined,
): BacktestRequest["financialCoverage"] {
	return (rows ?? []).map((row) => ({
		decisionDate: row.decision_date,
		knowledgeCutoff: row.knowledge_cutoff,
		members: row.candidate_count,
		eligibleCandidates: row.eligible_candidate_count ?? null,
		usable: row.common_count,
		statementQualification: row.statement_qualification ?? [],
	}));
}

export function mapBacktestReport(dto: BacktestReportResponse): BacktestReport {
	const alpha = dto.alpha_stats;
	const trades = dto.aggregated_trade_stats;
	const bill = dto.fee_statement;
	const dividends = dto.dividend_statement;
	const yearly = mapYearlyPerformance(dto.yearly_performance);
	const coverage = dto.coverage;
	if (
		dividends &&
		(dividends.currency !== "CNY" ||
			!Array.isArray(dividends.balances) ||
			!Array.isArray(dividends.events) ||
			!Array.isArray(dividends.entries) ||
			dividends.balances.some(
				(row) =>
					![row.cash, row.available_cash, row.receivable, row.tax_payable, row.market_value, row.nav].every(
						Number.isFinite,
					) ||
					Math.abs(row.cash + row.receivable + row.market_value - row.tax_payable - row.nav) > 0.00001 ||
					!Array.isArray(row.positions) ||
					row.positions.some(
						(p) =>
							!Number.isSafeInteger(p.instrument_id) ||
							p.instrument_id <= 0 ||
							!Number.isSafeInteger(p.quantity) ||
							p.quantity <= 0 ||
							!Number.isSafeInteger(p.available_quantity) ||
							p.available_quantity < 0 ||
							p.available_quantity > p.quantity ||
							!Number.isSafeInteger(p.locked_quantity) ||
							p.locked_quantity !== p.quantity - p.available_quantity ||
							!Number.isFinite(p.total_cost) ||
							Math.abs(p.total_cost - p.average_cost * p.quantity) > 0.00001 ||
							!Number.isFinite(p.average_cost) ||
							p.average_cost < 0 ||
							!Number.isFinite(p.market_value) ||
							p.market_value < 0,
					),
			) ||
			dividends.events.some(
				(event) =>
					(event.asset_class !== "stock" && event.asset_class !== "etf") ||
					(event.asset_class === "etf" && event.share_ratio !== 0) ||
					!Number.isSafeInteger(event.instrument_id) ||
					event.instrument_id <= 0 ||
					!event.source_snapshot_id ||
					!Number.isFinite(event.gross_per_share) ||
					event.gross_per_share < 0 ||
					!Number.isFinite(event.share_ratio) ||
					event.share_ratio < 0 ||
					event.gross_per_share + event.share_ratio <= 0 ||
					!Number.isFinite(event.taxable_share_income) ||
					event.taxable_share_income < 0 ||
					(event.share_ratio > 0 &&
						(!event.listing_date ||
							event.listing_date < event.ex_date ||
							// 票 local-029 裁决 A：无税假设（应税所得 0）不要求发行商声明，
							// 与 dividends.py 的 Distribution 校验保持同构。
							(event.taxable_share_income > 0 && !event.share_tax_basis))) ||
					!Number.isSafeInteger(event.registered_quantity) ||
					event.registered_quantity < 0,
			) ||
			dividends.entries.some(
				(entry) =>
					!Number.isFinite(entry.amount) ||
					![
						"receivable",
						"cash_payment",
						"tax_reserved",
						"tax_payment",
						"share_credit",
						"share_release",
						"share_tax_payment",
						"share_conversion",
					].includes(entry.kind),
			) ||
			(dividends.conversions ?? []).some(
				(conversion) =>
					!Number.isSafeInteger(conversion.instrument_id) ||
					conversion.instrument_id <= 0 ||
					!conversion.source_snapshot_id ||
					!conversion.event_id ||
					!Number.isFinite(conversion.ratio) ||
					conversion.ratio <= 0 ||
					conversion.ratio === 1 ||
					!(
						conversion.announcement_date &&
						conversion.effective_date &&
						conversion.announcement_date < conversion.effective_date
					) ||
					!conversion.rounding_note,
			))
	)
		throw new Error("分红账本金额或来源不一致，请重新读取报告。");
	if (
		bill != null &&
		(bill.currency !== "CNY" ||
			!Array.isArray(bill.fills) ||
			(bill.final_cash !== null && !Number.isFinite(bill.final_cash)) ||
			bill.fills.some(
				(fill) =>
					!fill ||
					!Number.isSafeInteger(fill.instrument_id) ||
					fill.instrument_id <= 0 ||
					fill.schedule?.instrument_id !== fill.instrument_id ||
					!["buy", "sell"].includes(fill.direction) ||
					!Number.isSafeInteger(fill.quantity) ||
					fill.quantity <= 0 ||
					fill.price <= 0 ||
					![
						fill.price,
						fill.commission,
						fill.stamp_duty,
						fill.transfer_fee,
						fill.total_fee,
						fill.schedule.commission_rate,
						fill.schedule.min_commission,
						fill.schedule.stamp_duty_rate,
						fill.schedule.transfer_fee_rate,
						fill.schedule.transfer_fee_per_share,
					].every((value) => Number.isFinite(value) && value >= 0),
			))
	) {
		throw new Error("费用账单响应无效；币种、成交方向、证券身份或金额不一致，请重新读取报告。");
	}
	return {
		runId: dto.run_id,
		coverage: coverage
			? {
					requestedStart: coverage.requested_start_date ?? null,
					requestedEnd: coverage.requested_end_date ?? null,
					effectiveStart: coverage.effective_start_date ?? null,
					effectiveEnd: coverage.effective_end_date ?? null,
					actualStart: coverage.actual_start_date ?? null,
					actualEnd: coverage.actual_end_date ?? null,
					plannedDays: coverage.planned_trading_days ?? null,
					completedDays: coverage.completed_trading_days ?? null,
					plannedSessions: coverage.planned_sessions ?? null,
					lastTrustedNav: coverage.last_trusted_nav ?? null,
					warmupSessions: coverage.warmup_sessions ?? null,
					warmupStart: coverage.warmup_start_date ?? null,
					plannedDecisions: coverage.planned_decisions ?? null,
					effectiveDecisions: coverage.effective_decisions ?? null,
					dataVersion: coverage.data_version_id ?? null,
					cutoff: coverage.information_cutoff ?? null,
					discardedSessions: coverage.discarded_sessions ?? null,
					terminalStatus: coverage.terminal_status,
					stopReason: coverage.stop_reason ?? null,
					limitations: coverage.limitations ?? [],
				}
			: null,
		decisionCoverage:
			dto.decision_coverage?.map((row) => ({
				date: row.trade_date,
				targetCount: row.target_count,
				requestedTopK: row.requested_top_k ?? null,
				rankedCount: row.ranked_count ?? null,
				selectedCount: row.selected_count ?? null,
			})) ?? null,
		orderGaps:
			dto.order_execution_gaps?.map((row) => ({
				date: row.trade_date,
				orderId: row.order_id,
				instrumentId: row.instrument_id,
				reason: row.reason,
				canRetry: row.can_retry,
			})) ?? null,
		skippedSessions: dto.skipped_sessions ?? null,
		financialCoverage: mapFinancialCoverage(dto.financial_coverage),
		benchmarkStatus: dto.benchmark_status ?? null,
		benchmarkGap: dto.benchmark_gap
			? {
					benchmarkId: dto.benchmark_gap.benchmark_instrument_id,
					benchmarkTicker: dto.benchmark_gap.benchmark_code ?? null,
					missingDates: dto.benchmark_gap.missing_dates,
				}
			: null,
		periodStart: dto.period?.["start"] ?? "",
		periodEnd: dto.period?.["end"] ?? "",
		initialCash: dto.initial_cash,
		finalNav: dto.final_nav,
		dividendStatement: dividends
			? {
					currency: dividends.currency,
					policy: dividends.policy,
					conversions: (dividends.conversions ?? []).map((conversion) => ({
						eventId: conversion.event_id,
						instrumentId: conversion.instrument_id,
						symbol: conversion.source_ticker || String(conversion.instrument_id),
						source: conversion.source_snapshot_id,
						announcement: conversion.announcement_date,
						effective: conversion.effective_date,
						ratio: conversion.ratio,
						roundingNote: conversion.rounding_note,
					})),
					events: dividends.events.map((event) => ({
						eventId: event.event_id,
						assetClass: event.asset_class,
						symbol: event.source_ticker || String(event.instrument_id),
						source: event.source_snapshot_id,
						announcement: event.announcement_date,
						record: event.record_date,
						ex: event.ex_date,
						pay: event.pay_date,
						shareRatio: event.share_ratio,
						listing: event.listing_date,
						taxableShareIncome: event.taxable_share_income,
						shareTaxBasis: event.share_tax_basis,
						grossPerShare: event.gross_per_share,
						quantity: event.registered_quantity,
					})),
					entries: dividends.entries.map((entry) => ({
						acquired: entry.acquired,
						eventId: entry.event_id,
						day: entry.day,
						kind: entry.kind,
						amount: entry.amount,
						quantity: entry.quantity,
					})),
					balances: dividends.balances.map((row) => ({
						day: row.trade_date,
						positions: row.positions.map((p) => ({
							instrumentId: p.instrument_id,
							quantity: p.quantity,
							availableQuantity: p.available_quantity,
							averageCost: p.average_cost,
							marketValue: p.market_value,
							totalCost: p.total_cost,
							lockedQuantity: p.locked_quantity,
							symbol: p.source_ticker,
						})),
						cash: row.cash,
						available: row.available_cash,
						receivable: row.receivable,
						tax: row.tax_payable,
						market: row.market_value,
						nav: row.nav,
					})),
				}
			: null,
		delistingValuation: dto.delisting_valuation
			? {
					asOf: dto.delisting_valuation.as_of,
					retainedValue: dto.delisting_valuation.retained_value,
					navAtZeroResidual: dto.delisting_valuation.nav_at_zero_residual,
					holdings: dto.delisting_valuation.holdings.map((holding) => ({
						instrumentId: holding.instrument_id,
						ticker: holding.ticker,
						delistedOn: holding.delisted_on,
						lastQuoteDate: holding.last_quote_date,
						valuationDate: holding.valuation_date,
						quantity: holding.quantity,
						mark: holding.mark,
						marketValue: holding.market_value,
						sourceSnapshotId: holding.source_snapshot_id,
					})),
				}
			: null,
		paidRights: (dto.paid_rights ?? []).map((issue) => ({
			issueId: issue.issue_id,
			recordDate: issue.record_date,
			paymentDate: issue.payment_date,
			policy: issue.policy,
			stage: issue.stage,
			registeredQuantity: issue.registered_quantity,
			wholeShareQuota: issue.whole_share_quota,
			subscriptionPrice: issue.subscription_price,
			paidCash: issue.paid_cash,
			allottedQuantity: issue.allotted_quantity,
			allocationDate: issue.allocation_date,
			sellableOn: issue.sellable_on,
			sourceSnapshotIds: issue.source_snapshot_ids,
		})),
		feeStatement: dto.fee_statement
			? {
					currency: dto.fee_statement.currency,
					policy: dto.fee_statement.policy,
					rulesObservedAt: dto.fee_statement.rules_observed_at,
					sourceRef: dto.fee_statement.source_ref,
					finalCash: dto.fee_statement.final_cash,
					fills: dto.fee_statement.fills.map((fill) => ({
						fillId: fill.fill_id,
						orderId: fill.order_id,
						instrumentId: fill.instrument_id,
						symbol: fill.symbol,
						tradeDate: fill.trade_date,
						direction: fill.direction,
						quantity: fill.quantity,
						price: fill.price,
						commission: fill.commission,
						stampDuty: fill.stamp_duty,
						transferFee: fill.transfer_fee,
						totalFee: fill.total_fee,
						schedule: {
							instrumentId: fill.schedule.instrument_id,
							asOfDate: fill.schedule.as_of_date,
							commissionRate: fill.schedule.commission_rate,
							minCommission: fill.schedule.min_commission,
							stampDutyRate: fill.schedule.stamp_duty_rate,
							transferFeeRate: fill.schedule.transfer_fee_rate,
							transferFeePerShare: fill.schedule.transfer_fee_per_share,
						},
					})),
				}
			: null,
		rebalanceFreq: dto.rebalance_freq,
		// null = 报告未记录引擎版本（旧报告），口径核对如实判「未记录」。
		engineVersion: dto.engine_version ?? null,
		yearlyPerformance: yearly?.rows ?? null,
		// 净值端点非正而被降级跳过的年度行数：其余行仍如实渲染，由年度表说明。
		yearlyDroppedRows: yearly?.dropped ?? 0,
		// null = 报告未记录 usage context（旧报告）：展示层各自回落 legacy 说明，
		// 口径核对据 null 如实判「未记录」，不以 legacy 常量冒充已记录事实。
		usageContext: dto.usage_context
			? {
					intendedUse: dto.usage_context.intended_use,
					historicalAvailability: dto.usage_context.historical_availability,
					samplePool: dto.usage_context.sample_pool,
					inputInstrumentIds: dto.usage_context.input_instrument_ids ?? [],
					limitations: dto.usage_context.limitations ?? legacyBacktestUsage.limitations,
				}
			: null,
		strategyPromotion: dto.strategy_promotion ?? null,
		pitPolicy: dto.pit_policy ?? null,
		tearsheetAnalytics: mapTearsheetAnalytics(dto.tearsheet_analytics),
		trialCount: dto.trial_count ?? null,
		dsr: dto.dsr ?? null,
		pbo: dto.pbo ?? null,
		alphaStats: alpha
			? {
					annualizedReturn: alpha.annualized_return,
					annualizedVolatility: alpha.annualized_volatility,
					sharpeRatio: alpha.sharpe_ratio,
					sortinoRatio: alpha.sortino_ratio,
					maxDrawdown: alpha.max_drawdown,
					maxDrawdownDurationDays: alpha.max_drawdown_duration_days,
					calmarRatio: alpha.calmar_ratio,
					informationRatio: alpha.information_ratio ?? null,
					trackingError: alpha.tracking_error ?? null,
					beta: alpha.beta ?? null,
					alphaAnnualized: alpha.alpha_annualized ?? null,
					totalTurnover: alpha.total_turnover,
					avgTurnoverPerRebalance: alpha.avg_turnover_per_rebalance,
					totalFees: alpha.total_fees,
					totalSlippage: alpha.total_slippage ?? null,
					netReturnAfterCost: alpha.net_return_after_cost,
					costDrag: alpha.cost_drag,
				}
			: null,
		tradeStats: trades
			? {
					totalTrades: trades.total_trades,
					longTrades: trades.long_trades,
					shortTrades: trades.short_trades,
					winTrades: trades.win_trades,
					lossTrades: trades.loss_trades,
					winRate: trades.win_rate,
					profitFactor: trades.profit_factor ?? null,
					avgWin: trades.avg_win,
					avgLoss: trades.avg_loss,
					avgWinLossRatio: trades.avg_win_loss_ratio ?? null,
					maxConsecutiveWins: trades.max_consecutive_wins,
					maxConsecutiveLosses: trades.max_consecutive_losses,
					avgHoldingDays: trades.avg_holding_days,
					medianHoldingDays: trades.median_holding_days,
					bestTrade: trades.best_trade,
					worstTrade: trades.worst_trade,
					avgTradeReturnPct: trades.avg_trade_return_rate * 100,
				}
			: null,
	};
}

function hasInvalidNavEndpoint(row: YearlyPerformanceResponse): boolean {
	// 净值端点非正/缺失的行是单行异常事实：跳过该行降级，不放大成整份报告不可读。
	return !Number.isFinite(row.start_nav) || row.start_nav <= 0 || !Number.isFinite(row.end_nav) || row.end_nav <= 0;
}

function mapYearlyPerformance(
	rows: readonly YearlyPerformanceResponse[] | null | undefined,
): { rows: readonly BacktestYearlyRow[]; dropped: number } | null {
	if (!rows) return null;
	const usable = rows.filter((row) => !hasInvalidNavEndpoint(row));
	const dropped = rows.length - usable.length;
	if (
		usable.some(
			(row) =>
				!Number.isSafeInteger(row.year) ||
				row.year < 1990 ||
				!Number.isFinite(row.period_return_rate) ||
				!Number.isFinite(row.max_drawdown_rate) ||
				row.max_drawdown_rate > 0 ||
				!Number.isSafeInteger(row.trade_count) ||
				row.trade_count < 0 ||
				!Number.isFinite(row.total_fees) ||
				row.total_fees < 0,
		)
	) {
		throw new Error("年度表现响应无效；请重新读取报告。");
	}
	return {
		rows: usable.map((row) => ({
			year: row.year,
			startNav: row.start_nav,
			endNav: row.end_nav,
			periodReturnPct: row.period_return_rate * 100,
			maxDrawdownPct: row.max_drawdown_rate * 100,
			tradeCount: row.trade_count,
			totalFees: row.total_fees,
		})),
		dropped,
	};
}

export async function fetchBacktestReport(runId: string): Promise<BacktestReport> {
	const dto = await apiClient.get("/api/v1/backtests/runs/{run_id}/report", {
		params: { path: { run_id: runId } },
	});
	return mapBacktestReport(dto);
}

export async function fetchBacktestNav(runId: string): Promise<BacktestNavPoint[]> {
	const rows = await apiClient.get("/api/v1/backtests/runs/{run_id}/nav", {
		params: { path: { run_id: runId }, query: { require_report: true } },
	});
	return rows.map((row) => ({ tradeDate: row.trade_date, nav: row.nav }));
}

export async function fetchBacktestBenchmark(runId: string): Promise<BacktestBenchmark> {
	const dto = await apiClient.get("/api/v1/backtests/runs/{run_id}/benchmark", {
		params: { path: { run_id: runId } },
	});
	return {
		runId: dto.run_id,
		dates: dto.dates ?? [],
		navs: dto.navs ?? [],
		benchmarkReturn:
			dto.benchmark_return !== null && dto.benchmark_return !== undefined
				? Number((dto.benchmark_return * 100).toFixed(4))
				: null,
	};
}

function mapBacktestTradeRecord(row: components["schemas"]["TradeResponse"]): BacktestTradeRecord {
	return {
		tradeDate: row.trade_date,
		instrumentId: row.instrument_id,
		symbol: row.symbol ?? null,
		direction: row.direction,
		entryDate: row.entry_date,
		exitDate: row.exit_date,
		entryPrice: row.entry_price,
		exitPrice: row.exit_price,
		quantity: row.quantity,
		pnl: row.pnl,
		commission: row.commission ?? null,
		stampDuty: row.stamp_duty ?? null,
		transferFee: row.transfer_fee ?? null,
		slippage: row.slippage ?? null,
		totalFee: row.total_fee ?? null,
	};
}

export async function fetchBacktestTrades(runId: string, offset: number, limit = 20, signal?: AbortSignal) {
	const { data: rows, pagination } = await apiClient.getPayload("/api/v1/backtests/runs/{run_id}/trades", {
		params: { path: { run_id: runId }, query: { offset, limit } },
		...(signal ? { signal } : {}),
	});
	if (
		!pagination ||
		pagination.offset !== offset ||
		pagination.limit !== limit ||
		!Number.isSafeInteger(pagination.total) ||
		pagination.total < offset ||
		rows.length !== Math.min(limit, pagination.total - offset)
	) {
		throw new Error("成交分页与记录总数不一致。");
	}
	return { trades: rows.map(mapBacktestTradeRecord), total: pagination.total, offset, limit };
}

const PINNED_DAY_TRADES_PAGE_SIZE = 200;
const PINNED_DAY_TRADES_MAX_ROWS = 5000;

export async function fetchBacktestTradesByDate(
	runId: string,
	tradeDate: string,
	signal?: AbortSignal,
): Promise<readonly BacktestTradeRecord[]> {
	const collected: BacktestTradeRecord[] = [];
	let offset = 0;
	while (offset < PINNED_DAY_TRADES_MAX_ROWS) {
		const { data: rows, pagination } = await apiClient.getPayload("/api/v1/backtests/runs/{run_id}/trades", {
			params: {
				path: { run_id: runId },
				query: { trade_date: tradeDate, limit: PINNED_DAY_TRADES_PAGE_SIZE, offset },
			},
			...(signal ? { signal } : {}),
		});
		collected.push(...rows.map(mapBacktestTradeRecord));
		const total = pagination && Number.isSafeInteger(pagination.total) ? pagination.total : null;
		if (rows.length === 0) break;
		if (total !== null) {
			if (collected.length >= total) break;
		} else if (rows.length < PINNED_DAY_TRADES_PAGE_SIZE) {
			break;
		}
		offset += rows.length;
	}
	return collected;
}

export async function fetchAllBacktestTrades(runId: string, total: number): Promise<BacktestTradeRecord[]> {
	const trades: BacktestTradeRecord[] = [];
	while (trades.length < total) {
		const page = await fetchBacktestTrades(runId, trades.length, 100);
		if (page.total !== total) throw new Error("导出期间成交记录发生变化，请刷新后重试。");
		trades.push(...page.trades);
	}
	return trades;
}

export async function fetchBacktestAudit(runId: string): Promise<BacktestAuditRecord[]> {
	const rows = await apiClient.get("/api/v1/backtests/runs/{run_id}/audit", {
		params: { path: { run_id: runId } },
	});
	return rows.map((row) => ({
		id: row.id,
		runId: row.run_id,
		tradeDate: row.trade_date,
		recordType: row.record_type,
		instrumentId: row.instrument_id ?? null,
		payload: row.payload ?? {},
		createdAt: row.created_at,
	}));
}

export async function fetchBacktestRequest(runId: string): Promise<BacktestRequest> {
	const dto = await apiClient.get("/api/v1/backtests/runs/{run_id}/request", {
		params: { path: { run_id: runId } },
	});
	if (
		!dto ||
		dto.run_id !== runId ||
		(dto.data_version_id != null && !isValidDataVersionId(dto.data_version_id)) ||
		!["historical_reconstruction", "limited_historical_research", "strict_snapshot_replay", "unclassified"].includes(
			dto.purpose,
		) ||
		!["pending", "ready", "blocked", "restricted", "unrecorded"].includes(dto.input_status)
	) {
		throw new Error("请求来源响应无效；请重试读取本次运行。");
	}
	const summary = dto.participation_summary ?? null;
	if (
		summary &&
		(!/^[a-f0-9]{64}$/u.test(summary.identity) ||
			!Number.isSafeInteger(summary.rows) ||
			summary.rows < 0 ||
			!summary.statuses ||
			Object.values(summary.statuses).some((count) => !Number.isSafeInteger(count) || count < 0) ||
			Object.values(summary.statuses).reduce((sum, count) => sum + count, 0) !== summary.rows ||
			(summary.rows > 0 && (!summary.start_date || !summary.end_date || summary.start_date > summary.end_date)))
	) {
		throw new Error("逐日参与摘要无效；请重试读取本次运行。");
	}

	return {
		runId: dto.run_id,
		purpose: dto.purpose,
		startDate: dto.start_date ?? null,
		endDate: dto.end_date ?? null,
		effectiveStartDate: dto.effective_start_date ?? null,
		effectiveEndDate: dto.effective_end_date ?? null,
		discardedSessions: dto.discarded_sessions ?? null,
		initialCash: dto.initial_cash ?? null,
		universe: dto.universe,
		inputStatus: dto.input_status,
		frozenAt: dto.frozen_at,
		dataVersionId: dto.data_version_id ?? null,
		rerunAvailable: dto.rerun_available === true,
		reason: dto.reason,
		members: dto.members ?? [],
		limitations: dto.limitations ?? [],
		financialCoverage: mapFinancialCoverage(dto.financial_coverage),
		participationSummary: summary
			? {
					identity: summary.identity,
					rows: summary.rows,
					start: summary.start_date,
					end: summary.end_date,
					statuses: summary.statuses,
				}
			: null,
		sources: (dto.sources ?? []).map((source) => ({
			dataset: source.dataset,
			source: source.source,
			snapshotId: source.snapshot_id,
			checksum: source.checksum,
			startDate: source.request_start,
			endDate: source.request_end,
			receivedAt: source.received_at,
			observedAt: source.observed_at,
			rows: source.rows,
			verified: source.verified,
			canonicalChecksum: source.canonical_checksum ?? null,
			isVerifiedEmpty: source.snapshot_layer === "verified_empty_provider_observation" && source.verified,
			ticker: source.source_ticker ?? null,
		})),
		issuerNotices: (dto.issuer_notices ?? []).map((notice) => ({
			dataset: notice.dataset,
			source: notice.source,
			snapshotId: notice.snapshot_id,
			checksum: notice.checksum,
			receivedAt: notice.received_at,
			observedAt: notice.observed_at,
			verified: notice.verified,
			url: notice.notice_url,
			knowledgeDate: notice.knowledge_date,
			ticker: notice.source_ticker ?? null,
			treatment: notice.treatment ?? null,
			exDate: notice.ex_date ?? null,
			recordDate: notice.record_date ?? null,
			providerListingDate: notice.provider_listing_date ?? null,
			providerShareRatio: notice.provider_share_ratio ?? null,
			ordinaryHolderCash: notice.ordinary_holder_cash ?? null,
			ordinaryHolderShareRatio: notice.ordinary_holder_share_ratio ?? null,
			referenceCash: notice.reference_cash ?? null,
			referenceShareRatio: notice.reference_share_ratio ?? null,
			anchorDate: notice.anchor_date ?? null,
			anchorClose: notice.anchor_close ?? null,
			referenceClose: notice.reference_close ?? null,
		})),
	};
}

export async function retryBacktestRun(input: { readonly runId: string; readonly idempotencyKey: string }) {
	const dto = await apiClient.post("/api/v1/backtests/runs/{run_id}/retry", {
		params: { path: { run_id: input.runId }, header: { "Idempotency-Key": input.idempotencyKey } },
	});
	if (
		!dto ||
		typeof dto.run_id !== "string" ||
		!/^[A-Za-z0-9._:-]+$/u.test(dto.run_id) ||
		dto.parent_run_id !== input.runId ||
		!["pending", "running", "completed", "failed", "cancelled"].includes(dto.status)
	) {
		throw new Error("恢复响应无效；请重试核对同一次恢复。");
	}
	return { runId: dto.run_id };
}

export async function fetchBacktestParticipation(runId: string, identity: string, tradeDate: string, offset: number) {
	const dto = await apiClient.get("/api/v1/backtests/runs/{run_id}/participation", {
		params: { path: { run_id: runId }, query: { identity, trade_date: tradeDate, offset, limit: 100 } },
	});
	if (
		!dto ||
		dto.identity !== identity ||
		dto.offset !== offset ||
		(dto.factor_candidates == null) !== (dto.factor_available == null) ||
		(dto.factor_candidates != null &&
			(!Number.isSafeInteger(dto.factor_candidates) ||
				dto.factor_candidates < 0 ||
				dto.factor_available == null ||
				!Number.isSafeInteger(dto.factor_available) ||
				dto.factor_available < 0 ||
				dto.factor_available > dto.factor_candidates)) ||
		!Number.isSafeInteger(dto.total) ||
		dto.total < 0 ||
		!Array.isArray(dto.items) ||
		dto.items.length > 100 ||
		dto.items.some((row) => row.trade_date !== tradeDate) ||
		dto.items.length !== Math.min(100, Math.max(0, dto.total - offset))
	) {
		throw new Error("逐日参与分页响应无效；请重开请求。");
	}
	const participation = dto.items;
	if (
		!Array.isArray(participation) ||
		participation.some(
			(row) =>
				!row ||
				!Number.isSafeInteger(row.instrument_id) ||
				row.instrument_id <= 0 ||
				typeof row.symbol !== "string" ||
				!row.symbol ||
				typeof row.trade_date !== "string" ||
				!/^\d{4}-\d{2}-\d{2}$/u.test(row.trade_date) ||
				![
					"eligible",
					"outside_universe",
					"not_listed",
					"delisted",
					"warmup",
					"listing_rule_unavailable",
					"suspended",
					"zero_volume",
				].includes(row.status) ||
				!Number.isSafeInteger(row.warmup_available) ||
				row.warmup_available < 0 ||
				!Number.isSafeInteger(row.warmup_required) ||
				row.warmup_required < 0 ||
				(row.evaluated !== undefined && typeof row.evaluated !== "boolean") ||
				(row.execution_rule != null && typeof row.execution_rule !== "string") ||
				(row.execution_gap != null && typeof row.execution_gap !== "string") ||
				(row.missing_factors != null && typeof row.missing_factors !== "string"),
		) ||
		new Set(participation.map((row) => `${row.trade_date}:${row.instrument_id}`)).size !== participation.length
	) {
		throw new Error("逐日参与记录无效；请重试读取本次运行。");
	}
	return {
		total: dto.total,
		factorCandidates: dto.factor_candidates,
		factorAvailable: dto.factor_available,
		items: participation.map((row) => ({
			instrumentId: row.instrument_id,
			symbol: row.symbol,
			tradeDate: row.trade_date,
			status: row.status,
			warmupAvailable: row.warmup_available,
			warmupRequired: row.warmup_required,
			evaluated: row.evaluated ?? false,
			executionRule: row.execution_rule ?? null,
			missingFactors: row.missing_factors,
			executionGap: row.execution_gap,
		})),
	};
}
