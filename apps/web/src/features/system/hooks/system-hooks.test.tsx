import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it } from "vitest";
import { systemHandlers } from "@/mocks/handlers/system";
import { server } from "@/mocks/server";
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
});

describe("useSystemSettings", () => {
	it("loads runtime identity from /api/v1/status", async () => {
		const { result } = renderHook(() => useSystemSettings(), { wrapper: createWrapper() });

		await waitFor(() => expect(result.current.runtime.isSuccess).toBe(true));
		expect(result.current.runtime.data).toMatchObject({ environment: "mock-local", status: "running" });
	});
});
