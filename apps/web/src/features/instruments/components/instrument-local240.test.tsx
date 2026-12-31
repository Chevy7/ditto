import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { upsertSignalPlan } from "@/entities/account";
import { useQueryClockStore } from "@/features/shell";
import { attachGlobalShortcuts } from "@/lib/keyboard-registry";
import { server } from "@/test/setup-msw";
import { InstrumentChartView } from "./instrument-chart-view";
import { InstrumentMetaStrip } from "./instrument-meta-strip";

vi.mock("@tanstack/react-router", async () => ({
	...(await vi.importActual<typeof import("@tanstack/react-router")>("@tanstack/react-router")),
	useRouter: () => null,
	Link: ({
		to,
		children,
		...rest
	}: {
		readonly to: string;
		readonly children?: ReactNode;
		readonly [key: string]: unknown;
	}) => (
		<a href={to} {...rest}>
			{children}
		</a>
	),
}));

vi.mock("@/components/chart", async () => {
	const actual = await vi.importActual<typeof import("@/components/chart")>("@/components/chart");
	return {
		...actual,
		ChartCockpit: ({
			chartId,
			identity,
		}: {
			readonly chartId: string;
			readonly identity: { readonly period?: string | null };
		}) => <div data-testid={`mock-cockpit-${chartId}`} data-period={identity.period ?? ""} />,
	};
});

function wrapper() {
	const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	return ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>;
}

describe("local-240 Instrument M03 / V07", () => {
	beforeEach(() => {
		useQueryClockStore.getState().reset();
		useQueryClockStore.getState().setLiveBoundary("2026-12-15", "PRE_OPEN");
	});

	it("collapses 120 anomalies into a compact grouped summary and closes searchable drawer on Esc before popping route", async () => {
		const anomalies = Array.from({ length: 120 }, (_, i) => ({
			anomaly_id: i + 1,
			dataset_key: "eq_adj_factor",
			detected_at: "2026-12-15T08:00:00Z",
			disposition: "open" as const,
			rule_code: "ADJ_JUMP",
			reason: "复权跳变待核",
			severity: "L2_QUARANTINE_ROW" as const,
			trade_date: `2026-${String(Math.floor(i / 28) + 1).padStart(2, "0")}-${String((i % 28) + 1).padStart(2, "0")}`,
		}));
		server.use(
			http.get("/api/v1/instruments/:id/risk-profile", () =>
				HttpResponse.json({
					data: {
						instrument_id: 1000001,
						name: "贵州茅台",
						ticker: "600519.SH",
						asset_class: "stock",
						exchange: "SSE",
						data_available: true,
						is_quarantined: true,
						is_st: false,
						is_suspended: false,
						adj_status: "SUSPECT_JUMP",
						window_days: 30,
						open_dq_anomalies: anomalies,
					},
				}),
			),
		);
		const popFallback = vi.fn(() => true);
		const detach = attachGlobalShortcuts({ priority: "fallback", onEscape: popFallback });
		try {
			render(<InstrumentMetaStrip id="1000001" source="screener" observeDate="2026-12-15" />, { wrapper: wrapper() });
			const summary = await screen.findByTestId("quarantine-compact-summary");
			expect(summary).toHaveTextContent("120条");
			expect(summary).toHaveTextContent("ADJ_JUMP");
			expect(summary).toHaveTextContent("仍可核对原始价 K 线");

			fireEvent.click(screen.getByTestId("quarantine-anomaly-toggle"));
			const drawer = screen.getByTestId("quarantine-anomaly-drawer");
			expect(drawer).toHaveTextContent("120 / 120 条");
			fireEvent.change(screen.getByTestId("quarantine-anomaly-search"), { target: { value: "2026-01-05" } });
			expect(drawer).toHaveTextContent("1 / 120 条");

			// Esc closes drawer BEFORE popping route
			fireEvent.keyDown(window, { key: "Escape" });
			expect(screen.queryByTestId("quarantine-anomaly-drawer")).toBeNull();
			expect(popFallback).not.toHaveBeenCalled();

			// Next Esc reaches fallback pop
			fireEvent.keyDown(window, { key: "Escape" });
			expect(popFallback).toHaveBeenCalledTimes(1);
		} finally {
			detach();
		}
	});

	it("renders B2 header without plan progress pill, switches to B3 with exact dates, and unwinds B3 -> B2 -> B1 on Esc", async () => {
		await upsertSignalPlan({
			plan_id: "plan-v07",
			signal_id: "sig-v07",
			account_id: "manual-a",
			signal_date: "2026-12-15",
			basis_close_date: "2026-12-14",
			earliest_executable_date: "2026-12-15",
			instrument_id: 1000001,
			side: "buy",
			planned_shares: 1600,
			plan_price: 94.8,
			stop_price: 87.4,
		});
		const popFallback = vi.fn(() => true);
		const detach = attachGlobalShortcuts({ priority: "fallback", onEscape: popFallback });
		try {
			render(
				<>
					<InstrumentMetaStrip id="1000001" source="screener" observeDate="2026-12-15" />
					<InstrumentChartView id="1000001" source="screener" observeDate="2026-12-15" />
				</>,
				{ wrapper: wrapper() },
			);
			const rail = await screen.findByTestId("chart-decision-rail");
			expect(rail).toHaveAttribute("data-object-mode", "tomorrow_candidate");
			expect(screen.queryByTestId("instrument-meta-plan-progress")).toBeNull();
			expect(screen.getByTestId("chart-active-object-header")).toHaveTextContent(
				"明日候选 · 待 12-15 收盘 · 最早 12-16",
			);
			expect(screen.getByTestId("chart-dual-object-switch-btn")).toHaveTextContent("查看 12-15 已有计划");

			// Switch B2 -> B3
			fireEvent.click(screen.getByTestId("chart-dual-object-switch-btn"));
			expect(rail).toHaveAttribute("data-object-mode", "today_plan");
			expect(screen.getByTestId("chart-active-object-header")).toHaveTextContent("12-15 计划 · 依据 12-14 收盘");
			await waitFor(() => expect(screen.getByTestId("chart-review-plan")).toHaveTextContent("核对 12-15 计划"));

			// First Esc unwinds B3 -> B2 (does NOT pop route)
			fireEvent.keyDown(window, { key: "Escape" });
			expect(rail).toHaveAttribute("data-object-mode", "tomorrow_candidate");
			expect(popFallback).not.toHaveBeenCalled();

			// Second Esc pops back to B1 Screener
			fireEvent.keyDown(window, { key: "Escape" });
			expect(popFallback).toHaveBeenCalledTimes(1);
		} finally {
			detach();
		}
	});
});
