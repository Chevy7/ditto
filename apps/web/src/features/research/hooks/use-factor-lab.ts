import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
	type AssetClassParam,
	type CustomFactorUpsertInput,
	combineFactors,
	computeFactorCorrelationMatrix,
	deleteCustomFactor,
	deleteExternalSignal,
	type EvaluateFactorInput,
	type ExternalAlphaSignalRegisterInput,
	evaluateFactorExpression,
	fetchCustomFactors,
	fetchExternalSignals,
	fetchFactorPresets,
	fetchFactorSchemaDictionary,
	registerExternalSignal,
	upsertCustomFactor,
} from "../api/factor-lab";

export const factorLabKeys = {
	all: ["research", "factor-lab"] as const,
	dictionary: () => [...factorLabKeys.all, "schema-dictionary"] as const,
	presets: () => [...factorLabKeys.all, "presets"] as const,
	customFactors: (assetClass?: AssetClassParam) =>
		[...factorLabKeys.all, "custom-factors", assetClass ?? "all"] as const,
	externalSignals: () => [...factorLabKeys.all, "external-signals"] as const,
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

export function useCustomFactors(assetClass?: AssetClassParam) {
	return useQuery({
		queryKey: factorLabKeys.customFactors(assetClass),
		queryFn: ({ signal }) => fetchCustomFactors(assetClass, signal),
	});
}

export function useUpsertCustomFactorMutation() {
	const queryClient = useQueryClient();
	return useMutation({
		mutationFn: (body: CustomFactorUpsertInput) => upsertCustomFactor(body),
		onSuccess: () => {
			void queryClient.invalidateQueries({ queryKey: [...factorLabKeys.all, "custom-factors"] });
		},
	});
}

export function useDeleteCustomFactorMutation() {
	const queryClient = useQueryClient();
	return useMutation({
		mutationFn: (factorId: string) => deleteCustomFactor(factorId),
		onSuccess: () => {
			void queryClient.invalidateQueries({ queryKey: [...factorLabKeys.all, "custom-factors"] });
		},
	});
}

export function useExternalSignals() {
	return useQuery({
		queryKey: factorLabKeys.externalSignals(),
		queryFn: ({ signal }) => fetchExternalSignals(signal),
	});
}

export function useRegisterExternalSignalMutation() {
	const queryClient = useQueryClient();
	return useMutation({
		mutationFn: (body: ExternalAlphaSignalRegisterInput) => registerExternalSignal(body),
		onSuccess: () => {
			void queryClient.invalidateQueries({ queryKey: factorLabKeys.externalSignals() });
			void queryClient.invalidateQueries({ queryKey: factorLabKeys.dictionary() });
		},
	});
}

export function useDeleteExternalSignalMutation() {
	const queryClient = useQueryClient();
	return useMutation({
		mutationFn: (signalName: string) => deleteExternalSignal(signalName),
		onSuccess: () => {
			void queryClient.invalidateQueries({ queryKey: factorLabKeys.externalSignals() });
			void queryClient.invalidateQueries({ queryKey: factorLabKeys.dictionary() });
		},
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
