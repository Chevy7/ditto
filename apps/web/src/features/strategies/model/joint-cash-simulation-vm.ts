import type { JointCashSimulationResponse } from "../api/strategy-portfolios";

export interface JointCashSimulationViewModel {
	readonly realizedNettingSavingsCny: number;
	readonly nettingAlphaBps: number;
	readonly grossTurnover: number;
	readonly netTurnover: number;
	readonly nettedTotalReturn: number;
	readonly nettedSharpe: number;
	readonly gc001RepoIncomeCny: number;
	readonly gc001RealRateCoverageRatio: number;
	readonly realizedUnhedgedBeta: number | null;
	readonly realizedHedgedBeta: number | null;
	readonly peakLockedFuturesMarginCny: number;
	readonly marginCallCount: number;
	readonly futuresRollCount: number;
}

export function mapJointCashSimulationDtoToViewModel(dto: JointCashSimulationResponse): JointCashSimulationViewModel {
	return {
		realizedNettingSavingsCny: dto.realized_netting_savings_cny,
		nettingAlphaBps: dto.netting_alpha_bps,
		grossTurnover: dto.gross_turnover,
		netTurnover: dto.net_turnover,
		nettedTotalReturn: dto.netted_total_return,
		nettedSharpe: dto.netted_sharpe,
		gc001RepoIncomeCny: dto.gc001_repo_income_cny,
		gc001RealRateCoverageRatio: dto.gc001_real_rate_coverage_ratio ?? 0,
		realizedUnhedgedBeta: dto.realized_unhedged_beta ?? null,
		realizedHedgedBeta: dto.realized_hedged_beta ?? null,
		peakLockedFuturesMarginCny: dto.peak_locked_futures_margin_cny ?? 0,
		marginCallCount: dto.margin_call_events?.length ?? 0,
		futuresRollCount: dto.futures_roll_count ?? 0,
	};
}
