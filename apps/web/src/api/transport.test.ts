// @vitest-environment node
import { describe, expect, it, vi } from "vitest";
import { ApiError } from "./errors";
import { installRuntimeConfig, resetRuntimeConfigForTests } from "./runtime-config";
import { apiClient, createApiClient, getApiClient } from "./transport";

describe("typed API transport", () => {
	it("unwraps the generated API envelope and serializes generated parameters", async () => {
		const fetcher = vi.fn<(request: Request) => Promise<Response>>().mockResolvedValue(
			Response.json({
				data: [],
				pagination: { total: 0, limit: 10, offset: 0, has_more: false },
			}),
		);
		const client = createApiClient({
			apiBaseUrl: "http://127.0.0.1:8000",
			apiContractVersion: "v1",
			fetcher,
		});

		await expect(
			client.get("/api/v1/backtests/runs", { params: { query: { limit: 10, offset: 0 } } }),
		).resolves.toEqual([]);
		const request = fetcher.mock.calls[0]?.[0];
		expect(request?.url).toBe("http://127.0.0.1:8000/api/v1/backtests/runs?limit=10&offset=0");
		expect(request?.headers.get("X-Ditto-API-Contract-Version")).toBe("v1");
	});

	it("normalizes an operation error without treating it as success data", async () => {
		const fetcher = vi.fn<(request: Request) => Promise<Response>>().mockResolvedValue(
			Response.json(
				{
					error_code: "VALIDATION_ERROR",
					detail: "bad request",
					request_id: "request-1",
					timestamp: "2026-09-04T00:00:00Z",
				},
				{ status: 422 },
			),
		);
		const client = createApiClient({
			apiBaseUrl: "http://127.0.0.1:8000",
			apiContractVersion: "v1",
			fetcher,
		});

		const error = await client.get("/api/v1/system/status").catch((reason: unknown) => reason);
		expect(error).toBeInstanceOf(ApiError);
		expect(error).toMatchObject({ status: 422, errorCode: "VALIDATION_ERROR", requestId: "request-1" });
	});

	it("preserves typed RFC 9457 validation issues with a useful field message", async () => {
		const fetcher = vi.fn<(request: Request) => Promise<Response>>().mockResolvedValue(
			Response.json(
				{
					errors: [
						{
							pointer: "/header/X-Ditto-API-Contract-Version",
							code: "literal_error",
							detail: "Input should be 'v1'",
						},
					],
				},
				{ status: 422 },
			),
		);
		const client = createApiClient({
			apiBaseUrl: "http://127.0.0.1:8000",
			apiContractVersion: "v2",
			fetcher,
		});

		const error = await client.get("/api/v1/system/status").catch((reason: unknown) => reason);

		expect(error).toBeInstanceOf(ApiError);
		expect(error).toMatchObject({
			status: 422,
			message: "/header/X-Ditto-API-Contract-Version: Input should be 'v1'",
			validationIssues: [
				{
					pointer: "/header/X-Ditto-API-Contract-Version",
					code: "literal_error",
					detail: "Input should be 'v1'",
					location: ["header", "X-Ditto-API-Contract-Version"],
					message: "Input should be 'v1'",
					type: "literal_error",
				},
			],
		});
	});

	it("uses a deterministic HTTP fallback when an error body is not an object", async () => {
		const fetcher = vi
			.fn<(request: Request) => Promise<Response>>()
			.mockResolvedValue(Response.json(17, { status: 500, statusText: "" }));
		const client = createApiClient({
			apiBaseUrl: "http://127.0.0.1:8000",
			apiContractVersion: "v1",
			fetcher,
		});

		await expect(client.get("/api/v1/system/status")).rejects.toMatchObject({ status: 500, message: "HTTP 500" });
	});

	it("rejects empty or undeclared success responses for the exact operation", async () => {
		const fetcher = vi
			.fn<(request: Request) => Promise<Response>>()
			.mockResolvedValueOnce(new Response(null, { status: 200 }))
			.mockResolvedValueOnce(new Response(null, { status: 204 }));
		const client = createApiClient({
			apiBaseUrl: "http://127.0.0.1:8000",
			apiContractVersion: "v1",
			fetcher,
		});

		await expect(client.get("/api/v1/system/status")).rejects.toMatchObject({
			errorCode: "API_CONTRACT_MISMATCH",
			message: expect.stringMatching(/media type <missing>/u),
		});
		await expect(client.get("/api/v1/system/status")).rejects.toThrow(/status 204 is not declared/u);
	});

	it("rejects a response media type that drifts from the declared operation", async () => {
		const fetcher = vi.fn<(request: Request) => Promise<Response>>().mockResolvedValue(
			new Response("not-json", {
				status: 200,
				headers: { "Content-Type": "text/plain; charset=utf-8" },
			}),
		);
		const client = createApiClient({
			apiBaseUrl: "http://127.0.0.1:8000",
			apiContractVersion: "v1",
			fetcher,
		});

		await expect(client.get("/api/v1/system/status")).rejects.toMatchObject({
			name: "ApiError",
			errorCode: "API_CONTRACT_MISMATCH",
			status: 200,
			message: expect.stringMatching(/text\/plain.*application\/json/u),
		});
	});

	it.each([
		["parseAs", { parseAs: "text" }],
		["baseUrl", { baseUrl: "https://example.invalid" }],
		["headers", { headers: { "X-Ditto-API-Contract-Version": "v2" } }],
		["fetch", { fetch: vi.fn() }],
		["pathSerializer", { pathSerializer: () => "/api/v1/not-the-declared-operation" }],
		["bodySerializer", { bodySerializer: () => "{}" }],
	] as const)("rejects the per-operation %s transport escape hatch at runtime", async (_field, unsafeInit) => {
		const fetcher = vi.fn<(request: Request) => Promise<Response>>().mockResolvedValue(
			Response.json({
				data: {
					status: "ok",
				},
			}),
		);
		const client = createApiClient({
			apiBaseUrl: "http://127.0.0.1:8000",
			apiContractVersion: "v1",
			fetcher,
		});

		await expect(client.get("/api/v1/system/status", unsafeInit as never)).rejects.toThrow(/request option/u);
		expect(fetcher).not.toHaveBeenCalled();
	});

	it("rejects a Headers object that attempts to override the transport-owned contract version", async () => {
		const fetcher = vi.fn<(request: Request) => Promise<Response>>().mockResolvedValue(
			Response.json({
				status: "running",
			}),
		);
		const client = createApiClient({
			apiBaseUrl: "http://127.0.0.1:8000",
			apiContractVersion: "v1",
			fetcher,
		});

		await expect(
			client.get("/api/v1/system/status", {
				params: { header: new Headers({ "X-Ditto-API-Contract-Version": "v2" }) },
			} as never),
		).rejects.toThrow(/plain object|transport-owned/u);
		expect(fetcher).not.toHaveBeenCalled();
	});

	it("rejects duplicate case-insensitive header parameters before serialization", async () => {
		const fetcher = vi.fn<(request: Request) => Promise<Response>>().mockResolvedValue(Response.json({ data: {} }));
		const client = createApiClient({
			apiBaseUrl: "http://127.0.0.1:8000",
			apiContractVersion: "v1",
			fetcher,
		});

		await expect(
			client.post("/api/v1/backtests/runs", {
				body: {},
				params: { header: { "Idempotency-Key": "first", "idempotency-key": "second" } },
			} as never),
		).rejects.toThrow(/duplicate.*header/u);
		expect(fetcher).not.toHaveBeenCalled();
	});

	it("owns Accept negotiation and refuses automatic redirects", async () => {
		const requests: Request[] = [];
		const fetcher = vi.fn<(request: Request) => Promise<Response>>(async (request) => {
			requests.push(request);
			return Response.json({ status: "running" });
		});
		const client = createApiClient({
			apiBaseUrl: "http://127.0.0.1:8000",
			apiContractVersion: "v1",
			fetcher,
		});

		await client.get("/api/v1/system/status");

		expect(requests[0]?.headers.get("Accept")).toBe("application/json");
		expect(requests.map((request) => request.redirect)).toEqual(["error"]);
	});

	it("normalizes undeclared error statuses into ApiError cleanly", async () => {
		const fetcher = vi
			.fn<(request: Request) => Promise<Response>>()
			.mockResolvedValue(Response.json({ error_code: "TEAPOT", detail: "not brewing" }, { status: 418 }));
		const client = createApiClient({
			apiBaseUrl: "http://127.0.0.1:8000",
			apiContractVersion: "v1",
			fetcher,
		});

		await expect(client.get("/api/v1/system/status")).rejects.toMatchObject({
			name: "ApiError",
			errorCode: "TEAPOT",
			status: 418,
		});
	});

	it("rejects non-positive and non-finite timeout budgets before network access", () => {
		for (const timeoutMs of [0, -1, Number.POSITIVE_INFINITY]) {
			expect(() =>
				createApiClient({ apiBaseUrl: "http://127.0.0.1:8000", apiContractVersion: "v1", timeoutMs }),
			).toThrow(/positive finite/u);
		}
	});

	it("aborts a stalled request at the transport timeout", async () => {
		vi.useFakeTimers();
		const fetcher = vi.fn<(request: Request) => Promise<Response>>(
			(request) =>
				new Promise((_resolve, reject) => {
					request.signal.addEventListener("abort", () => reject(request.signal.reason), { once: true });
				}),
		);
		const client = createApiClient({
			apiBaseUrl: "http://127.0.0.1:8000",
			apiContractVersion: "v1",
			fetcher,
			timeoutMs: 25,
		});

		const request = client.get("/api/v1/system/status");
		const assertion = expect(request).rejects.toMatchObject({ name: "ApiTimeoutError", timeoutMs: 25 });
		await vi.advanceTimersByTimeAsync(25);
		await assertion;
		vi.useRealTimers();
	});

	it("does not invoke the network seam when the caller signal is already aborted", async () => {
		const fetcher = vi.fn<(request: Request) => Promise<Response>>();
		const client = createApiClient({
			apiBaseUrl: "http://127.0.0.1:8000",
			apiContractVersion: "v1",
			fetcher,
		});
		const controller = new AbortController();
		controller.abort(new DOMException("caller stopped", "AbortError"));

		await expect(client.get("/api/v1/system/status", { signal: controller.signal })).rejects.toMatchObject({
			name: "AbortError",
		});
		expect(fetcher).not.toHaveBeenCalled();
	});

	it("keeps the timeout active until a response body finishes", async () => {
		vi.useFakeTimers();
		let bodyController: ReadableStreamDefaultController<Uint8Array> | undefined;
		const fetcher = vi.fn<(request: Request) => Promise<Response>>(
			async () =>
				new Response(
					new ReadableStream<Uint8Array>({
						start(controller) {
							bodyController = controller;
						},
					}),
					{ headers: { "Content-Type": "application/json" } },
				),
		);
		const client = createApiClient({
			apiBaseUrl: "http://127.0.0.1:8000",
			apiContractVersion: "v1",
			fetcher,
			timeoutMs: 25,
		});
		const request = client.get("/api/v1/system/status");
		const observed = Promise.race([
			request.catch((error: unknown) => error),
			new Promise<"still-pending">((resolve) => setTimeout(() => resolve("still-pending"), 50)),
		]);

		try {
			await vi.advanceTimersByTimeAsync(50);
			expect(await observed).toMatchObject({ name: "ApiTimeoutError", timeoutMs: 25 });
		} finally {
			try {
				bodyController?.error(new Error("test cleanup"));
			} catch {}
			await request.catch(() => undefined);
			vi.useRealTimers();
		}
	});

	it("keeps the caller abort signal bound after response headers arrive", async () => {
		let downstreamSignal: AbortSignal | undefined;
		let resolveHeaders!: () => void;
		const headersArrived = new Promise<void>((resolve) => {
			resolveHeaders = resolve;
		});
		const fetcher = vi.fn<(request: Request) => Promise<Response>>(async (request) => {
			downstreamSignal = request.signal;
			resolveHeaders();
			return new Response(new ReadableStream<Uint8Array>({}), {
				headers: { "Content-Type": "application/json" },
			});
		});
		const client = createApiClient({
			apiBaseUrl: "http://127.0.0.1:8000",
			apiContractVersion: "v1",
			fetcher,
		});
		const controller = new AbortController();
		const pending = client.get("/api/v1/system/status", { signal: controller.signal });
		await headersArrived;
		await Promise.resolve();

		controller.abort(new DOMException("caller stopped", "AbortError"));
		expect(downstreamSignal?.aborted).toBe(true);
		await expect(pending).rejects.toMatchObject({ name: "AbortError" });
	});

	it("allows per-operation timeoutMs overrides beyond the default 10s budget", async () => {
		vi.useFakeTimers();
		const fetcher = vi.fn<(request: Request) => Promise<Response>>(
			(request) =>
				new Promise((resolve, reject) => {
					const timer = setTimeout(
						() =>
							resolve(
								new Response(JSON.stringify({ data: { status: "ok" } }), {
									headers: { "Content-Type": "application/json" },
								}),
							),
						60,
					);
					request.signal.addEventListener(
						"abort",
						() => {
							clearTimeout(timer);
							reject(request.signal.reason);
						},
						{ once: true },
					);
				}),
		);
		const client = createApiClient({
			apiBaseUrl: "http://127.0.0.1:8000",
			apiContractVersion: "v1",
			fetcher,
			timeoutMs: 25,
		});

		const request = client.get("/api/v1/system/status", { timeoutMs: 120 });
		await vi.advanceTimersByTimeAsync(70);
		expect(await request).toEqual({ status: "ok" });

		await expect(client.get("/api/v1/system/status", { timeoutMs: 0 })).rejects.toThrow(/positive finite/u);
		vi.useRealTimers();
	});

	it("parses RFC 9457 validation errors and X-Request-ID/X-Trace-ID headers", async () => {
		const fetcher = vi.fn<(request: Request) => Promise<Response>>().mockResolvedValue(
			Response.json(
				{
					status_code: 422,
					error: "VALIDATION_ERROR",
					error_code: "VALIDATION_ERROR",
					detail: "Request validation failed",
					errors: [{ pointer: "/body/initial_cash", code: "greater_than", detail: "Input should be greater than 0" }],
					request_id: "req-rfc9457",
					trace_id: "trace-rfc9457",
					timestamp: "2026-12-21T00:00:00Z",
				},
				{
					status: 422,
					headers: {
						"X-Request-ID": "req-rfc9457",
						"X-Trace-ID": "trace-rfc9457",
					},
				},
			),
		);
		const client = createApiClient({
			apiBaseUrl: "http://127.0.0.1:8000",
			apiContractVersion: "v1",
			fetcher,
		});

		const error = await client.get("/api/v1/system/status").catch((reason: unknown) => reason);
		expect(error).toBeInstanceOf(ApiError);
		expect(error).toMatchObject({
			status: 422,
			errorCode: "VALIDATION_ERROR",
			requestId: "req-rfc9457",
			traceId: "trace-rfc9457",
			validationIssues: [
				{
					pointer: "/body/initial_cash",
					location: ["body", "initial_cash"],
					code: "greater_than",
					type: "greater_than",
					message: "Input should be greater than 0",
				},
			],
		});
	});

	it("normalizes RFC 6901 hash/dot pointers, ignores malformed items, and falls back to response trace headers", async () => {
		const fetcher = vi.fn<(request: Request) => Promise<Response>>().mockResolvedValue(
			Response.json(
				{
					status_code: 422,
					error: "VALIDATION_ERROR",
					error_code: "VALIDATION_ERROR",
					detail: "Validation failed",
					errors: [
						null,
						{ pointer: "#/missing_code" },
						{ pointer: "#", code: "ROOT_ERROR", detail: "root invalid" },
						{ pointer: "#/items/0/tag~1name~0v1", code: "BAD_ITEM", detail: "bad element" },
						{ pointer: "query.as_of_date.0", code: "INVALID_DATE", detail: "invalid date" },
					],
				},
				{
					status: 422,
					headers: {
						"X-Request-ID": "hdr-req-1",
						"X-Trace-ID": "hdr-trace-1",
					},
				},
			),
		);
		const client = createApiClient({
			apiBaseUrl: "http://127.0.0.1:8000",
			apiContractVersion: "v1",
			fetcher,
		});

		const error = await client.get("/api/v1/system/status").catch((reason: unknown) => reason);
		expect(error).toBeInstanceOf(ApiError);
		expect(error).toMatchObject({
			requestId: "hdr-req-1",
			traceId: "hdr-trace-1",
			validationIssues: [
				{ pointer: "#", location: [], code: "ROOT_ERROR", detail: "root invalid" },
				{
					pointer: "#/items/0/tag~1name~0v1",
					location: ["items", 0, "tag/name~v1"],
					code: "BAD_ITEM",
					detail: "bad element",
				},
				{
					pointer: "query.as_of_date.0",
					location: ["query", "as_of_date", 0],
					code: "INVALID_DATE",
					detail: "invalid date",
				},
			],
		});
	});

	it("propagates body stream pull errors and lazily resolves apiClient proxy properties", async () => {
		const brokenStream = new ReadableStream<Uint8Array>({
			pull() {
				return Promise.reject(new Error("stream broke mid-body"));
			},
		});
		const fetcher = vi.fn<(request: Request) => Promise<Response>>().mockResolvedValue(
			new Response(brokenStream, {
				status: 200,
				headers: { "Content-Type": "application/json" },
			}),
		);
		const client = createApiClient({
			apiBaseUrl: "http://127.0.0.1:8000",
			apiContractVersion: "v1",
			fetcher,
		});
		await expect(client.get("/api/v1/system/status")).rejects.toThrow(/stream broke mid-body/u);

		installRuntimeConfig(
			{ schemaVersion: 1, runtime: "live", apiOrigin: "http://127.0.0.1:8000" },
			{ production: false },
		);
		const first = getApiClient();
		expect(getApiClient()).toBe(first);
		expect(typeof apiClient.get).toBe("function");
		expect((apiClient as unknown as Record<string, unknown>)["nonexistentMethod"]).toBeUndefined();
		expect((apiClient as unknown as Record<symbol, unknown>)[Symbol.toStringTag]).toBeUndefined();

		installRuntimeConfig(
			{ schemaVersion: 1, runtime: "live", apiOrigin: "http://127.0.0.1:8100" },
			{ production: false },
		);
		expect(getApiClient()).not.toBe(first);
		resetRuntimeConfigForTests();
	});

	it("validates quoted/duplicate media parameters, getPayload envelopes, body forwarding, and param shape guards", async () => {
		const fetcher = vi
			.fn<(request: Request) => Promise<Response>>()
			.mockResolvedValueOnce(
				new Response(JSON.stringify({ data: { status: "ok" }, meta: { page: 1 } }), {
					status: 200,
					headers: { "Content-Type": 'application/json; charset="utf-8"' },
				}),
			)
			.mockResolvedValueOnce(
				new Response(JSON.stringify({ data: { status: "ok" } }), {
					status: 200,
					headers: { "Content-Type": "*/json" },
				}),
			)
			.mockResolvedValueOnce(
				new Response(JSON.stringify({ data: { status: "ok" } }), {
					status: 200,
					headers: { "Content-Type": "application/json; charset=utf-8; charset=utf-8" },
				}),
			)
			.mockResolvedValueOnce(
				new Response(JSON.stringify({ data: { status: "ok" } }), {
					status: 200,
					headers: { "Content-Type": "application/xml" },
				}),
			)
			.mockResolvedValueOnce(
				new Response(JSON.stringify({ data: { delivered: true } }), {
					status: 200,
					headers: { "Content-Type": "application/json" },
				}),
			);
		const client = createApiClient({
			apiBaseUrl: "http://127.0.0.1:8000",
			apiContractVersion: "v1",
			fetcher,
		});

		await expect(client.getPayload("/api/v1/system/status")).resolves.toEqual({
			data: { status: "ok" },
			meta: { page: 1 },
		});
		await expect(client.get("/api/v1/system/status")).rejects.toMatchObject({ errorCode: "API_CONTRACT_MISMATCH" });
		await expect(client.get("/api/v1/system/status")).rejects.toMatchObject({ errorCode: "API_CONTRACT_MISMATCH" });
		await expect(client.get("/api/v1/system/status")).rejects.toMatchObject({ errorCode: "API_CONTRACT_MISMATCH" });
		await expect(client.post("/api/v1/system/alerts/test", { body: { channel: "desktop" } as never })).resolves.toEqual(
			{
				delivered: true,
			},
		);

		await expect(client.get("/api/v1/system/status", { params: [] as never })).rejects.toThrow(
			/operation params must be a plain object/u,
		);
		await expect(
			client.get("/api/v1/system/status", {
				params: { header: { "X-Custom": "1", "x-custom": "2" } } as never,
			}),
		).rejects.toThrow(/duplicate header parameter/u);
	});
});
