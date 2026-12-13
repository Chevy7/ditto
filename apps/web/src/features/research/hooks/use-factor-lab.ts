import { useMutation, useQuery } from "@tanstack/react-query";
import {
	combineFactors,
	computeFactorCorrelationMatrix,
	type EvaluateFactorInput,
	evaluateFactorExpression,
	fetchFactorPresets,
	fetchFactorSchemaDictionary,
} from "../api/factor-lab";

export const factorLabKeys = {
	all: ["research", "factor-lab"] as const,
	dictionary: () => [...factorLabKeys.all, "schema-dictionary"] as const,
	presets: () => [...factorLabKeys.all, "presets"] as const,
};

export function useFactorSchemaDictionary() {
	return useQuery({
		queryKey: factorLabKeys.dictionary(),
		queryFn: fetchFactorSchemaDictionary,
		staleTime: 10 * 60_000,
	});
}

export function useFactorPresets() {
	return useQuery({
		queryKey: factorLabKeys.presets(),
		queryFn: fetchFactorPresets,
		staleTime: 10 * 60_000,
	});
}

export function useEvaluateFactorMutation() {
	return useMutation({
		mutationFn: ({ input, signal }: { readonly input: EvaluateFactorInput; readonly signal?: AbortSignal }) =>
			evaluateFactorExpression(input, signal),
	});
}

export function useFactorCorrelationMutation() {
	return useMutation({
		mutationFn: ({
			input,
			signal,
		}: {
			readonly input: Parameters<typeof computeFactorCorrelationMatrix>[0];
			readonly signal?: AbortSignal;
		}) => computeFactorCorrelationMatrix(input, signal),
	});
}

export function useFactorCombineMutation() {
	return useMutation({
		mutationFn: ({
			input,
			signal,
		}: {
			readonly input: Parameters<typeof combineFactors>[0];
			readonly signal?: AbortSignal;
		}) => combineFactors(input, signal),
	});
}
