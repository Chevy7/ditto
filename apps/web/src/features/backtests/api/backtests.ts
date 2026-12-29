import type { components } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";
import { isValidIsoCalendarDate } from "@/lib/iso-calendar-date";
import { isChildRun, isRerunFingerprint } from "../lib/recovery-intent";
import { studioValidation } from "../model/studio-validation";
import { readBacktestReport } from "./report";

type BacktestSubmission = {
	readonly signal?: AbortSignal;
	readonly strategyId: string;
	readonly idempotencyKey: string;
	readonly startDate: string;
	readonly endDate: string;
	readonly asOfDate?: string;
	readonly phase?: "PRE_OPEN" | "POST_CLOSE";
	readonly initialCash: number;
} & (
	| {
			readonly strategyVersion?: number;
			readonly costConfig?: BacktestCostConfigInput;
			readonly studioSpecHash?: never;
	  }
	| { readonly strategyVersion: number; readonly costConfig?: never; readonly studioSpecHash: string }
);

export async function createBacktestRun(input: BacktestSubmission) {
	const result = await apiClient.post("/api/v1/backtests/runs", {
		params: { header: { "Idempotency-Key": input.idempotencyKey } },
		...(input.signal ? { signal: input.signal } : {}),
		body: {
			strategy_id: input.strategyId,
			studio_validation: input.studioSpecHash !== undefined,
			...(input.studioSpecHash !== undefined ? { expected_spec_hash: input.studioSpecHash } : {}),
			...(input.strategyVersion !== undefined ? { strategy_version: input.strategyVersion } : {}),
			start_date: input.startDate,
			end_date: input.endDate,
			...(input.asOfDate ? { as_of_date: input.asOfDate } : {}),
			phase: input.phase ?? "POST_CLOSE",
			initial_cash: input.initialCash,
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
		result.strategy_id !== input.strategyId ||
		typeof result.run_id !== "string" ||
		!/^[a-zA-Z0-9_-]+$/.test(result.run_id)
	)
		throw new Error("无法确认任务编号及受理策略");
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
	VerifiedRerun,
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
		...(dto.report_availability ? { reportAvailability: dto.report_availability } : {}),
		...(dto.missing_artifacts && dto.missing_artifacts.length > 0 ? { missingArtifacts: dto.missing_artifacts } : {}),
		...(dto.rerun_mode ? { rerunMode: dto.rerun_mode } : {}),
	};
}

export interface FetchBacktestRunsParams {
	readonly strategyId?: string | undefined;
	readonly status?: string | undefined;
	readonly search?: string | undefined;
	readonly limit?: number | undefined;
	readonly offset?: number | undefined;
}

export async function fetchBacktestRuns(params?: FetchBacktestRunsParams): Promise<BacktestRun[]> {
	const hasParams =
		params &&
		(params.strategyId || params.status || params.search || params.limit !== undefined || params.offset !== undefined);
	const rows = await apiClient.get(
		"/api/v1/backtests/runs",
		hasParams
			? {
					params: {
						query: {
							...(params.strategyId ? { strategy_id: params.strategyId } : {}),
							...(params.status ? { status: params.status } : {}),
							...(params.search ? { search: params.search } : {}),
							...(params.limit !== undefined ? { limit: params.limit } : {}),
							...(params.offset !== undefined ? { offset: params.offset } : {}),
						},
					},
				}
			: undefined,
	);
	return rows.map(mapBacktestRun);
}

export async function fetchBacktestRunStatusCounts(params?: {
	readonly strategyId?: string | undefined;
	readonly search?: string | undefined;
}): Promise<Readonly<Record<string, number>>> {
	const hasParams = params && (params.strategyId || params.search);
	const counts = await apiClient.get(
		"/api/v1/backtests/runs/status-counts",
		hasParams
			? {
					params: {
						query: {
							...(params.strategyId ? { strategy_id: params.strategyId } : {}),
							...(params.search ? { search: params.search } : {}),
						},
					},
				}
			: undefined,
	);
	if (
		!counts ||
		typeof counts !== "object" ||
		Array.isArray(counts) ||
		Object.values(counts).some((count) => !Number.isSafeInteger(count) || count < 0) ||
		!Number.isSafeInteger(Object.values(counts).reduce((total, count) => total + count, 0))
	) {
		throw new Error("回测状态计数无效");
	}
	return counts;
}

export async function fetchBacktestRun(runId: string, signal?: AbortSignal): Promise<BacktestRun> {
	const dto = await apiClient.get("/api/v1/backtests/runs/{run_id}", {
		params: { path: { run_id: runId } },
		...(signal ? { signal } : {}),
	});
	if (dto.run_id !== runId) throw new Error("返回的运行编号与请求不一致");
	return mapBacktestRun(dto);
}

export async function cancelBacktestRun(runId: string): Promise<{ readonly runId: string; readonly status: string }> {
	const dto = await apiClient.post("/api/v1/backtests/runs/{run_id}/cancel", {
		params: { path: { run_id: runId } },
	});
	if (dto.run_id !== runId || dto.status !== "cancelled") throw new Error("取消回执与运行不符");
	return { runId: dto.run_id, status: dto.status };
}

export async function deleteBacktestRun(runId: string): Promise<boolean> {
	const receipt = await apiClient.delete("/api/v1/backtests/runs/{run_id}", {
		params: { path: { run_id: runId } },
	});
	return receipt.deleted;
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

type ReportWithValidation = BacktestReport & { readonly validation: ReturnType<typeof studioValidation> };
export function mapBacktestReport(dto: BacktestReportResponse): ReportWithValidation {
	const alpha = dto.alpha_stats;
	const trades = dto.aggregated_trade_stats;
	const dividends = dto.dividend_statement;
	const yearly = mapYearlyPerformance(dto.yearly_performance);
	const coverage = dto.coverage;
	if (dividends && dividends.currency !== "CNY") {
		throw new Error("分红账本仅支持 CNY 币种，请重新读取报告。");
	}
	if (dto.fee_statement != null && dto.fee_statement.currency !== "CNY") {
		throw new Error("费用账单响应无效；仅支持 CNY 币种，请重新读取报告。");
	}
	return {
		runId: dto.run_id,
		validation: studioValidation(dto),
		artifactCreatedAt: dto.artifact_created_at ?? null,
		benchmarkInstrumentId: dto.benchmark_instrument_id ?? null,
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

export async function fetchBacktestReport(runId: string, signal?: AbortSignal): Promise<ReportWithValidation> {
	return mapBacktestReport(await readBacktestReport(runId, signal));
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
	if (dto.run_id !== runId) throw new Error("基准不属于当前运行");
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

function tradePageTotal(
	pagination: components["schemas"]["PaginationResponse"] | null | undefined,
	count: number,
	offset: number,
	limit: number,
): number {
	if (pagination == null) {
		// Only a short first page proves the complete result without a total.
		if (offset === 0 && count < limit) return count;
		throw new Error("成交分页不一致");
	}
	const { total } = pagination;
	if (
		!Number.isSafeInteger(total) ||
		pagination.offset !== offset ||
		pagination.limit !== limit ||
		pagination.has_more !== offset + limit < total ||
		count > limit ||
		offset + count > total
	)
		throw new Error("成交分页不一致");
	if (count !== Math.min(limit, total - offset)) throw new Error("成交记录不完整");
	return total;
}

export async function fetchBacktestTrades(runId: string, offset: number, limit = 20, signal?: AbortSignal) {
	const { data: rows, pagination } = await apiClient.getPayload("/api/v1/backtests/runs/{run_id}/trades", {
		params: { path: { run_id: runId }, query: { offset, limit } },
		...(signal ? { signal } : {}),
	});
	const total = tradePageTotal(pagination, rows.length, offset, limit);
	return { trades: rows.map(mapBacktestTradeRecord), total, offset, limit };
}

const PINNED_DAY_TRADES_PAGE_SIZE = 100;
const PINNED_DAY_TRADES_MAX_ROWS = 5000;

export async function fetchBacktestTradesByDate(
	runId: string,
	tradeDate: string,
	signal?: AbortSignal,
): Promise<readonly BacktestTradeRecord[]> {
	const collected: BacktestTradeRecord[] = [];
	let total: number | undefined;
	do {
		const offset = collected.length;
		const { data: rows, pagination } = await apiClient.getPayload("/api/v1/backtests/runs/{run_id}/trades", {
			params: {
				path: { run_id: runId },
				query: { trade_date: tradeDate, limit: PINNED_DAY_TRADES_PAGE_SIZE, offset },
			},
			...(signal ? { signal } : {}),
		});
		if (rows.some((row) => row.trade_date !== tradeDate)) throw new Error("成交日期与固定日不一致");
		if (total !== undefined && pagination?.total !== total) throw new Error("当日成交分页不一致");
		total = tradePageTotal(pagination, rows.length, offset, PINNED_DAY_TRADES_PAGE_SIZE);
		if (total > PINNED_DAY_TRADES_MAX_ROWS) throw new Error("当日成交超过读取上限");
		collected.push(...rows.map(mapBacktestTradeRecord));
	} while (collected.length < total);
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

function validGeneration(value: number | null | undefined): value is number {
	return value != null && Number.isSafeInteger(value) && value > 0;
}

function rerunQualification(
	dto: components["schemas"]["BacktestRequestResponse"],
): Pick<BacktestRequest, "rerun" | "rerunReason"> {
	const mode = dto.available_rerun_mode;
	const generation = dto.current_generation;
	const fingerprint = dto.rerun_fingerprint;
	const original = dto.data_generation;
	const reason = dto.rerun_reason?.trim() ?? "";
	if (mode == null && dto.rerun_available !== true) return { rerun: null, rerunReason: reason };
	if (
		validGeneration(original) &&
		validGeneration(generation) &&
		isRerunFingerprint(fingerprint) &&
		reason &&
		((mode === "reproduce" &&
			dto.input_status === "ready" &&
			dto.rerun_available === true &&
			original === generation) ||
			(mode === "modified_rerun" && dto.input_status === "restricted" && dto.rerun_available === false))
	) {
		return { rerun: { mode, generation, fingerprint }, rerunReason: reason };
	}
	return { rerun: null, rerunReason: "无法核对复算条件。请重新读取原报告。" };
}

export async function fetchBacktestRequest(runId: string): Promise<BacktestRequest> {
	const dto = await apiClient.get("/api/v1/backtests/runs/{run_id}/request", {
		params: { path: { run_id: runId } },
	});
	if (dto.run_id !== runId) throw new Error("请求凭证与当前运行不符。请重新读取。");
	const comparison = dto.input_diff?.["parent_run_id"];
	const origin = dto.input_diff?.["origin"];
	const reason = dto.input_diff?.["reason"];
	const comparisonRunId = typeof comparison === "string" && comparison.trim() ? comparison : null;
	const inputDifference = typeof reason === "string" && reason.trim() ? reason : null;
	const summary = dto.participation_summary ?? null;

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
		clock:
			dto.as_of_date &&
			isValidIsoCalendarDate(dto.as_of_date) &&
			(dto.phase === "PRE_OPEN" || dto.phase === "POST_CLOSE")
				? { asOfDate: dto.as_of_date, phase: dto.phase }
				: null,
		comparisonRunId,
		...rerunQualification(dto),
		dataGeneration: validGeneration(dto.data_generation) ? dto.data_generation : null,
		differenceOrigin:
			comparisonRunId && inputDifference && (origin === "user" || origin === "system") ? origin : "unverified",
		inputDifference,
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

export async function retryBacktestRun(input: {
	readonly runId: string;
	readonly idempotencyKey: string;
	readonly rerun: VerifiedRerun | null;
}) {
	const dto = await apiClient.post("/api/v1/backtests/runs/{run_id}/retry", {
		params: {
			path: { run_id: input.runId },
			query: input.rerun
				? {
						mode: input.rerun.mode,
						expected_generation: input.rerun.generation,
						expected_rerun_fingerprint: input.rerun.fingerprint,
					}
				: {},
			header: { "Idempotency-Key": input.idempotencyKey },
		},
	});
	if (dto.parent_run_id !== input.runId || !isChildRun(dto.run_id, input.runId)) {
		throw new Error("无法核对新运行回执与原请求的关系。请用同一次请求重试。");
	}
	return { runId: dto.run_id };
}

export async function fetchBacktestParticipation(runId: string, identity: string, tradeDate: string, offset: number) {
	const dto = await apiClient.get("/api/v1/backtests/runs/{run_id}/participation", {
		params: { path: { run_id: runId }, query: { identity, trade_date: tradeDate, offset, limit: 100 } },
	});
	return {
		total: dto.total,
		factorCandidates: dto.factor_candidates,
		factorAvailable: dto.factor_available,
		items: dto.items.map((row) => ({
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
