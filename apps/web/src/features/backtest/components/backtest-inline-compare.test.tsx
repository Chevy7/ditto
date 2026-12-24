import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { describe, expect, it, vi } from "vitest";
import { server } from "@/test/setup-msw";
import type { BacktestRun } from "../types";
import { BacktestInlineCompare } from "./backtest-inline-compare";

function makeWrapper() {
	const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	return ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>;
}

const RUN_A: BacktestRun = {
	runId: "run-inline-a",
	strategyId: "strat_momentum",
	strategyName: "动量轮动",
	strategyVersion: "v1",
	mode: "backtest",
	status: "completed",
	startedAt: "2026-01-02T09:00:00+08:00",
	completedAt: "2026-01-02T09:05:00+08:00",
	errorMessage: "",
	parentRunId: "",
	progressPct: 100,
	currentStep: "done",
	completedDays: 4,
	totalDays: 4,
	reportState: "available",
	benchmarkReturn: null,
	annualizedReturn: 0.22,
	sharpeRatio: 1.8,
	maxDrawdown: -0.05,
};

const RUN_B: BacktestRun = {
	...RUN_A,
	runId: "run-inline-b",
	strategyName: "价值红利",
	annualizedReturn: 0.14,
};

describe("BacktestInlineCompare", () => {
	it("renders normalized multi-run NAV comparison, supports chart-click pinning and quick-pick anchor buttons", async () => {
		server.use(
			http.get("/api/v1/backtests/runs/run-inline-a/nav", () =>
				HttpResponse.json({
					data: [
						{ trade_date: "2026-01-02", nav: 1.0 },
						{ trade_date: "2026-01-05", nav: 1.05 },
						{ trade_date: "2026-01-06", nav: 1.12 },
						{ trade_date: "2026-01-07", nav: 1.15 },
					],
				}),
			),
			http.get("/api/v1/backtests/runs/run-inline-b/nav", () =>
				HttpResponse.json({
					data: [
						{ trade_date: "2026-01-02", nav: 2.0 },
						{ trade_date: "2026-01-05", nav: 2.04 },
						{ trade_date: "2026-01-06", nav: 2.1 },
						{ trade_date: "2026-01-07", nav: 2.2 },
					],
				}),
			),
		);

		const onPinnedDateChange = vi.fn();
		const { rerender } = render(
			<BacktestInlineCompare
				runs={[RUN_A, RUN_B]}
				pinnedDate={null}
				onPinnedDateChange={onPinnedDateChange}
				directCompareHref="/research/backtests/run-inline-a?compare=run-inline-b"
			/>,
			{ wrapper: makeWrapper() },
		);

		const delta = await screen.findByTestId("backtest-inline-anchor-delta");
		expect(delta).toHaveTextContent("2026-01-07");

		const surface = screen.getByTestId("backtest-inline-chart-click-surface");
		vi.spyOn(surface, "getBoundingClientRect").mockReturnValue({
			left: 0,
			top: 0,
			right: 300,
			bottom: 180,
			width: 300,
			height: 180,
			x: 0,
			y: 0,
			toJSON: () => ({}),
		});
		fireEvent.click(surface, { clientX: 100 });
		expect(onPinnedDateChange).toHaveBeenCalledWith("2026-01-05");

		fireEvent.click(screen.getByRole("button", { name: "2026-01-06" }));
		expect(onPinnedDateChange).toHaveBeenCalledWith("2026-01-06");

		rerender(
			<BacktestInlineCompare
				runs={[RUN_A, RUN_B]}
				pinnedDate="2026-01-06"
				onPinnedDateChange={onPinnedDateChange}
				directCompareHref="/research/backtests/run-inline-a?compare=run-inline-b"
			/>,
		);
		fireEvent.click(screen.getByRole("button", { name: "清除锚点" }));
		expect(onPinnedDateChange).toHaveBeenCalledWith(null);
	});

	it("returns null when fewer than 2 runs are selected", () => {
		const { container } = render(
			<BacktestInlineCompare runs={[RUN_A]} pinnedDate={null} onPinnedDateChange={() => {}} directCompareHref={null} />,
			{ wrapper: makeWrapper() },
		);
		expect(container).toBeEmptyDOMElement();
	});
});
