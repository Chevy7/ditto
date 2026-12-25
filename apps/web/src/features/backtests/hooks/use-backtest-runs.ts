import { useQuery } from "@tanstack/react-query";
import { backtestRunsQueryOptions } from "../queries/backtest-queries";

/** 目录存在未落定 run 时继续读取真实任务状态；全部落定后停止轮询。 */
export function useBacktestRuns() {
	return useQuery(backtestRunsQueryOptions({ pollInProgress: true }));
}
