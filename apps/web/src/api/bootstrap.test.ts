import { afterEach, describe, expect, it, vi } from "vitest";
import {
	getLatestCompatibilityResult,
	resetCompatibilityStateForTests,
	subscribeCompatibilityResult,
	verifyBackendCompatibility,
} from "./bootstrap";
import type { WebBuildMetadata } from "./build-metadata";
import { CONTRACT_MISMATCH_BANNER_MESSAGE } from "./compatibility";
import { installRuntimeConfig, resetRuntimeConfigForTests } from "./runtime-config";
import type { ApiClient } from "./transport";

const build: WebBuildMetadata = {
	productVersion: "0.1.0",
	gitSha: "a".repeat(40),
	apiContractVersion: "v1",
	apiContractSha256: "b".repeat(64),
};

const status = {
	status: "running",
	version: "0.1.0",
	product_version: "0.1.0",
	git_sha: "a".repeat(40),
	api_contract_version: "v1",
	api_contract_sha256: "b".repeat(64),
	environment: "development",
	features: { data_collection: true, data_validation: true, backtest: true, trading: true },
	observability: { level: "INFO", structured: true },
};

afterEach(() => {
	resetCompatibilityStateForTests();
	vi.unstubAllGlobals();
	resetRuntimeConfigForTests();
});

describe("compatibility bootstrap", () => {
	it("uses the client-level embedded contract assertion for the status handshake", async () => {
		const get = vi.fn().mockResolvedValue(status);
		await expect(
			verifyBackendCompatibility({
				build,
				client: { get: get as ApiClient["get"] },
			}),
		).resolves.toEqual({
			versionMismatch: false,
			contractShaMismatch: false,
			bannerMessage: null,
			warnings: [],
		});
		expect(get).toHaveBeenCalledWith("/api/v1/system/status");
		expect(getLatestCompatibilityResult().versionMismatch).toBe(false);
	});

	it("records mismatch banner state, notifies subscribers on transitions, and forwards warnings", async () => {
		const get = vi.fn().mockResolvedValue({ ...status, api_contract_sha256: "c".repeat(64) });
		const listener = vi.fn();
		const warnings: string[] = [];
		const unsubscribe = subscribeCompatibilityResult(listener);

		const result = await verifyBackendCompatibility({
			build,
			client: { get: get as ApiClient["get"] },
			onWarning: (msg) => warnings.push(msg),
		});
		expect(result.versionMismatch).toBe(true);
		expect(result.bannerMessage).toBe(CONTRACT_MISMATCH_BANNER_MESSAGE);
		expect(getLatestCompatibilityResult().bannerMessage).toBe(CONTRACT_MISMATCH_BANNER_MESSAGE);
		expect(listener).toHaveBeenCalledTimes(1);
		expect(warnings.length).toBeGreaterThan(0);

		// Repeat verification with identical mismatch does not re-notify listeners
		await verifyBackendCompatibility({
			build,
			client: { get: get as ApiClient["get"] },
		});
		expect(listener).toHaveBeenCalledTimes(1);

		unsubscribe();
		resetCompatibilityStateForTests();
		expect(listener).toHaveBeenCalledTimes(1);
	});

	it("uses installed runtime and embedded build metadata when no test doubles are supplied", async () => {
		installRuntimeConfig(
			{ schemaVersion: 1, runtime: "live", apiOrigin: "http://127.0.0.1:8000" },
			{ production: false },
		);
		const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(Response.json({ data: status }));
		vi.stubGlobal("fetch", fetchMock);

		await expect(verifyBackendCompatibility()).resolves.toEqual({
			versionMismatch: false,
			contractShaMismatch: false,
			bannerMessage: null,
			warnings: [],
		});
		expect(fetchMock).toHaveBeenCalledOnce();
	});
});
