import { apiClient } from "@/api/transport";

export type SystemRuntimeStatus = {
	readonly environment: string;
	readonly features: readonly { readonly enabled: boolean; readonly name: string }[];
	readonly observability: { readonly level: string; readonly structured: boolean };
	readonly status: string;
	readonly version: string;
};

export async function fetchSystemRuntimeStatus(): Promise<SystemRuntimeStatus> {
	const response = await apiClient.get("/api/v1/system/status");
	return {
		environment: response.environment,
		features: Object.entries(response.features ?? {}).map(([name, enabled]) => ({
			enabled: Boolean(enabled),
			name,
		})),
		observability: {
			level: String(response.observability?.["level"] ?? ""),
			structured: Boolean(response.observability?.["structured"]),
		},
		status: response.status,
		version: response.version,
	};
}
