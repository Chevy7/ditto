import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { createElement, type ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ExecutionAlphaWaterfall, MonthlyPnlCalendarHeatmap } from "@/components/data";
import { useQueryClockStore } from "@/entities/query-clock";
import { instrumentsHandlers } from "@/mocks/handlers/instruments";
import { server } from "@/test/setup-msw";
import { InstrumentChartView } from "./instrument-chart-view";
import { InstrumentMetaStrip } from "./instrument-meta-strip";

let lastCockpitHeight: number | undefined;

vi.mock("@/components/chart", () => ({
	ChartCockpit: (props: unknown) => {
		lastCockpitHeight = (props as { height?: number }).height;
		return createElement("div", {
			"data-testid": "a2c-cockpit-stub",
			"data-height": String(lastCockpitHeight ?? ""),
		});
	},
}));

function createWrapper() {
	const qc = new QueryClient({
		defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false } },
	});
	return ({ children }: { readonly children: ReactNode }) => (
		<QueryClientProvider client={qc}>{children}</QueryClientProvider>
	);
}

describe("Stage A2C V15 Page Redesign & Data Viz Craft Checks", () => {
	beforeEach(() => {
		useQueryClockStore.getState().setLiveBoundary("2026-12-25", "POST_CLOSE");
		lastCockpitHeight = undefined;
		server.use(...instrumentsHandlers);
	});

	it("renders InstrumentMetaStrip with live/close price and zero raw internal ID, and lifts ChartCockpit to >=560px with watchlist quick-switcher", async () => {
		server.use(
			http.get("*/api/v1/markets/watchlist/items", () =>
				HttpResponse.json({
					data: {
						items: [
							{
								instrument_id: 1000001,
								ticker: "600519.SH",
								name: "贵州茅台",
								asset_class: "stock",
								sort_order: 0,
								thesis: "",
								invalidation_condition: "",
								planned_entry: null,
								planned_stop: null,
								planned_target: null,
								created_at: "2026-10-15T00:00:00Z",
								updated_at: "2026-10-15T00:00:00Z",
							},
							{
								instrument_id: 1000002,
								ticker: "300750.SZ",
								name: "宁德时代",
								asset_class: "stock",
								sort_order: 1,
								thesis: "",
								invalidation_condition: "",
								planned_entry: null,
								planned_stop: null,
								planned_target: null,
								created_at: "2026-10-15T00:00:00Z",
								updated_at: "2026-10-15T00:00:00Z",
							},
						],
					},
				}),
			),
		);

		render(
			<>
				<InstrumentMetaStrip id="1000001" />
				<InstrumentChartView id="1000001" />
			</>,
			{ wrapper: createWrapper() },
		);

		expect(await screen.findByText("贵州茅台")).toBeInTheDocument();
		expect(screen.queryByText("内部 ID")).toBeNull();
		expect(await screen.findByTestId("a2c-cockpit-stub")).toHaveAttribute("data-height", "560");
		expect(lastCockpitHeight).toBeGreaterThanOrEqual(560);
		expect(await screen.findByTestId("instrument-watchlist-quick-switcher")).toHaveTextContent("宁德时代");
	});

	it("renders MonthlyPnlCalendarHeatmap as 6-column Mon-Fri + Weekly Subtotal with 7-step --hm-* intensity buckets", () => {
		render(
			<MonthlyPnlCalendarHeatmap
				year={2026}
				month={12}
				days={[
					{
						tradeDate: "2026-12-03",
						realizedPnl: 12000,
						totalPnl: 12000,
						fillCount: 2,
						structureTagCount: 1,
						disciplineViolationCount: 0,
						planCount: 1,
						hasReviewNote: false,
						tags: [],
					},
					{
						tradeDate: "2026-12-04",
						realizedPnl: -4000,
						totalPnl: -4000,
						fillCount: 1,
						structureTagCount: 0,
						disciplineViolationCount: 0,
						planCount: 0,
						hasReviewNote: false,
						tags: [],
					},
				]}
			/>,
		);

		expect(screen.getByText("周小计")).toBeInTheDocument();
		expect(screen.queryByText("周六")).toBeNull();
		expect(screen.queryByText("周日")).toBeNull();
		expect(screen.getByTestId("monthly-pnl-calendar-day-2026-12-03")).toHaveAttribute("data-hm-step", "p3");
		expect(screen.getByTestId("monthly-pnl-calendar-day-2026-12-04")).toHaveAttribute("data-hm-step", "n1");
		expect(screen.getByTestId("monthly-pnl-calendar-week-1")).toHaveTextContent("+8,000");
	});

	it("places negative delta labels below bars in ExecutionAlphaWaterfall to prevent label collisions", () => {
		render(
			<ExecutionAlphaWaterfall
				modelReturn={0.05}
				paperReturn={0.04}
				manualReturn={0.046}
				identityError={0}
				legs={[
					{
						legId: "friction",
						label: "执行摩擦",
						deltaReturn: -0.01,
						linkedTradeIds: [],
						linkedVetoIds: [],
						detailNote: "费率滑点",
					},
					{
						legId: "timing",
						label: "择时价差",
						deltaReturn: 0.006,
						linkedTradeIds: [],
						linkedVetoIds: [],
						detailNote: "回踩低吸",
					},
				]}
			/>,
		);

		const frictionGroup = screen.getByTestId("execution-alpha-waterfall-svg-friction");
		const frictionRect = frictionGroup.querySelector("rect");
		const frictionTexts = frictionGroup.querySelectorAll("text");
		const rectY = Number(frictionRect?.getAttribute("y") ?? "0");
		const rectH = Number(frictionRect?.getAttribute("height") ?? "0");
		const valueLabelY = Number(frictionTexts[0]?.getAttribute("y") ?? "0");
		// Negative bar value label is strictly below the bar bottom, never colliding above rectY
		expect(valueLabelY).toBeGreaterThanOrEqual(rectY + rectH);
	});
});
