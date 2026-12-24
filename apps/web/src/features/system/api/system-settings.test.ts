import { HttpResponse, http } from "msw";
import { describe, expect, it } from "vitest";
import { server } from "@/test/setup-msw";
import { fetchSystemRuntimeStatus } from "./system-settings";

describe("system-settings api", () => {
	it("parses valid runtime status response", async () => {
		const status = await fetchSystemRuntimeStatus();
		expect(status).toMatchObject({
			environment: "mock-local",
			status: "running",
			version: "0.1.0-mock",
			observability: { level: "INFO", structured: true },
		});
		expect(status.features.length).toBeGreaterThan(0);
	});

	it("rejects malformed runtime status payloads fail-closed", async () => {
		server.use(http.get("/api/v1/system/status", () => HttpResponse.json({ status: "running" })));
		await expect(fetchSystemRuntimeStatus()).rejects.toThrow("status response is incomplete");

		server.use(
			http.get("/api/v1/system/status", () =>
				HttpResponse.json({
					status: "running",
					environment: "mock",
					version: "1.0",
					features: { trading: "yes" },
					observability: { level: "INFO", structured: true },
				}),
			),
		);
		await expect(fetchSystemRuntimeStatus()).rejects.toThrow("status.features.trading is invalid");

		server.use(
			http.get("/api/v1/system/status", () =>
				HttpResponse.json({
					status: "running",
					environment: "mock",
					version: "1.0",
					features: { trading: true },
					observability: { level: "INFO", structured: "true" },
				}),
			),
		);
		await expect(fetchSystemRuntimeStatus()).rejects.toThrow("status.observability.structured is invalid");

		server.use(
			http.get("/api/v1/system/status", () =>
				HttpResponse.json({
					status: "running",
					environment: "",
					version: "1.0",
					features: { trading: true },
					observability: { level: "INFO", structured: true },
				}),
			),
		);
		await expect(fetchSystemRuntimeStatus()).rejects.toThrow("status.environment is unavailable");
	});
});
