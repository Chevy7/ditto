import { ApiError } from "@/api/errors";

/** The API's own explanation of a failure: its detail when it sent one, else the message. */
export function apiErrorDetail(error: unknown, fallback?: string): string {
	if (error instanceof ApiError) {
		const raw = error.detail ?? error.message;
		return raw && raw.trim().length > 0 ? raw : (fallback ?? "请求失败");
	}
	if (error instanceof Error) {
		const msg = error.message.trim();
		if (msg === "Failed to fetch" || msg === "Load failed" || msg.startsWith("NetworkError")) {
			return fallback ?? "无法连接本地服务，请稍后重试";
		}
		return msg.length > 0 ? msg : (fallback ?? "未知错误");
	}
	if (error == null) return fallback ?? "未知错误";
	const text = String(error).trim();
	return text.length > 0 ? text : (fallback ?? "未知错误");
}

/** A failed read in the reader's language, with the HTTP status and code kept as detail. */
export function describeApiError(error: unknown, fallback?: string): string {
	if (error instanceof ApiError) {
		const code = error.errorCode ? ` · ${error.errorCode}` : "";
		return `读取失败（HTTP ${error.status}${code}）：${apiErrorDetail(error, fallback)}`;
	}
	return `读取失败：${apiErrorDetail(error, fallback)}`;
}
