import type { components } from "@/api/generated/schema";
import { apiClient, LONG_API_TIMEOUT_MS } from "@/api/transport";

export type StudyQuestionTypeLiteral = components["schemas"]["StudyQuestionTypeLiteral"];
export type StudyValidationScopeLiteral = components["schemas"]["StudyValidationScopeLiteral"];
export type StudyValidationScopeRowResponse = components["schemas"]["StudyValidationScopeRowResponse"];
export type StudyValidationScopeEvaluationResponse = components["schemas"]["StudyValidationScopeEvaluationResponse"];
export type ResearchStudyDraftResponse = components["schemas"]["ResearchStudyDraftResponse"];
export type ResearchStudyDraftListResponse = components["schemas"]["ResearchStudyDraftListResponse"];
export type CreateStudyDraftRequest = components["schemas"]["CreateStudyDraftRequest"];
export type UpdateStudyDraftRequest = components["schemas"]["UpdateStudyDraftRequest"];

export type FalsifiedHypothesisResponse = components["schemas"]["FalsifiedHypothesisResponse"];
export type FalsifiedHypothesisListResponse = components["schemas"]["FalsifiedHypothesisListResponse"];
export type CreateFalsifiedHypothesisRequest = components["schemas"]["CreateFalsifiedHypothesisRequest"];

export type SavedComparisonEvidenceResponse = components["schemas"]["SavedComparisonEvidenceResponse"];
export type SavedComparisonEvidenceListResponse = components["schemas"]["SavedComparisonEvidenceListResponse"];
export type CreateSavedComparisonEvidenceRequest = components["schemas"]["CreateSavedComparisonEvidenceRequest"];

export type MonthlyReturnPointRequest = components["schemas"]["MonthlyReturnPointRequest"];
export type ConcentrationAblationRequest = components["schemas"]["ConcentrationAblationRequest"];
export type ConcentrationAblationCurvePointResponse = components["schemas"]["ConcentrationAblationCurvePointResponse"];
export type ConcentrationAblationResultResponse = components["schemas"]["ConcentrationAblationResultResponse"];
export type Q4Q5InversionPairResponse = components["schemas"]["Q4Q5InversionPairResponse"];
export type ConcentrationAblationResponse = components["schemas"]["ConcentrationAblationResponse"];

export type PrivateResearchNoteResponse = components["schemas"]["PrivateResearchNoteResponse"];
export type PrivateResearchNoteListResponse = components["schemas"]["PrivateResearchNoteListResponse"];
export type CreatePrivateNoteRequest = components["schemas"]["CreatePrivateNoteRequest"];
export type UpdatePrivateNoteRequest = components["schemas"]["UpdatePrivateNoteRequest"];
export type DeleteResearchResourceResponse = components["schemas"]["DeleteReceipt"];

const MONTH_QUERY_PATTERN = /^(?:(\d{4})|(\d{2}))-(0[1-9]|1[0-2])$/u;

/** Normalize a Cmd+K month query token (`2026-09` or `26-03`) to canonical `YYYY-MM` or null. */
export function parseMonthQueryToken(raw: string): string | null {
	const trimmed = raw.trim();
	const match = MONTH_QUERY_PATTERN.exec(trimmed);
	if (!match) return null;
	const year = match[1] ?? `20${match[2]}`;
	const month = match[3];
	return `${year}-${month}`;
}

export const researchWorkspaceKeys = {
	all: ["research-workspace"] as const,
	studyDrafts: (params?: { readonly presetKey?: string | undefined; readonly monthQuery?: string | undefined }) =>
		[...researchWorkspaceKeys.all, "study-drafts", params?.presetKey ?? "", params?.monthQuery ?? ""] as const,
	studyDraft: (studyId: string) => [...researchWorkspaceKeys.all, "study-draft", studyId] as const,
	falsifiedHypotheses: () => [...researchWorkspaceKeys.all, "falsified-hypotheses"] as const,
	comparisonEvidences: (params?: {
		readonly baselineRunId?: string | undefined;
		readonly variantRunId?: string | undefined;
	}) =>
		[
			...researchWorkspaceKeys.all,
			"comparison-evidences",
			params?.baselineRunId ?? "",
			params?.variantRunId ?? "",
		] as const,
	privateNotes: (params?: {
		readonly snapshotAsOfDate?: string | undefined;
		readonly subjectType?: string | undefined;
		readonly subjectId?: string | undefined;
	}) =>
		[
			...researchWorkspaceKeys.all,
			"private-notes",
			params?.snapshotAsOfDate ?? "",
			params?.subjectType ?? "",
			params?.subjectId ?? "",
		] as const,
};

export function listStudyDrafts(
	params?: { readonly presetKey?: string | undefined; readonly monthQuery?: string | undefined },
	signal?: AbortSignal,
): Promise<ResearchStudyDraftListResponse> {
	const query: { preset_key?: string; month_query?: string } = {};
	if (params?.presetKey) query.preset_key = params.presetKey;
	if (params?.monthQuery) query.month_query = params.monthQuery;
	return apiClient.get("/api/v1/research/study-drafts", {
		...(Object.keys(query).length > 0 ? { params: { query } } : {}),
		...(signal ? { signal } : {}),
	});
}

export async function getStudyDraft(studyId: string, signal?: AbortSignal): Promise<ResearchStudyDraftResponse> {
	const draft = await apiClient.get("/api/v1/research/study-drafts/{study_id}", {
		params: { path: { study_id: studyId } },
		...(signal ? { signal } : {}),
	});
	if (draft.study_id !== studyId) throw new Error("返回的研究草稿与请求不符");
	return draft;
}

export function createStudyDraft(
	body: CreateStudyDraftRequest,
	signal?: AbortSignal,
): Promise<ResearchStudyDraftResponse> {
	return apiClient.post("/api/v1/research/study-drafts", {
		body,
		...(signal ? { signal } : {}),
	});
}

export function updateStudyDraft(
	studyId: string,
	body: UpdateStudyDraftRequest,
	signal?: AbortSignal,
): Promise<ResearchStudyDraftResponse> {
	return apiClient.put("/api/v1/research/study-drafts/{study_id}", {
		params: { path: { study_id: studyId } },
		body,
		...(signal ? { signal } : {}),
	});
}

export function deleteStudyDraft(studyId: string, signal?: AbortSignal): Promise<DeleteResearchResourceResponse> {
	return apiClient.delete("/api/v1/research/study-drafts/{study_id}", {
		params: { path: { study_id: studyId } },
		...(signal ? { signal } : {}),
	});
}

export function listFalsifiedHypotheses(signal?: AbortSignal): Promise<FalsifiedHypothesisListResponse> {
	return apiClient.get("/api/v1/research/falsified-hypotheses", signal ? { signal } : undefined);
}

export function createFalsifiedHypothesis(
	body: CreateFalsifiedHypothesisRequest,
	signal?: AbortSignal,
): Promise<FalsifiedHypothesisResponse> {
	return apiClient.post("/api/v1/research/falsified-hypotheses", {
		body,
		...(signal ? { signal } : {}),
	});
}

export function deleteFalsifiedHypothesis(
	hypothesisId: string,
	signal?: AbortSignal,
): Promise<DeleteResearchResourceResponse> {
	return apiClient.delete("/api/v1/research/falsified-hypotheses/{hypothesis_id}", {
		params: { path: { hypothesis_id: hypothesisId } },
		...(signal ? { signal } : {}),
	});
}

export function listComparisonEvidences(
	params?: { readonly baselineRunId?: string | undefined; readonly variantRunId?: string | undefined },
	signal?: AbortSignal,
): Promise<SavedComparisonEvidenceListResponse> {
	const query: { baseline_run_id?: string; variant_run_id?: string } = {};
	if (params?.baselineRunId) query.baseline_run_id = params.baselineRunId;
	if (params?.variantRunId) query.variant_run_id = params.variantRunId;
	return apiClient.get("/api/v1/research/comparison-evidences", {
		...(Object.keys(query).length > 0 ? { params: { query } } : {}),
		...(signal ? { signal } : {}),
	});
}

export function createComparisonEvidence(
	body: CreateSavedComparisonEvidenceRequest,
	signal?: AbortSignal,
): Promise<SavedComparisonEvidenceResponse> {
	return apiClient.post("/api/v1/research/comparison-evidences", {
		body,
		...(signal ? { signal } : {}),
	});
}

export function deleteComparisonEvidence(
	evidenceId: string,
	signal?: AbortSignal,
): Promise<DeleteResearchResourceResponse> {
	return apiClient.delete("/api/v1/research/comparison-evidences/{evidence_id}", {
		params: { path: { evidence_id: evidenceId } },
		...(signal ? { signal } : {}),
	});
}

export function computeFactorConcentrationAblation(
	body: ConcentrationAblationRequest,
	signal?: AbortSignal,
): Promise<ConcentrationAblationResponse> {
	return apiClient.post("/api/v1/research/factors/concentration-ablation", {
		body,
		timeoutMs: LONG_API_TIMEOUT_MS,
		...(signal ? { signal } : {}),
	});
}

export function listPrivateNotes(
	params?: {
		readonly snapshotAsOfDate?: string | undefined;
		readonly subjectType?: string | undefined;
		readonly subjectId?: string | undefined;
	},
	signal?: AbortSignal,
): Promise<PrivateResearchNoteListResponse> {
	const query: { snapshot_as_of_date?: string; subject_type?: string; subject_id?: string } = {};
	if (params?.snapshotAsOfDate) query.snapshot_as_of_date = params.snapshotAsOfDate;
	if (params?.subjectType) query.subject_type = params.subjectType;
	if (params?.subjectId) query.subject_id = params.subjectId;
	return apiClient.get("/api/v1/research/private-notes", {
		...(Object.keys(query).length > 0 ? { params: { query } } : {}),
		...(signal ? { signal } : {}),
	});
}

export function createPrivateNote(
	body: CreatePrivateNoteRequest,
	signal?: AbortSignal,
): Promise<PrivateResearchNoteResponse> {
	return apiClient.post("/api/v1/research/private-notes", {
		body,
		...(signal ? { signal } : {}),
	});
}

export function updatePrivateNote(
	noteId: string,
	body: UpdatePrivateNoteRequest,
	signal?: AbortSignal,
): Promise<PrivateResearchNoteResponse> {
	return apiClient.put("/api/v1/research/private-notes/{note_id}", {
		params: { path: { note_id: noteId } },
		body,
		...(signal ? { signal } : {}),
	});
}

export function deletePrivateNote(noteId: string, signal?: AbortSignal): Promise<DeleteResearchResourceResponse> {
	return apiClient.delete("/api/v1/research/private-notes/{note_id}", {
		params: { path: { note_id: noteId } },
		...(signal ? { signal } : {}),
	});
}
