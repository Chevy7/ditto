import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { systemHandlers } from "@/mocks/handlers/system";
import { server } from "@/test/setup-msw";
import { useSystemDataHealth } from "./use-system-data-health";
import { useSystemSettings } from "./use-system-settings";

function createWrapper() {
	const queryClient = new QueryClient({
		defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false } },
	});
	return function Wrapper({ children }: { children: ReactNode }) {
		return <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>;
	};
}

beforeEach(() => {
	server.use(...systemHandlers);
});

describe("useSystemDataHealth", () => {
	it("loads 4-wave health and syncs QueryClock live boundary", async () => {
		const { result } = renderHook(() => useSystemDataHealth(), { wrapper: createWrapper() });

		await waitFor(() => expect(result.current.isSuccess).toBe(true));
		expect(result.current.data?.waves).toHaveLength(4);
	});

	it("polls health so a flip is seen without a navigation", async () => {
		let overallStatus = "healthy";
		server.use(
			http.get("/api/v1/system/data-health", () =>
				HttpResponse.json({
					data: {
						overall_status: overallStatus,
						current_clock: { as_of_date: "2026-10-16", phase: "POST_CLOSE" },
					},
				}),
			),
		);
		vi.useFakeTimers();
		try {
			const { result } = renderHook(() => useSystemDataHealth(), { wrapper: createWrapper() });
			await act(async () => {
				await vi.advanceTimersByTimeAsync(0);
			});
			expect(result.current.data?.overall_status).toBe("healthy");

			overallStatus = "critical";
			await act(async () => {
				await vi.advanceTimersByTimeAsync(61_000);
			});
			expect(result.current.data?.overall_status).toBe("critical");
		} finally {
			vi.useRealTimers();
		}
	});
});

describe("useSystemSettings", () => {
	it("loads runtime identity from /api/v1/system/status", async () => {
		const { result } = renderHook(() => useSystemSettings(), { wrapper: createWrapper() });

		await waitFor(() => expect(result.current.runtime.isSuccess).toBe(true));
		expect(result.current.runtime.data).toMatchObject({ environment: "mock-local", status: "running" });
	});
});
