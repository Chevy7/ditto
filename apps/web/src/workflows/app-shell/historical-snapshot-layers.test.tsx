import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { InstrumentChartView } from "@/features/instruments/components/instrument-chart-view";
import { MarketsCalendarPage, WatchlistPage } from "@/features/markets";
import { RiskPage } from "@/features/portfolio";
import { ScreenerV2Page } from "@/features/selection";
import { useQueryClockStore } from "@/features/shell";
import { server } from "@/mocks/server";

vi.mock("@tanstack/react-router", async () => {
	const actual = await vi.importActual<typeof import("@tanstack/react-router")>("@tanstack/react-router");
	return {
		...actual,
		useNavigate: () => vi.fn(),
		useRouter: () => ({ routesById: {} }),
		useLocation: () => ({ pathname: "/" }),
		useMatches: () => [],
		Link: ({ children, to, ...props }: { children?: ReactNode; to: string; [key: string]: unknown }) => (
			<a href={to} {...props}>
				{children}
			</a>
		),
	};
});

vi.mock("@/components/chart", () => ({
	ChartCockpit: () => <div data-testid="mock-chart-cockpit" />,
}));

function renderWithQuery(ui: ReactNode) {
	const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
	return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

describe("Spec A6: Historical Snapshot 3-Layer Rules (PrivateResearchNotesPanel & HistoricalIndependentBanner)", () => {
	beforeEach(() => {
		useQueryClockStore.getState().reset();
		useQueryClockStore.getState().setLiveBoundary("2026-10-15", "POST_CLOSE");
		useQueryClockStore.getState().enterHistorical("2026-09-18", "POST_CLOSE");
	});

	afterEach(() => {
		server.resetHandlers();
		useQueryClockStore.getState().reset();
	});

	it("mounts PrivateResearchNotesPanel on Screener in historical snapshot mode", () => {
		renderWithQuery(<ScreenerV2Page />);
		expect(screen.getByTestId("private-notes-panel")).toBeInTheDocument();
		expect(screen.getByTestId("private-notes-snapshot-badge")).toHaveTextContent("2026-09-18");
	});

	it("mounts PrivateResearchNotesPanel on InstrumentChartView in historical snapshot mode", () => {
		renderWithQuery(<InstrumentChartView id="100001" />);
		expect(screen.getByTestId("private-notes-panel")).toBeInTheDocument();
		expect(screen.getByTestId("private-notes-snapshot-badge")).toHaveTextContent("2026-09-18");
	});

	it("mounts HistoricalIndependentBanner on Risk page in historical mode", () => {
		renderWithQuery(<RiskPage />);
		expect(screen.getByTestId("historical-independent-banner")).toHaveTextContent("独立时段 · 账本与计划只读");
	});

	it("mounts HistoricalIndependentBanner on Watchlist page in historical mode", () => {
		renderWithQuery(
			<WatchlistPage
				resolveEntry={async () => ({
					instrument_id: 100001,
					exchange: "SSE",
					ticker: "600519.SH",
					name: "贵州茅台",
					asset_class: "stock",
					is_active: true,
				})}
				searchCatalog={async () => ({ items: [], total: 0 })}
				observationQuery={{
					data: { stock: "2026-09-18", etf: "2026-09-18", commonDate: "2026-09-18" },
					isLoading: false,
					isError: false,
					refetch: vi.fn(),
				}}
			/>,
		);
		expect(screen.getByTestId("historical-independent-banner")).toHaveTextContent("独立时段 · 账本与计划只读");
	});

	it("mounts HistoricalIndependentBanner on Calendar page in historical mode", () => {
		renderWithQuery(<MarketsCalendarPage initialMonth="2026-09" />);
		expect(screen.getByTestId("historical-independent-banner")).toHaveTextContent("独立时段 · 账本与计划只读");
		expect(screen.getByTestId("calendar-historical-notice")).toHaveTextContent("独立时段 · 账本与计划只读");
	});
});
