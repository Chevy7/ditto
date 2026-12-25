import { readWebBuildMetadata, type WebBuildMetadata } from "./build-metadata";
import { type CompatibilityResult, evaluateCompatibility, parseSystemStatus } from "./compatibility";
import { type ApiClient, getApiClient } from "./transport";

const DEFAULT_COMPATIBILITY_RESULT: CompatibilityResult = Object.freeze({
	versionMismatch: false,
	contractShaMismatch: false,
	bannerMessage: null,
	warnings: [],
});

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

export async function verifyBackendCompatibility(options: {
	readonly release: boolean;
	readonly client?: Pick<ApiClient, "get">;
	readonly build?: WebBuildMetadata;
	readonly onWarning?: (message: string) => void;
}): Promise<CompatibilityResult> {
	const build = options.build ?? readWebBuildMetadata();
	const client = options.client ?? getApiClient();
	const payload = await client.get("/api/v1/system/status");
	const result = evaluateCompatibility(parseSystemStatus(payload), build, { release: options.release });
	setLatestCompatibilityResult(result);
	for (const warning of result.warnings) options.onWarning?.(warning);
	return result;
}
