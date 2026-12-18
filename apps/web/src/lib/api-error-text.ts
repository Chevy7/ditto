import { ApiError } from "@/api/errors";

/** The API's own explanation of a failure: its detail when it sent one, else the message. */
export function apiErrorDetail(error: unknown): string {
	if (error instanceof ApiError) return error.detail ?? error.message;
	return error instanceof Error ? error.message : String(error);
}

/** A failed read in the reader's language, with the HTTP status and code kept as detail. */
export function describeApiError(error: unknown): string {
	if (error instanceof ApiError) {
		const code = error.errorCode ? ` · ${error.errorCode}` : "";
		return `读取失败（HTTP ${error.status}${code}）：${apiErrorDetail(error)}`;
	}
	return `读取失败：${apiErrorDetail(error)}`;
}
