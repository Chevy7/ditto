import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { server } from "@/test/setup-msw";
import { TradeReplayDrawer } from "./review-trade-replay-drawer";

vi.mock("@/components/chart", () => ({
	ChartCockpit: ({
		ariaLabel,
		markers = [],
		series = [],
		initialFocusTime,
		offsetBracket,
	}: {
		readonly markers?: readonly { readonly kind: string }[];
		readonly ariaLabel?: string;
		readonly series?: readonly { readonly bars?: readonly { readonly time: number | string }[] }[];
		readonly initialFocusTime?: number | string | null;
		readonly offsetBracket?: { readonly label?: string; readonly kind?: string } | null;
	}) => {
		const count = series[0]?.bars?.length ?? 0;
		return (
			<section
				data-testid="mock-replay-chart"
				aria-label={ariaLabel}
				data-bar-count={count}
				data-markers={markers.map((m) => m.kind).join(",")}
				data-focus-time={initialFocusTime != null ? String(initialFocusTime) : ""}
				data-bracket-label={offsetBracket?.label ?? ""}
				data-bracket-kind={offsetBracket?.kind ?? ""}
			>
				bars={count}
			</section>
		);
	},
}));

function createWrapper() {
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	return ({ children }: { children: ReactNode }) => (
		<QueryClientProvider client={client}>{children}</QueryClientProvider>
	);
}

afterEach(() => {
	server.resetHandlers();
});

const SAMPLE_TRADE = {
	trade_id: "trd-replay-1",
	instrument_id: 1,
	ticker: "600519.SH",
	name: "贵州茅台",
	entry_date: "2026-10-14",
	exit_date: "2026-10-16",
	entry_price: 1510,
	exit_price: 1540,
	quantity: 100,
	net_pnl: 2954.7,
	return_rate: 0.0195,
	mae_rate: -0.008,
	mae_price: 1498,
	mae_r: -0.4,
	mfe_rate: 0.025,
	mfe_price: 1548,
	mfe_r: 1.25,
	planned_stop: 1480,
	planned_target: 1580,
	risk_1r: 3000,
	realized_r: 0.98,
	signal_id: "sig-1",
	mtm_valuation_complete: true,
	attachment_refs: [],
	is_closed: true,
	tags: ["ICT_FVG"],
	note: "",
};

describe("TradeReplayDrawer intraday minute drill-down", () => {
	it("separates an open valuation from a traded exit and keeps fill precision", () => {
		render(
			<TradeReplayDrawer
				trade={{ ...SAMPLE_TRADE, is_closed: false, exit_date: null, entry_price: 1.237, exit_price: 1.401 }}
				overlayBundle={null}
				onClose={vi.fn()}
			/>,
			{ wrapper: createWrapper() },
		);
		const header = screen.getByTestId("review-replay-header-metrics");
		expect(header).toHaveTextContent("1.237");
		expect(header).toHaveTextContent("持仓未平");
		expect(header).toHaveTextContent("1.401");
		expect(header).not.toHaveTextContent("离场");
	});
	it.each(["sell", "buy", "round", "window"] as const)(
		"anchors %s replay markers and recovers unavailable intraday bars",
		async (side) => {
			const onClose = vi.fn();
			let failBars = false;
			server.use(
				http.get("/api/v1/instruments/:id/intraday/bars", () => {
					if (failBars) {
						return HttpResponse.json({ detail: "intraday source offline" }, { status: 503 });
					}
					return HttpResponse.json({
						data: {
							instrument_id: 1,
							ticker: "600519.SH",
							name: "贵州茅台",
							period: "5m",
							adjustment: "none",
							as_of_date: "2026-10-14",
							freshness_semantics: "intraday_cached_non_pit",
							source: "eltdx",
							fallback_to_daily: false,
							cache_hit: true,
							is_partial_depth: false,
							fetched_at: "2026-10-14T15:00:00+08:00",
							bars: [
								...(side === "window"
									? [
											{
												trade_date: "2026-10-13",
												bar_end: "2026-10-13T10:15:00+08:00",
												open: 800,
												high: 900,
												low: 750,
												close: 850,
												volume: 1000,
												amount: 850000,
												is_complete: true,
											},
										]
									: []),
								{
									trade_date: "2026-10-14",
									bar_end: "2026-10-14T10:15:00+08:00",
									open: 1508,
									high: 1512,
									low: 1506,
									close: 1510,
									volume: 10_000,
									amount: 15_100_000,
									is_complete: true,
								},
								{
									trade_date: "2026-10-14",
									bar_end: "2026-10-14T10:20:00+08:00",
									open: 1510,
									high: 1516,
									low: 1509,
									close: 1515,
									volume: 12_000,
									amount: 18_180_000,
									is_complete: true,
								},
							],
							vwap_bands: [],
							session_reference_levels: [],
							structure_events: { fvgs: [], sweeps: [], wyckoff_events: [] },
						},
					});
				}),
			);

			render(
				<TradeReplayDrawer
					trade={
						side === "round" || side === "window"
							? SAMPLE_TRADE
							: {
									trade_id: SAMPLE_TRADE.trade_id,
									instrument_id: 1,
									name: "贵州茅台",
									ticker: "600519.SH",
									side,
									trade_date: "2026-10-14",
									fill_price: 1510,
									quantity: 100,
								}
					}
					overlayBundle={null}
					initialPeriod="5m"
					executedAt="10:15:20"
					referencePrice={side === "window" ? null : 1500}
					onClose={onClose}
				/>,
				{ wrapper: createWrapper() },
			);

			expect(screen.getByTestId("review-replay-period-5m")).toHaveAttribute("aria-pressed", "true");
			await waitFor(() =>
				expect(screen.getByTestId("mock-replay-chart")).toHaveAttribute(
					"data-bar-count",
					side === "window" ? "3" : "2",
				),
			);
			expect(screen.getByTestId("mock-replay-chart")).toHaveAttribute(
				"data-focus-time",
				String(Math.floor(Date.parse("2026-10-14T10:20:00+08:00") / 1000)),
			);
			expect(screen.getByTestId("mock-replay-chart")).toHaveAttribute(
				"data-bracket-kind",
				side === "window" ? "" : "fill",
			);
			expect(screen.getByTestId("mock-replay-chart")).toHaveAttribute(
				"data-bracket-label",
				side === "window" ? "" : "成交偏离 +0.67%",
			);

			const markers = screen.getByTestId("mock-replay-chart").getAttribute("data-markers");
			expect(markers).toContain(side === "sell" ? "sell" : "buy");
			if (side !== "round" && side !== "window") {
				expect(markers).not.toContain(side === "sell" ? "buy" : "sell");
				expect(screen.getByTestId("review-replay-header-metrics")).not.toHaveTextContent(/持仓中|未记录理由/u);
			}
			// Toggle intraday checkboxes and switch to daily
			fireEvent.click(screen.getByLabelText("VWAP"));
			fireEvent.click(screen.getByLabelText("VPOC"));
			fireEvent.click(screen.getByTestId("review-replay-period-daily"));
			expect(screen.getByTestId("review-replay-period-daily")).toHaveAttribute("aria-pressed", "true");

			// Trigger intraday failure -> fallback banner -> retry recovery
			failBars = true;
			fireEvent.click(screen.getByTestId("review-replay-period-15m"));
			expect(await screen.findByTestId("review-replay-intraday-fallback")).not.toHaveTextContent(/已自动回退/u);
			expect(screen.queryByTestId("mock-replay-chart")).not.toBeInTheDocument();
			failBars = false;
			fireEvent.click(screen.getByRole("button", { name: "恢复分钟源" }));
			await waitFor(() =>
				expect(screen.getByTestId("mock-replay-chart")).toHaveAttribute(
					"data-bar-count",
					side === "window" ? "3" : "2",
				),
			);

			fireEvent.click(screen.getByRole("button", { name: /关闭/ }));
			expect(onClose).toHaveBeenCalledTimes(1);
		},
	);
});
