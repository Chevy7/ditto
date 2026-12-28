import createOpenApiClient, { type Client, type ClientPathsWithMethod, type MaybeOptionalInit } from "openapi-fetch";
import { readWebBuildMetadata } from "./build-metadata";
import { ApiError, type ApiValidationIssue, validCorrelationId } from "./errors";
import { type OperationSuccessContract, operationSuccessContracts } from "./generated/operation-contracts";
import type { paths } from "./generated/schema";
import { PageAction } from "./operation-result";
import { readRuntimeConfig, resolveApiBaseUrl } from "./runtime-config";

type HttpMethod = "get" | "put" | "post" | "delete" | "options" | "head" | "patch" | "trace";
type OpenApiClient = Client<paths>;
type ApiPath<Method extends HttpMethod> = ClientPathsWithMethod<OpenApiClient, Method>;
type RawOperationInit<Method extends HttpMethod, Path extends ApiPath<Method>> = Method extends keyof paths[Path]
	? MaybeOptionalInit<paths[Path], Method>
	: never;
type DefinedRawOperationInit<Method extends HttpMethod, Path extends ApiPath<Method>> = Exclude<
	RawOperationInit<Method, Path>,
	undefined
>;
type OperationRequestShape<Method extends HttpMethod, Path extends ApiPath<Method>> = Pick<
	DefinedRawOperationInit<Method, Path>,
	Extract<keyof DefinedRawOperationInit<Method, Path>, "params" | "body">
>;

type SafeRequestControls = {
	readonly action?: PageAction;
	readonly signal?: AbortSignal;
	/** Per-operation timeout override for long-running sync research/backtest calls (must be > 0). */
	readonly timeoutMs?: number;
};

export type OperationInit<Method extends HttpMethod, Path extends ApiPath<Method>> =
	undefined extends RawOperationInit<Method, Path>
		? (OperationRequestShape<Method, Path> & SafeRequestControls) | undefined
		: OperationRequestShape<Method, Path> & SafeRequestControls;
type InitArguments<Method extends HttpMethod, Path extends ApiPath<Method>> =
	undefined extends OperationInit<Method, Path>
		? [init?: Exclude<OperationInit<Method, Path>, undefined>]
		: [init: OperationInit<Method, Path>];
type UnwrapApiEnvelope<Value> = Value extends { data: infer Data } ? Data : Value;
type OperationDefinition<Method extends HttpMethod, Path extends ApiPath<Method>> = Method extends keyof paths[Path]
	? paths[Path][Method]
	: never;
type ResponseMap<Method extends HttpMethod, Path extends ApiPath<Method>> =
	OperationDefinition<Method, Path> extends { responses: infer Responses } ? Responses : never;
type DecimalDigit = "0" | "1" | "2" | "3" | "4" | "5" | "6" | "7" | "8" | "9";
export type SuccessStatusKey<Status> = Status extends number
	? `${Status}` extends `2${DecimalDigit}${DecimalDigit}`
		? Status
		: never
	: Status extends "2XX"
		? Status
		: never;
type SuccessStatus<Responses> = {
	[Status in keyof Responses]: SuccessStatusKey<Status>;
}[keyof Responses];
type SuccessResponse<Method extends HttpMethod, Path extends ApiPath<Method>> = ResponseMap<Method, Path>[Extract<
	keyof ResponseMap<Method, Path>,
	SuccessStatus<ResponseMap<Method, Path>>
>];
type ErrorStatus<Method extends HttpMethod, Path extends ApiPath<Method>> = Exclude<
	keyof ResponseMap<Method, Path>,
	SuccessStatus<ResponseMap<Method, Path>>
>;
type ResponseContent<Value> = Value extends { content: infer Content }
	? Content extends Readonly<Record<string, unknown>>
		? Content[keyof Content]
		: undefined
	: undefined;

export type OperationSuccess<Method extends HttpMethod, Path extends ApiPath<Method>> = UnwrapApiEnvelope<
	ResponseContent<SuccessResponse<Method, Path>>
>;
export type OperationPayload<Method extends HttpMethod, Path extends ApiPath<Method>> = ResponseContent<
	SuccessResponse<Method, Path>
>;
export type OperationError<Method extends HttpMethod, Path extends ApiPath<Method>> = ResponseContent<
	ResponseMap<Method, Path>[ErrorStatus<Method, Path>]
>;

type TypedMethod<Method extends HttpMethod> = <Path extends ApiPath<Method>>(
	path: Path,
	...init: InitArguments<Method, Path>
) => Promise<OperationSuccess<Method, Path>>;

type TypedPayloadMethod<Method extends HttpMethod> = <Path extends ApiPath<Method>>(
	path: Path,
	...init: InitArguments<Method, Path>
) => Promise<OperationPayload<Method, Path>>;

export type ApiClient = {
	readonly get: TypedMethod<"get">;
	readonly getPayload: TypedPayloadMethod<"get">;
	readonly post: TypedMethod<"post">;
	readonly put: TypedMethod<"put">;
	readonly patch: TypedMethod<"patch">;
	readonly delete: TypedMethod<"delete">;
};

export const DEFAULT_API_TIMEOUT_MS = 10_000;
/** Extended timeout budget for heavy synchronous compute endpoints (parameter sweep / walk-forward / factor lab). */
export const LONG_API_TIMEOUT_MS = 60_000;

export class ApiTimeoutError extends Error {
	readonly timeoutMs: number;

	constructor(timeoutMs: number) {
		super(`API request exceeded the ${timeoutMs} ms timeout`);
		this.timeoutMs = timeoutMs;
		this.name = "ApiTimeoutError";
	}
}

type ApiFetchResult = {
	readonly data?: unknown;
	readonly error?: unknown;
	readonly response: Response;
};

type UntypedRequest = (
	method: HttpMethod,
	path: string,
	init?: Readonly<Record<string, unknown>>,
) => Promise<ApiFetchResult>;

const SAFE_OPERATION_REQUEST_KEYS = new Set(["params", "body", "signal", "timeoutMs", "action"]);
const REQUEST_PARAMETER_LOCATIONS = new Set(["cookie", "header", "path", "query"]);
const TRANSPORT_CONTRACT_HEADER = "x-ditto-api-contract-version";
const JSON_MEDIA_TYPES = Object.freeze(["application/json"] as const);

function isPlainObject(value: unknown): value is Record<string, unknown> {
	if (typeof value !== "object" || value === null || Array.isArray(value)) return false;
	const prototype = Object.getPrototypeOf(value) as unknown;
	return prototype === Object.prototype || prototype === null;
}

function record(value: unknown): Record<string, unknown> | undefined {
	return typeof value === "object" && value !== null && !Array.isArray(value)
		? (value as Record<string, unknown>)
		: undefined;
}

function optionalString(value: unknown): string | undefined {
	return typeof value === "string" ? value : undefined;
}

function optionalTimestamp(value: unknown): string | number | undefined {
	return typeof value === "string" || typeof value === "number" ? value : undefined;
}

function pointerToLocation(pointer: string): readonly (string | number)[] {
	if (pointer === "#" || pointer === "" || pointer === "/") return [];
	if (pointer.startsWith("#/") || pointer.startsWith("/")) {
		const trimmed = pointer.startsWith("#/") ? pointer.slice(2) : pointer.slice(1);
		return trimmed.split("/").map((seg) => {
			const unescaped = seg.replaceAll("~1", "/").replaceAll("~0", "~");
			return /^\d+$/u.test(unescaped) ? Number(unescaped) : unescaped;
		});
	}
	return pointer.split(".").map((seg) => (/^\d+$/u.test(seg) ? Number(seg) : seg));
}

function rfc9457Issues(value: unknown): readonly ApiValidationIssue[] {
	if (!Array.isArray(value)) return [];
	return value.flatMap((candidate) => {
		const issue = record(candidate);
		if (!issue) return [];
		const pointer = optionalString(issue["pointer"]);
		const code = optionalString(issue["code"]);
		const detail = optionalString(issue["detail"]);
		if (!pointer || !code || !detail) return [];
		return [{ pointer, code, detail, location: pointerToLocation(pointer), message: detail, type: code }];
	});
}

function correlationId(raw: unknown, header: string | null) {
	const value = optionalString(raw);
	return validCorrelationId(value) ?? validCorrelationId(header) ?? value ?? header ?? undefined;
}

function apiError(result: ApiFetchResult): ApiError {
	const payload = record(result.error);
	const detail = optionalString(payload?.["detail"]);
	const issues = rfc9457Issues(payload?.["errors"]);
	const error = optionalString(payload?.["error"]);
	const requestId = correlationId(payload?.["request_id"], result.response.headers.get("X-Request-ID"));
	const traceId = correlationId(payload?.["trace_id"], result.response.headers.get("X-Trace-ID"));
	return new ApiError({
		status: result.response.status,
		message:
			(issues[0] ? `${issues[0].pointer}: ${issues[0].detail}` : undefined) ??
			detail ??
			error ??
			(result.response.statusText || `HTTP ${result.response.status}`),
		payload: result.error,
		errorCode: optionalString(payload?.["error_code"]),
		requestId,
		traceId,
		detail,
		details: record(payload?.["details"]),
		timestamp: optionalTimestamp(payload?.["timestamp"]),
		validationIssues: issues,
	});
}

function contractMismatch(
	result: ApiFetchResult,
	message: string,
	payload: Readonly<Record<string, unknown>>,
): ApiError {
	return new ApiError({
		status: result.response.status,
		message,
		payload,
		errorCode: "API_CONTRACT_MISMATCH",
		requestId: result.response.headers.get("X-Request-ID") ?? undefined,
		traceId: result.response.headers.get("X-Trace-ID") ?? undefined,
	});
}

const MEDIA_TOKEN = /^[!#$%&'*+.^_`|~0-9A-Za-z-]+$/u;

type ParsedMediaType = {
	readonly essence: string;
	readonly type: string;
	readonly subtype: string;
	readonly parameters: ReadonlyMap<string, string>;
};

function splitMediaSections(value: string): readonly string[] | undefined {
	const sections: string[] = [];
	let start = 0;
	let quoted = false;
	let escaped = false;
	for (let i = 0; i < value.length; i += 1) {
		const ch = value[i];
		if (ch === undefined || (ch.charCodeAt(0) < 32 && ch !== "\t")) return undefined;
		if (escaped) {
			escaped = false;
			continue;
		}
		if (quoted && ch === "\\") {
			escaped = true;
			continue;
		}
		if (ch === '"') {
			quoted = !quoted;
			continue;
		}
		if (ch === ";" && !quoted) {
			sections.push(value.slice(start, i).trim());
			start = i + 1;
		}
	}
	if (quoted || escaped) return undefined;
	sections.push(value.slice(start).trim());
	return sections;
}

function decodeMediaParamValue(value: string): string | undefined {
	if (!value.startsWith('"')) return MEDIA_TOKEN.test(value) ? value : undefined;
	if (value.length < 2 || !value.endsWith('"')) return undefined;
	let decoded = "";
	let escaped = false;
	for (const ch of value.slice(1, -1)) {
		if (escaped) {
			decoded += ch;
			escaped = false;
		} else if (ch === "\\") {
			escaped = true;
		} else if (ch === '"' || ch.charCodeAt(0) < 32) {
			return undefined;
		} else {
			decoded += ch;
		}
	}
	return escaped ? undefined : decoded;
}

function parseMediaType(headerValue: string | null): ParsedMediaType | undefined {
	if (!headerValue) return undefined;
	const parts = splitMediaSections(headerValue.trim());
	const rawEssence = parts?.[0] ?? "";
	const slash = rawEssence.indexOf("/");
	if (!parts || slash <= 0 || rawEssence.indexOf("/", slash + 1) !== -1) return undefined;
	const rawType = rawEssence.slice(0, slash).trim();
	const rawSubtype = rawEssence.slice(slash + 1).trim();
	if (
		(rawType !== "*" && !MEDIA_TOKEN.test(rawType)) ||
		(rawSubtype !== "*" && !MEDIA_TOKEN.test(rawSubtype)) ||
		(rawType === "*" && rawSubtype !== "*")
	) {
		return undefined;
	}
	const parameters = new Map<string, string>();
	for (const seg of parts.slice(1)) {
		const eq = seg.indexOf("=");
		if (eq <= 0) return undefined;
		const name = seg.slice(0, eq).trim().toLowerCase();
		const val = decodeMediaParamValue(seg.slice(eq + 1).trim());
		if (!MEDIA_TOKEN.test(name) || val === undefined || parameters.has(name)) return undefined;
		parameters.set(name, name === "charset" ? val.toLowerCase() : val);
	}
	const type = rawType.toLowerCase();
	const subtype = rawSubtype.toLowerCase();
	return { essence: `${type}/${subtype}`, type, subtype, parameters };
}

function isJsonMedia(parsed: ParsedMediaType | undefined): boolean {
	if (!parsed) return false;
	return parsed.subtype === "json" || parsed.subtype.endsWith("+json");
}

function declaredSuccessMediaTypes(contract: OperationSuccessContract, status: number): readonly string[] | undefined {
	if (typeof contract === "number") {
		return status === contract ? JSON_MEDIA_TYPES : undefined;
	}
	return contract[String(status)] ?? contract["2XX"];
}

function matchesDeclaredMedia(actual: ParsedMediaType, declaredValue: string): boolean {
	const declared = parseMediaType(declaredValue);
	if (!declared) return false;
	if (declared.type !== "*" && declared.type !== actual.type) return false;
	if (declared.subtype !== "*" && declared.subtype !== actual.subtype) return false;
	for (const [name, value] of declared.parameters) {
		if (actual.parameters.get(name) !== value) return false;
	}
	return true;
}

function parseJsonBody(raw: unknown, result: ApiFetchResult, method: HttpMethod, path: string): unknown {
	if (typeof raw !== "string") return raw;
	try {
		return JSON.parse(raw) as unknown;
	} catch (error) {
		throw contractMismatch(result, `response JSON is invalid for ${method} ${path}`, {
			actualMediaType: result.response.headers.get("Content-Type")?.trim(),
			method,
			path,
			status: result.response.status,
			parseError: error instanceof Error ? error.message : String(error),
		});
	}
}

function unwrap(result: ApiFetchResult, unwrapEnvelope: boolean, method: HttpMethod, path: string): unknown {
	const operation = `${method} ${path}`;
	const contract = operationSuccessContracts[operation];
	if (contract === undefined) {
		throw contractMismatch(result, `operation ${operation} is absent from the runtime contract`, {
			method,
			path,
			status: result.response.status,
		});
	}
	const actualHeader = result.response.headers.get("Content-Type")?.trim() ?? null;
	const parsedMedia = parseMediaType(actualHeader);

	if (!result.response.ok) {
		const rawError = result.error;
		const parsedError =
			rawError !== undefined && rawError !== "" && isJsonMedia(parsedMedia)
				? parseJsonBody(rawError, result, method, path)
				: rawError;
		throw apiError({ error: parsedError, response: result.response });
	}

	const declaredMediaTypes = declaredSuccessMediaTypes(contract, result.response.status);
	if (!declaredMediaTypes) {
		throw contractMismatch(result, `status ${result.response.status} is not declared for ${operation}`, {
			method,
			path,
			status: result.response.status,
		});
	}
	if (declaredMediaTypes.length === 0) {
		if ((result.data !== undefined && result.data !== "") || actualHeader) {
			throw contractMismatch(result, `response body is not declared for ${operation}`, {
				actualMediaType: actualHeader,
				method,
				path,
				status: result.response.status,
			});
		}
		return undefined;
	}
	if (!parsedMedia || !declaredMediaTypes.some((declared) => matchesDeclaredMedia(parsedMedia, declared))) {
		throw contractMismatch(
			result,
			`response media type ${actualHeader ?? "<missing>"} is not declared for ${operation}; expected ${declaredMediaTypes.join(", ")}`,
			{
				actualMediaType: actualHeader,
				declaredMediaTypes,
				method,
				path,
				status: result.response.status,
			},
		);
	}
	if (result.data === undefined || result.data === "") {
		throw contractMismatch(result, `response body is missing for ${operation}`, {
			declaredMediaTypes,
			method,
			path,
			status: result.response.status,
		});
	}
	const decoded = isJsonMedia(parsedMedia) ? parseJsonBody(result.data, result, method, path) : result.data;
	if (!unwrapEnvelope) return decoded;
	const payload = record(decoded);
	return payload && Object.hasOwn(payload, "data") ? payload["data"] : decoded;
}

function validateOperationParams(value: unknown, method: HttpMethod, path: string): Readonly<Record<string, unknown>> {
	if (!isPlainObject(value)) throw new TypeError("operation params must be a plain object");
	const params: Record<string, unknown> = Object.create(null) as Record<string, unknown>;
	for (const [location, rawValues] of Object.entries(value)) {
		if (!REQUEST_PARAMETER_LOCATIONS.has(location)) {
			throw new TypeError(`undeclared operation parameter location: ${location}`);
		}
		if (!isPlainObject(rawValues)) throw new TypeError(`operation params.${location} must be a plain object`);
		if (location === "header") {
			const seen = new Set<string>();
			for (const name of Object.keys(rawValues)) {
				const lower = name.toLowerCase();
				if (lower === TRANSPORT_CONTRACT_HEADER) {
					throw new TypeError("API contract version is transport-owned, not a per-operation request option");
				}
				if (seen.has(lower)) {
					throw new TypeError(`duplicate header parameter for ${method} ${path}: ${name}`);
				}
				seen.add(lower);
			}
		}
		params[location] = rawValues;
	}
	return params;
}

type FetchPolicy = { readonly baseFetcher: (request: Request) => Promise<Response>; readonly timeoutMs: number };

function sanitizedRequestInit(options: {
	readonly init: Readonly<Record<string, unknown>> | undefined;
	readonly method: HttpMethod;
	readonly path: string;
	readonly policy: FetchPolicy;
}): Readonly<Record<string, unknown>> {
	const { init, method, path, policy } = options;
	const operation = `${method} ${path}`;
	if (operationSuccessContracts[operation] === undefined) {
		throw new TypeError(`operation ${operation} is absent from the runtime contract`);
	}
	const sanitized: Record<string, unknown> = {
		headers: { Accept: "application/json" },
		parseAs: "text",
	};
	if (init === undefined) return sanitized;
	if (!isPlainObject(init)) throw new TypeError("operation request must be a plain object");
	for (const key of Reflect.ownKeys(init)) {
		if (typeof key !== "string") throw new TypeError("operation request must not contain symbol properties");
		const descriptor = Object.getOwnPropertyDescriptor(init, key);
		if (!descriptor?.enumerable || !("value" in descriptor)) {
			throw new TypeError(`operation request.${key} must be an enumerable data property`);
		}
		if (!SAFE_OPERATION_REQUEST_KEYS.has(key)) {
			throw new TypeError(`unsupported per-operation request option: ${key}`);
		}
	}
	if ("params" in init && init["params"] !== undefined) {
		sanitized["params"] = validateOperationParams(init["params"], method, path);
	}
	if ("signal" in init && init["signal"] !== undefined) {
		if (!(init["signal"] instanceof AbortSignal)) {
			throw new TypeError("operation request signal must be an AbortSignal");
		}
		sanitized["signal"] = init["signal"];
	}
	const timeoutMs = init["timeoutMs"] === undefined ? policy.timeoutMs : init["timeoutMs"];
	if (typeof timeoutMs !== "number" || !Number.isFinite(timeoutMs) || timeoutMs <= 0)
		throw new TypeError("API timeout must be a positive finite number");
	const action = init["action"];
	if (action !== undefined) {
		if (!(action instanceof PageAction)) throw new TypeError("unsupported per-operation request option: action");
		const headersSeen = action.beginAttempt();
		sanitized["fetch"] = withTimeout(async (request) => {
			const response = await policy.baseFetcher(request);
			if (!request.signal.aborted)
				headersSeen(response.status, response.headers.get("X-Request-ID"), response.headers.get("X-Trace-ID"));
			return response;
		}, timeoutMs);
	} else if (timeoutMs !== policy.timeoutMs) {
		sanitized["fetch"] = withTimeout(policy.baseFetcher, timeoutMs);
	}
	if ("body" in init && init["body"] !== undefined) {
		sanitized["body"] = init["body"];
	}
	return sanitized;
}

function typedMethod<Method extends HttpMethod>(
	request: UntypedRequest,
	method: Method,
	unwrapEnvelope: boolean,
	policy: FetchPolicy,
): TypedMethod<Method> | TypedPayloadMethod<Method> {
	const invoke = async (path: string, init?: Readonly<Record<string, unknown>>): Promise<unknown> =>
		unwrap(
			await request(method, path, sanitizedRequestInit({ init, method, path, policy })),
			unwrapEnvelope,
			method,
			path,
		);
	return invoke as TypedMethod<Method> | TypedPayloadMethod<Method>;
}

function responseWithLifecycle(
	response: Response,
	signal: AbortSignal,
	setBodyAbort: (abort: (reason: unknown) => void) => void,
	cleanup: () => void,
): Response {
	if (!response.body) {
		cleanup();
		return response;
	}
	const reader = response.body.getReader();
	let controller: ReadableStreamDefaultController<Uint8Array> | undefined;
	let settled = false;
	const abort = (reason: unknown): void => {
		if (settled) return;
		settled = true;
		controller?.error(reason);
		cleanup();
		void reader.cancel(reason).catch(() => undefined);
	};
	const body = new ReadableStream<Uint8Array>({
		start(streamController) {
			controller = streamController;
			setBodyAbort(abort);
			if (signal.aborted) abort(signal.reason);
		},
		async pull(streamController) {
			try {
				const chunk = await reader.read();
				if (settled) return;
				if (chunk.done) {
					settled = true;
					streamController.close();
					cleanup();
					return;
				}
				streamController.enqueue(chunk.value);
			} catch (error) {
				if (settled) return;
				settled = true;
				streamController.error(error);
				cleanup();
			}
		},
		cancel(reason) {
			if (settled) return undefined;
			settled = true;
			cleanup();
			return reader.cancel(reason);
		},
	});
	return new Response(body, {
		headers: response.headers,
		status: response.status,
		statusText: response.statusText,
	});
}

function withTimeout(
	fetcher: (request: Request) => Promise<Response>,
	timeoutMs: number,
): (request: Request) => Promise<Response> {
	if (!Number.isFinite(timeoutMs) || timeoutMs <= 0) {
		throw new TypeError("API timeout must be a positive finite number");
	}
	return async (request) => {
		if (request.signal.aborted) throw request.signal.reason;
		const controller = new AbortController();
		let bodyAbort: ((reason: unknown) => void) | undefined;
		let rejectBeforeResponse: (reason: unknown) => void = () => undefined;
		const forwardAbort = () => controller.abort(request.signal.reason);
		const abort = new Promise<never>((_resolve, reject) => {
			rejectBeforeResponse = reject;
		});
		const handleControlledAbort = () => {
			const reason = controller.signal.reason;
			rejectBeforeResponse(reason);
			bodyAbort?.(reason);
		};
		controller.signal.addEventListener("abort", handleControlledAbort, { once: true });
		if (request.signal.aborted) forwardAbort();
		else request.signal.addEventListener("abort", forwardAbort, { once: true });
		const timeout = setTimeout(() => controller.abort(new ApiTimeoutError(timeoutMs)), timeoutMs);
		let cleaned = false;
		const cleanup = () => {
			if (cleaned) return;
			cleaned = true;
			clearTimeout(timeout);
			request.signal.removeEventListener("abort", forwardAbort);
			controller.signal.removeEventListener("abort", handleControlledAbort);
		};
		try {
			const response = await Promise.race([fetcher(new Request(request, { signal: controller.signal })), abort]);
			if (!(response instanceof Response)) throw new TypeError("API fetcher must return a Response");
			return responseWithLifecycle(
				response,
				controller.signal,
				(abortBody) => {
					bodyAbort = abortBody;
				},
				cleanup,
			);
		} catch (error) {
			cleanup();
			throw error;
		}
	};
}

export function createApiClient(options: {
	readonly apiBaseUrl: string;
	readonly apiContractVersion: string;
	readonly fetcher?: (request: Request) => Promise<Response>;
	readonly timeoutMs?: number;
}): ApiClient {
	const baseFetcher = options.fetcher ?? ((request) => fetch(request));
	const policy = { baseFetcher, timeoutMs: options.timeoutMs ?? DEFAULT_API_TIMEOUT_MS };
	const fetcher = withTimeout(baseFetcher, policy.timeoutMs);
	const openApiClient = createOpenApiClient<paths>({
		baseUrl: options.apiBaseUrl,
		headers: { "X-Ditto-API-Contract-Version": options.apiContractVersion },
		fetch: fetcher,
		redirect: "error",
	});
	const request = openApiClient.request as unknown as UntypedRequest;
	return Object.freeze({
		get: typedMethod(request, "get", true, policy) as TypedMethod<"get">,
		getPayload: typedMethod(request, "get", false, policy) as TypedPayloadMethod<"get">,
		post: typedMethod(request, "post", true, policy) as TypedMethod<"post">,
		put: typedMethod(request, "put", true, policy) as TypedMethod<"put">,
		patch: typedMethod(request, "patch", true, policy) as TypedMethod<"patch">,
		delete: typedMethod(request, "delete", true, policy) as TypedMethod<"delete">,
	});
}

let singleton: ApiClient | undefined;
let singletonIdentity = "";

export function getApiClient(): ApiClient {
	const runtime = readRuntimeConfig();
	const build = readWebBuildMetadata();
	const identity = `${resolveApiBaseUrl(runtime)}\0${build.apiContractVersion}`;
	if (!singleton || singletonIdentity !== identity) {
		singleton = createApiClient({
			apiBaseUrl: resolveApiBaseUrl(runtime),
			apiContractVersion: build.apiContractVersion,
		});
		singletonIdentity = identity;
	}
	return singleton;
}

/** Stable facade whose methods resolve the runtime-configured client lazily after bootstrap. */
export const apiClient: ApiClient = new Proxy(Object.create(null) as ApiClient, {
	get(_target, property) {
		if (typeof property !== "string" || !Object.hasOwn(getApiClient(), property)) return undefined;
		return getApiClient()[property as keyof ApiClient];
	},
});
