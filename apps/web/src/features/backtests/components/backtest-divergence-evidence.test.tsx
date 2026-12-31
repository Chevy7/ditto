import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useQueryClockStore } from "@/features/shell";
import { server } from "@/test/setup-msw";
import { BacktestDivergencePanel, buildRealCalendarPathSegments } from "./backtest-divergence-panel";
import { BacktestPage } from "./backtest-page";

vi.mock("@tanstack/react-router", async () => {
	const actual = await vi.importActual<typeof import("@tanstack/react-router")>("@tanstack/react-router");
	return {
		...actual,
		useParams: () => ({ id: "bt-001" }),
	};
});

vi.mock("@/components/chart", async () => {
	const actual = await vi.importActual<typeof import("@/components/chart")>("@/components/chart");
	return {
		...actual,
		ChartCockpit: ({ chartId }: { readonly chartId: string }) => <div data-testid={`mock-chart-${chartId}`} />,
	};
});

function renderWithQuery(ui: ReactNode) {
	const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
	return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

describe("Stage N3C Backtest Compare Divergence, Real-Calendar Gap Breaking, Saved Evidence & 3-Layer Historical Strip", () => {
	beforeEach(() => {
		useQueryClockStore.getState().reset();
	});

	it("breaks SVG path segments cleanly across null values and large calendar gaps (no false bridging)", () => {
		const segments = buildRealCalendarPathSegments([
			{ date: "2026-06-01", x: 10, y: 50 },
			{ date: "2026-06-02", x: 20, y: 45 },
			{ date: "2026-06-03", x: 30, y: null },
			{ date: "2026-06-04", x: 40, y: 42 },
			// 12-day gap should also break segment
			{ date: "2026-06-16", x: 160, y: 38 },
			{ date: "2026-06-17", x: 170, y: 35 },
		]);
		expect(segments).toHaveLength(3);
		expect(segments[0]).toBe("M 10 50 L 20 45");
		expect(segments[1]).toBe("M 40 42");
		expect(segments[2]).toBe("M 160 38 L 170 35");
	});

	it.each([
		{ baseline: 1, variant: 4, first: "基线", fourth: "变体" },
		{ baseline: 4, variant: 1, first: "变体", fourth: "基线" },
	])("distinguishes both solid curves with #$baseline as baseline", async ({ baseline, variant, first, fourth }) => {
		renderWithQuery(
			<BacktestDivergencePanel
				slots={{ baseline: baseline - 1, variant: variant - 1 }}
				baselineRunId={`bt-${baseline}`}
				variantRunId={`bt-${variant}`}
				activeSubTab="compare"
				cursorDate="2026-06-12"
				zoomStart="2026-06-12"
				zoomEnd="2026-06-15"
				onJumpToDate={vi.fn()}
				onApplyEvidence={vi.fn()}
			/>,
		);

		await screen.findByTestId("divergence-same-day-diff");
		expect(screen.getByText(`○ 实线 · ${first} bt-1`)).toBeVisible();
		expect(screen.getByText(`□ 实线 · ${fourth} bt-4`)).toBeVisible();
		for (const window of ["overview", "zoom"]) {
			const plot = screen.getByTestId(`divergence-real-calendar-${window}`);
			expect(plot.querySelector('circle[stroke="var(--chart-run-1)"]')).toBeVisible();
			expect(plot.querySelector('rect[stroke="var(--chart-run-4)"]')).toBeVisible();
			for (const slot of [1, 4]) {
				const line = plot.querySelector(`path[stroke="var(--chart-run-${slot})"]`);
				expect(line).toBeVisible();
				expect(line).not.toHaveAttribute("stroke-dasharray");
			}
		}
	});

	it("marks the eighth slot even in a single-day zoom and preserves keyboard date selection", async () => {
		const user = userEvent.setup();
		const onJumpToDate = vi.fn();
		renderWithQuery(
			<BacktestDivergencePanel
				slots={{ baseline: 4, variant: 7 }}
				baselineRunId="bt-5"
				variantRunId="bt-8"
				activeSubTab="compare"
				cursorDate="2026-06-12"
				zoomStart="2026-06-12"
				zoomEnd="2026-06-12"
				onJumpToDate={onJumpToDate}
				onApplyEvidence={vi.fn()}
			/>,
		);

		expect(await screen.findByText("△ 虚线 · 变体 bt-8")).toBeVisible();
		expect(screen.getByText("□ 虚线 · 基线 bt-5")).toBeVisible();
		const zoom = screen.getByTestId("divergence-real-calendar-zoom");
		expect(zoom.querySelectorAll('polygon[stroke="var(--chart-run-8)"]')).toHaveLength(1);
		expect(zoom.querySelectorAll('rect[stroke="var(--chart-run-5)"]')).toHaveLength(1);
		const overview = screen.getByRole("slider", { name: /全期真实历日/ });
		expect(overview.querySelector('path[stroke="var(--chart-run-8)"]')).toHaveAttribute("stroke-dasharray", "5 2");
		overview.focus();
		await user.keyboard("{ArrowRight}");
		expect(onJumpToDate).toHaveBeenCalledWith("2026-06-15");
		expect(overview).toHaveFocus();
	});

	it("renders first divergence day separating D0 vs post-5d impact, 4-item cost table, hatched missing-benchmark regions & saves/reopens comparison evidence", async () => {
		const user = userEvent.setup();
		const onApplyEvidence = vi.fn();
		const savedStore: Array<{
			evidence_id: string;
			baseline_run_id: string;
			variant_run_id: string;
			active_tab: string;
			cursor_date: string | null;
			zoom_start: string | null;
			zoom_end: string | null;
			snapshot_readings: Record<string, unknown>;
			user_judgment: string;
			created_at: string;
		}> = [];

		server.use(
			http.get("/api/v1/research/comparison-evidences", () =>
				HttpResponse.json({ data: { evidences: [...savedStore] } }),
			),
			http.post("/api/v1/research/comparison-evidences", async ({ request }) => {
				const body = (await request.json()) as Record<string, unknown>;
				const created = {
					evidence_id: "ev-n3c-1",
					baseline_run_id: String(body["baseline_run_id"]),
					variant_run_id: String(body["variant_run_id"]),
					active_tab: String(body["active_tab"] ?? "compare"),
					cursor_date: (body["cursor_date"] as string | null) ?? null,
					zoom_start: (body["zoom_start"] as string | null) ?? null,
					zoom_end: (body["zoom_end"] as string | null) ?? null,
					snapshot_readings: (body["snapshot_readings"] as Record<string, unknown>) ?? {},
					user_judgment: String(body["user_judgment"] ?? ""),
					created_at: "2026-09-20T10:00:00Z",
				};
				savedStore.unshift(created);
				return HttpResponse.json({ data: created }, { status: 201 });
			}),
		);

		renderWithQuery(
			<BacktestDivergencePanel
				slots={{ baseline: 2, variant: 0 }}
				baselineRunId="bt-001"
				variantRunId="bt-002"
				activeSubTab="compare"
				cursorDate="2026-06-12"
				zoomStart="2026-06-11"
				zoomEnd="2026-06-19"
				benchmarkPoints={[
					{ tradeDate: "2026-06-11", value: 100 },
					{ tradeDate: "2026-06-12", value: null },
					{ tradeDate: "2026-06-15", value: 101.2 },
				]}
				onApplyEvidence={onApplyEvidence}
				onJumpToDate={vi.fn()}
			/>,
		);

		// Auto-detected first divergence day headline + strictly separated D0 vs Post-5d impact
		expect(await screen.findByTestId("divergence-same-day-diff")).toHaveTextContent("分歧当日收益差");
		expect(screen.getByTestId("divergence-headline")).toHaveTextContent("2026-06-12");
		expect(screen.getByTestId("divergence-same-day-diff")).toHaveTextContent("+0.42 pp");
		expect(screen.getByTestId("divergence-post-5d-impact")).toHaveTextContent("分歧后 5 日持仓影响");
		expect(screen.getByTestId("divergence-post-5d-impact")).toHaveTextContent("+1.35 pp");
		expect(screen.getByTestId("divergence-post-5d-impact")).toHaveTextContent("贵州茅台");

		// 4-item cost breakdown table
		const costTable = screen.getByTestId("divergence-cost-breakdown-table");
		expect(costTable).toHaveTextContent("佣金");
		expect(costTable).toHaveTextContent("印花税");
		expect(costTable).toHaveTextContent("过户费");
		expect(costTable).toHaveTextContent("滑点");

		// Swapping roles and a third run must not repaint either series in the local charts.
		expect(screen.getByText("点线 · 基线 bt-001")).toBeVisible();
		expect(screen.getByText("实线 · 变体 bt-002")).toBeVisible();
		for (const window of ["overview", "zoom"]) {
			const plot = screen.getByTestId(`divergence-real-calendar-${window}`);
			expect(plot.querySelector('path[stroke="var(--chart-run-3)"]')).toHaveAttribute("stroke-dasharray", "1.5 2");
			const variant = plot.querySelector('path[stroke="var(--chart-run-1)"]');
			expect(variant).toBeInTheDocument();
			expect(variant).not.toHaveAttribute("stroke-dasharray");
		}
		expect(screen.getByTestId("divergence-real-calendar-overview-hatch-0")).toBeInTheDocument();
		expect(screen.getByTestId("divergence-real-calendar-zoom-hatch-0")).toBeInTheDocument();

		// Save comparison evidence -> inline readable receipt -> reopen restores cursor, zoom, active_tab
		await user.type(screen.getByTestId("evidence-judgment-input"), "变体避开 6/12 追高滑点");
		await user.click(screen.getByTestId("evidence-save-btn"));

		const receipt = await screen.findByTestId("saved-evidence-receipt");
		expect(receipt).toHaveTextContent("ev-n3c-1");
		expect(receipt).toHaveTextContent("2026-06-12");
		expect(receipt).toHaveTextContent("2026-06-11 → 2026-06-19");

		const reopenBtn = await screen.findByTestId("evidence-reopen-ev-n3c-1");
		await user.click(reopenBtn);
		expect(onApplyEvidence).toHaveBeenCalledWith(
			expect.objectContaining({
				evidence_id: "ev-n3c-1",
				cursor_date: "2026-06-12",
				zoom_start: "2026-06-11",
				zoom_end: "2026-06-19",
				active_tab: "compare",
			}),
		);
	});

	it("shows layered 快照日 / 末样本日 / 游标读数日 strip and writable private notes on BacktestPage in historical mode", async () => {
		useQueryClockStore.getState().setLiveBoundary("2026-10-15", "POST_CLOSE");
		useQueryClockStore.getState().enterHistorical("2026-09-18", "POST_CLOSE");

		renderWithQuery(<BacktestPage routeSearch={{ pinnedDate: "2026-06-12" }} />);

		const strip = await screen.findByTestId("backtest-temporal-layers-strip");
		expect(strip).toHaveTextContent("快照日");
		expect(strip).toHaveTextContent("2026-09-18");
		expect(strip).toHaveTextContent("末样本日");
		expect(strip).toHaveTextContent("游标读数日");
		expect(strip).toHaveTextContent("2026-06-12");

		// Private research notes remain writable in historical mode
		expect(await screen.findByTestId("private-notes-panel")).toHaveTextContent("历史快照下允许记录私人手记");
		await waitFor(() => {
			expect(screen.getByTestId("private-note-input")).not.toBeDisabled();
		});
	});
});
