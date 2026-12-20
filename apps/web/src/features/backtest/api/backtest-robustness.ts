import type { components } from "@/api/generated/schema";
import { apiClient, LONG_API_TIMEOUT_MS } from "@/api/transport";

export type RobustnessAssetClass = components["schemas"]["AssetClassParam"];
export type RobustnessRebalanceFreq = components["schemas"]["RebalanceFreqParam"];
export type RobustnessPriceMode = components["schemas"]["PriceModeParam"];
export type RebalanceRobustnessGrade = components["schemas"]["RebalanceTimingSensitivityResponse"]["robustness_grade"];
export type CostBreakevenStatus = components["schemas"]["CostSensitivityResponse"]["breakeven_status"];

export type RebalanceTimingSlot = {
	readonly slotIndex: number;
	readonly weekdayLabel: string;
	readonly annualReturnPct: number;
	readonly totalReturnPct: number;
	readonly sharpe: number;
	readonly maxDrawdownPct: number;
	readonly calmar: number;
	readonly totalTurnover: number;
	readonly rebalanceCount: number;
	readonly navPreview: readonly number[];
};

export type RebalanceTimingSensitivityResult = {
	readonly strategyId: string | null;
	readonly rebalanceFreq: string;
	readonly slots: readonly RebalanceTimingSlot[];
	readonly sharpeMean: number;
	readonly sharpeStd: number;
	readonly sharpeMin: number;
	readonly sharpeMax: number;
	readonly sharpeRange: number;
	readonly annualReturnMeanPct: number;
	readonly annualReturnStdPct: number;
	readonly annualReturnRangePct: number;
	readonly maxDrawdownWorstPct: number;
	readonly bestSlotIndex: number;
	readonly worstSlotIndex: number;
	readonly robustnessGrade: RebalanceRobustnessGrade;
	readonly assessmentNote: string;
	readonly elapsedMs: number;
};

export type CostSensitivityPoint = {
	readonly multiplier: number;
	readonly baseSlippageBps: number;
	readonly impactY: number;
	readonly totalReturnPct: number;
	readonly annualReturnPct: number;
	readonly sharpe: number;
	readonly maxDrawdownPct: number;
	readonly calmar: number;
	readonly totalTurnover: number;
	readonly totalFees: number;
	readonly totalSlippage: number;
	readonly costDragPct: number;
	readonly navPreview: readonly number[];
};

export type CostSensitivityResult = {
	readonly strategyId: string | null;
	readonly points: readonly CostSensitivityPoint[];
	readonly breakevenCostMultiple: number | null;
	readonly breakevenStatus: CostBreakevenStatus;
	readonly baselineSharpe: number;
	readonly worstSharpe: number;
	readonly elapsedMs: number;
};

export type BootstrapQuantiles = {
	readonly p01: number;
	readonly p05: number;
	readonly p50: number;
	readonly p95: number;
	readonly p99: number;
	readonly mean: number;
	readonly std: number;
};

export type BlockBootstrapResult = {
	readonly source: string;
	readonly runId: string | null;
	readonly seed: number;
	readonly blockSize: number;
	readonly effectiveBlockSize: number;
	readonly nSamples: number;
	readonly nObservations: number;
	readonly initialNav: number;
	readonly observedMaxDrawdownPct: number;
	readonly observedTerminalReturnPct: number;
	readonly observedTerminalNav: number;
	readonly observedSharpe: number;
	readonly observedLag1Autocorr: number;
	readonly bootstrapMeanLag1Autocorr: number;
	readonly probLoss: number;
	readonly maxDrawdownPct: BootstrapQuantiles;
	readonly terminalReturnPct: BootstrapQuantiles;
	readonly terminalNav: BootstrapQuantiles;
	readonly sharpe: BootstrapQuantiles;
	readonly elapsedMs: number;
};

export interface RobustnessStrategyRunInput {
	readonly startDate: string;
	readonly endDate: string;
	readonly asOfDate?: string | null;
	readonly strategyId?: string | null;
	readonly expression?: string | null;
	readonly assetClass?: RobustnessAssetClass;
	readonly rebalanceFreq?: RobustnessRebalanceFreq;
	readonly rebalanceIntervalDays?: number | null;
	readonly priceMode?: RobustnessPriceMode;
	readonly topK?: number;
	readonly initialCash?: number;
	readonly baseSlippageBps?: number;
	readonly impactY?: number;
	readonly commissionRate?: number;
	readonly stampDutyRate?: number;
	readonly transferFeeRate?: number;
	readonly maxAdvParticipation?: number;
}

export interface RebalanceTimingInput extends RobustnessStrategyRunInput {
	readonly slots?: readonly number[];
}

export interface CostSensitivityInput extends RobustnessStrategyRunInput {
	readonly multipliers?: readonly number[];
}

export interface BlockBootstrapInput {
	readonly runId?: string | null;
	readonly dailyReturns?: readonly number[] | null;
	readonly blockSize?: number;
	readonly nSamples?: number;
	readonly seed?: number;
	readonly initialNav?: number;
}

function buildSharedRunFields(input: RobustnessStrategyRunInput) {
	const assetClass = input.assetClass ?? "stock";
	const isEtf = assetClass === "etf";
	return {
		start_date: input.startDate,
		end_date: input.endDate,
		asset_class: assetClass,
		rebalance_freq: input.rebalanceFreq ?? "weekly",
		price_mode: input.priceMode ?? "next_open",
		top_k: input.topK ?? 20,
		initial_cash: input.initialCash ?? 1_000_000,
		base_slippage_bps: input.baseSlippageBps ?? 2,
		impact_y: input.impactY ?? 0.25,
		commission_rate: input.commissionRate ?? 0.0003,
		stamp_duty_rate: input.stampDutyRate ?? (isEtf ? 0 : 0.0005),
		transfer_fee_rate: input.transferFeeRate ?? (isEtf ? 0 : 0.00001),
		max_adv_participation: input.maxAdvParticipation ?? 0.05,
		...(input.asOfDate ? { as_of_date: input.asOfDate } : {}),
		...(input.strategyId ? { strategy_id: input.strategyId } : {}),
		...(input.expression ? { expression: input.expression } : {}),
		...(input.rebalanceIntervalDays !== undefined ? { rebalance_interval_days: input.rebalanceIntervalDays } : {}),
	};
}

function mapQuantiles(dto: components["schemas"]["BootstrapQuantilesResponse"]): BootstrapQuantiles {
	return {
		p01: dto.p01,
		p05: dto.p05,
		p50: dto.p50,
		p95: dto.p95,
		p99: dto.p99,
		mean: dto.mean,
		std: dto.std,
	};
}

function rateToPct(rate: number): number {
	return Number((rate * 100).toFixed(6));
}

function mapRateQuantilesAsPct(dto: components["schemas"]["BootstrapQuantilesResponse"]): BootstrapQuantiles {
	return {
		p01: rateToPct(dto.p01),
		p05: rateToPct(dto.p05),
		p50: rateToPct(dto.p50),
		p95: rateToPct(dto.p95),
		p99: rateToPct(dto.p99),
		mean: rateToPct(dto.mean),
		std: rateToPct(dto.std),
	};
}

export async function runRebalanceTimingSensitivity(
	input: RebalanceTimingInput,
	signal?: AbortSignal,
): Promise<RebalanceTimingSensitivityResult> {
	const dto = await apiClient.post("/api/v1/backtests/rebalance-timing-sensitivity", {
		body: {
			...buildSharedRunFields(input),
			...(input.slots && input.slots.length > 0 ? { slots: [...input.slots] } : {}),
		},
		timeoutMs: LONG_API_TIMEOUT_MS,
		...(signal ? { signal } : {}),
	});

	return {
		strategyId: dto.strategy_id,
		rebalanceFreq: dto.rebalance_freq,
		slots: dto.slots.map((slot) => ({
			slotIndex: slot.slot_index,
			weekdayLabel: slot.weekday_label,
			annualReturnPct: rateToPct(slot.annual_return_rate),
			totalReturnPct: rateToPct(slot.total_return_rate),
			sharpe: slot.sharpe,
			maxDrawdownPct: rateToPct(slot.max_drawdown_rate),
			calmar: slot.calmar,
			totalTurnover: slot.total_turnover,
			rebalanceCount: slot.rebalance_count,
			navPreview: slot.nav_preview,
		})),
		sharpeMean: dto.sharpe_mean,
		sharpeStd: dto.sharpe_std,
		sharpeMin: dto.sharpe_min,
		sharpeMax: dto.sharpe_max,
		sharpeRange: dto.sharpe_range,
		annualReturnMeanPct: rateToPct(dto.annual_return_mean_rate),
		annualReturnStdPct: rateToPct(dto.annual_return_std_rate),
		annualReturnRangePct: rateToPct(dto.annual_return_range_rate),
		maxDrawdownWorstPct: rateToPct(dto.max_drawdown_worst_rate),
		bestSlotIndex: dto.best_slot_index,
		worstSlotIndex: dto.worst_slot_index,
		robustnessGrade: dto.robustness_grade,
		assessmentNote: dto.assessment_note,
		elapsedMs: dto.elapsed_ms,
	};
}

export async function runCostSensitivity(
	input: CostSensitivityInput,
	signal?: AbortSignal,
): Promise<CostSensitivityResult> {
	const dto = await apiClient.post("/api/v1/backtests/cost-sensitivity", {
		body: {
			...buildSharedRunFields(input),
			...(input.multipliers && input.multipliers.length >= 2 ? { multipliers: [...input.multipliers] } : {}),
		},
		timeoutMs: LONG_API_TIMEOUT_MS,
		...(signal ? { signal } : {}),
	});

	return {
		strategyId: dto.strategy_id,
		points: dto.points.map((pt) => ({
			multiplier: pt.multiplier,
			baseSlippageBps: pt.base_slippage_bps,
			impactY: pt.impact_y,
			totalReturnPct: rateToPct(pt.total_return_rate),
			annualReturnPct: rateToPct(pt.annual_return_rate),
			sharpe: pt.sharpe,
			maxDrawdownPct: rateToPct(pt.max_drawdown_rate),
			calmar: pt.calmar,
			totalTurnover: pt.total_turnover,
			totalFees: pt.total_fees,
			totalSlippage: pt.total_slippage,
			costDragPct: rateToPct(pt.cost_drag_rate),
			navPreview: pt.nav_preview,
		})),
		breakevenCostMultiple: dto.breakeven_cost_multiple,
		breakevenStatus: dto.breakeven_status,
		baselineSharpe: dto.baseline_sharpe,
		worstSharpe: dto.worst_sharpe,
		elapsedMs: dto.elapsed_ms,
	};
}

export async function runBlockBootstrap(
	input: BlockBootstrapInput,
	signal?: AbortSignal,
): Promise<BlockBootstrapResult> {
	const dto = await apiClient.post("/api/v1/backtests/block-bootstrap", {
		body: {
			block_size: input.blockSize ?? 10,
			n_samples: input.nSamples ?? 1000,
			seed: input.seed ?? 42,
			initial_nav: input.initialNav ?? 1,
			...(input.runId ? { run_id: input.runId } : {}),
			...(input.dailyReturns && input.dailyReturns.length >= 2 ? { daily_returns: [...input.dailyReturns] } : {}),
		},
		timeoutMs: LONG_API_TIMEOUT_MS,
		...(signal ? { signal } : {}),
	});

	return {
		source: dto.source,
		runId: dto.run_id,
		seed: dto.seed,
		blockSize: dto.block_size,
		effectiveBlockSize: dto.effective_block_size,
		nSamples: dto.n_samples,
		nObservations: dto.n_observations,
		initialNav: dto.initial_nav,
		observedMaxDrawdownPct: rateToPct(dto.observed_max_drawdown_rate),
		observedTerminalReturnPct: rateToPct(dto.observed_terminal_return_rate),
		observedTerminalNav: dto.observed_terminal_nav,
		observedSharpe: dto.observed_sharpe,
		observedLag1Autocorr: dto.observed_lag1_autocorr,
		bootstrapMeanLag1Autocorr: dto.bootstrap_mean_lag1_autocorr,
		probLoss: dto.prob_loss,
		maxDrawdownPct: mapRateQuantilesAsPct(dto.max_drawdown_rate),
		terminalReturnPct: mapRateQuantilesAsPct(dto.terminal_return_rate),
		terminalNav: mapQuantiles(dto.terminal_nav),
		sharpe: mapQuantiles(dto.sharpe),
		elapsedMs: dto.elapsed_ms,
	};
}
