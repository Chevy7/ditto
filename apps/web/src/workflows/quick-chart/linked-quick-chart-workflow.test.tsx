import "@/test/setup-msw";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useNavigationTrailStore } from "@/features/navigation";
import { LinkedQuickChartWorkflow } from "./linked-quick-chart-workflow";

const mockNavigate = vi.fn();
const capturedCockpitProps: Array<Record<string, unknown>> = [];

vi.mock("@tanstack/react-router", () => ({
	useNavigate: () => mockNavigate,
}));

vi.mock("@/components/chart", () => ({
	ChartCockpit: (props: Record<string, unknown>) => {
		capturedCockpitProps.push(props);
		return <div data-testid="mock-quick-cockpit" />;
	},
}));

vi.mock("@/features/instruments", () => ({
	useInstrumentDetail: () => ({ data: { instrument_id: 1, price_increment: "0.001", asset_class: "stock" } }),
	useInstrumentChart: () => ({
		isLoading: false,
		isError: false,
		data: {
			bars: [{ trade_date: "2024-11-08", open: 10, high: 11, low: 9.8, close: 10.5, volume: 1000 }],
			sources: ["ditto-lake"],
			as_of: "2024-11-08T15:00:00+08:00",
			source_snapshot_ids: ["snap-1"],
			adjustment: "none",
			period: "daily",
		},
	}),
	toCockpitBars: () => [{ time: 1731024000, open: 10, high: 11, low: 9.8, close: 10.5, volume: 1000 }],
	tradeDateToUnix: () => 1731024000,
}));

describe("LinkedQuickChartWorkflow extensions", () => {
	beforeEach(() => {
		mockNavigate.mockReset();
		useNavigationTrailStore.getState().clearTrail();
		window.history.replaceState({}, "", "/markets");
	});

	it("forwards markers, priceZones, initialFocusTime, renders extraPanels, supports 5-tier intraday switching, and pushes a TrailFrame on expand", async () => {
		capturedCockpitProps.length = 0;
		const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
		render(
			<QueryClientProvider client={client}>
				<LinkedQuickChartWorkflow
					open
					onClose={vi.fn()}
					target={{
						instrumentId: 1,
						ticker: "000001.SZ",
						name: "平安银行",
						observeDate: "2024-11-08",
						markers: [{ id: "m1", time: 1731024000, direction: "buy", label: "买 1000" }],
						priceZones: [
							{
								id: "z1",
								from: 1731024000,
								to: 1731110400,
								lowPrice: 9.8,
								highPrice: 11,
								color: "var(--chart-series-up)",
								label: "MAE/MFE",
							},
						],
						initialFocusTime: 1731024000,
						planPrice: 10.0,
						stopPrice: 9.5,
						extraPanels: <div>排雷胶囊与成交证据</div>,
					}}
				>
					<div>主工作区</div>
				</LinkedQuickChartWorkflow>
			</QueryClientProvider>,
		);

		expect(await screen.findByTestId("mock-quick-cockpit")).toBeInTheDocument();
		expect(screen.getByTestId("quick-chart-extra-panels")).toHaveTextContent("排雷胶囊与成交证据");
		const lastProps = capturedCockpitProps[capturedCockpitProps.length - 1]!;
		expect(lastProps["pricePrecision"]).toMatchObject({ precision: 3, minMove: 0.001 });
		expect(lastProps["markers"]).toHaveLength(1);
		expect(lastProps["priceZones"]).toHaveLength(1);
		expect(lastProps["initialFocusTime"]).toBe(1731024000);
		expect(lastProps["offsetBracket"]).toMatchObject({
			planPrice: 10.0,
			measurePrice: 10.5,
			label: "偏离 +5.00%",
			kind: "live",
		});

		fireEvent.click(screen.getByTestId("quick-chart-period-15m"));
		await waitFor(() => {
			const latest = capturedCockpitProps[capturedCockpitProps.length - 1]!;
			expect(latest["timeVisible"]).toBe(true);
		});

		fireEvent.click(screen.getByTestId("quick-chart-expand"));
		expect(useNavigationTrailStore.getState().frames).toHaveLength(1);
		expect(useNavigationTrailStore.getState().frames[0]?.route).toBe("/markets");
		expect(useNavigationTrailStore.getState().frames[0]?.selectionKey).toBe("000001.SZ");
		expect(mockNavigate).toHaveBeenCalledWith(expect.objectContaining({ to: "/instruments/$id", params: { id: "1" } }));
	});
});
