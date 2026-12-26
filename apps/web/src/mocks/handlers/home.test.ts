import { beforeEach, describe, expect, it } from "vitest";
import { server } from "@/test/setup-msw";
import { homeHandlers } from "./home";
import { handlers } from "./index";

beforeEach(() => {
	server.use(...homeHandlers);
});

function readEnvelopeData(body: unknown): Record<string, unknown> {
	if (typeof body !== "object" || body === null || !("data" in body)) {
		throw new Error("expected JSON envelope with data object");
	}
	const data = body.data;
	if (typeof data !== "object" || data === null || Array.isArray(data)) {
		throw new Error("expected JSON envelope data to be a plain object");
	}
	return Object.fromEntries(Object.entries(data));
}

describe("homeHandlers (/api/v1 live routes only)", () => {
	it("serves /api/v1/system/close-readiness", async () => {
		const res = await fetch("/api/v1/system/close-readiness?trade_date=2026-07-02");
		const data = readEnvelopeData(await res.json());
		expect(res.status).toBe(200);
		expect(data["trade_date"]).toBe("2026-07-02");
		expect(data["calendar_status"]).toBe("open");
	});

	it("serves /api/v1/today/summary", async () => {
		const res = await fetch("/api/v1/today/summary?as_of_date=2026-12-11&phase=POST_CLOSE");
		const data = readEnvelopeData(await res.json());
		expect(res.status).toBe(200);
		const clock = data["clock"];
		expect(typeof clock === "object" && clock !== null && "as_of_date" in clock ? clock.as_of_date : null).toBe(
			"2026-12-11",
		);
		expect(data["data_available"]).toBe(true);
	});

	it("registers only /api/v1/ handlers (plus fail-closed wildcard) (E5)", () => {
		expect(handlers.length).toBeGreaterThan(0);
		for (const h of handlers) {
			if (!("info" in h) || typeof h.info !== "object" || h.info === null || !("path" in h.info)) {
				throw new Error("every registered MSW handler must expose info.path");
			}
			const path = h.info.path;
			expect(typeof path).toBe("string");
			if (typeof path === "string") {
				expect(path === "*" || path.startsWith("/api/v1/")).toBe(true);
			}
		}
	});
});
