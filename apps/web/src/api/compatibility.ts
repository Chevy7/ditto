import { validateWebBuildMetadata } from "./build-metadata";
import type { components } from "./generated/schema";
import { booleanValue, hashValue, recordValue, stringValue } from "./validation";

export type SystemStatus = components["schemas"]["SystemStatusResponse"];

export const CONTRACT_MISMATCH_BANNER_MESSAGE = "工作台版本已更新，请刷新页面以同步最新接口契约";

export type CompatibilityResult = {
	readonly versionMismatch: boolean;
	readonly contractShaMismatch: boolean;
	readonly bannerMessage: string | null;
	readonly warnings: readonly string[];
};

export class CompatibilityError extends Error {
	readonly reason: "api_version" | "service_not_ready" | "release_identity";
	constructor(message: string, reason: CompatibilityError["reason"] = "release_identity") {
		super(message);
		this.name = "CompatibilityError";
		this.reason = reason;
	}
}

export function parseSystemStatus(value: unknown): SystemStatus {
	const boundary = "systemStatus";
	const record = recordValue(value, boundary);
	if (stringValue(record, "status", boundary) !== "running") {
		throw new CompatibilityError("system status must be running", "service_not_ready");
	}
	stringValue(record, "version", boundary);
	stringValue(record, "product_version", boundary);
	const gitSha = stringValue(record, "git_sha", boundary);
	if (!/^[0-9a-f]{40}$/u.test(gitSha))
		throw new CompatibilityError("system status git_sha must be a full lowercase hash");
	const apiContractVersion = stringValue(record, "api_contract_version", boundary);
	if (!/^v[1-9]\d*$/u.test(apiContractVersion)) {
		throw new CompatibilityError("system status api_contract_version must use vN syntax");
	}
	hashValue(record, "api_contract_sha256", boundary);
	stringValue(record, "environment", boundary);
	const features = recordValue(record["features"], boundary, "features");
	for (const field of ["data_collection", "data_validation", "backtest", "trading"] as const) {
		booleanValue(features, field, `${boundary}.features`);
	}
	const observability = recordValue(record["observability"], boundary, "observability");
	stringValue(observability, "level", `${boundary}.observability`);
	booleanValue(observability, "structured", `${boundary}.observability`);
	return value as SystemStatus;
}

export function evaluateCompatibility(server: SystemStatus, web: unknown): CompatibilityResult {
	const checkedWeb = validateWebBuildMetadata(web);
	if (server.api_contract_version !== checkedWeb.apiContractVersion) {
		throw new CompatibilityError(
			"API contract version is incompatible: Web=" +
				checkedWeb.apiContractVersion +
				", backend=" +
				server.api_contract_version,
			"api_version",
		);
	}

	const contractShaMismatch = server.api_contract_sha256 !== checkedWeb.apiContractSha256;
	const differences = [
		server.product_version === checkedWeb.productVersion ? undefined : "product version",
		server.git_sha === checkedWeb.gitSha ? undefined : "Git SHA",
		contractShaMismatch ? "API contract hash" : undefined,
	].filter((value): value is string => value !== undefined);

	if (differences.length === 0) {
		return {
			versionMismatch: false,
			contractShaMismatch: false,
			bannerMessage: null,
			warnings: [],
		};
	}

	return {
		versionMismatch: true,
		contractShaMismatch,
		bannerMessage: CONTRACT_MISMATCH_BANNER_MESSAGE,
		warnings: differences.map((field) =>
			field === "API contract hash"
				? `API contract hash drift: Web=${checkedWeb.apiContractSha256}, backend=${server.api_contract_sha256}`
				: `build identity drift (${field})`,
		),
	};
}
