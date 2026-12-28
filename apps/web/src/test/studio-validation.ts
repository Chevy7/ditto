import { HttpResponse, http } from "msw";
import { vi } from "vitest";
import type { components } from "@/api/generated/schema";
import { server } from "./setup-msw";

type Result = components["schemas"]["StrategyFullBacktestResponse"];

export function serveStudioRun(
	response: Result | Promise<Result>,
	options: {
		loseReceipt?: boolean;
		wrongReceipt?: boolean;
		staleDetail?: boolean;
		rejected?: boolean;
		running?: boolean;
		missing?: boolean;
		wrongRun?: boolean;
	} = {},
) {
	const submitted = vi.fn<(key: string | null, body: unknown) => void>();
	const reads = vi.fn();
	const reports = vi.fn();
	const cancel = vi.fn();
	const id = response instanceof Promise ? "bt-run-track2-999" : response.run_id;
	const path = "/api/v1/backtests/runs";
	let running = options.running;
	server.use(
		http.post(path, async ({ request }) => {
			const body = await request.json();
			submitted(request.headers.get("Idempotency-Key"), body);
			const strategyId =
				typeof body === "object" && body !== null && "strategy_id" in body ? body["strategy_id"] : null;
			if (options.rejected)
				return HttpResponse.json(
					{ error_code: "STUDIO_VALIDATION_INPUTS_REQUIRED", detail: "版本已变更" },
					{ status: 422 },
				);
			if (options.loseReceipt && submitted.mock.calls.length === 1) return HttpResponse.error();
			return HttpResponse.json(
				{
					data: {
						run_id: id,
						strategy_id: options.wrongReceipt && submitted.mock.calls.length === 1 ? "other" : strategyId,
						status: "pending",
					},
				},
				{ status: 202 },
			);
		}),
		http.get(`${path}/${id}`, async () => {
			reads();
			const result = await response;
			return HttpResponse.json({
				data: {
					run_id: id,
					strategy_id: options.staleDetail ? "other" : result.strategy_id,
					strategy_version: String(result.strategy_version),
					spec_hash: result.spec_hash,
					engine_track: "track2",
					status: running ? "running" : "completed",
					completed_days: running ? 15 : 30,
					total_days: 30,
					current_step: "",
					report_state: running ? null : options.missing ? "missing" : "available",
					report_availability: running ? null : "ready",
				},
			});
		}),
		http.get(`${path}/${id}/report`, async () => {
			reports();
			const result = await response;
			return HttpResponse.json({
				data: { run_id: id, studio_result: options.wrongRun ? { ...result, run_id: "another-run" } : result },
			});
		}),
		http.post(`${path}/${id}/cancel`, () => {
			cancel();
			return HttpResponse.json({ data: {} });
		}),
	);
	return {
		submitted,
		reads,
		reports,
		cancel,
		finish() {
			running = false;
		},
	};
}
