import { recordValue, stringValue } from "./validation.ts";

const SUPPORTED_API_CONTRACT_VERSION = "v1";
const BUILD_METADATA_FIELDS = ["productVersion", "gitSha", "apiContractVersion", "apiContractSha256"] as const;
const SEMVER =
	/^(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)(?:-(?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*)(?:\.(?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*))*)?(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$/u;
const FULL_GIT_SHA = /^[0-9a-f]{40}$/u;
const FULL_SHA256 = /^[0-9a-f]{64}$/u;

export type WebBuildMetadata = {
	readonly productVersion: string;
	readonly gitSha: string;
	readonly apiContractVersion: "v1";
	readonly apiContractSha256: string;
};

declare const __DITTO_WEB_BUILD_METADATA__: unknown;

export class BuildMetadataError extends Error {
	constructor(message: string) {
		super(message);
		this.name = "BuildMetadataError";
	}
}

export function validateWebBuildMetadata(value: unknown): WebBuildMetadata {
	const boundary = "webBuildMetadata";
	const record = recordValue(value, boundary);
	requireExactFields(record, BUILD_METADATA_FIELDS, boundary);
	const productVersion = stringValue(record, "productVersion", boundary);
	const gitSha = stringValue(record, "gitSha", boundary);
	const apiContractVersion = stringValue(record, "apiContractVersion", boundary);
	const apiContractSha256 = stringValue(record, "apiContractSha256", boundary);
	if (!SEMVER.test(productVersion)) {
		throw new BuildMetadataError(`${boundary} product version must be valid SemVer`);
	}
	if (!FULL_GIT_SHA.test(gitSha)) {
		throw new BuildMetadataError(`${boundary} Git SHA must be a full lowercase 40-character hash`);
	}
	requireV1(apiContractVersion, boundary);
	if (!FULL_SHA256.test(apiContractSha256)) {
		throw new BuildMetadataError(`${boundary} contract SHA must be a full lowercase 64-character hash`);
	}
	return Object.freeze({
		productVersion,
		gitSha,
		apiContractVersion: SUPPORTED_API_CONTRACT_VERSION,
		apiContractSha256,
	});
}

export function readWebBuildMetadata(): WebBuildMetadata {
	return validateWebBuildMetadata(__DITTO_WEB_BUILD_METADATA__);
}

function requireV1(value: string, boundary: string): asserts value is "v1" {
	if (value !== SUPPORTED_API_CONTRACT_VERSION) {
		throw new BuildMetadataError(`invalid API contract version ${value} for ${boundary}; expected v1`);
	}
}

function requireExactFields(
	record: Readonly<Record<string, unknown>>,
	expected: readonly string[],
	boundary: string,
): void {
	const actual = Object.keys(record).sort();
	const canonicalExpected = [...expected].sort();
	if (actual.length !== canonicalExpected.length || actual.some((field, index) => field !== canonicalExpected[index])) {
		throw new BuildMetadataError(
			`${boundary} has invalid fields: expected=${canonicalExpected.join(",")}, actual=${actual.join(",")}`,
		);
	}
}
