import { readWebBuildMetadata } from "./build-metadata";
import { ApiError, diagnosticRequestId, validCorrelationId } from "./errors";

export const operationLabels = {
	boot: "启动核验",
	posting: "账本登记",
	account: "读取账户",
	today: "今日摘要",
	market: "市场查询",
	instrument: "标的身份",
	health: "数据健康",
	watchlist: "自选清单",
	risk: "风险试算",
	strategy: "策略研究",
	signal: "信号查询",
	jobs: "计算任务",
	calendar: "事件日历",
} as const;
export type Operation = keyof typeof operationLabels;
type BusinessResult =
	| "ready"
	| "accepted"
	| "empty"
	| "degraded"
	| "rejected"
	| "unknown"
	| "cancelled"
	| "timeout"
	| "replayed"
	| "expected_missing";
type PageResult = "usable" | "empty" | "partial" | "failed" | "left" | "pending";
type RetryReason = "initial" | "user" | "verify" | "automatic";
interface Attempt {
	readonly attempt: number;
	readonly retry: RetryReason;
	readonly startMs: number;
	status: number | null;
	requestId: string | null;
	traceId: string | null;
	headersMs: number | null;
}
let sequence = 0;
const maxAttempts = 32;

/** One local interaction, with no request data or server-side identifiers synthesized by the browser. */
export class PageAction {
	readonly actionId = ++sequence;
	readonly operation: Operation;
	readonly #start = performance.now();
	readonly #attempts: Attempt[] = [];
	#counter = 0;
	#retry: RetryReason = "initial";
	#firstFailure: number | null = null;
	#firstUsable: number | null = null;

	constructor(operation: Operation) {
		this.operation = operation;
	}

	retry(reason: Exclude<RetryReason, "initial">) {
		this.#retry = reason;
	}

	/** The closure is tied to this attempt even if a prior request finishes last. */
	beginAttempt() {
		const attempt: Attempt = {
			attempt: ++this.#counter,
			retry: this.#retry,
			startMs: performance.now() - this.#start,
			status: null,
			requestId: null,
			traceId: null,
			headersMs: null,
		};
		this.#retry = "automatic";
		if (this.#attempts.length === maxAttempts) this.#attempts.shift();
		this.#attempts.push(attempt);
		return (status: number, requestId: string | null, traceId: string | null) => {
			attempt.status = status;
			attempt.requestId = validCorrelationId(requestId);
			attempt.traceId = validCorrelationId(traceId);
			attempt.headersMs = performance.now() - this.#start;
		};
	}

	/** Call at the view boundary. A JSON envelope or submission receipt never implies a rendered result. */
	visible(business: BusinessResult, page: PageResult) {
		const elapsedMs = performance.now() - this.#start;
		if (page === "partial" || page === "failed") this.#firstFailure ??= elapsedMs;
		if (page === "usable" || page === "empty") this.#firstUsable ??= elapsedMs;
		const result = {
			operation: this.operation,
			actionId: this.actionId,
			attempts: this.#attempts.map((item) => ({ ...item })),
			attemptCount: this.#counter,
			business,
			page,
			elapsedMs,
			firstUsableMs: this.#firstUsable,
			recoveredMs:
				this.#firstFailure !== null && (page === "usable" || page === "empty") ? elapsedMs - this.#firstFailure : null,
		};
		// One bounded User Timing entry per type; a local observer can sample transitions.
		if (typeof performance.measure === "function" && typeof performance.clearMeasures === "function") {
			const name = `ditto.${this.operation}`;
			try {
				performance.clearMeasures(name);
				performance.measure(name, { start: this.#start, duration: elapsedMs, detail: result });
			} catch {
				// User Timing may be disabled independently of the application.
			}
		}
		return result;
	}
}

function version(): string {
	try {
		const build = readWebBuildMetadata();
		return `${build.productVersion} (${build.gitSha.slice(0, 9)})`;
	} catch {
		return "版本待核";
	}
}

export function readFailure(error: unknown) {
	if (error instanceof Error && error.name === "ApiTimeoutError") return "读取超时，请重试。";
	if (!(error instanceof ApiError)) return "读取失败，请检查连接后重试。";
	const code = error.errorCode && /^[A-Z][A-Z0-9_]{1,63}$/u.test(error.errorCode) ? ` · ${error.errorCode}` : "";
	return `读取失败（HTTP ${error.status}${code}）`;
}

/** Allow-list copyable fields. Never format exception text, URLs, form values or response bodies. */
export function diagnosticText(operation: Operation, error: unknown, code?: string) {
	const apiError = error instanceof ApiError ? error : null;
	const requestId = diagnosticRequestId(error);
	const traceId = validCorrelationId(apiError?.traceId);
	const rawCode = code ?? apiError?.errorCode;
	const safeCode = rawCode && /^[A-Z][A-Z0-9_]{1,63}$/u.test(rawCode) ? rawCode : "UNKNOWN";
	return [
		operationLabels[operation],
		version(),
		new Date().toISOString(),
		apiError ? `HTTP ${apiError.status}` : null,
		safeCode,
		requestId ? `request_id ${requestId}` : null,
		traceId ? `trace_id ${traceId}` : null,
	]
		.filter(Boolean)
		.join(" · ");
}
