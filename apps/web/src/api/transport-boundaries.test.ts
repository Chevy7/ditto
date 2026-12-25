import { describe, expect, it, vi } from "vitest";
import { createApiClient } from "./transport";

describe("untrusted transport boundary inputs", () => {
	it.each([
		null,
		[],
		new Date(),
		{ [Symbol("option")]: 1 },
		Object.defineProperty({}, "body", { value: {}, enumerable: false }),
		Object.defineProperty({}, "body", { get: () => ({}), enumerable: true }),
		{ signal: {} },
		{ exactJson: {} },
		{ params: { nowhere: {} } },
		{ params: { query: new Map() } },
	])("rejects malformed operation options before network access %#", async (init) => {
		const fetcher = vi.fn<(request: Request) => Promise<Response>>();
		const client = createApiClient({ apiBaseUrl: "http://127.0.0.1:8000", apiContractVersion: "v1", fetcher });
		await expect(client.get("/api/v1/system/status", init as never)).rejects.toThrow(TypeError);
		expect(fetcher).not.toHaveBeenCalled();
	});

	it("rejects an unknown operation before network access", async () => {
		const fetcher = vi.fn<(request: Request) => Promise<Response>>();
		const client = createApiClient({ apiBaseUrl: "http://127.0.0.1:8000", apiContractVersion: "v1", fetcher });
		await expect(client.get("/not-declared" as never)).rejects.toThrow(/absent/u);
		expect(fetcher).not.toHaveBeenCalled();
	});

	it("retains valid RFC 9457 issue details and rejects malformed validation issue entries", async () => {
		const fetcher = vi.fn<(request: Request) => Promise<Response>>(async () =>
			Response.json(
				{
					errors: [
						null,
						1,
						{ pointer: "/body" },
						{ pointer: "", code: "bad", detail: "bad" },
						{ pointer: "/body", code: "", detail: "bad" },
						{ pointer: "/body", code: 1, detail: "bad" },
						{ pointer: "/0", code: "missing", detail: "required" },
					],
					timestamp: 123,
				},
				{ status: 422 },
			),
		);
		const client = createApiClient({ apiBaseUrl: "http://127.0.0.1:8000", apiContractVersion: "v1", fetcher });
		await expect(client.get("/api/v1/system/status")).rejects.toMatchObject({
			timestamp: 123,
			validationIssues: [{ pointer: "/0", code: "missing", detail: "required", message: "required", type: "missing" }],
		});
	});

	it.each(["", "{"])("rejects missing or malformed declared JSON: %j", async (body) => {
		const client = createApiClient({
			apiBaseUrl: "http://127.0.0.1:8000",
			apiContractVersion: "v1",
			fetcher: async () => new Response(body, { headers: { "Content-Type": "application/json" } }),
		});
		await expect(client.get("/api/v1/system/status")).rejects.toMatchObject({ errorCode: "API_CONTRACT_MISMATCH" });
	});

	it.each([
		"/json",
		"application/",
		"application/json/extra",
		"application/json; broken",
		'application/json; p="a"b"',
		'application/json; p="a\\"',
		'application/json; p="a\u0001b"',
	])("rejects malformed response Content-Type header: %j", async (contentType) => {
		const client = createApiClient({
			apiBaseUrl: "http://127.0.0.1:8000",
			apiContractVersion: "v1",
			fetcher: async () => new Response('{"status":"ok"}', { headers: { "Content-Type": contentType } }),
		});
		await expect(client.get("/api/v1/system/status")).rejects.toMatchObject({ errorCode: "API_CONTRACT_MISMATCH" });
	});

	it("accepts RFC 9110 quoted media parameters with semicolons and escapes on 2xx and 4xx JSON responses", async () => {
		const okClient = createApiClient({
			apiBaseUrl: "http://127.0.0.1:8000",
			apiContractVersion: "v1",
			fetcher: async () =>
				new Response('{"status":"ok"}', {
					headers: {
						"Content-Type": 'application/json; charset="UTF-8"; profile="https://example.com/a;b"; q="a\\"b"',
					},
				}),
		});
		await expect(okClient.get("/api/v1/system/status")).resolves.toEqual({ status: "ok" });

		const errClient = createApiClient({
			apiBaseUrl: "http://127.0.0.1:8000",
			apiContractVersion: "v1",
			fetcher: async () =>
				new Response(
					JSON.stringify({
						error_code: "VALIDATION_ERROR",
						detail: "bad field",
						errors: [{ pointer: "/body/x", code: "invalid", detail: "bad" }],
					}),
					{
						status: 422,
						headers: { "Content-Type": 'application/problem+json; profile="https://example.com/a;b"' },
					},
				),
		});
		await expect(errClient.get("/api/v1/system/status")).rejects.toMatchObject({
			status: 422,
			errorCode: "VALIDATION_ERROR",
			validationIssues: [{ pointer: "/body/x", code: "invalid", detail: "bad" }],
		});
	});

	it("rejects an invalid fetch seam", async () => {
		const invalid = createApiClient({
			apiBaseUrl: "http://127.0.0.1:8000",
			apiContractVersion: "v1",
			fetcher: async () => ({}) as Response,
		});
		await expect(invalid.get("/api/v1/system/status")).rejects.toThrow(/must return a Response/u);
	});
});
