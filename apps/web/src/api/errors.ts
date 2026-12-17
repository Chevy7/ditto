export type ApiValidationIssue = {
	readonly location: readonly (string | number)[];
	readonly message: string;
	readonly type: string;
};

/** The failure in the reader's language, with the HTTP status and code kept as detail. */
export function describeApiError(error: unknown, fallback = "未知错误"): string {
	if (error instanceof ApiError) {
		const code = error.errorCode ? ` · ${error.errorCode}` : "";
		return `读取失败（HTTP ${error.status}${code}）：${error.message}`;
	}
	return error instanceof Error ? `读取失败：${error.message}` : fallback;
}

export class ApiError extends Error {
	readonly status: number;
	readonly errorCode: string | undefined;
	readonly requestId: string | undefined;
	readonly detail: string | undefined;
	readonly timestamp: string | number | undefined;
	readonly validationIssues: readonly ApiValidationIssue[];
	readonly payload: unknown;

	constructor(params: {
		readonly status: number;
		readonly message: string;
		readonly payload: unknown;
		readonly errorCode?: string | undefined;
		readonly requestId?: string | undefined;
		readonly detail?: string | undefined;
		readonly timestamp?: string | number | undefined;
		readonly validationIssues?: readonly ApiValidationIssue[] | undefined;
	}) {
		super(params.message);
		this.status = params.status;
		this.errorCode = params.errorCode;
		this.requestId = params.requestId;
		this.detail = params.detail;
		this.timestamp = params.timestamp;
		this.validationIssues = params.validationIssues ?? [];
		this.payload = params.payload;
		this.name = "ApiError";
	}
}
