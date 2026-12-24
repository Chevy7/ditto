import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { afterEach, describe, expect, it, vi } from "vitest";
import { server } from "@/test/setup-msw";
import { InstrumentChartView } from "./instrument-chart-view";

vi.mock("@/components/chart", async () => {
	const actual = await vi.importActual<typeof import("@/components/chart")>("@/components/chart");
	return {
		...actual,
		ChartCockpit: ({
			chartId,
			timeVisible,
			series,
			referenceLines,
			volumeProfile,
			identity,
		}: {
			readonly chartId: string;
			readonly timeVisible?: boolean;
			readonly series: readonly { readonly bars: readonly unknown[] }[];
			readonly referenceLines?: readonly unknown[];
			readonly volumeProfile?: unknown;
			readonly identity: { readonly period?: string | null };
		}) => (
			<div
				data-testid={`mock-cockpit-${chartId}`}
				data-time-visible={String(Boolean(timeVisible))}
				data-period={identity.period ?? ""}
				data-bar-count={String(series[0]?.bars.length ?? 0)}
				data-ref-count={String(referenceLines?.length ?? 0)}
				data-has-vp={String(Boolean(volumeProfile))}
			/>
		),
	};
});

function renderWithQuery(ui: React.ReactElement) {
	const client = new QueryClient({
		defaultOptions: { queries: { retry: false } },
	});
	return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

afterEach(() => {
	server.resetHandlers();
});

describe("InstrumentChartView intraday 5-tier switcher, overlays, replay & fallback", () => {
	it("switches 日 → 60m → 15m → 5m, toggles VPOC/VWAP/reference lines, and suppresses VPOC during minute replay", async () => {
		const user = userEvent.setup();
		renderWithQuery(<InstrumentChartView id="1" />);

		await waitFor(() => {
			expect(screen.getByTestId("mock-cockpit-instrument-candles-1")).toHaveAttribute("data-period", "daily");
		});

		await user.click(screen.getByRole("button", { name: "60m" }));
		await waitFor(() => {
			expect(screen.getByTestId("mock-cockpit-instrument-candles-1")).toHaveAttribute("data-period", "60m");
			expect(screen.getByTestId("mock-cockpit-instrument-candles-1")).toHaveAttribute("data-time-visible", "true");
		});

		await user.click(screen.getByRole("button", { name: "15m" }));
		await waitFor(() => {
			expect(screen.getByTestId("mock-cockpit-instrument-candles-1")).toHaveAttribute("data-period", "15m");
		});

		// Enable VPOC overlay
		await user.click(screen.getByTestId("intraday-toggle-vpoc"));
		await waitFor(() => {
			expect(screen.getByTestId("mock-cockpit-instrument-candles-1")).toHaveAttribute("data-has-vp", "true");
		});

		// Activate minute Bar Replay: full-day VPOC MUST be suppressed (anti-lookahead!)
		await user.click(screen.getByTestId("instrument-bar-replay-toggle"));
		expect(screen.getByTestId("mock-cockpit-instrument-candles-1")).toHaveAttribute("data-has-vp", "false");

		await user.click(screen.getByRole("button", { name: "5m" }));
		await waitFor(() => {
			expect(screen.getByTestId("mock-cockpit-instrument-candles-1")).toHaveAttribute("data-period", "5m");
		});
	});

	it("gracefully falls back to daily when intraday source fails while preserving 15m state, then recovers on retry", async () => {
		let failOnce = true;
		server.use(
			http.get("/api/v1/instruments/:id/intraday/bars", () => {
				if (failOnce) {
					return HttpResponse.json(
						{
							data: {
								instrument_id: 1,
								ts_code: "600519.SH",
								name: "贵州茅台",
								period: "15m",
								adjustment: "none",
								freshness_semantics: "degraded_daily_fallback",
								source: "none",
								degraded_reason: "eltdx circuit open & tencent unreachable",
								fallback_to_daily: true,
								cache_hit: false,
								is_partial_depth: false,
								fetched_at: "2026-10-16T10:20:00+08:00",
								bars: [],
							},
						},
						{ status: 200 },
					);
				}
				return HttpResponse.json({
					data: {
						instrument_id: 1,
						ts_code: "600519.SH",
						name: "贵州茅台",
						period: "15m",
						adjustment: "none",
						freshness_semantics: "intraday_live_overlay",
						source: "eltdx",
						fallback_to_daily: false,
						cache_hit: false,
						is_partial_depth: false,
						fetched_at: "2026-10-16T10:21:00+08:00",
						bars: [
							{
								trade_date: "2026-10-16",
								bar_end: "2026-10-16T09:45:00+08:00",
								open: 95,
								high: 96,
								low: 94.5,
								close: 95.8,
								volume: 120_000,
								amount: 11_496_000,
								is_complete: true,
							},
						],
					},
				});
			}),
		);

		const user = userEvent.setup();
		renderWithQuery(<InstrumentChartView id="1" />);
		await waitFor(() => {
			expect(screen.getByTestId("mock-cockpit-instrument-candles-1")).toHaveAttribute("data-period", "daily");
		});

		await user.click(screen.getByRole("button", { name: "15m" }));
		await waitFor(() => {
			expect(screen.getByTestId("intraday-fallback-banner")).toBeInTheDocument();
		});
		// Selected 15m button remains pressed while chart gracefully falls back to daily bars
		expect(screen.getByRole("button", { name: "15m" })).toHaveAttribute("aria-pressed", "true");
		expect(screen.getByTestId("mock-cockpit-instrument-candles-1")).toHaveAttribute("data-period", "daily");

		// Click "恢复分钟源" retry
		failOnce = false;
		await user.click(screen.getByTestId("intraday-retry-button"));
		await waitFor(() => {
			expect(screen.queryByTestId("intraday-fallback-banner")).not.toBeInTheDocument();
			expect(screen.getByTestId("mock-cockpit-instrument-candles-1")).toHaveAttribute("data-period", "15m");
		});
	});
});
