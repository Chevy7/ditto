import { describe, expect, it, vi } from "vitest";
import { createApiClient, mediaTypeSatisfiesContract } from "./transport";

describe("untrusted transport boundary inputs", () => {
	it.each([
		"",
		"application",
		"application/json/extra",
		"/json",
		"application/",
		"*/json",
		"app lication/json",
		"application/js on",
		"application/json;broken",
		"application/json;=value",
		"application/json;bad name=x",
		"application/json;x=a b",
		"application/json;x=a;x=b",
		'application/json;x="unfinished',
		'application/json;x="escaped\\',
		'application/json;x="a"b"',
		'application/json;x="a\tb"',
		"application/json;\u0001=x",
	])("rejects malformed media declarations: %j", (value) => {
		expect(mediaTypeSatisfiesContract("application/json", value)).toBe(false);
		expect(mediaTypeSatisfiesContract(value, "*/*")).toBe(false);
	});

	it("handles quoted parameters, escaping, wildcards and mismatches", () => {
		expect(mediaTypeSatisfiesContract('text/plain; profile="a;b"', 'text/plain;profile="a;b"')).toBe(true);
		expect(mediaTypeSatisfiesContract('text/plain; profile="a\\"b"', 'text/plain;profile="a\\"b"')).toBe(true);
		expect(mediaTypeSatisfiesContract("text/plain", "*/*")).toBe(true);
		expect(mediaTypeSatisfiesContract("text/plain", "application/json")).toBe(false);
		expect(mediaTypeSatisfiesContract("application/xml", "application/json")).toBe(false);
	});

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
		{ params: { cookie: {} } },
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

	it("rejects an invalid fetch seam", async () => {
		const invalid = createApiClient({
			apiBaseUrl: "http://127.0.0.1:8000",
			apiContractVersion: "v1",
			fetcher: async () => ({}) as Response,
		});
		await expect(invalid.get("/api/v1/system/status")).rejects.toThrow(/must return a Response/u);
	});
});
