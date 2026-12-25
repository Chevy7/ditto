import { useQuery } from "@tanstack/react-query";
import { backtestRunsQueryOptions } from "../queries/backtest-queries";

/** 目录存在未落定 run 时继续读取真实任务状态；全部落定后停止轮询。 */
export function useBacktestRuns(params?: {
	readonly search?: string | undefined;
	readonly status?: string | undefined;
	readonly limit?: number | undefined;
	readonly offset?: number | undefined;
}) {
	return useQuery(
		backtestRunsQueryOptions({
			pollInProgress: true,
			search: params?.search,
			status: params?.status,
			limit: params?.limit,
			offset: params?.offset,
		}),
	);
}
