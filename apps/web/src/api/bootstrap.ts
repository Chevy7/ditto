import { readWebBuildMetadata, type WebBuildMetadata } from "./build-metadata";
import { type CompatibilityResult, evaluateCompatibility, parseSystemStatus } from "./compatibility";
import type { PageAction } from "./operation-result";
import { type ApiClient, getApiClient } from "./transport";

const DEFAULT_COMPATIBILITY_RESULT: CompatibilityResult = Object.freeze({
	versionMismatch: false,
	contractShaMismatch: false,
	bannerMessage: null,
	warnings: [],
});

let verifiedAt: number | undefined;
export function lastConnectionCheck() {
	return verifiedAt;
}
let latestCompatibilityResult: CompatibilityResult = DEFAULT_COMPATIBILITY_RESULT;
const compatibilityListeners = new Set<() => void>();

export function getLatestCompatibilityResult(): CompatibilityResult {
	return latestCompatibilityResult;
}

export function subscribeCompatibilityResult(listener: () => void): () => void {
	compatibilityListeners.add(listener);
	return () => {
		compatibilityListeners.delete(listener);
	};
}

export function resetCompatibilityStateForTests(): void {
	latestCompatibilityResult = DEFAULT_COMPATIBILITY_RESULT;
	verifiedAt = undefined;
	for (const listener of compatibilityListeners) listener();
}

function setLatestCompatibilityResult(next: CompatibilityResult): void {
	if (
		latestCompatibilityResult.versionMismatch === next.versionMismatch &&
		latestCompatibilityResult.contractShaMismatch === next.contractShaMismatch &&
		latestCompatibilityResult.bannerMessage === next.bannerMessage
	) {
		return;
	}
	latestCompatibilityResult = next;
	for (const listener of compatibilityListeners) listener();
}

export async function verifyBackendCompatibility(options?: {
	readonly client?: Pick<ApiClient, "get">;
	readonly build?: WebBuildMetadata;
	readonly action?: PageAction;
	readonly onWarning?: (message: string) => void;
}): Promise<CompatibilityResult> {
	const build = options?.build ?? readWebBuildMetadata();
	const client = options?.client ?? getApiClient();
	// Only bootstrap can seed a fresh client. Subsequent polls belong to their own query cache.
	verifiedAt = undefined;
	const payload = options?.action
		? await client.get("/api/v1/system/status", { action: options.action })
		: await client.get("/api/v1/system/status");
	const result = evaluateCompatibility(parseSystemStatus(payload), build);
	if (options?.action?.operation === "boot") verifiedAt = Date.now();
	setLatestCompatibilityResult(result);
	for (const warning of result.warnings) options?.onWarning?.(warning);
	return result;
}
