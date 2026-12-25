import { queryOptions } from "@tanstack/react-query";
import { getStudyDraft, listFalsifiedHypotheses, researchWorkspaceKeys } from "@/entities/query-clock";
import { fetchFactorCatalog } from "../api/factor-catalog";
import {
	type AssetClassParam,
	fetchCustomFactors,
	fetchExternalSignals,
	fetchFactorPresets,
	fetchFactorSchemaDictionary,
} from "../api/factor-lab";

export const factorLabKeys = {
	all: ["research", "factor-lab"] as const,
	dictionary: () => [...factorLabKeys.all, "schema-dictionary"] as const,
	presets: () => [...factorLabKeys.all, "presets"] as const,
	customFactors: (assetClass?: AssetClassParam) =>
		[...factorLabKeys.all, "custom-factors", assetClass ?? "all"] as const,
	externalSignals: () => [...factorLabKeys.all, "external-signals"] as const,
};

export const factorLabQueries = {
	studyDraft: (studyId: string) =>
		queryOptions({
			queryKey: researchWorkspaceKeys.studyDraft(studyId),
			queryFn: ({ signal }) => getStudyDraft(studyId, signal),
			enabled: Boolean(studyId),
		}),
	falsifiedHypotheses: (enabled: boolean) =>
		queryOptions({
			queryKey: researchWorkspaceKeys.falsifiedHypotheses(),
			queryFn: ({ signal }) => listFalsifiedHypotheses(signal),
			enabled,
		}),
	catalog: () =>
		queryOptions({
			queryKey: ["research", "factor-catalog"] as const,
			queryFn: fetchFactorCatalog,
		}),
	dictionary: () =>
		queryOptions({
			queryKey: factorLabKeys.dictionary(),
			queryFn: fetchFactorSchemaDictionary,
			staleTime: 10 * 60_000,
		}),
	presets: () =>
		queryOptions({
			queryKey: factorLabKeys.presets(),
			queryFn: fetchFactorPresets,
			staleTime: 10 * 60_000,
		}),
	customFactors: (assetClass?: AssetClassParam) =>
		queryOptions({
			queryKey: factorLabKeys.customFactors(assetClass),
			queryFn: ({ signal }) => fetchCustomFactors(assetClass, signal),
		}),
	externalSignals: () =>
		queryOptions({
			queryKey: factorLabKeys.externalSignals(),
			queryFn: ({ signal }) => fetchExternalSignals(signal),
		}),
};
