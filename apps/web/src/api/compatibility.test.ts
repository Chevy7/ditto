// @vitest-environment node
import { describe, expect, it } from "vitest";
import type { WebBuildMetadata } from "./build-metadata";
import { CONTRACT_MISMATCH_BANNER_MESSAGE, evaluateCompatibility, parseSystemStatus } from "./compatibility";

const web: WebBuildMetadata = {
	productVersion: "0.1.0",
	gitSha: "a".repeat(40),
	apiContractVersion: "v1",
	apiContractSha256: "b".repeat(64),
};

const status = {
	status: "running",
	version: "0.1.0",
	product_version: web.productVersion,
	git_sha: web.gitSha,
	api_contract_version: web.apiContractVersion,
	api_contract_sha256: web.apiContractSha256,
	environment: "development",
	features: { data_collection: true, data_validation: true, backtest: true, trading: true },
	observability: { level: "INFO", structured: true },
};

describe("single-commit backend compatibility", () => {
	it("accepts an exact single-commit identity silently", () => {
		expect(evaluateCompatibility(parseSystemStatus(status), web, { release: true })).toEqual({
			versionMismatch: false,
			contractShaMismatch: false,
			bannerMessage: null,
			warnings: [],
		});
	});

	it("surfaces the deterministic refresh banner when api_contract_sha256 differs", () => {
		const result = evaluateCompatibility(parseSystemStatus({ ...status, api_contract_sha256: "f".repeat(64) }), web, {
			release: true,
		});
		expect(result.versionMismatch).toBe(true);
		expect(result.contractShaMismatch).toBe(true);
		expect(result.bannerMessage).toBe(CONTRACT_MISMATCH_BANNER_MESSAGE);
		expect(result.warnings).toEqual([expect.stringMatching(/API contract hash drift/i)]);
	});

	it.each([
		["product_version", "0.1.1", "build identity drift (product version)"],
		["git_sha", "f".repeat(40), "build identity drift (Git SHA)"],
	] as const)("surfaces the refresh banner when %s differs", (field, value, expectedWarning) => {
		const result = evaluateCompatibility(parseSystemStatus({ ...status, [field]: value }), web, {
			release: true,
		});
		expect(result.versionMismatch).toBe(true);
		expect(result.contractShaMismatch).toBe(false);
		expect(result.bannerMessage).toBe(CONTRACT_MISMATCH_BANNER_MESSAGE);
		expect(result.warnings).toEqual([expectedWarning]);
	});

	it("fails closed on any incompatible API contract version in every environment", () => {
		expect(() =>
			evaluateCompatibility(parseSystemStatus({ ...status, api_contract_version: "v2" }), web, { release: false }),
		).toThrow(/API contract version/i);
		expect(() =>
			evaluateCompatibility(parseSystemStatus({ ...status, api_contract_version: "v2" }), web, { release: true }),
		).toThrow(/API contract version/i);
	});

	it("fails closed when Web build metadata itself contains an invalid API version", () => {
		expect(() =>
			evaluateCompatibility(parseSystemStatus(status), { ...web, apiContractVersion: "latest" }, { release: false }),
		).toThrow(/invalid API contract version latest/u);
	});

	it.each([
		{ ...status, status: "ready" },
		{ ...status, git_sha: "weak" },
		{ ...status, api_contract_version: "latest" },
		{ ...status, api_contract_sha256: "not-a-hash" },
		{ ...status, features: { trading: "yes" } },
	])("rejects malformed status payloads %#", (payload) => {
		expect(() => parseSystemStatus(payload)).toThrow(/status/i);
	});
});
