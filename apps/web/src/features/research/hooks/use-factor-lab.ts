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
	registerExternalSignal,
	upsertCustomFactor,
} from "../api/factor-lab";
import { factorLabKeys, factorLabQueries } from "../queries/factor-lab-queries";

export { factorLabKeys };

export function useFactorSchemaDictionary() {
	return useQuery(factorLabQueries.dictionary());
}

export function useFactorPresets() {
	return useQuery(factorLabQueries.presets());
}

export function useCustomFactors(assetClass?: AssetClassParam) {
	return useQuery(factorLabQueries.customFactors(assetClass));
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
	return useQuery(factorLabQueries.externalSignals());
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
