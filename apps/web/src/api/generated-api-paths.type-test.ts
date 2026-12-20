import { describe, expect, it } from "vitest";
import type { paths } from "@/api/generated/schema";

type Assert<T extends true> = T;

type RequiredLiveApiPath =
	| "/api/v1/portfolio/reviews/cockpit"
	| "/api/v1/today/summary"
	| "/api/v1/markets/industry-heatmap"
	| "/api/v1/research/factors/evaluate"
	| "/api/v1/backtests/fast-screen"
	| "/api/v1/backtests/parameter-sweep";

type MissingRequiredLiveApiPath = Exclude<RequiredLiveApiPath, keyof paths>;

type GeneratedApiIncludesRequiredLivePaths = Assert<MissingRequiredLiveApiPath extends never ? true : false>;

describe("generated API paths contract", () => {
	it("includes every required live API path", () => {
		const ok: GeneratedApiIncludesRequiredLivePaths = true;
		expect(ok).toBe(true);
	});
});
