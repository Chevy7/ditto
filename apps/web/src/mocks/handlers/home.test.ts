import { beforeEach, describe, expect, it } from "vitest";
import { server } from "@/test/setup-msw";
import { homeHandlers } from "./home";
import { handlers } from "./index";

beforeEach(() => {
	server.use(...homeHandlers);
});

describe("homeHandlers (/api/v1 live routes only)", () => {
	it("serves /api/v1/system/close-readiness", async () => {
		const res = await fetch("/api/v1/system/close-readiness?trade_date=2026-07-02");
		const body = (await res.json()) as { data: { trade_date: string; calendar_status: string } };
		expect(res.status).toBe(200);
		expect(body.data.trade_date).toBe("2026-07-02");
		expect(body.data.calendar_status).toBe("open");
	});

	it("serves /api/v1/today/summary", async () => {
		const res = await fetch("/api/v1/today/summary?as_of_date=2026-12-11&phase=POST_CLOSE");
		const body = (await res.json()) as { data: { clock: { as_of_date: string }; data_available: boolean } };
		expect(res.status).toBe(200);
		expect(body.data.clock.as_of_date).toBe("2026-12-11");
		expect(body.data.data_available).toBe(true);
	});

	it("registers no extinct pre-/api/v1/ handlers (E5)", () => {
		const paths = handlers
			.map((h) =>
				"info" in h && typeof h.info === "object" && h.info !== null && "path" in h.info ? String(h.info.path) : "",
			)
			.filter(Boolean);
		for (const forbidden of ["/api/ai/", "/api/trading/", "/api/home/"]) {
			expect(paths.filter((p) => p.startsWith(forbidden))).toEqual([]);
		}
	});
});
