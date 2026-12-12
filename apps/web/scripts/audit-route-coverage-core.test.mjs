import { describe, expect, it } from "vitest";
import { auditRouteCoverage, normalizeRoute } from "./audit-route-coverage-core.mjs";

describe("route coverage audit", () => {
	it("normalizes trailing slashes and preserves root", () => {
		expect(normalizeRoute("/")).toBe("/");
		expect(normalizeRoute("/markets/")).toBe("/markets");
		expect(normalizeRoute("/system/settings///")).toBe("/system/settings");
	});

	it("reports missing, unexpected, and retired routes", () => {
		const result = auditRouteCoverage({
			expectedRoutes: ["/", "/markets", "/system", "/system/settings"],
			actualRoutes: ["/", "/markets", "/system", "/showcase", "/research/node-descriptors"],
			allowedNonProductRoutes: ["/research/node-descriptors"],
			retiredRoutes: ["/showcase", "/system/jobs"],
		});

		expect(result).toEqual({
			missingRoutes: ["/system/settings"],
			unexpectedRoutes: ["/showcase"],
			retiredRoutesPresent: ["/showcase"],
		});
	});
});
