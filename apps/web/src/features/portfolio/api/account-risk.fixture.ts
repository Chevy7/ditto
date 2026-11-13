/**
 * Shared server-shaped risk payloads for history API/component fixtures（票 777）.
 *
 * `accountRiskPayload` mirrors a two-segment window with one estimation-gap
 * day; `singleSegmentRiskPayload` covers one linkable segment; override per
 * test as needed.
 */

export function accountRiskPayload(
	overrides?: Record<string, unknown>,
): Record<string, unknown> {
	return {
		risk_policy_version: "account-history-risk-v1",
		point_count: 3,
		valued_point_count: 2,
		gap_day_count: 1,
		gap_day_ratio: "0.3333333333",
		segment_count: 2,
		window_twr: null,
		window_twr_reason: "segmented_window",
		segments: [
			{
				segment_id: 0,
				start_date: "2026-03-02",
				end_date: "2026-03-02",
				point_count: 1,
				chain_point_count: 1,
				return_count: 0,
				annualized_volatility: null,
				max_drawdown: null,
				max_drawdown_peak_date: null,
				max_drawdown_trough_date: null,
				window_return: null,
			},
			{
				segment_id: 1,
				start_date: "2026-03-04",
				end_date: "2026-03-04",
				point_count: 1,
				chain_point_count: 1,
				return_count: 1,
				annualized_volatility: null,
				max_drawdown: null,
				max_drawdown_peak_date: null,
				max_drawdown_trough_date: null,
				window_return: "0.1",
			},
		],
		...overrides,
	};
}

export function singleSegmentRiskPayload(
	windowReturn: string,
	overrides?: Record<string, unknown>,
): Record<string, unknown> {
	return {
		risk_policy_version: "account-history-risk-v1",
		point_count: 2,
		valued_point_count: 2,
		gap_day_count: 0,
		gap_day_ratio: "0",
		segment_count: 1,
		window_twr: windowReturn,
		window_twr_reason: null,
		segments: [
			{
				segment_id: 0,
				start_date: "2026-03-02",
				end_date: "2026-03-03",
				point_count: 2,
				chain_point_count: 2,
				return_count: 1,
				annualized_volatility: null,
				max_drawdown: null,
				max_drawdown_peak_date: null,
				max_drawdown_trough_date: null,
				window_return: windowReturn,
			},
		],
		...overrides,
	};
}

export function emptyAccountRiskPayload(): Record<string, unknown> {
	return {
		risk_policy_version: "account-history-risk-v1",
		point_count: 0,
		valued_point_count: 0,
		gap_day_count: 0,
		gap_day_ratio: null,
		segment_count: 0,
		window_twr: null,
		window_twr_reason: "no_valued_points",
		segments: [],
	};
}
