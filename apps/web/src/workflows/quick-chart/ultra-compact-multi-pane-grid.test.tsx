import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useUIPreferences } from "@/features/shell";
import { SystemSettingsPage } from "@/features/system/components/settings-page";
import { server } from "@/test/setup-msw";
import { LinkedQuickChartWorkflow } from "./linked-quick-chart-workflow";

vi.mock("@tanstack/react-router", () => ({
	useNavigate: () => vi.fn(),
}));

vi.mock("@/components/chart", () => ({
	ChartCockpit: ({
		chartId,
		rangeId,
		ariaLabel,
		pricePrecision,
	}: {
		pricePrecision?: { precision: number };
		chartId: string;
		rangeId?: string;
		ariaLabel?: string;
	}) => (
		<section
			data-testid={`mock-cockpit-${chartId}`}
			data-price-digits={pricePrecision?.precision}
			data-range-id={rangeId ?? ""}
			aria-label={ariaLabel}
		>
			MockChart:{chartId}
		</section>
	),
}));

function createWrapper() {
	const client = new QueryClient({
		defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
	});
	return function Wrapper({ children }: { readonly children: ReactNode }) {
		return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
	};
}

describe("Stage A3C Ultra-Compact 28px Density & 2x2 Linked Multi-Pane Chart Grid", () => {
	beforeEach(() => {
		window.localStorage.clear();
		useUIPreferences.setState({
			theme: "mist",
			density: "standard",
			marketRegion: "cn",
			defaultHomeAccount: "",
			sidebarCollapsed: false,
		});
		document.documentElement.removeAttribute("data-density");
	});

	it("supports ultra-compact 28px density preset in SystemSettingsPage with bounded 4K reading container", async () => {
		const user = userEvent.setup();
		render(<SystemSettingsPage availableAccounts={[]} />, { wrapper: createWrapper() });

		const ultraBtn = screen.getByTestId("settings-density-ultra-compact");
		expect(ultraBtn).toHaveTextContent("极密 (28px)");
		await user.click(ultraBtn);

		expect(useUIPreferences.getState().density).toBe("ultra-compact");
		expect(document.documentElement).toHaveAttribute("data-density", "ultra-compact");
		expect(document.querySelector('[data-reading-container="settings"]')).toHaveClass("max-w-6xl");
	});

	it("switches LinkedQuickChartWorkflow into 2x2 linked quad grid with Group A/B sync and peer symbol comparison", async () => {
		const user = userEvent.setup();
		server.use(
			http.get("/api/v1/instruments/:id/chart", () =>
				HttpResponse.json({
					data: {
						instrument_id: 101,
						adjustment: "none",
						period: "daily",
						as_of: "2026-10-15T15:00:00+08:00",
						sources: ["ditto-lake"],
						source_snapshot_ids: ["snap-1"],
						bars: [
							{ trade_date: "2026-10-14", open: 10, high: 11, low: 9.8, close: 10.6, volume: 12000 },
							{ trade_date: "2026-10-15", open: 10.6, high: 11.2, low: 10.4, close: 11.0, volume: 15000 },
						],
					},
				}),
			),
			http.post("/api/v1/intraday/bars", () =>
				HttpResponse.json({
					data: {
						fallback_to_daily: true,
						source: "degraded_tencent_live",
						fetched_at: "2026-10-15T15:00:00+08:00",
						bars: [],
					},
				}),
			),
			http.get("/api/v1/instruments", () =>
				HttpResponse.json({
					data: [
						{
							instrument_id: 101,
							ticker: "600519",
							name: "贵州茅台",
							exchange: "SSE",
							asset_class: "stock",
							is_active: true,
						},
						{
							instrument_id: 510300,
							ticker: "510300",
							name: "沪深300ETF",
							exchange: "SSE",
							asset_class: "etf",
							is_active: true,
						},
					],
				}),
			),
		);

		render(
			<LinkedQuickChartWorkflow
				open
				target={{ instrumentId: 101, ticker: "600519.SH", name: "贵州茅台" }}
				onClose={vi.fn()}
			>
				<div>Primary List</div>
			</LinkedQuickChartWorkflow>,
			{ wrapper: createWrapper() },
		);

		// Switch to 2x2 quad grid
		await user.click(screen.getByTestId("quick-chart-layout-quad"));
		const quadGrid = await screen.findByTestId("quick-chart-quad-grid");
		expect(quadGrid).toBeInTheDocument();
		expect(screen.getByTestId("linked-quick-chart-pane")).toHaveAttribute("data-layout-mode", "quad");
		expect(screen.getByTestId("linked-quick-chart-pane")).toHaveAttribute("data-sync-group", "A");

		const pane1 = screen.getByTestId("quick-chart-grid-pane-1");
		const pane2 = screen.getByTestId("quick-chart-grid-pane-2");
		const pane3 = screen.getByTestId("quick-chart-grid-pane-3");
		expect(pane1).toHaveAttribute("data-pane-range-id", "quick-grid-group-A");
		expect(pane2).toHaveAttribute("data-pane-range-id", "quick-grid-group-A");
		expect(pane3).toHaveAttribute("data-pane-range-id", "quick-grid-group-A");

		// Switch global grid sync to Group B, then cycle pane 2 to independent
		await user.click(screen.getByTestId("quick-chart-sync-B"));
		expect(pane1).toHaveAttribute("data-pane-range-id", "quick-grid-group-B");
		await user.click(screen.getByTestId("quick-chart-pane-2-group-btn"));
		expect(pane2).toHaveAttribute("data-pane-sync-group", "none");

		// Switch pane 1 to compare peer symbol 510300.SH
		await user.click(screen.getByTestId("quick-chart-pane-1-symbol-toggle"));
		const combo = screen.getByRole("combobox", { name: "窗格 2 对比标的" });
		await user.type(combo, "510300");
		await user.click(await screen.findByRole("option", { name: /510300/ }));
		await waitFor(() => expect(pane1).toHaveTextContent("510300.SH"));
		await waitFor(() => expect(pane1.querySelector("[data-price-digits]")).toHaveAttribute("data-price-digits", "3"));
	});
});
