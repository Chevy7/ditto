// @vitest-environment node
import { describe, expect, it, vi } from "vitest";
import { pollAsyncTask } from "./long-task";

describe("pollAsyncTask", () => {
	it("polls until terminal state and reports each progress snapshot", async () => {
		const stages = [
			{ status: "running", progress: 10 },
			{ status: "running", progress: 65 },
			{ status: "completed", progress: 100 },
		];
		let idx = 0;
		const seen: number[] = [];
		const final = await pollAsyncTask({
			fetchStatus: async () => stages[idx++]!,
			isTerminal: (s) => s.status === "completed",
			onProgress: (s) => seen.push(s.progress),
			intervalMs: 0,
		});
		expect(final).toEqual({ status: "completed", progress: 100 });
		expect(seen).toEqual([10, 65, 100]);
	});

	it("invokes onCancel and rejects immediately when signal is pre-aborted", async () => {
		const controller = new AbortController();
		controller.abort(new DOMException("stopped", "AbortError"));
		const onCancel = vi.fn();
		const fetchStatus = vi.fn();
		await expect(
			pollAsyncTask({
				fetchStatus,
				isTerminal: () => false,
				onCancel,
				signal: controller.signal,
				intervalMs: 50,
			}),
		).rejects.toMatchObject({ name: "AbortError" });
		expect(fetchStatus).not.toHaveBeenCalled();
		expect(onCancel).toHaveBeenCalledTimes(1);
	});

	it("aborts during sleep between polls and triggers onCancel", async () => {
		const controller = new AbortController();
		const onCancel = vi.fn();
		const promise = pollAsyncTask({
			fetchStatus: async () => {
				setTimeout(() => controller.abort(new DOMException("user cancelled", "AbortError")), 5);
				return { status: "running", progress: 25 };
			},
			isTerminal: (s) => s.status === "completed",
			onCancel,
			signal: controller.signal,
			intervalMs: 500,
		});
		await expect(promise).rejects.toMatchObject({ name: "AbortError" });
		expect(onCancel).toHaveBeenCalledTimes(1);
	});

	it("rejects when maxAttempts is exceeded", async () => {
		await expect(
			pollAsyncTask({
				fetchStatus: async () => ({ status: "running" }),
				isTerminal: () => false,
				intervalMs: 0,
				maxAttempts: 2,
			}),
		).rejects.toThrow(/within 2 polls/u);
	});

	it("handles abort without custom reason or onCancel, and handles non-zero poll sleep completion", async () => {
		const controller = new AbortController();
		controller.abort();
		await expect(
			pollAsyncTask({
				fetchStatus: async () => ({ status: "running" }),
				isTerminal: () => false,
				signal: controller.signal,
			}),
		).rejects.toBeDefined();

		// Non-zero sleep completes normally and reaches terminal state on second poll
		let count = 0;
		const res = await pollAsyncTask({
			fetchStatus: async () => ({ done: ++count >= 2 }),
			isTerminal: (s) => s.done,
			intervalMs: 5,
		});
		expect(res.done).toBe(true);
		expect(count).toBe(2);

		// Rejecting onCancel callback is swallowed gracefully
		const c2 = new AbortController();
		const p = pollAsyncTask({
			fetchStatus: async () => {
				c2.abort();
				return { done: false };
			},
			isTerminal: (s) => s.done,
			onCancel: async () => {
				throw new Error("cancel endpoint failed");
			},
			signal: c2.signal,
			intervalMs: 5,
		});
		await expect(p).rejects.toBeDefined();
	});

	it("rejects with AbortError and skips onProgress when aborted while fetchStatus settles with a terminal state", async () => {
		const controller = new AbortController();
		const onProgress = vi.fn();
		const onCancel = vi.fn();
		await expect(
			pollAsyncTask({
				fetchStatus: async () => {
					controller.abort(new DOMException("aborted mid-flight", "AbortError"));
					return { status: "completed" };
				},
				isTerminal: (s) => s.status === "completed",
				onProgress,
				onCancel,
				signal: controller.signal,
				intervalMs: 0,
			}),
		).rejects.toMatchObject({ name: "AbortError" });
		expect(onCancel).toHaveBeenCalledTimes(1);
		expect(onProgress).not.toHaveBeenCalled();
	});
});
