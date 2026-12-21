import { queryOptions } from "@tanstack/react-query";
import { getStudyDraft, researchWorkspaceKeys } from "@/entities/query-clock";

export const factorLabQueries = {
	studyDraft: (studyId: string) =>
		queryOptions({
			queryKey: researchWorkspaceKeys.studyDraft(studyId),
			queryFn: ({ signal }) => getStudyDraft(studyId, signal),
			enabled: Boolean(studyId),
		}),
};
