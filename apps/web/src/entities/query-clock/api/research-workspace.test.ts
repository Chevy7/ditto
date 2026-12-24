import { HttpResponse, http } from "msw";
import { describe, expect, it } from "vitest";
import { server } from "@/test/setup-msw";
import {
	computeFactorConcentrationAblation,
	createComparisonEvidence,
	createFalsifiedHypothesis,
	createPrivateNote,
	createStudyDraft,
	deleteComparisonEvidence,
	deleteFalsifiedHypothesis,
	deletePrivateNote,
	deleteStudyDraft,
	getStudyDraft,
	listComparisonEvidences,
	listFalsifiedHypotheses,
	listPrivateNotes,
	listStudyDrafts,
	parseMonthQueryToken,
	researchWorkspaceKeys,
	updatePrivateNote,
	updateStudyDraft,
} from "./research-workspace";

describe("research-workspace typed API client", () => {
	it("normalizes YYYY-MM and YY-MM month tokens for Cmd+K search", () => {
		expect(parseMonthQueryToken("2026-09")).toBe("2026-09");
		expect(parseMonthQueryToken("26-03")).toBe("2026-03");
		expect(parseMonthQueryToken("  26-12  ")).toBe("2026-12");
		expect(parseMonthQueryToken("2026-13")).toBeNull();
		expect(parseMonthQueryToken("26-00")).toBeNull();
		expect(parseMonthQueryToken("momentum")).toBeNull();
	});

	it("generates stable query keys across all research workspace resources", () => {
		expect(researchWorkspaceKeys.studyDrafts()).toEqual(["research-workspace", "study-drafts", "", ""]);
		expect(researchWorkspaceKeys.studyDrafts({ presetKey: "mom", monthQuery: "2026-09" })).toEqual([
			"research-workspace",
			"study-drafts",
			"mom",
			"2026-09",
		]);
		expect(researchWorkspaceKeys.studyDraft("sd-1")).toEqual(["research-workspace", "study-draft", "sd-1"]);
		expect(researchWorkspaceKeys.falsifiedHypotheses()).toEqual(["research-workspace", "falsified-hypotheses"]);
		expect(researchWorkspaceKeys.comparisonEvidences()).toEqual(["research-workspace", "comparison-evidences", "", ""]);
		expect(researchWorkspaceKeys.comparisonEvidences({ baselineRunId: "r1", variantRunId: "r2" })).toEqual([
			"research-workspace",
			"comparison-evidences",
			"r1",
			"r2",
		]);
		expect(researchWorkspaceKeys.privateNotes()).toEqual(["research-workspace", "private-notes", "", "", ""]);
		expect(
			researchWorkspaceKeys.privateNotes({
				snapshotAsOfDate: "2026-09-18",
				subjectType: "backtest_run",
				subjectId: "bt-001",
			}),
		).toEqual(["research-workspace", "private-notes", "2026-09-18", "backtest_run", "bt-001"]);
	});

	it("performs full study drafts lifecycle (list, get, create, update, delete)", async () => {
		let capturedQuery = "";
		server.use(
			http.get("/api/v1/research/study-drafts", ({ request }) => {
				capturedQuery = new URL(request.url).search;
				return HttpResponse.json({
					data: {
						drafts: [
							{
								study_id: "sd-crash-3of3",
								preset_key: "small-cap-quality-rev",
								formula: "cs_rank(fin.roe_ttm)",
								universe_scope: "csi800",
								start_date: "2024-01-01",
								end_date: "2026-09-30",
								cost_bps: 15,
								question_type: "crash_breadth",
								regime_highlight: "crash",
								validation_scope: "all_crash_3of3",
								ablated_months: [],
								observation_months: ["2026-03", "2026-06", "2026-09"],
								active_month: "2026-09",
								trial_max_weight: 0.08,
								checked_at: "2026-09-30",
								origin_snapshot: {},
								updated_at: "2026-10-01T08:00:00Z",
								scope_evaluation: {
									validation_scope: "all_crash_3of3",
									total_count: 3,
									included_count: 3,
									scope_ratio_label: "全部急跌月 3 / 3",
									mean_included_ic: -0.02,
									mean_post_filter_ic: null,
									rows: [
										{
											month: "2026-09",
											raw_ic: 0.1,
											post_filter_ic: null,
											regime: "crash",
											included: true,
											exclusion_reason: null,
										},
									],
								},
							},
						],
					},
				});
			}),
			http.get("/api/v1/research/study-drafts/:studyId", ({ params }) =>
				HttpResponse.json({
					data: {
						study_id: String(params["studyId"]),
						preset_key: "small-cap-quality-rev",
						formula: "cs_rank(fin.roe_ttm)",
						universe_scope: "csi800",
						start_date: "2024-01-01",
						end_date: "2026-09-30",
						cost_bps: 15,
						question_type: "crash_breadth",
						regime_highlight: "crash",
						validation_scope: "failed_only_2of3",
						ablated_months: [],
						observation_months: ["2026-03", "2026-06", "2026-09"],
						active_month: "2026-09",
						trial_max_weight: 0.08,
						checked_at: "2026-09-30",
						origin_snapshot: {},
						updated_at: "2026-10-01T08:00:00Z",
						scope_evaluation: null,
					},
				}),
			),
			http.post("/api/v1/research/study-drafts", async ({ request }) => {
				const body = (await request.json()) as Record<string, unknown>;
				return HttpResponse.json(
					{
						data: {
							study_id: String(body["study_id"] ?? "sd-created"),
							preset_key: String(body["preset_key"]),
							formula: String(body["formula"]),
							universe_scope: String(body["universe_scope"] ?? "csi800"),
							start_date: String(body["start_date"]),
							end_date: String(body["end_date"]),
							cost_bps: Number(body["cost_bps"] ?? 15),
							question_type: String(body["question_type"] ?? "custom"),
							regime_highlight: (body["regime_highlight"] as string | null) ?? null,
							validation_scope: String(body["validation_scope"] ?? "full"),
							ablated_months: (body["ablated_months"] as string[]) ?? [],
							observation_months: (body["observation_months"] as string[]) ?? [],
							active_month: (body["active_month"] as string | null) ?? null,
							trial_max_weight: (body["trial_max_weight"] as number | null) ?? null,
							checked_at: (body["checked_at"] as string | null) ?? null,
							origin_snapshot: (body["origin_snapshot"] as Record<string, unknown>) ?? {},
							updated_at: "2026-10-01T08:00:00Z",
							scope_evaluation: null,
						},
					},
					{ status: 201 },
				);
			}),
			http.put("/api/v1/research/study-drafts/:studyId", async ({ params, request }) => {
				const body = (await request.json()) as Record<string, unknown>;
				return HttpResponse.json({
					data: {
						study_id: String(params["studyId"]),
						preset_key: "small-cap-quality-rev",
						formula: String(body["formula"] ?? "cs_rank(fin.roe_ttm)"),
						universe_scope: "csi800",
						start_date: "2024-01-01",
						end_date: "2026-09-30",
						cost_bps: 15,
						question_type: "crash_breadth",
						regime_highlight: "crash",
						validation_scope: String(body["validation_scope"] ?? "failed_only_2of3"),
						ablated_months: [],
						observation_months: ["2026-03", "2026-06", "2026-09"],
						active_month: String(body["active_month"] ?? "2026-09"),
						trial_max_weight: null,
						checked_at: null,
						origin_snapshot: {},
						updated_at: "2026-10-01T08:05:00Z",
						scope_evaluation: null,
					},
				});
			}),
			http.delete("/api/v1/research/study-drafts/:studyId", ({ params }) =>
				HttpResponse.json({ data: { resource_id: String(params["studyId"]), deleted: true } }),
			),
		);

		const all = await listStudyDrafts();
		expect(all.drafts).toHaveLength(1);
		expect(capturedQuery).toBe("");

		const controller = new AbortController();
		const filtered = await listStudyDrafts(
			{ presetKey: "small-cap-quality-rev", monthQuery: "2026-09" },
			controller.signal,
		);
		expect(filtered.drafts[0]?.study_id).toBe("sd-crash-3of3");
		expect(capturedQuery).toContain("preset_key=small-cap-quality-rev");
		expect(capturedQuery).toContain("month_query=2026-09");

		const one = await getStudyDraft("sd-crash-3of3", controller.signal);
		expect(one.validation_scope).toBe("failed_only_2of3");
		const oneNoSig = await getStudyDraft("sd-crash-3of3");
		expect(oneNoSig.study_id).toBe("sd-crash-3of3");

		const created = await createStudyDraft(
			{
				preset_key: "small-cap-quality-rev",
				formula: "cs_rank(fin.roe_ttm)",
				universe_scope: "csi800",
				cost_bps: 15,
				start_date: "2024-01-01",
				end_date: "2026-09-30",
				question_type: "crash_breadth",
				validation_scope: "all_crash_3of3",
				observation_months: ["2026-09"],
				active_month: "2026-09",
			},
			controller.signal,
		);
		expect(created.study_id).toBe("sd-created");
		await createStudyDraft({
			preset_key: "small-cap-quality-rev",
			formula: "cs_rank(eq.close)",
			universe_scope: "csi800",
			cost_bps: 15,
			question_type: "custom",
			validation_scope: "full",
			start_date: "2024-01-01",
			end_date: "2026-09-30",
		});

		const updated = await updateStudyDraft("sd-created", { validation_scope: "failed_only_2of3" }, controller.signal);
		expect(updated.validation_scope).toBe("failed_only_2of3");
		await updateStudyDraft("sd-created", { active_month: "2026-03" });

		const deleted = await deleteStudyDraft("sd-created", controller.signal);
		expect(deleted.deleted).toBe(true);
		await deleteStudyDraft("sd-created");
	});

	it("manages falsified hypotheses, comparison evidences, concentration ablation and private notes", async () => {
		const controller = new AbortController();
		server.use(
			http.get("/api/v1/research/falsified-hypotheses", () =>
				HttpResponse.json({
					data: {
						hypotheses: [
							{
								hypothesis_id: "fh-1",
								formula: "cs_rank(eq.pe_ttm)",
								universe_scope: "csi800",
								evidence_summary: "Top-2 months accounted for 82% of Q5 spread",
								archived_date: "2026-09-18",
								created_at: "2026-09-18T10:00:00Z",
							},
						],
					},
				}),
			),
			http.post("/api/v1/research/falsified-hypotheses", async ({ request }) => {
				const body = (await request.json()) as Record<string, unknown>;
				return HttpResponse.json(
					{
						data: {
							hypothesis_id: "fh-new",
							formula: String(body["formula"]),
							universe_scope: String(body["universe_scope"]),
							evidence_summary: String(body["evidence_summary"]),
							archived_date: String(body["archived_date"] ?? "2026-09-20"),
							created_at: "2026-09-20T10:00:00Z",
						},
					},
					{ status: 201 },
				);
			}),
			http.delete("/api/v1/research/falsified-hypotheses/:hypothesisId", ({ params }) =>
				HttpResponse.json({ data: { resource_id: String(params["hypothesisId"]), deleted: true } }),
			),
			http.get("/api/v1/research/comparison-evidences", () =>
				HttpResponse.json({
					data: {
						evidences: [
							{
								evidence_id: "ev-1",
								baseline_run_id: "bt-001",
								variant_run_id: "bt-002",
								active_tab: "compare",
								cursor_date: "2026-06-12",
								zoom_start: "2026-06-01",
								zoom_end: "2026-06-30",
								snapshot_readings: { same_day_return_diff_pp: 0.42 },
								user_judgment: "Variant avoided chase fill",
								created_at: "2026-09-20T10:00:00Z",
							},
						],
					},
				}),
			),
			http.post("/api/v1/research/comparison-evidences", async ({ request }) => {
				const body = (await request.json()) as Record<string, unknown>;
				return HttpResponse.json(
					{
						data: {
							evidence_id: "ev-new",
							baseline_run_id: String(body["baseline_run_id"]),
							variant_run_id: String(body["variant_run_id"]),
							active_tab: String(body["active_tab"] ?? "compare"),
							cursor_date: (body["cursor_date"] as string | null) ?? null,
							zoom_start: (body["zoom_start"] as string | null) ?? null,
							zoom_end: (body["zoom_end"] as string | null) ?? null,
							snapshot_readings: (body["snapshot_readings"] as Record<string, unknown>) ?? {},
							user_judgment: String(body["user_judgment"] ?? ""),
							created_at: "2026-09-20T10:00:00Z",
						},
					},
					{ status: 201 },
				);
			}),
			http.delete("/api/v1/research/comparison-evidences/:evidenceId", ({ params }) =>
				HttpResponse.json({ data: { resource_id: String(params["evidenceId"]), deleted: true } }),
			),
			http.post("/api/v1/research/factors/concentration-ablation", () =>
				HttpResponse.json({
					data: {
						ablation: {
							top_k: 2,
							ablated_months: ["2026-02", "2026-08"],
							full_total_return_pct: 18.4,
							ablated_total_return_pct: 9.8,
							return_reduction_pp: 8.6,
							concentration_share_pct: 46.7,
							curve_points: [
								{
									month: "2026-02",
									full_q5_nav: 1.05,
									ablated_q5_nav: 1.0,
									q5_return_pct: 5.0,
									is_ablated: true,
								},
							],
						},
						q4_q5_inversions: [
							{
								month: "2026-06",
								q4_return_pct: 3.1,
								q5_return_pct: 1.4,
								inversion_gap_pp: 1.7,
								rank_ic: -0.04,
								regime: "crash",
							},
						],
					},
				}),
			),
			http.get("/api/v1/research/private-notes", () =>
				HttpResponse.json({
					data: {
						notes: [
							{
								note_id: "pn-1",
								snapshot_as_of_date: "2026-09-18",
								subject_type: "backtest_run",
								subject_id: "bt-001",
								content: "Historical replay observation",
								updated_at: "2026-09-18T11:00:00Z",
							},
						],
					},
				}),
			),
			http.post("/api/v1/research/private-notes", async ({ request }) => {
				const body = (await request.json()) as Record<string, unknown>;
				return HttpResponse.json(
					{
						data: {
							note_id: "pn-new",
							snapshot_as_of_date: String(body["snapshot_as_of_date"]),
							subject_type: String(body["subject_type"]),
							subject_id: String(body["subject_id"]),
							content: String(body["content"]),
							updated_at: "2026-09-18T11:05:00Z",
						},
					},
					{ status: 201 },
				);
			}),
			http.put("/api/v1/research/private-notes/:noteId", async ({ params, request }) => {
				const body = (await request.json()) as Record<string, unknown>;
				return HttpResponse.json({
					data: {
						note_id: String(params["noteId"]),
						snapshot_as_of_date: String(body["snapshot_as_of_date"] ?? "2026-09-18"),
						subject_type: "backtest_run",
						subject_id: "bt-001",
						content: String(body["content"]),
						updated_at: "2026-09-18T11:10:00Z",
					},
				});
			}),
			http.delete("/api/v1/research/private-notes/:noteId", ({ params }) =>
				HttpResponse.json({ data: { resource_id: String(params["noteId"]), deleted: true } }),
			),
		);

		expect((await listFalsifiedHypotheses()).hypotheses).toHaveLength(1);
		expect((await listFalsifiedHypotheses(controller.signal)).hypotheses[0]?.hypothesis_id).toBe("fh-1");
		expect(
			(
				await createFalsifiedHypothesis(
					{ formula: "cs_rank(eq.pe_ttm)", universe_scope: "csi800", evidence_summary: "Falsified" },
					controller.signal,
				)
			).hypothesis_id,
		).toBe("fh-new");
		await createFalsifiedHypothesis({
			formula: "cs_rank(eq.pb)",
			universe_scope: "csi800",
			evidence_summary: "No edge",
		});
		expect((await deleteFalsifiedHypothesis("fh-new", controller.signal)).deleted).toBe(true);
		await deleteFalsifiedHypothesis("fh-new");

		expect((await listComparisonEvidences()).evidences).toHaveLength(1);
		expect(
			(await listComparisonEvidences({ baselineRunId: "bt-001", variantRunId: "bt-002" }, controller.signal)).evidences,
		).toHaveLength(1);
		expect(
			(
				await createComparisonEvidence(
					{
						baseline_run_id: "bt-001",
						variant_run_id: "bt-002",
						active_tab: "compare",
						cursor_date: "2026-06-12",
						user_judgment: "Good",
					},
					controller.signal,
				)
			).evidence_id,
		).toBe("ev-new");
		await createComparisonEvidence({
			baseline_run_id: "bt-001",
			variant_run_id: "bt-002",
			active_tab: "compare",
			user_judgment: "",
		});
		expect((await deleteComparisonEvidence("ev-new", controller.signal)).deleted).toBe(true);
		await deleteComparisonEvidence("ev-new");

		const ablation = await computeFactorConcentrationAblation(
			{
				asset_class: "stock",
				top_k: 2,
				min_inversion_gap: 0,
				monthly_points: [{ month: "2026-02", q5_return: 0.05, q4_return: 0.03 }],
			},
			controller.signal,
		);
		expect(ablation.ablation.return_reduction_pp).toBe(8.6);
		expect(ablation.q4_q5_inversions[0]?.month).toBe("2026-06");
		await computeFactorConcentrationAblation({ asset_class: "stock", top_k: 2, min_inversion_gap: 0 });

		expect((await listPrivateNotes()).notes).toHaveLength(1);
		expect(
			(
				await listPrivateNotes(
					{ snapshotAsOfDate: "2026-09-18", subjectType: "backtest_run", subjectId: "bt-001" },
					controller.signal,
				)
			).notes[0]?.note_id,
		).toBe("pn-1");
		expect(
			(
				await createPrivateNote(
					{
						snapshot_as_of_date: "2026-09-18",
						subject_type: "backtest_run",
						subject_id: "bt-001",
						content: "Note",
					},
					controller.signal,
				)
			).note_id,
		).toBe("pn-new");
		await createPrivateNote({
			snapshot_as_of_date: "2026-09-18",
			subject_type: "factor",
			subject_id: "f-1",
			content: "Note 2",
		});
		expect((await updatePrivateNote("pn-new", { content: "Edited" }, controller.signal)).content).toBe("Edited");
		await updatePrivateNote("pn-new", { content: "Edited 2" });
		expect((await deletePrivateNote("pn-new", controller.signal)).deleted).toBe(true);
		await deletePrivateNote("pn-new");
	});
});
