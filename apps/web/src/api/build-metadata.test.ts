import { describe, expect, it } from "vitest";
import { validateWebBuildMetadata, type WebBuildMetadata } from "./build-metadata";

const current: WebBuildMetadata = {
	productVersion: "0.1.0",
	gitSha: "a".repeat(40),
	apiContractVersion: "v1",
	apiContractSha256: "b".repeat(64),
};

describe("single-commit Web build metadata", () => {
	it("validates and freezes the exact four-field build identity", () => {
		const validated = validateWebBuildMetadata(current);
		expect(validated).toEqual(current);
		expect(Object.isFrozen(validated)).toBe(true);
	});

	it.each([
		["productVersion", { ...current, productVersion: "v0.1.0" }],
		["gitSha", { ...current, gitSha: "deadbeef" }],
		["apiContractVersion", { ...current, apiContractVersion: "v2" }],
		["apiContractSha256", { ...current, apiContractSha256: "short" }],
	] as const)("rejects invalid %s", (_label, candidate) => {
		expect(() => validateWebBuildMetadata(candidate)).toThrow();
	});

	it("rejects undeclared fields such as retired compatibilityPolicy", () => {
		expect(() =>
			validateWebBuildMetadata({
				...current,
				compatibilityPolicy: {},
			}),
		).toThrow(/invalid fields/iu);
	});
});
