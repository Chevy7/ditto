import { HttpResponse, http, type RequestHandler } from "msw";
import type {
	ConcentrationAblationRequest,
	ConcentrationAblationResponse,
	CreateFalsifiedHypothesisRequest,
	CreatePrivateNoteRequest,
	CreateSavedComparisonEvidenceRequest,
	CreateStudyDraftRequest,
	FalsifiedHypothesisResponse,
	PrivateResearchNoteResponse,
	ResearchStudyDraftResponse,
	SavedComparisonEvidenceResponse,
	StudyValidationScopeEvaluationResponse,
	StudyValidationScopeLiteral,
	UpdatePrivateNoteRequest,
	UpdateStudyDraftRequest,
} from "@/entities/query-clock/api/research-workspace";
import { mockFactorCatalog } from "../fixtures/factor-catalog-live";

function buildMockScopeEvaluation(scope: StudyValidationScopeLiteral): StudyValidationScopeEvaluationResponse {
	const baseRows = [
		{
			month: "2026-03",
			raw_ic: -0.062,
			post_filter_ic: 0.018,
			regime: "crash",
			regime_reason: "月收益 -7.20% ≤ -6.00%",
			trading_days: 22,
			benchmark_return: -0.072,
			benchmark_max_drawdown: -0.085,
			q4_return: -0.02,
			q5_return: -0.04,
		},
		{
			month: "2026-06",
			raw_ic: -0.048,
			post_filter_ic: null,
			regime: "crash",
			regime_reason: "月内最大回撤 -8.40% ≤ -8.00%",
			trading_days: 20,
			benchmark_return: -0.055,
			benchmark_max_drawdown: -0.084,
			q4_return: -0.01,
			q5_return: -0.03,
		},
		{
			month: "2026-09",
			raw_ic: 0.1,
			post_filter_ic: null,
			regime: "crash",
			regime_reason: "月收益 -6.40% ≤ -6.00%",
			trading_days: 21,
			benchmark_return: -0.064,
			benchmark_max_drawdown: -0.071,
			q4_return: 0.03,
			q5_return: 0.05,
		},
	] as const;
	const rows = baseRows.map((row) => {
		const isFailed = row.raw_ic < 0;
		const excluded = scope === "failed_only" && !isFailed;
		return {
			...row,
			calibrated_ic: row.raw_ic,
			is_inverted: row.q4_return > row.q5_return,
			failure_status: isFailed ? ("failed" as const) : ("passed" as const),
			included: !excluded,
			exclusion_reason: excluded ? "本次未纳入 · 方向校正后读数为正" : null,
		};
	});
	const includedRows = rows.filter((r) => r.included);
	const postRows = includedRows.filter((r) => r.post_filter_ic !== null);
	return {
		validation_scope: scope,
		target_regime: "crash",
		rule_version: "regime_rule_v1",
		direction_sign: 1,
		total_month_count: rows.length,
		eligible_regime_month_count: rows.length,
		included_month_count: includedRows.length,
		paired_post_filter_month_count: postRows.length,
		undetermined_count: 0,
		is_empty_scope: false,
		total_count: rows.length,
		included_count: includedRows.length,
		coverage_ratio_label: `${rows.length} / ${rows.length}`,
		scope_ratio_label: `${includedRows.length} / ${rows.length}`,
		paired_ratio_label: `${postRows.length} / ${includedRows.length}`,
		mean_included_ic:
			includedRows.length > 0 ? includedRows.reduce((acc, r) => acc + r.raw_ic, 0) / includedRows.length : null,
		mean_post_filter_ic:
			postRows.length > 0 ? postRows.reduce((acc, r) => acc + (r.post_filter_ic ?? 0), 0) / postRows.length : null,
		mean_ic_delta:
			postRows.length > 0
				? postRows.reduce((acc, r) => acc + ((r.post_filter_ic ?? 0) - r.raw_ic), 0) / postRows.length
				: null,
		rows,
	};
}

const mockStudyDrafts: ResearchStudyDraftResponse[] = [
	{
		study_id: "study-small-cap-3of3",
		preset_key: "small-cap-quality-rev",
		formula: "cs_rank(fin.roe_ttm) - cs_rank(eq.close / ts_delay(eq.close, 20) - 1)",
		universe_scope: "csi800",
		start_date: "2024-01-01",
		end_date: "2026-09-30",
		cost_bps: 15,
		question_type: "crash_breadth",
		regime_highlight: "急跌",
		validation_scope: "all_target_regime",
		ablated_months: [],
		observation_months: ["2026-03", "2026-06", "2026-09"],
		active_month: "2026-09",
		trial_max_weight: 0.08,
		checked_at: "2026-09-30",
		origin_snapshot: { source: "factor-lab", rule_version: "regime_rule_v1" },
		updated_at: "2026-09-30T15:30:00Z",
		requires_reevaluation: false,
		scope_evaluation: buildMockScopeEvaluation("all_target_regime"),
	},
];

const mockFalsifiedHypotheses: FalsifiedHypothesisResponse[] = [
	{
		hypothesis_id: "fh-mock-1",
		formula: "cs_rank(eq.turnover_rate_f)",
		universe_scope: "csi800",
		evidence_summary: "剔除表现最好的 2 个月后 Q5 年化收益缩水 9.4 pp，集中度过高已证伪。",
		archived_date: "2026-09-12",
		created_at: "2026-09-12T09:00:00Z",
	},
];

const mockComparisonEvidences: SavedComparisonEvidenceResponse[] = [];
const mockPrivateNotes: PrivateResearchNoteResponse[] = [];
const mockCustomFactors: Array<{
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
const mockExternalSignals: Array<{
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

export const researchHandlers: RequestHandler[] = [
	http.get("/api/v1/research/factors", () => HttpResponse.json({ data: mockFactorCatalog })),

	// 研究判断默认空列表（比较视图保存旅程由用例内 server.use 覆盖）。
	http.get("/api/v1/research/judgments", () => HttpResponse.json({ data: [] })),

	// Phase 2 Batch 2B Factor Lab v2 endpoints
	http.get("/api/v1/research/factors/schema-dictionary", () =>
		HttpResponse.json({
			data: {
				fields: [
					{
						name: "eq.close",
						namespace: "eq",
						label: "收盘价",
						unit: "CNY",
						dataset: "eq_bar_daily",
						wave: "W1",
						pit_rule: "POST_CLOSE",
					},
					{
						name: "fin.roe_ttm",
						namespace: "fin",
						label: "ROE TTM",
						unit: "%",
						dataset: "fin_metric_vintages",
						wave: "W1",
						pit_rule: "available_date<=trade_date",
					},
					{
						name: "etf.close",
						namespace: "etf",
						label: "ETF 收盘价",
						unit: "CNY",
						dataset: "etf_bar_daily",
						wave: "W1",
						pit_rule: "POST_CLOSE",
					},
					{
						name: "macro.cn10y_yield",
						namespace: "macro",
						label: "中债10年到期收益率",
						unit: "%",
						dataset: "macro_rates",
						wave: "W1",
						pit_rule: "published_at<=as_of",
					},
				],
				operators: [
					{
						name: "ts_slope",
						category: "time_series",
						signature: "ts_slope(x, w)",
						description: "滚动线性回归斜率",
						min_args: 2,
						max_args: 2,
					},
					{
						name: "cs_rank",
						category: "cross_section",
						signature: "cs_rank(x)",
						description: "截面分位排名",
						min_args: 1,
						max_args: 1,
					},
				],
			},
		}),
	),
	http.get("/api/v1/research/factors/presets", () =>
		HttpResponse.json({
			data: [
				{
					preset_id: "etf-slope-r2",
					name: "ETF 斜率×R²动量",
					expression: "ts_slope(etf.close, 20) * ts_r2(etf.close, 20)",
					description: "ETF 趋势动量质量复合",
					asset_class: "etf",
					holding_period: 5,
					n_quantiles: 5,
				},
				{
					preset_id: "small-cap-quality-rev",
					name: "小市值质量反转",
					expression: "cs_rank(fin.roe_ttm) - cs_rank(eq.close / ts_delay(eq.close, 20) - 1)",
					description: "基本面质量叠加 20 日短期反转",
					asset_class: "stock",
					holding_period: 5,
					n_quantiles: 5,
				},
				{
					preset_id: "etf-flow-accel",
					name: "ETF 份额流加速度",
					expression: "cs_rank(etf_share_flow_accel_5d)",
					description: "申赎份额变化加速度",
					asset_class: "etf",
					holding_period: 5,
					n_quantiles: 5,
				},
			],
		}),
	),
	http.post("/api/v1/research/factors/evaluate", async ({ request }) => {
		const body = (await request.json()) as {
			readonly expression?: string;
			readonly regime_dimension?: string;
			readonly preprocess?: { readonly neutralization_mode?: string };
			readonly holding_period?: number;
		};
		const dimension = body.regime_dimension ?? "erp";
		const isCne6 = body.preprocess?.neutralization_mode === "cne6_lite";
		const regimeRowsByDim: Record<
			string,
			readonly {
				readonly regime: string;
				readonly mean_ic: number;
				readonly ic_ir: number;
				readonly long_only_excess_annual: number;
				readonly days: number;
			}[]
		> = {
			erp: [
				{ regime: "高ERP低估区", mean_ic: 0.058, ic_ir: 0.82, long_only_excess_annual: 0.145, days: 112 },
				{ regime: "中性ERP区", mean_ic: 0.036, ic_ir: 0.51, long_only_excess_annual: 0.088, days: 86 },
				{ regime: "低ERP拥挤区", mean_ic: 0.011, ic_ir: 0.16, long_only_excess_annual: 0.022, days: 46 },
			],
			net_liquidity: [
				{ regime: "净流动性扩张", mean_ic: 0.064, ic_ir: 0.91, long_only_excess_annual: 0.162, days: 134 },
				{ regime: "净流动性收缩", mean_ic: 0.019, ic_ir: 0.28, long_only_excess_annual: 0.038, days: 110 },
			],
			breadth: [
				{ regime: "高市场宽度(>60%)", mean_ic: 0.052, ic_ir: 0.74, long_only_excess_annual: 0.128, days: 148 },
				{ regime: "低市场宽度(<40%)", mean_ic: -0.014, ic_ir: -0.21, long_only_excess_annual: -0.031, days: 96 },
			],
			volatility: [
				{ regime: "低波稳态", mean_ic: 0.054, ic_ir: 0.79, long_only_excess_annual: 0.132, days: 152 },
				{ regime: "高波冲击", mean_ic: 0.018, ic_ir: 0.24, long_only_excess_annual: 0.041, days: 92 },
			],
		};
		return HttpResponse.json({
			data: {
				expression: body.expression ?? "cs_rank(fin.roe_ttm)",
				dependencies: ["fin.roe_ttm", "eq.close"],
				lookback: 20,
				elapsed_ms: 280,
				n_dates: 244,
				avg_cross_section: 2850,
				latest_date: "2026-10-15",
				mask_summary: {
					total_rows: 32000,
					eligible_rows: 29400,
					excluded_st: 500,
					excluded_suspended: 420,
					excluded_new_listing: 310,
					excluded_one_word_limit: 190,
					excluded_board: 680,
					excluded_low_adv: 500,
					excluded_unlock: 0,
					excluded_holder_reduce: 0,
					excluded_earnings_loss: 0,
				},
				mean_rank_ic: isCne6 ? 0.039 : 0.046,
				ic_std: 0.068,
				ic_ir: isCne6 ? 0.57 : 0.68,
				ic_t_stat: isCne6 ? 2.85 : 3.42,
				ic_win_rate: 0.63,
				mean_pearson_ic: isCne6 ? 0.035 : 0.042,
				long_only_top_annual_return: 0.194,
				long_only_excess_annual: 0.118,
				long_only_net_excess_annual: 0.098,
				long_only_excess_sharpe: 1.41,
				avg_top_turnover: 0.21,
				monotonicity: 0.91,
				dates: ["2026-10-14", "2026-10-15"],
				ic_series: [
					{ trade_date: "2026-10-14", ic: 0.042, rolling_ir: 0.61 },
					{ trade_date: "2026-10-15", ic: 0.051, rolling_ir: 0.68 },
				],
				monthly_ic: [
					{ year: 2025, month: 12, days: 22, mean_ic: 0.041 },
					{ year: 2026, month: 9, days: 20, mean_ic: 0.053 },
				],
				annual_ic_matrix: [
					{ year: 2024, mean_ic: 0.038, ic_ir: 0.56, hit_rate: 0.59, days: 242 },
					{ year: 2025, mean_ic: 0.044, ic_ir: 0.66, hit_rate: 0.63, days: 244 },
					{ year: 2026, mean_ic: 0.049, ic_ir: 0.72, hit_rate: 0.65, days: 190 },
				],
				fama_macbeth: {
					mean_slope: isCne6 ? 0.0031 : 0.0042,
					nw_t_stat: isCne6 ? 2.64 : 3.18,
					p_value: isCne6 ? 0.0083 : 0.0015,
					periods: 244,
					nw_lags: 5,
					r_squared_avg: 0.022,
				},
				quantiles: [
					{ quantile: 1, annual_return: -0.03, mean_period_return: -0.001, avg_count: 570 },
					{ quantile: 5, annual_return: 0.194, mean_period_return: 0.004, avg_count: 570 },
				],
				quantile_nav: { Q1: [1, 0.99], Q5: [1, 1.03] },
				long_only_excess_nav: [1, 1.02],
				long_only_net_excess_nav: [1, 1.015],
				holding_period: body.holding_period ?? 5,
				decay_horizons: [1, 5, 10],
				horizon_decay: [
					{ horizon: 1, mean_ic: 0.029, ic_ir: 0.43, long_only_excess_annual: 0.072 },
					{ horizon: 5, mean_ic: 0.046, ic_ir: 0.68, long_only_excess_annual: 0.118 },
					{ horizon: 10, mean_ic: 0.041, ic_ir: 0.61, long_only_excess_annual: 0.102 },
				],
				rank_autocorrelation: [{ lag: 1, autocorr: 0.88 }],
				regime_dimension: dimension,
				regime_source: "macro_quadrant",
				regime_fallback_reason: null,
				regime_ic: regimeRowsByDim[dimension] ?? regimeRowsByDim["erp"],
				top_holdings: [
					{
						instrument_id: 1,
						ticker: "600519.SH",
						name: "贵州茅台",
						industry: "食品饮料",
						factor_value: 2.34,
						close: 1620.5,
						circ_mv: 2.03e12,
						pct_change: 1.12,
					},
				],
				bottom_holdings: [],
				industry_deviations: [{ label: "食品饮料", top_weight: 0.18, universe_weight: 0.09, deviation: 0.09 }],
				mcap_deviations: [{ label: "中盘", top_weight: 0.36, universe_weight: 0.25, deviation: 0.11 }],
			},
		});
	}),
	http.post("/api/v1/research/factors/correlation-matrix", async ({ request }) => {
		const body = (await request.json()) as { readonly factors?: readonly { readonly name: string }[] };
		const names = (body.factors ?? [{ name: "f1" }, { name: "f2" }]).map((f) => f.name);
		const matrix = names.map((_, r) => names.map((__, c) => (r === c ? 1 : 0.24)));
		return HttpResponse.json({
			data: { factor_names: names, matrix, n_dates: 244 },
		});
	}),
	http.post("/api/v1/research/factors/combine", async ({ request }) => {
		const body = (await request.json()) as {
			readonly method?: string;
			readonly factors?: readonly { readonly name: string; readonly expression: string }[];
		};
		const factors = body.factors ?? [
			{ name: "f1", expression: "cs_rank(fin.roe_ttm)" },
			{ name: "f2", expression: "cs_rank(eq.close / ts_delay(eq.close, 20) - 1)" },
		];
		const method = body.method ?? "icir_weighted";
		const equalW = Number((1 / Math.max(1, factors.length)).toFixed(4));
		const weights = Object.fromEntries(factors.map((f) => [f.name, equalW]));
		const rollingWeights =
			method === "rolling_ridge"
				? [
						{
							effective_date: "2025-04-01",
							train_start_date: "2025-01-02",
							train_end_date: "2025-03-31",
							alpha: 1.0,
							weights: Object.fromEntries(
								factors.map((f, idx) => [
									f.name,
									Number((idx === 0 ? 0.6 : 0.4 / Math.max(1, factors.length - 1)).toFixed(3)),
								]),
							),
						},
						{
							effective_date: "2025-07-01",
							train_start_date: "2025-04-01",
							train_end_date: "2025-06-30",
							alpha: 10.0,
							weights: Object.fromEntries(
								factors.map((f, idx) => [
									f.name,
									Number((idx === 0 ? 0.52 : 0.48 / Math.max(1, factors.length - 1)).toFixed(3)),
								]),
							),
						},
						{
							effective_date: "2025-10-08",
							train_start_date: "2025-07-01",
							train_end_date: "2025-09-30",
							alpha: 10.0,
							weights: Object.fromEntries(
								factors.map((f, idx) => [
									f.name,
									Number((idx === 0 ? 0.64 : 0.36 / Math.max(1, factors.length - 1)).toFixed(3)),
								]),
							),
						},
					]
				: [];
		return HttpResponse.json({
			data: {
				method,
				weights,
				composite_ic: 0.058,
				composite_ir: 0.86,
				composite_long_only_excess: 0.152,
				n_dates: 244,
				drop_one: factors.map((f) => ({
					factor_name: f.name,
					weight: equalW,
					full_ic: 0.058,
					without_ic: 0.041,
					delta_ic: 0.017,
					full_ir: 0.86,
					without_ir: 0.62,
					delta_ir: 0.24,
					full_long_only_excess: 0.152,
					without_long_only_excess: 0.104,
					delta_long_only_excess: 0.048,
				})),
				rolling_weights: rollingWeights,
				block2_draft: {
					combine_method: method,
					asset_class: "stock",
					factors: factors.map((f) => ({ name: f.name, expression: f.expression, weight: equalW })),
					holding_period: 5,
					composite_expression: factors.map((f) => `${equalW} * (${f.expression})`).join(" + "),
				},
			},
		});
	}),

	// Stage N3C Research Workspace APIs
	http.get("/api/v1/research/study-drafts", ({ request }) => {
		const url = new URL(request.url);
		const presetKey = url.searchParams.get("preset_key");
		const monthQuery = url.searchParams.get("month_query");
		const filtered = mockStudyDrafts.filter((d) => {
			if (presetKey && d.preset_key !== presetKey) return false;
			if (monthQuery) {
				const normalized = monthQuery.length === 5 ? `20${monthQuery}` : monthQuery;
				return d.active_month === normalized || d.observation_months.includes(normalized);
			}
			return true;
		});
		return HttpResponse.json({ data: { drafts: filtered } });
	}),
	http.get("/api/v1/research/study-drafts/:studyId", ({ params }) => {
		const found = mockStudyDrafts.find((d) => d.study_id === params["studyId"]);
		if (!found) {
			return HttpResponse.json({ detail: "study draft not found", error_code: "NOT_FOUND" }, { status: 404 });
		}
		return HttpResponse.json({ data: found });
	}),
	http.post("/api/v1/research/study-drafts", async ({ request }) => {
		const body = (await request.json()) as CreateStudyDraftRequest;
		if (body.study_id && mockStudyDrafts.some((d) => d.study_id === body.study_id))
			return HttpResponse.json({ detail: "草稿编号已存在", error_code: "STUDY_DRAFT_ALREADY_EXISTS" }, { status: 409 });
		const scope = body.validation_scope ?? "all_target_regime";
		const created: ResearchStudyDraftResponse = {
			study_id: body.study_id ?? `study-${Date.now().toString(36)}`,
			preset_key: body.preset_key,
			formula: body.formula,
			universe_scope: body.universe_scope ?? "csi800",
			start_date: body.start_date,
			end_date: body.end_date,
			cost_bps: body.cost_bps ?? 15,
			question_type: body.question_type ?? "custom",
			regime_highlight: body.regime_highlight ?? null,
			validation_scope: scope,
			ablated_months: body.ablated_months ?? [],
			observation_months: body.observation_months ?? [],
			active_month: body.active_month ?? null,
			trial_max_weight: body.trial_max_weight ?? null,
			checked_at: body.checked_at ?? null,
			origin_snapshot: body.origin_snapshot ?? {},
			updated_at: new Date().toISOString(),
			requires_reevaluation: false,
			scope_evaluation: buildMockScopeEvaluation(scope),
		};
		mockStudyDrafts.unshift(created);
		return HttpResponse.json({ data: created }, { status: 201 });
	}),
	http.put("/api/v1/research/study-drafts/:studyId", async ({ params, request }) => {
		const idx = mockStudyDrafts.findIndex((d) => d.study_id === params["studyId"]);
		if (idx < 0) {
			return HttpResponse.json({ detail: "study draft not found", error_code: "NOT_FOUND" }, { status: 404 });
		}
		const body = (await request.json()) as UpdateStudyDraftRequest;
		const existing = mockStudyDrafts[idx]!;
		if (existing.requires_reevaluation) return HttpResponse.json({ detail: "原验证条件待核" }, { status: 409 });
		const nextScope = body.validation_scope ?? existing.validation_scope;
		const updated: ResearchStudyDraftResponse = {
			...existing,
			...(body.formula !== undefined && body.formula !== null ? { formula: body.formula } : {}),
			...(body.regime_highlight !== undefined ? { regime_highlight: body.regime_highlight } : {}),
			...(body.ablated_months !== undefined && body.ablated_months !== null
				? { ablated_months: body.ablated_months }
				: {}),
			...(body.observation_months !== undefined && body.observation_months !== null
				? { observation_months: body.observation_months }
				: {}),
			...(body.active_month !== undefined ? { active_month: body.active_month } : {}),
			validation_scope: nextScope,
			updated_at: new Date().toISOString(),
			scope_evaluation: buildMockScopeEvaluation(nextScope),
		};
		mockStudyDrafts[idx] = updated;
		return HttpResponse.json({ data: updated });
	}),
	http.delete("/api/v1/research/study-drafts/:studyId", ({ params }) => {
		const id = String(params["studyId"]);
		const idx = mockStudyDrafts.findIndex((d) => d.study_id === id);
		if (idx >= 0) mockStudyDrafts.splice(idx, 1);
		return HttpResponse.json({ data: { deleted_id: id, deleted: true } });
	}),
	http.get("/api/v1/research/falsified-hypotheses", () =>
		HttpResponse.json({ data: { hypotheses: mockFalsifiedHypotheses } }),
	),
	http.post("/api/v1/research/falsified-hypotheses", async ({ request }) => {
		const body = (await request.json()) as CreateFalsifiedHypothesisRequest;
		const created: FalsifiedHypothesisResponse = {
			hypothesis_id: body.hypothesis_id ?? `fh-${Date.now().toString(36)}`,
			formula: body.formula,
			universe_scope: body.universe_scope,
			evidence_summary: body.evidence_summary,
			archived_date: body.archived_date ?? "2026-09-30",
			created_at: new Date().toISOString(),
		};
		mockFalsifiedHypotheses.unshift(created);
		return HttpResponse.json({ data: created }, { status: 201 });
	}),
	http.delete("/api/v1/research/falsified-hypotheses/:hypothesisId", ({ params }) => {
		const id = String(params["hypothesisId"]);
		const idx = mockFalsifiedHypotheses.findIndex((h) => h.hypothesis_id === id);
		if (idx >= 0) mockFalsifiedHypotheses.splice(idx, 1);
		return HttpResponse.json({ data: { deleted_id: id, deleted: true } });
	}),
	http.get("/api/v1/research/comparison-evidences", ({ request }) => {
		const url = new URL(request.url);
		const baseline = url.searchParams.get("baseline_run_id");
		const variant = url.searchParams.get("variant_run_id");
		const evidences = mockComparisonEvidences.filter(
			(ev) => (!baseline || ev.baseline_run_id === baseline) && (!variant || ev.variant_run_id === variant),
		);
		return HttpResponse.json({ data: { evidences } });
	}),
	http.post("/api/v1/research/comparison-evidences", async ({ request }) => {
		const body = (await request.json()) as CreateSavedComparisonEvidenceRequest;
		const created: SavedComparisonEvidenceResponse = {
			evidence_id: body.evidence_id ?? `ev-${Date.now().toString(36)}`,
			baseline_run_id: body.baseline_run_id,
			variant_run_id: body.variant_run_id,
			active_tab: body.active_tab ?? "compare",
			cursor_date: body.cursor_date ?? null,
			zoom_start: body.zoom_start ?? null,
			zoom_end: body.zoom_end ?? null,
			snapshot_readings: body.snapshot_readings ?? {},
			user_judgment: body.user_judgment ?? "",
			created_at: new Date().toISOString(),
		};
		mockComparisonEvidences.unshift(created);
		return HttpResponse.json({ data: created }, { status: 201 });
	}),
	http.delete("/api/v1/research/comparison-evidences/:evidenceId", ({ params }) => {
		const id = String(params["evidenceId"]);
		const idx = mockComparisonEvidences.findIndex((ev) => ev.evidence_id === id);
		if (idx >= 0) mockComparisonEvidences.splice(idx, 1);
		return HttpResponse.json({ data: { deleted_id: id, deleted: true } });
	}),
	http.post("/api/v1/research/factors/concentration-ablation", async ({ request }) => {
		const body = (await request.json()) as ConcentrationAblationRequest;
		const pts = [
			...(body.monthly_points ?? [
				{ month: "2026-01", q5_return: 0.024, q4_return: 0.015, rank_ic: 0.042, regime: "震荡" },
				{ month: "2026-02", q5_return: 0.068, q4_return: 0.032, rank_ic: 0.088, regime: "上行" },
				{ month: "2026-03", q5_return: -0.021, q4_return: 0.008, rank_ic: -0.062, regime: "急跌" },
				{ month: "2026-06", q5_return: 0.012, q4_return: 0.034, rank_ic: -0.048, regime: "急跌" },
				{ month: "2026-08", q5_return: 0.059, q4_return: 0.025, rank_ic: 0.075, regime: "上行" },
				{ month: "2026-09", q5_return: 0.031, q4_return: 0.019, rank_ic: 0.1, regime: "急跌" },
			]),
		].sort((a, b) => a.month.localeCompare(b.month));
		const topK = body.top_k ?? 2;
		const ablatedSet = new Set(
			body.explicit_ablated_months ??
				[...pts]
					.sort((a, b) => b.q5_return - a.q5_return)
					.slice(0, topK)
					.map((p) => p.month),
		);
		let fullNav = 1;
		let ablatedNav = 1;
		const curvePoints = pts.map((pt) => {
			const isAblated = ablatedSet.has(pt.month);
			fullNav *= 1 + pt.q5_return;
			if (!isAblated) ablatedNav *= 1 + pt.q5_return;
			return {
				month: pt.month,
				full_q5_nav: Number(fullNav.toFixed(8)),
				ablated_q5_nav: Number(ablatedNav.toFixed(8)),
				q5_return_rate: Number(pt.q5_return.toFixed(8)),
				is_ablated: isAblated,
			};
		});
		const fullRate = Number((fullNav - 1).toFixed(8));
		const ablatedRate = Number((ablatedNav - 1).toFixed(8));
		const reductionPp = Number(((fullNav - ablatedNav) * 100).toFixed(6));
		const inversions = pts
			.filter((pt) => pt.q4_return != null && pt.q4_return > pt.q5_return)
			.map((pt) => ({
				month: pt.month,
				q4_return_rate: Number((pt.q4_return ?? 0).toFixed(8)),
				q5_return_rate: Number(pt.q5_return.toFixed(8)),
				inversion_gap_pp: Number((((pt.q4_return ?? 0) - pt.q5_return) * 100).toFixed(6)),
				rank_ic: pt.rank_ic ?? null,
				regime: pt.regime ?? null,
			}));
		const response: ConcentrationAblationResponse = {
			ablation: {
				top_k: topK,
				ablated_months: pts.filter((pt) => ablatedSet.has(pt.month)).map((pt) => pt.month),
				full_total_return_rate: fullRate,
				ablated_total_return_rate: ablatedRate,
				return_reduction_pp: reductionPp,
				concentration_share_ratio: fullNav !== 1 ? Number(((fullNav - ablatedNav) / (fullNav - 1)).toFixed(6)) : null,
				curve_points: curvePoints,
			},
			q4_q5_inversions: inversions,
		};
		return HttpResponse.json({ data: response });
	}),
	http.get("/api/v1/research/private-notes", ({ request }) => {
		const url = new URL(request.url);
		const snap = url.searchParams.get("snapshot_as_of_date");
		const subjectType = url.searchParams.get("subject_type");
		const subjectId = url.searchParams.get("subject_id");
		const notes = mockPrivateNotes.filter(
			(n) =>
				(!snap || n.snapshot_as_of_date === snap) &&
				(!subjectType || n.subject_type === subjectType) &&
				(!subjectId || n.subject_id === subjectId),
		);
		return HttpResponse.json({ data: { notes } });
	}),
	http.post("/api/v1/research/private-notes", async ({ request }) => {
		const body = (await request.json()) as CreatePrivateNoteRequest;
		const created: PrivateResearchNoteResponse = {
			note_id: body.note_id ?? `pn-${Date.now().toString(36)}`,
			snapshot_as_of_date: body.snapshot_as_of_date,
			subject_type: body.subject_type,
			subject_id: body.subject_id,
			content: body.content,
			updated_at: new Date().toISOString(),
		};
		mockPrivateNotes.unshift(created);
		return HttpResponse.json({ data: created }, { status: 201 });
	}),
	http.put("/api/v1/research/private-notes/:noteId", async ({ params, request }) => {
		const idx = mockPrivateNotes.findIndex((n) => n.note_id === params["noteId"]);
		if (idx < 0) {
			return HttpResponse.json({ detail: "note not found", error_code: "NOT_FOUND" }, { status: 404 });
		}
		const body = (await request.json()) as UpdatePrivateNoteRequest;
		const existing = mockPrivateNotes[idx]!;
		const updated: PrivateResearchNoteResponse = {
			...existing,
			content: body.content,
			snapshot_as_of_date: body.snapshot_as_of_date ?? existing.snapshot_as_of_date,
			updated_at: new Date().toISOString(),
		};
		mockPrivateNotes[idx] = updated;
		return HttpResponse.json({ data: updated });
	}),
	http.delete("/api/v1/research/private-notes/:noteId", ({ params }) => {
		const id = String(params["noteId"]);
		const idx = mockPrivateNotes.findIndex((n) => n.note_id === id);
		if (idx >= 0) mockPrivateNotes.splice(idx, 1);
		return HttpResponse.json({ data: { deleted_id: id, deleted: true } });
	}),
	http.get("/api/v1/research/custom-factors", () => HttpResponse.json({ data: mockCustomFactors })),
	http.post("/api/v1/research/custom-factors", async ({ request }) => {
		const body = (await request.json()) as Record<string, unknown>;
		const now = new Date().toISOString();
		const created = {
			factor_id: `cf_mock_${mockCustomFactors.length + 1}`,
			name: String(body["name"] ?? "custom"),
			expression: String(body["expression"] ?? "eq.close"),
			asset_class: (body["asset_class"] === "etf" ? "etf" : "stock") as "stock" | "etf",
			category: String(body["category"] ?? "custom"),
			description: String(body["description"] ?? ""),
			tags: [] as string[],
			last_ic: typeof body["last_ic"] === "number" ? body["last_ic"] : null,
			last_icir: typeof body["last_icir"] === "number" ? body["last_icir"] : null,
			created_at: now,
			updated_at: now,
		};
		mockCustomFactors.push(created);
		return HttpResponse.json({ data: created });
	}),
	http.delete("/api/v1/research/custom-factors/:factorId", ({ params }) => {
		const id = String(params["factorId"]);
		const idx = mockCustomFactors.findIndex((f) => f.factor_id === id);
		if (idx >= 0) mockCustomFactors.splice(idx, 1);
		return HttpResponse.json({ data: { deleted_id: id, deleted: true } });
	}),
	http.get("/api/v1/research/external-signals", () => HttpResponse.json({ data: mockExternalSignals })),
	http.post("/api/v1/research/external-signals", async ({ request }) => {
		const body = (await request.json()) as Record<string, unknown>;
		const now = new Date().toISOString();
		const created = {
			signal_name: String(body["signal_name"] ?? "ext_alpha"),
			storage_path: String(body["file_path"] ?? "/tmp/alpha.parquet"),
			file_format: (String(body["file_path"] ?? "").endsWith(".csv") ? "csv" : "parquet") as "parquet" | "csv",
			asset_class: (body["asset_class"] === "etf" ? "etf" : "stock") as "stock" | "etf",
			description: String(body["description"] ?? ""),
			row_count: 1200,
			instrument_count: 300,
			min_trade_date: "2025-01-02",
			max_trade_date: "2026-10-15",
			has_available_at: true,
			checksum_sha256: "abc123",
			registered_at: now,
			updated_at: now,
		};
		mockExternalSignals.push(created);
		return HttpResponse.json({ data: created });
	}),
	http.delete("/api/v1/research/external-signals/:signalName", ({ params }) => {
		const name = String(params["signalName"]);
		const idx = mockExternalSignals.findIndex((s) => s.signal_name === name);
		if (idx >= 0) mockExternalSignals.splice(idx, 1);
		return HttpResponse.json({ data: { deleted_id: name, deleted: true } });
	}),
];
