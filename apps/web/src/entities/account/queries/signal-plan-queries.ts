import { queryOptions } from "@tanstack/react-query";
import {
	type ListOrderDraftBatchesParams,
	type ListSignalPlansParams,
	listOrderDraftBatches,
	listSignalPlans,
	signalPlanKeys,
} from "../api/signal-plans";

export const signalPlanQueries = {
	list: (params: ListSignalPlansParams = {}, options?: { readonly enabled?: boolean | undefined }) =>
		queryOptions({
			queryKey: signalPlanKeys.list(params),
			queryFn: () => listSignalPlans(params),
			enabled: options?.enabled ?? true,
			staleTime: 15_000,
		}),
	batches: (params: ListOrderDraftBatchesParams = {}, options?: { readonly enabled?: boolean | undefined }) =>
		queryOptions({
			queryKey: signalPlanKeys.batches({ accountId: params.accountId, signalDate: params.signalDate }),
			queryFn: () => listOrderDraftBatches(params),
			enabled: options?.enabled ?? true,
		}),
};
