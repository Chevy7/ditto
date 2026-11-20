import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
	createFactorEvaluationRun,
	type FactorEvaluationRunCreateRequest,
	type FactorEvaluationRunSummary,
	fetchFactorEvaluationRun,
	fetchFactorEvaluationRuns,
} from "../api/factor-evaluation-runs";
import { factorEvaluationRunKeys } from "../api/query-keys";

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
		staleTime: 0,
		refetchOnMount: "always",
	});
}

/** Each export must read the exact saved runs again, including cached charts. */
export function useFactorEvaluationExport(factorId: string) {
	const queryClient = useQueryClient();
	const { mutateAsync, isPending, error } = useMutation({
		mutationFn: (runIds: readonly string[]) =>
			Promise.all(runIds.map((runId) => fetchFactorEvaluationRun(factorId, runId))),
		onError: (_error, runIds) => {
			void queryClient.invalidateQueries({ queryKey: factorEvaluationRunKeys.list(factorId) });
			for (const runId of runIds) {
				void queryClient.invalidateQueries({ queryKey: factorEvaluationRunKeys.detail(factorId, runId) });
			}
		},
	});

	async function recheck(runIds: readonly string[]) {
		try {
			return await mutateAsync(runIds);
		} catch {
			return null;
		}
	}

	return { recheck, isPending, error };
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
