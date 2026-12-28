export type ApiValidationIssue = {
	readonly pointer: string;
	readonly code: string;
	readonly detail: string;
	readonly location: readonly (string | number)[];
	readonly message: string;
	readonly type: string;
};

export class ApiError extends Error {
	readonly status: number;
	readonly errorCode: string | undefined;
	readonly requestId: string | undefined;
	readonly traceId: string | undefined;
	readonly detail: string | undefined;
	readonly details: Readonly<Record<string, unknown>> | undefined;
	readonly timestamp: string | number | undefined;
	readonly validationIssues: readonly ApiValidationIssue[];
	readonly payload: unknown;

	constructor(params: {
		readonly status: number;
		readonly message: string;
		readonly payload: unknown;
		readonly errorCode?: string | undefined;
		readonly requestId?: string | undefined;
		readonly traceId?: string | undefined;
		readonly detail?: string | undefined;
		readonly details?: Readonly<Record<string, unknown>> | undefined;
		readonly timestamp?: string | number | undefined;
		readonly validationIssues?: readonly ApiValidationIssue[] | undefined;
	}) {
		super(params.message);
		this.status = params.status;
		this.errorCode = params.errorCode;
		this.requestId = params.requestId;
		this.traceId = params.traceId;
		this.detail = params.detail;
		this.details = params.details;
		this.timestamp = params.timestamp;
		this.validationIssues = params.validationIssues ?? [];
		this.payload = params.payload;
		this.name = "ApiError";
	}
}

/** A timeout cannot prove that the server rejected a write. */
export function isRejectedWrite(error: unknown): boolean {
	return error instanceof ApiError && error.status >= 400 && error.status < 500 && error.status !== 408;
}

/** Only canonical server correlation IDs belong in user-visible diagnostics. */
export function validCorrelationId(value: string | undefined | null) {
	return typeof value === "string" && /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/u.test(value)
		? value
		: null;
}
export function diagnosticRequestId(error: unknown) {
	return error instanceof ApiError ? validCorrelationId(error.requestId) : null;
}
