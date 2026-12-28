// @vitest-environment node
import { describe, expect, it, vi } from "vitest";
import { ApiError } from "./errors";
import { diagnosticText, PageAction } from "./operation-result";
import { createApiClient } from "./transport";

const requestId = "94a221c1-de65-4405-9e62-8266d6fa8d72";
const traceId = "27cf766f-8445-448b-b1d2-64af0e645ab1";
const headers = { "X-Request-ID": requestId, "X-Trace-ID": traceId };
const statusPath = "/api/v1/system/status";
const create = (fetcher: (request: Request) => Promise<Response>) =>
	createApiClient({ apiBaseUrl: "http://localhost:3000", apiContractVersion: "v1", fetcher });

describe("page action outcomes", () => {
	it("distinguishes completed HTTP, failed business status, read retry and rendered recovery", async () => {
		const fetcher = vi
			.fn<(request: Request) => Promise<Response>>()
			.mockResolvedValueOnce(Response.json({ data: { status: "blocked", private: "formula" } }, { headers }))
			.mockResolvedValueOnce(Response.json({ detail: "token=do-not-copy" }, { status: 404, headers }))
			.mockResolvedValueOnce(Response.json({ data: { status: "ready" } }, { headers }));
		const client = create(fetcher);
		const action = new PageAction("boot");
		await client.get(statusPath, { action });
		const first = action.visible("degraded", "partial");
		expect(first.attempts).toMatchObject([{ status: 200, requestId, traceId, attempt: 1 }]);
		expect(first).toMatchObject({ business: "degraded", page: "partial", elapsedMs: expect.any(Number) });
		action.retry("verify");
		await expect(client.get(statusPath, { action })).rejects.toMatchObject({ status: 404 });
		const empty = action.visible("expected_missing", "empty");
		expect(empty.attempts.at(-1)).toMatchObject({ status: 404, retry: "verify" });
		action.retry("user");
		await client.get(statusPath, { action });
		const final = action.visible("ready", "usable");
		expect(final.actionId).toBe(first.actionId);
		expect(first.attempts).toHaveLength(1);
		expect(final.attempts).toHaveLength(3);
		expect(final.recoveredMs).toBeGreaterThanOrEqual(0);
		expect(JSON.stringify(final)).not.toMatch(/formula|do-not-copy|localhost|api\/v1/);
		expect(fetcher.mock.calls[0]?.[0].headers.has("X-Request-ID")).toBe(false);
	});
	it("never associates an interrupted attempt with a different 200 or replay", async () => {
		const action = new PageAction("posting");
		const client = create(
			vi
				.fn()
				.mockRejectedValueOnce(new TypeError("private note"))
				.mockResolvedValueOnce(Response.json({ data: { status: "replayed" } }, { headers })),
		);
		await expect(client.get(statusPath, { action })).rejects.toThrow();
		const failed = action.visible("unknown", "failed");
		expect(failed.attempts[0]).toMatchObject({ status: null, requestId: null, traceId: null });
		action.retry("verify");
		await client.get(statusPath, { action });
		const result = action.visible("replayed", "usable");
		expect(result.attempts.map((a) => a.requestId)).toEqual([null, requestId]);
		expect(JSON.stringify(result)).not.toContain("private note");
	});
	it("retains headers seen before cancellation and respects the operation timeout", async () => {
		const action = new PageAction("market");
		const client = create(async () => new Response(new ReadableStream(), { headers }));
		await expect(client.get(statusPath, { action, timeoutMs: 20 })).rejects.toMatchObject({ name: "ApiTimeoutError" });
		const late = action.visible("timeout", "failed");
		expect(late.attempts[0]).toMatchObject({ status: 200, requestId });
		const controller = new AbortController();
		controller.abort();
		await expect(client.get(statusPath, { action, signal: controller.signal })).rejects.toMatchObject({
			name: "AbortError",
		});
		expect(action.visible("cancelled", "left").attempts.at(-1)).toMatchObject({ status: null, requestId: null });
	});
	it("retains the canonical request ID accepted by middleware even when its version differs", async () => {
		const accepted = "01943b7e-9bf7-7406-bb85-9a71590eb892";
		const action = new PageAction("boot");
		const client = create(async () =>
			Response.json(
				{ detail: "offline" },
				{
					status: 503,
					headers: { "X-Request-ID": accepted, "X-Trace-ID": accepted },
				},
			),
		);
		const error: unknown = await client.get(statusPath, { action }).catch((cause: unknown) => cause);
		expect(error).toBeInstanceOf(ApiError);
		expect(action.visible("unknown", "failed").attempts).toMatchObject([
			{ status: 503, requestId: accepted, traceId: accepted },
		]);
		const text = diagnosticText("boot", error);
		expect(text).toContain(`request_id ${accepted}`);
		expect(text).toContain(`trace_id ${accepted}`);
	});
	it("limits copied diagnostics to identifiers and stable labels", () => {
		const error = new ApiError({
			message: "sensitive note",
			status: 503,
			payload: { "Idempotency-Key": "secret" },
			requestId,
			traceId: "token=secret",
			errorCode: "sql: private",
		});
		const text = diagnosticText("boot", error);
		expect(text).toContain(requestId);
		expect(text).toContain("503");
		expect(text).not.toMatch(/token|secret|private|note|Idempotency/);
		expect(diagnosticText("market", new Error("formula"))).not.toContain("formula");
	});
});

it("does not let an unavailable performance timeline block a visible page", () => {
	const action = new PageAction("watchlist");
	const measure = vi.spyOn(performance, "measure").mockImplementation(() => {
		throw new Error("unavailable");
	});
	try {
		expect(action.visible("ready", "usable").page).toBe("usable");
	} finally {
		measure.mockRestore();
	}
});
