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

	it("retains valid issue details and rejects malformed validation issue entries", async () => {
		const fetcher = vi.fn<(request: Request) => Promise<Response>>(async () =>
			Response.json(
				{
					detail: [
						null,
						1,
						{ loc: "body" },
						{ loc: [null], msg: "bad", type: "bad" },
						{ loc: [], msg: "", type: "bad" },
						{ loc: [], msg: "bad", type: 1 },
						{ loc: ["body", 0], msg: "required", type: "missing" },
					],
					timestamp: 123,
				},
				{ status: 422 },
			),
		);
		const client = createApiClient({ apiBaseUrl: "http://127.0.0.1:8000", apiContractVersion: "v1", fetcher });
		await expect(client.get("/api/v1/system/status")).rejects.toMatchObject({
			timestamp: 123,
			validationIssues: [{ location: ["body", 0], message: "required", type: "missing" }],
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

	it.each(["/json", "application/", "application/json/extra", "application/json; broken"])(
		"rejects malformed response Content-Type header: %j",
		async (contentType) => {
			const client = createApiClient({
				apiBaseUrl: "http://127.0.0.1:8000",
				apiContractVersion: "v1",
				fetcher: async () => new Response('{"status":"ok"}', { headers: { "Content-Type": contentType } }),
			});
			await expect(client.get("/api/v1/system/status")).rejects.toMatchObject({ errorCode: "API_CONTRACT_MISMATCH" });
		},
	);

	it("rejects an invalid fetch seam", async () => {
		const invalid = createApiClient({
			apiBaseUrl: "http://127.0.0.1:8000",
			apiContractVersion: "v1",
			fetcher: async () => ({}) as Response,
		});
		await expect(invalid.get("/api/v1/system/status")).rejects.toThrow(/must return a Response/u);
	});
});
