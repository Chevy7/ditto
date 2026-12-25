import { queryOptions } from "@tanstack/react-query";
import {
	listComparisonEvidences,
	listFalsifiedHypotheses,
	listPrivateNotes,
	listStudyDrafts,
	researchWorkspaceKeys,
} from "../api/research-workspace";

export const researchWorkspaceQueries = {
	privateNotes: (
		params: {
			readonly snapshotAsOfDate?: string | undefined;
			readonly subjectType?: string | undefined;
			readonly subjectId?: string | undefined;
		},
		options?: { readonly enabled?: boolean | undefined },
	) =>
		queryOptions({
			queryKey: researchWorkspaceKeys.privateNotes(params),
			queryFn: ({ signal }) => listPrivateNotes(params, signal),
			enabled: options?.enabled ?? true,
		}),
	studyDrafts: (
		params?: { readonly presetKey?: string | undefined; readonly monthQuery?: string | undefined },
		options?: {
			readonly enabled?: boolean | undefined;
			readonly staleTime?: number | undefined;
			readonly retry?: boolean | number | undefined;
		},
	) =>
		queryOptions({
			queryKey: researchWorkspaceKeys.studyDrafts(params),
			queryFn: ({ signal }) => listStudyDrafts(params, signal),
			...(options?.enabled !== undefined ? { enabled: options.enabled } : {}),
			...(options?.staleTime !== undefined ? { staleTime: options.staleTime } : {}),
			...(options?.retry !== undefined ? { retry: options.retry } : {}),
		}),
	falsifiedHypotheses: (options?: { readonly enabled?: boolean | undefined }) =>
		queryOptions({
			queryKey: researchWorkspaceKeys.falsifiedHypotheses(),
			queryFn: ({ signal }) => listFalsifiedHypotheses(signal),
			enabled: options?.enabled ?? true,
		}),
	comparisonEvidences: (
		params: { readonly baselineRunId?: string | undefined; readonly variantRunId?: string | undefined },
		options?: { readonly enabled?: boolean | undefined },
	) =>
		queryOptions({
			queryKey: researchWorkspaceKeys.comparisonEvidences(params),
			queryFn: ({ signal }) => listComparisonEvidences(params, signal),
			enabled: options?.enabled ?? true,
		}),
};
