import { HttpResponse, http, type RequestHandler } from "msw";
import type {
	ConcentrationAblationBody,
	ConcentrationAblationResponse,
	CreateFalsifiedHypothesisBody,
	CreatePrivateNoteBody,
	CreateSavedComparisonEvidenceBody,
	CreateStudyDraftBody,
	FalsifiedHypothesisResponse,
	PrivateResearchNoteResponse,
	ResearchStudyDraftResponse,
	SavedComparisonEvidenceResponse,
	StudyValidationScopeEvaluationResponse,
	StudyValidationScopeLiteral,
	UpdatePrivateNoteBody,
	UpdateStudyDraftBody,
} from "@/api/research-workspace";
import { mockFactorCatalog } from "../fixtures/factor-catalog-live";

function buildMockScopeEvaluation(scope: StudyValidationScopeLiteral): StudyValidationScopeEvaluationResponse {
	const baseRows = [
		{ month: "2026-03", raw_ic: -0.062, post_filter_ic: 0.018, regime: "急跌" },
		{ month: "2026-06", raw_ic: -0.048, post_filter_ic: null, regime: "急跌" },
		{ month: "2026-09", raw_ic: 0.1, post_filter_ic: null, regime: "急跌" },
	] as const;
	const rows = baseRows.map((row) => {
		const excluded = scope === "failed_only_2of3" && row.raw_ic > 0;
		return {
			...row,
			included: !excluded,
			exclusion_reason: excluded ? "本次未纳入 · 原读数为正" : null,
		};
	});
	const includedRows = rows.filter((r) => r.included);
	const postRows = includedRows.filter((r) => r.post_filter_ic !== null);
	return {
		validation_scope: scope,
		total_count: rows.length,
		included_count: includedRows.length,
		scope_ratio_label:
			scope === "failed_only_2of3"
				? `仅验证失效月 ${includedRows.length} / ${rows.length}`
				: `全部急跌月 ${includedRows.length} / ${rows.length}`,
		mean_included_ic:
			includedRows.length > 0 ? includedRows.reduce((acc, r) => acc + r.raw_ic, 0) / includedRows.length : null,
		mean_post_filter_ic:
			postRows.length > 0 ? postRows.reduce((acc, r) => acc + (r.post_filter_ic ?? 0), 0) / postRows.length : null,
		rows,
	};
}

const mockStudyDrafts: ResearchStudyDraftResponse[] = [
	{
		study_id: "study-small-cap-3of3",
		preset_key: "small-cap-quality-rev",
		formula: "cs_rank(fin.roe_ttm) - cs_rank(eq.close / ts_delay(eq.close, 20) - 1)",
		universe_scope: "csi800",
		date_start: "2024-01-01",
		date_end: "2026-09-30",
		cost_bps: 15,
		question_type: "crash_breadth",
		regime_highlight: "急跌",
		validation_scope: "all_crash_3of3",
		ablated_months: [],
		observation_months: ["2026-03", "2026-06", "2026-09"],
		active_month: "2026-09",
		trial_max_weight: 0.08,
		checked_at: "2026-09-30",
		origin_snapshot: { source: "factor-lab" },
		updated_at: "2026-09-30T15:30:00Z",
		scope_evaluation: buildMockScopeEvaluation("all_crash_3of3"),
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
						dataset: "equity_daily",
						wave: "W1",
						pit_rule: "POST_CLOSE",
					},
					{
						name: "fin.roe_ttm",
						namespace: "fin",
						label: "ROE TTM",
						unit: "%",
						dataset: "equity_financial_ttm",
						wave: "W1",
						pit_rule: "available_date<=trade_date",
					},
					{
						name: "etf.close",
						namespace: "etf",
						label: "ETF 收盘价",
						unit: "CNY",
						dataset: "etf_daily",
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
		const body = (await request.json()) as CreateStudyDraftBody;
		const scope = body.validation_scope ?? "all_crash_3of3";
		const created: ResearchStudyDraftResponse = {
			study_id: body.study_id ?? `study-${Date.now().toString(36)}`,
			preset_key: body.preset_key,
			formula: body.formula,
			universe_scope: body.universe_scope ?? "csi800",
			date_start: body.date_start,
			date_end: body.date_end,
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
		const body = (await request.json()) as UpdateStudyDraftBody;
		const existing = mockStudyDrafts[idx]!;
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
		return HttpResponse.json({ data: { resource_id: id, deleted: idx >= 0 } });
	}),
	http.get("/api/v1/research/falsified-hypotheses", () =>
		HttpResponse.json({ data: { hypotheses: mockFalsifiedHypotheses } }),
	),
	http.post("/api/v1/research/falsified-hypotheses", async ({ request }) => {
		const body = (await request.json()) as CreateFalsifiedHypothesisBody;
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
		return HttpResponse.json({ data: { resource_id: id, deleted: idx >= 0 } });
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
		const body = (await request.json()) as CreateSavedComparisonEvidenceBody;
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
		return HttpResponse.json({ data: { resource_id: id, deleted: idx >= 0 } });
	}),
	http.post("/api/v1/research/factors/concentration-ablation", async ({ request }) => {
		const body = (await request.json()) as ConcentrationAblationBody;
		const pts = body.monthly_points ?? [
			{ month: "2026-01", q5_return: 0.024, q4_return: 0.015, rank_ic: 0.042, regime: "震荡" },
			{ month: "2026-02", q5_return: 0.068, q4_return: 0.032, rank_ic: 0.088, regime: "上行" },
			{ month: "2026-03", q5_return: -0.021, q4_return: 0.008, rank_ic: -0.062, regime: "急跌" },
			{ month: "2026-06", q5_return: 0.012, q4_return: 0.034, rank_ic: -0.048, regime: "急跌" },
			{ month: "2026-08", q5_return: 0.059, q4_return: 0.025, rank_ic: 0.075, regime: "上行" },
			{ month: "2026-09", q5_return: 0.031, q4_return: 0.019, rank_ic: 0.1, regime: "急跌" },
		];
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
				full_q5_nav: Number(fullNav.toFixed(4)),
				ablated_q5_nav: Number(ablatedNav.toFixed(4)),
				q5_return_pct: Number((pt.q5_return * 100).toFixed(2)),
				is_ablated: isAblated,
			};
		});
		const fullPct = Number(((fullNav - 1) * 100).toFixed(2));
		const ablatedPct = Number(((ablatedNav - 1) * 100).toFixed(2));
		const reductionPp = Number((fullPct - ablatedPct).toFixed(2));
		const inversions = pts
			.filter((pt) => pt.q4_return != null && pt.q4_return > pt.q5_return)
			.map((pt) => ({
				month: pt.month,
				q4_return_pct: Number(((pt.q4_return ?? 0) * 100).toFixed(2)),
				q5_return_pct: Number((pt.q5_return * 100).toFixed(2)),
				inversion_gap_pp: Number((((pt.q4_return ?? 0) - pt.q5_return) * 100).toFixed(2)),
				rank_ic: pt.rank_ic ?? null,
				regime: pt.regime ?? null,
			}));
		const response: ConcentrationAblationResponse = {
			ablation: {
				top_k: topK,
				ablated_months: [...ablatedSet],
				full_total_return_pct: fullPct,
				ablated_total_return_pct: ablatedPct,
				return_reduction_pp: reductionPp,
				concentration_share_pct: fullPct !== 0 ? Number(((reductionPp / fullPct) * 100).toFixed(1)) : null,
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
		const body = (await request.json()) as CreatePrivateNoteBody;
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
		const body = (await request.json()) as UpdatePrivateNoteBody;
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
		return HttpResponse.json({ data: { resource_id: id, deleted: idx >= 0 } });
	}),
];
