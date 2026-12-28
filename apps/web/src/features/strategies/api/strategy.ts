import type { components } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";
import type { LotDiscretizationViewModel } from "@/components/data";
import { paperBindingKeys } from "@/entities/account";
import { isValidIsoCalendarDate } from "@/lib/iso-calendar-date";

export type StrategySpecResponse = components["schemas"]["StrategySpecResponse"];
export type StrategySpecListResponse = components["schemas"]["StrategySpecListResponse"];
export type StrategySpecDiffResponse = components["schemas"]["StrategySpecDiffResponse"];
export type SpecFieldDiffResponse = components["schemas"]["SpecFieldDiffResponse"];
export type CreateStrategyRequest = components["schemas"]["CreateStrategyRequest"];
export type UpdateStrategyRequest = components["schemas"]["UpdateStrategyRequest"];
export type ActivateStrategyRequest = components["schemas"]["ActivateStrategyRequest"];
export type CloneStrategyRequest = components["schemas"]["CloneStrategyRequest"];
export type RunStrategyFastScreenRequest = components["schemas"]["RunStrategyFastScreenRequest"];
export type RunStrategyFullBacktestRequest = components["schemas"]["RunStrategyFullBacktestRequest"];
export type FastScreenResponse = components["schemas"]["FastScreenResponse"];
export type StrategyFullBacktestResponse = components["schemas"]["StrategyFullBacktestResponse"];
export type StrategyLifecycleState = StrategySpecResponse["state"];

export interface StrategyRecipe {
	readonly id: string;
	readonly title: string;
	readonly summary: string;
	readonly buildPayload: (suffix: string) => CreateStrategyRequest;
}

/** Built-in 3 starter recipes for 30-second cold-start validation (Blueprint §5.8). */
export const CLASSIC_STRATEGY_RECIPES: readonly StrategyRecipe[] = [
	{
		id: "etf-slope-r2-momentum",
		title: "ETF 斜率R²动量轮动",
		summary: "宽基与行业 ETF 20 日动量斜率轮动 + 缓冲换仓 K1=3 / K2=5 + 风险平价权重。",
		buildPayload: (suffix) => ({
			strategy_id: `etf-slope-r2-${suffix}`,
			name: "ETF 斜率R²动量轮动",
			description: "内置经典配方：ETF 20日动量斜率 + Buffer 缓冲换仓 + 风险平价",
			universe: {
				asset_class: "etf",
				exclude_st: false,
				exclude_suspended: true,
				min_listing_days: 60,
				exclude_one_word_limit: true,
				allowed_boards: null,
				min_adv_20d: 20_000_000,
				exclude_recent_unlock_30d: false,
				exclude_recent_holder_reduce_30d: false,
				exclude_recent_earnings_loss_30d: false,
			},
			alpha: {
				factors: [
					{
						name: "etf_mom_20",
						expression: "ts_pct_change(close, 20)",
						weight: 1,
						direction: "desc",
					},
				],
				composite_expression: "ts_pct_change(close, 20)",
				combine_method: "equal_weight",
				holding_period: 5,
				winsorize_mad: 3,
				standardize: "rank",
				neutralize_industry: false,
				neutralize_size: false,
				top_k: 3,
			},
			regime: {
				macro_regime_filter: "none",
				breadth_min_ratio: null,
				trailing_stop_mode: "none",
				trailing_stop_rate: 0.08,
				april_small_cap_empty: false,
				benchmark_ma_window: 20,
			},
			allocation: {
				allocation_method: "risk_parity",
				rebalance_freq: "weekly",
				rebalance_interval_days: null,
				cash_target: 0,
				max_single_weight: 0.4,
				min_weight: 0.05,
				enter_rank: 3,
				exit_rank: 5,
			},
			execution: {
				price_mode: "next_open",
				commission_rate: 0.0001,
				stamp_duty_rate: 0,
				transfer_fee_rate: 0.00001,
				base_slippage_bps: 1.5,
				impact_model: "square_root",
				impact_y: 0.2,
				max_adv_participation: 0.05,
			},
			auto_follow_paper: false,
			paper_price_mode: "next_open",
		}),
	},
	{
		id: "smallcap-multifactor-minefield",
		title: "小市值多因子 + 解禁排雷",
		summary: "A 股小市值排雷（去 ST/停牌/一字板/30日解禁）+ 四月空仓规则 + Buffer K1=20/K2=35。",
		buildPayload: (suffix) => ({
			strategy_id: `smallcap-clean-${suffix}`,
			name: "小市值多因子+解禁排雷",
			description: "内置经典配方：排雷掩码 + 动量估值复合打分 + 四月小市值空仓 + Buffer 降换手",
			universe: {
				asset_class: "stock",
				exclude_st: true,
				exclude_suspended: true,
				min_listing_days: 90,
				exclude_one_word_limit: true,
				allowed_boards: ["MAIN", "CHINEXT"],
				min_adv_20d: 15_000_000,
				exclude_recent_unlock_30d: true,
				exclude_recent_holder_reduce_30d: true,
				exclude_recent_earnings_loss_30d: true,
			},
			alpha: {
				factors: [
					{ name: "rev_5d", expression: "-ts_pct_change(close, 5)", weight: 0.5, direction: "desc" },
					{ name: "low_vol_20d", expression: "-ts_std(ts_pct_change(close, 1), 20)", weight: 0.5, direction: "desc" },
				],
				composite_expression: "0.5 * (-ts_pct_change(close, 5)) + 0.5 * (-ts_std(ts_pct_change(close, 1), 20))",
				combine_method: "equal_weight",
				holding_period: 5,
				winsorize_mad: 3,
				standardize: "zscore",
				neutralize_industry: true,
				neutralize_size: false,
				top_k: 20,
			},
			regime: {
				macro_regime_filter: "none",
				breadth_min_ratio: 0.35,
				trailing_stop_mode: "none",
				trailing_stop_rate: 0.12,
				april_small_cap_empty: true,
				benchmark_ma_window: 60,
			},
			allocation: {
				allocation_method: "inverse_vol",
				rebalance_freq: "weekly",
				rebalance_interval_days: null,
				cash_target: 0.05,
				max_single_weight: 0.1,
				min_weight: 0.01,
				enter_rank: 20,
				exit_rank: 35,
			},
			execution: {
				price_mode: "next_vwap",
				commission_rate: 0.0003,
				stamp_duty_rate: 0.0005,
				transfer_fee_rate: 0.00001,
				base_slippage_bps: 3.0,
				impact_model: "square_root",
				impact_y: 0.3,
				max_adv_participation: 0.05,
			},
			auto_follow_paper: false,
			paper_price_mode: "next_vwap",
		}),
	},
	{
		id: "global-macro-erp-timing",
		title: "全球宏观 ERP + 净流动性择时",
		summary: "风险偏好 Regime 过滤（Risk-On Only）+ 市场宽度阈值 + 核心蓝筹均衡配置。",
		buildPayload: (suffix) => ({
			strategy_id: `macro-erp-timing-${suffix}`,
			name: "全球宏观ERP+净流动性择时",
			description: "内置经典配方：宏观 Regime 滤网 + 趋势均线保护 + 蓝筹等权",
			universe: {
				asset_class: "stock",
				exclude_st: true,
				exclude_suspended: true,
				min_listing_days: 120,
				exclude_one_word_limit: true,
				allowed_boards: ["MAIN"],
				min_adv_20d: 50_000_000,
				exclude_recent_unlock_30d: false,
				exclude_recent_holder_reduce_30d: false,
				exclude_recent_earnings_loss_30d: false,
			},
			alpha: {
				factors: [{ name: "mom_60d", expression: "ts_pct_change(close, 60)", weight: 1, direction: "desc" }],
				composite_expression: "ts_pct_change(close, 60)",
				combine_method: "equal_weight",
				holding_period: 20,
				winsorize_mad: 3,
				standardize: "zscore",
				neutralize_industry: false,
				neutralize_size: false,
				top_k: 10,
			},
			regime: {
				macro_regime_filter: "risk_on_only",
				breadth_min_ratio: 0.4,
				trailing_stop_mode: "none",
				trailing_stop_rate: 0.1,
				april_small_cap_empty: false,
				benchmark_ma_window: 60,
			},
			allocation: {
				allocation_method: "equal_weight",
				rebalance_freq: "monthly",
				rebalance_interval_days: null,
				cash_target: 0.1,
				max_single_weight: 0.15,
				min_weight: 0.02,
				enter_rank: 10,
				exit_rank: 16,
			},
			execution: {
				price_mode: "next_open",
				commission_rate: 0.0003,
				stamp_duty_rate: 0.0005,
				transfer_fee_rate: 0.00001,
				base_slippage_bps: 2.0,
				impact_model: "square_root",
				impact_y: 0.25,
				max_adv_participation: 0.05,
			},
			auto_follow_paper: false,
			paper_price_mode: "next_open",
		}),
	},
];

export const strategyKeys = {
	all: paperBindingKeys.strategies,
	signalProducers: [...paperBindingKeys.lists, "signal-producers"] as const,
	list: (state?: StrategyLifecycleState) => [...paperBindingKeys.lists, state ?? "all"] as const,
	detail: (strategyId: string, version?: number) =>
		[...paperBindingKeys.details, strategyId, version ?? "latest"] as const,
	diff: (strategyId: string, version?: number) =>
		[...strategyKeys.all, "diff", strategyId, version ?? "latest"] as const,
};

export async function listStrategies(state?: StrategyLifecycleState): Promise<readonly StrategySpecResponse[]> {
	const data = await apiClient.get("/api/v1/strategies", {
		params: state ? { query: { state } } : {},
	});
	return data.strategies;
}

export async function listSignalStrategies(): Promise<readonly StrategySpecResponse[]> {
	const data = await apiClient.get("/api/v1/strategies", {
		params: { query: { state: "active", include_prior_active: true } },
	});
	return data.strategies;
}

export async function createStrategy(body: CreateStrategyRequest): Promise<StrategySpecResponse> {
	return apiClient.post("/api/v1/strategies", { body });
}

export async function getStrategy(strategyId: string, version?: number): Promise<StrategySpecResponse> {
	return apiClient.get("/api/v1/strategies/{strategy_id}", {
		params: {
			path: { strategy_id: strategyId },
			...(version !== undefined ? { query: { version } } : {}),
		},
	});
}

export function hasDraftRevision(spec: StrategySpecResponse) {
	return (
		spec.state === "draft" &&
		Number.isSafeInteger(spec.version) &&
		spec.version > 0 &&
		typeof spec.spec_hash === "string" &&
		!!spec.spec_hash.trim()
	);
}

export function draftRevision(spec: StrategySpecResponse) {
	if (!hasDraftRevision(spec)) throw new Error("请重新读取并核对草稿版本及内容摘要。");
	return { strategy_version: spec.version, expected_spec_hash: spec.spec_hash };
}

export async function updateStrategy(strategyId: string, body: UpdateStrategyRequest): Promise<StrategySpecResponse> {
	return apiClient.put("/api/v1/strategies/{strategy_id}", {
		params: { path: { strategy_id: strategyId } },
		body,
	});
}

export async function diffStrategy(strategyId: string, version?: number): Promise<StrategySpecDiffResponse> {
	return apiClient.get("/api/v1/strategies/{strategy_id}/diff", {
		params: {
			path: { strategy_id: strategyId },
			...(version !== undefined ? { query: { version } } : {}),
		},
	});
}

export type ActivateStrategyInput = Omit<ActivateStrategyRequest, "initial_cash" | "confirm_rebind"> & {
	readonly initial_cash?: number;
	readonly confirm_rebind?: boolean;
};

export type StrategyPromotionPrecheckResponse = components["schemas"]["StrategyPromotionPrecheckResponse"];

export function adaptStrategyPromotionPrecheck(dto: StrategyPromotionPrecheckResponse): LotDiscretizationViewModel {
	const d = dto.diagnostics;
	return {
		accountNavCny: d.account_nav_cny,
		maxSingleWeight: d.max_single_weight,
		targetCount: d.target_count,
		realizedCount: d.realized_count,
		excludedOverCapCount: d.excluded_over_cap_count,
		truncatedToZeroCount: d.truncated_to_zero_count,
		l1TruncationErrorRate: d.l1_truncation_error_rate,
		idleCashDragRate: d.idle_cash_drag_rate,
		isAdjustmentRecommended: d.is_adjustment_recommended,
		recommendedMaxPositions: d.recommended_max_positions ?? null,
		recommendedEtfTickers: d.recommended_etf_tickers ?? [],
		adviceSummary: d.advice_summary ?? null,
	};
}

export async function fetchStrategyPromotionPrecheck(
	strategyId: string,
	params: {
		readonly asOfDate: string;
		readonly phase?: "PRE_OPEN" | "POST_CLOSE" | undefined;
		readonly accountId?: string | undefined;
		readonly accountNavCny?: number | undefined;
	},
	signal?: AbortSignal,
): Promise<StrategyPromotionPrecheckResponse> {
	return apiClient.get("/api/v1/strategies/{strategy_id}/promotion-precheck", {
		params: {
			path: { strategy_id: strategyId },
			query: {
				as_of_date: params.asOfDate,
				phase: params.phase ?? "POST_CLOSE",
				...(params.accountId ? { account_id: params.accountId } : {}),
				...(params.accountNavCny !== undefined && params.accountNavCny > 0
					? { account_nav_cny: params.accountNavCny }
					: {}),
			},
		},
		...(signal ? { signal } : {}),
	});
}

interface ReviewedActivation {
	readonly strategyId: string;
	readonly body: ActivateStrategyInput;
}

export function activationAccount({ strategyId, body }: ReviewedActivation): string | null {
	if (body.paper_binding_mode === "auto_create_dedicated") return `paper:${strategyId}`;
	return body.paper_binding_mode === "bind_existing" ? (body.target_paper_account_id ?? null) : null;
}

/** Recoverable strategy reads may carry a stale preference. Only the account receipt can confirm following. */
export function confirmedPaperBinding(spec: StrategySpecResponse) {
	const row = spec.paper_binding;
	if (
		spec.state !== "active" ||
		!row ||
		typeof row.account_id !== "string" ||
		!row.account_id.trim() ||
		typeof row.account_name !== "string" ||
		!row.account_name.trim() ||
		typeof row.auto_follow !== "boolean" ||
		typeof row.account_created !== "boolean" ||
		(row.price_mode !== "next_open" && row.price_mode !== "next_vwap") ||
		(row.initial_cash != null && (!Number.isFinite(row.initial_cash) || row.initial_cash < 0)) ||
		(row.account_created && (row.initial_cash == null || row.initial_cash <= 0)) ||
		(row.next_signal_date != null &&
			(typeof row.next_signal_date !== "string" || !isValidIsoCalendarDate(row.next_signal_date))) ||
		(row.rebound_from_strategy_id != null && typeof row.rebound_from_strategy_id !== "string") ||
		(row.rebound_from_strategy_name != null && typeof row.rebound_from_strategy_name !== "string")
	)
		return null;
	return row;
}

export function matchesActivationReceipt(intent: ReviewedActivation, receipt: StrategySpecResponse): boolean {
	const { strategyId, body } = intent;
	if (
		receipt.strategy_id !== strategyId ||
		receipt.version !== body.strategy_version ||
		receipt.spec_hash !== body.expected_spec_hash ||
		receipt.state !== "active" ||
		receipt.auto_follow_paper !== body.auto_follow_paper ||
		receipt.paper_price_mode !== body.paper_price_mode
	)
		return false;
	if (body.paper_binding_mode === "none") return receipt.paper_binding == null && !receipt.auto_follow_paper;
	const binding = confirmedPaperBinding(receipt);
	if (
		!binding ||
		binding.account_id !== activationAccount(intent) ||
		binding.auto_follow !== body.auto_follow_paper ||
		binding.price_mode !== body.paper_price_mode ||
		(binding.rebound_from_strategy_id ?? null) !== (body.expected_bound_strategy_id ?? null)
	)
		return false;
	if (binding.account_created === true)
		return (
			body.paper_binding_mode === "auto_create_dedicated" &&
			!body.confirm_rebind &&
			binding.initial_cash === body.initial_cash
		);
	return true;
}

export async function activateStrategy(
	strategyId: string,
	body: ActivateStrategyInput = {},
): Promise<StrategySpecResponse> {
	const { initial_cash = 1_000_000, confirm_rebind = false, ...rest } = body;
	return apiClient.post("/api/v1/strategies/{strategy_id}/activate", {
		params: { path: { strategy_id: strategyId } },
		body: {
			...rest,
			initial_cash,
			confirm_rebind,
		},
	});
}

export function matchesArchiveReceipt(original: StrategySpecResponse, archived: StrategySpecResponse): boolean {
	return (
		archived?.strategy_id === original.strategy_id &&
		archived.version === original.version &&
		typeof original.spec_hash === "string" &&
		original.spec_hash.trim().length > 0 &&
		archived.spec_hash === original.spec_hash &&
		archived.state === "archived" &&
		archived.auto_follow_paper === false &&
		archived.paper_binding == null
	);
}

export async function archiveStrategy(strategyId: string): Promise<StrategySpecResponse> {
	return apiClient.post("/api/v1/strategies/{strategy_id}/archive", {
		params: { path: { strategy_id: strategyId } },
	});
}

export async function deleteDraftStrategy(strategyId: string): Promise<boolean> {
	const receipt = await apiClient.delete("/api/v1/strategies/{strategy_id}", {
		params: { path: { strategy_id: strategyId } },
	});
	return receipt.deleted;
}

export async function cloneStrategy(
	strategyId: string,
	body: CloneStrategyRequest = {},
): Promise<StrategySpecResponse> {
	return apiClient.post("/api/v1/strategies/{strategy_id}/clone", {
		params: { path: { strategy_id: strategyId } },
		body,
	});
}

export async function runStrategyFastScreen(
	strategyId: string,
	body: RunStrategyFastScreenRequest,
	signal?: AbortSignal,
): Promise<FastScreenResponse> {
	return apiClient.post("/api/v1/strategies/{strategy_id}/fast-screen", {
		params: { path: { strategy_id: strategyId } },
		body,
		...(signal ? { signal } : {}),
	});
}

export async function runStrategyFullBacktest(
	strategyId: string,
	body: RunStrategyFullBacktestRequest,
	signal?: AbortSignal,
): Promise<StrategyFullBacktestResponse> {
	return apiClient.post("/api/v1/strategies/{strategy_id}/full-backtest", {
		params: { path: { strategy_id: strategyId } },
		body,
		...(signal ? { signal } : {}),
	});
}
