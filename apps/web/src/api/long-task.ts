/**
 * Cancellable async task polling utility for long-running backend jobs
 * (e.g., Track 2 realistic backtests that report monotonic stage progress).
 */

export interface PollAsyncTaskOptions<T> {
	readonly fetchStatus: (signal: AbortSignal) => Promise<T>;
	readonly isTerminal: (state: T) => boolean;
	readonly onProgress?: (state: T) => void;
	readonly onCancel?: () => Promise<void> | void;
	readonly signal?: AbortSignal;
	readonly intervalMs?: number;
	readonly maxAttempts?: number;
}

function abortError(signal: AbortSignal): unknown {
	return signal.reason ?? new DOMException("Task cancelled", "AbortError");
}

function sleepAbortable(ms: number, signal: AbortSignal): Promise<void> {
	if (signal.aborted) return Promise.reject(abortError(signal));
	if (ms <= 0) return Promise.resolve();
	return new Promise<void>((resolve, reject) => {
		const onAbort = () => {
			clearTimeout(timer);
			reject(abortError(signal));
		};
		const timer = setTimeout(() => {
			signal.removeEventListener("abort", onAbort);
			resolve();
		}, ms);
		signal.addEventListener("abort", onAbort, { once: true });
	});
}

export async function pollAsyncTask<T>(options: PollAsyncTaskOptions<T>): Promise<T> {
	const { fetchStatus, isTerminal, onProgress, onCancel, signal, intervalMs = 500, maxAttempts = 600 } = options;
	const internal = new AbortController();
	let cancelNotified = false;
	const triggerCancel = () => {
		if (cancelNotified) return;
		cancelNotified = true;
		if (onCancel) {
			void Promise.resolve(onCancel()).catch(() => undefined);
		}
	};
	const forwardAbort = () => {
		internal.abort(signal ? abortError(signal) : new DOMException("Task cancelled", "AbortError"));
		triggerCancel();
	};
	if (signal) {
		if (signal.aborted) {
			forwardAbort();
			throw abortError(signal);
		}
		signal.addEventListener("abort", forwardAbort, { once: true });
	}
	try {
		for (let attempt = 0; attempt < maxAttempts; attempt += 1) {
			if (internal.signal.aborted) {
				throw abortError(internal.signal);
			}
			const state = await fetchStatus(internal.signal);
			if (internal.signal.aborted || signal?.aborted) {
				throw abortError(signal ?? internal.signal);
			}
			onProgress?.(state);
			if (isTerminal(state)) {
				return state;
			}
			await sleepAbortable(intervalMs, internal.signal);
		}
		throw new Error(`Async task did not reach terminal state within ${maxAttempts} polls`);
	} finally {
		signal?.removeEventListener("abort", forwardAbort);
	}
}
