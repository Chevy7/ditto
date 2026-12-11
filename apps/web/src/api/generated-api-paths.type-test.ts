import { describe, expect, it } from "vitest";
import type { paths } from "@/api/generated/schema";

type Assert<T extends true> = T;

type RequiredLiveApiPath =
	| "/api/v1/manual/daily-decision/v3"
	| "/api/v1/agent/capabilities"
	| "/api/v1/agent/sessions"
	| "/api/v1/agent/runs"
	| "/api/v1/agent/runs/{run_id}"
	| "/api/v1/agent/runs/{run_id}/cancel"
	| "/api/v1/agent/runs/{run_id}/events"
	| "/api/v1/agent/approvals"
	| "/api/v1/agent/approvals/{approval_id}"
	| "/api/v1/agent/approvals/{approval_id}/decision"
	| "/api/v1/agent/campaigns"
	| "/api/v1/agent/campaigns/{campaign_id}"
	| "/api/v1/agent/campaigns/{campaign_id}/approve"
	| "/api/v1/agent/campaigns/{campaign_id}/cancel"
	| "/api/v1/agent/campaigns/{campaign_id}/events"
	| "/api/v1/agent/decision-opinions";

type MissingRequiredLiveApiPath = Exclude<RequiredLiveApiPath, keyof paths>;

type GeneratedApiIncludesRequiredLivePaths = Assert<MissingRequiredLiveApiPath extends never ? true : false>;

describe("generated API paths contract", () => {
	it("includes every required live API path", () => {
		const ok: GeneratedApiIncludesRequiredLivePaths = true;
		expect(ok).toBe(true);
	});
});
