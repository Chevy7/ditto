import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import type { components } from "@/api/generated/schema";
import {
	createFactorEvaluationRun,
	type FactorEvaluationRunCreateRequest,
	type FactorEvaluationRunSummary,
	fetchFactorEvaluationRun,
	fetchFactorEvaluationRuns,
} from "../api/factor-evaluation-runs";
import { factorEvaluationRunKeys } from "../api/query-keys";

type RunDetailDTO = components["schemas"]["FactorEvaluationRunDetailResponse"];

function newRunIdempotencyKey(): string {
	return `factor-evaluation-run-${globalThis.crypto?.randomUUID?.() ?? `${Date.now()}-${Math.random().toString(36).slice(2)}`}`;
}

/** 已保存评价运行列表（真实 GET；空列表 = 无工件空态）。 */
export function useFactorEvaluationRuns(factorId: string) {
	return useQuery({
		queryKey: factorEvaluationRunKeys.list(factorId),
		queryFn: () => fetchFactorEvaluationRuns(factorId),
		enabled: factorId.length > 0,
	});
}

/** 单个已保存运行的序列+汇总（真实 GET 重读，按存储原样）。 */
export function useFactorEvaluationRun(factorId: string, runId: string | null) {
	return useQuery({
		queryKey: factorEvaluationRunKeys.detail(factorId, runId ?? "missing"),
		queryFn: () => fetchFactorEvaluationRun(factorId, runId as string),
		enabled: Boolean(factorId && runId),
	});
}

type CreateVariables = {
	readonly request: FactorEvaluationRunCreateRequest;
	/** 重试复用同一 key（失败结果未知时不重复落第二个请求身份）。 */
	readonly idempotencyKey?: string;
};

/** 显式生成评价运行（真实 POST）；成功后失效列表并返回新 run。 */
export function useCreateFactorEvaluationRun(factorId: string) {
	const queryClient = useQueryClient();
	return useMutation<FactorEvaluationRunSummary, Error, CreateVariables>({
		mutationFn: ({ request, idempotencyKey }) =>
			createFactorEvaluationRun(factorId, request, idempotencyKey ?? newRunIdempotencyKey()),
		onSuccess: (run) => {
			void queryClient.invalidateQueries({
				queryKey: factorEvaluationRunKeys.list(factorId),
			});
			void queryClient.invalidateQueries({
				queryKey: factorEvaluationRunKeys.detail(factorId, run.runId),
			});
		},
	});
}

export type { RunDetailDTO };
