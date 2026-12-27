import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useQueryClockStore } from "@/entities/query-clock";
import { instrumentsHandlers } from "@/mocks/handlers/instruments";
import { server } from "@/test/setup-msw";
import { InstrumentHubPage } from "./instrument-hub-page";

// Mock TanStack Router's useParams & Link (used by InstrumentHubPage & InstrumentMetaStrip)
vi.mock("@tanstack/react-router", async () => {
	const actual = await vi.importActual<typeof import("@tanstack/react-router")>("@tanstack/react-router");
	return {
		...actual,
		Link: ({ to, children, ...rest }: { to: string; children?: ReactNode; [k: string]: unknown }) => (
			<a href={to} {...rest}>
				{children}
			</a>
		),
		useParams: () => ({ id: "1000001" }),
	};
});

// Stub heavy lightweight-charts canvas in happy-dom unit tests
vi.mock("./instrument-chart-view", () => ({
	InstrumentChartView: ({ id }: { id: string }) => <div data-testid="chart-stub">chart-{id}</div>,
}));

function createQueryClient(): QueryClient {
	return new QueryClient({
		defaultOptions: {
			queries: { retry: false, refetchOnWindowFocus: false },
		},
	});
}

function createWrapper() {
	const queryClient = createQueryClient();
	return function Wrapper({ children }: { children: ReactNode }) {
		return <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>;
	};
}

// ── InstrumentHubPage information hierarchy ──

describe("InstrumentHubPage info-level annotations", () => {
	beforeEach(() => {
		useQueryClockStore.getState().setLiveBoundary("2026-03-10", "POST_CLOSE");
		server.use(...instrumentsHandlers);
	});

	it("annotates 3 L1 information units on default naked K-line chart tab", async () => {
		render(<InstrumentHubPage />, { wrapper: createWrapper() });

		// Wait for instrument name to load (meta strip)
		await screen.findByText("贵州茅台");

		const l1Units = document.querySelectorAll("[data-info-level='l1']");
		const l1UnitNames = Array.from(l1Units).map((el) => el.getAttribute("data-info-unit"));

		expect(l1UnitNames).toContain("instrument-meta");
		expect(l1UnitNames).toContain("instrument-tabs");
		expect(l1UnitNames).toContain("instrument-chart");
		expect(l1Units).toHaveLength(3);
	});

	it("annotates PIT fundamentals L1, structured events L2, and identity archive L3", async () => {
		render(<InstrumentHubPage search={{ tab: "fundamentals" }} />, { wrapper: createWrapper() });

		await screen.findAllByText("1000001");

		const l1UnitNames = Array.from(document.querySelectorAll("[data-info-level='l1']")).map((el) =>
			el.getAttribute("data-info-unit"),
		);
		expect(l1UnitNames).toContain("instrument-fundamentals");
		expect(l1UnitNames).toContain("instrument-fundamentals-ttm");

		const l2UnitNames = Array.from(document.querySelectorAll("[data-info-level='l2']")).map((el) =>
			el.getAttribute("data-info-unit"),
		);
		expect(l2UnitNames).toContain("instrument-structured-events");

		const l3UnitNames = Array.from(document.querySelectorAll("[data-info-level='l3']")).map((el) =>
			el.getAttribute("data-info-unit"),
		);
		expect(l3UnitNames).toContain("instrument-profile");
	});
});
