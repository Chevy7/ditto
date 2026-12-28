import { apiClient } from "@/api/transport";

export async function readBacktestReport(runId: string, signal?: AbortSignal) {
	const dto = await apiClient.get("/api/v1/backtests/runs/{run_id}/report", {
		params: { path: { run_id: runId } },
		...(signal ? { signal } : {}),
	});
	if (dto.run_id !== runId) throw new Error("报告运行身份不一致，请重新核对");
	return dto;
}
