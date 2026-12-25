import "@/test/setup-msw";
import { describe, expect, it } from "vitest";
import { fetchSystemRuntimeStatus } from "./system-settings";

describe("system-settings api", () => {
	it("maps runtime status response into feature flags and observability ViewModel", async () => {
		const status = await fetchSystemRuntimeStatus();
		expect(status).toMatchObject({
			environment: "mock-local",
			status: "running",
			version: "0.1.0-mock",
			observability: { level: "INFO", structured: true },
		});
		expect(status.features.length).toBeGreaterThan(0);
	});
});
