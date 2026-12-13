import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useQueryClockStore } from "@/features/shell";
import { instrumentsHandlers } from "@/mocks/handlers/instruments";
import { server } from "@/mocks/server";
import type { TechnicalAnalysisQueryBody, TechnicalAnalysisSnapshot } from "../api/technical-analysis";
import { InstrumentTechnicalView } from "./instrument-technical-view";

const OBSERVE_DATE = "2026-08-31";
const CUTOFF_ISO = "2026-08-31T15:00:00+08:00";
let receivedBody: TechnicalAnalysisQueryBody | null = null;

const snapshot = {
	as_of: CUTOFF_ISO,
	conflicts: [{ daily: "bullish", dimension: "trend", reason_code: "daily_weekly_disagreement", weekly: "bearish" }],
	input_hash: "e".repeat(64),
	instrument_id: 600519,
	instrument_name: "贵州茅台",
	knowledge_cutoff: CUTOFF_ISO,
	last_computed_bar_at: "2026-08-31T07:00:00Z",
	last_visible_bar_at: "2026-08-31T07:00:00Z",
	levels: [
		{
			algorithm_version: "support-resistance.v1",
			confidence: 0.82,
			kind: "support",
			price: 1718,
			timeframe: "daily",
			touches: 3,
			window: 60,
		},
		{
			algorithm_version: "support-resistance.v1",
			confidence: 0.74,
			kind: "resistance",
			price: 1808,
			timeframe: "daily",
			touches: 2,
			window: 60,
		},
	],
	missing_inputs: [],
	portfolio_snapshot_id: null,
	publication_cutoff: CUTOFF_ISO,
	readings: [
		{
			indicator_version: "sma.v1",
			name: "sma",
			parameters: [{ name: "window", value: 20 }],
			reason: null,
			status: "ready",
			timeframe: "daily",
			value: 1742.35,
			window: 20,
		},
		{
			indicator_version: "rsi.v1",
			name: "rsi",
			parameters: [{ name: "window", value: 14 }],
			reason: null,
			status: "ready",
			timeframe: "weekly",
			value: 61.24,
			window: 14,
		},
	],
	registry_version: "technical-indicator-registry.v1",
	research_case_id: null,
	selection_run_id: null,
	snapshot_id: `technical-analysis:sha256:${"f".repeat(64)}`,
	source_snapshot_ids: ["lake-v2:equity_daily:gen-1"],
	spec_hash: "a".repeat(64),
	status: "ready",
	timeframe_summaries: [
		{ breakout: "neutral", momentum: "bullish", timeframe: "daily", trend: "bullish" },
		{ breakout: "neutral", momentum: "neutral", timeframe: "weekly", trend: "bearish" },
	],
	warnings: [],
} satisfies TechnicalAnalysisSnapshot;

function wrapper() {
	const client = new QueryClient({ defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false } } });
	return ({ children }: { children: ReactNode }) => (
		<QueryClientProvider client={client}>{children}</QueryClientProvider>
	);
}

beforeEach(() => {
	receivedBody = null;
	useQueryClockStore.getState().reset();
	server.use(
		...instrumentsHandlers,
		http.post("/api/v1/technical-analysis/snapshots/query", async ({ request }) => {
			receivedBody = (await request.json()) as TechnicalAnalysisQueryBody;
			return HttpResponse.json({
				data: {
					...snapshot,
					instrument_id: receivedBody.instrument_id,
					instrument_name: receivedBody.instrument_name,
					source_snapshot_ids: receivedBody.source_snapshot_ids,
				},
			});
		}),
	);
});

describe("InstrumentTechnicalView", () => {
	it("binds the explicit observeDate PIT cutoff and renders auditable technical evidence", async () => {
		const onSnapshotIdentity = vi.fn();
		render(<InstrumentTechnicalView id="600519" observeDate={OBSERVE_DATE} onSnapshotIdentity={onSnapshotIdentity} />, {
			wrapper: wrapper(),
		});

		await expect(screen.findByText("技术证据快照")).resolves.toBeInTheDocument();
		expect(screen.getByText("1,718.00")).toBeInTheDocument();
		expect(screen.getByText("日线 / 周线冲突")).toBeInTheDocument();
		expect(screen.getByText("technical-indicator-registry.v1")).toBeInTheDocument();

		await waitFor(() => {
			expect(onSnapshotIdentity).toHaveBeenLastCalledWith(snapshot.snapshot_id);
			expect(receivedBody).toMatchObject({
				as_of: CUTOFF_ISO,
				instrument_code: "600519.SH",
				instrument_id: 600519,
				knowledge_cutoff: CUTOFF_ISO,
				publication_cutoff: CUTOFF_ISO,
				selection_run_id: null,
				source_snapshot_ids: [],
			});
		});
	});

	it("fails closed when neither observeDate nor QueryClock cutoff is supplied", () => {
		render(<InstrumentTechnicalView id="600519" />, { wrapper: wrapper() });

		expect(screen.getByText("需要精确证据上下文")).toBeInTheDocument();
		expect(receivedBody).toBeNull();
	});

	it("uses active historical QueryClock cutoff when observeDate is omitted", async () => {
		useQueryClockStore.getState().enterHistorical("2026-08-28", "PRE_OPEN");
		render(<InstrumentTechnicalView id="600519" />, { wrapper: wrapper() });

		await expect(screen.findByText("技术证据快照")).resolves.toBeInTheDocument();
		await waitFor(() => {
			expect(receivedBody).toMatchObject({
				as_of: "2026-08-28T09:00:00+08:00",
				instrument_id: 600519,
				source_snapshot_ids: [],
			});
		});
	});

	it("clamps observeDate exceeding historical QueryClock asOfDate and preserves PRE_OPEN cutoff", async () => {
		useQueryClockStore.getState().enterHistorical("2026-05-01", "PRE_OPEN");
		render(<InstrumentTechnicalView id="600519" observeDate="2026-08-31" />, { wrapper: wrapper() });

		await expect(screen.findByText("技术证据快照")).resolves.toBeInTheDocument();
		await waitFor(() => {
			expect(receivedBody).toMatchObject({
				as_of: "2026-05-01T09:00:00+08:00",
				knowledge_cutoff: "2026-05-01T09:00:00+08:00",
				publication_cutoff: "2026-05-01T09:00:00+08:00",
				instrument_id: 600519,
			});
		});
	});

	it("clamps same-day observeDate to PRE_OPEN when historical QueryClock is PRE_OPEN", async () => {
		useQueryClockStore.getState().enterHistorical("2026-05-01", "PRE_OPEN");
		render(<InstrumentTechnicalView id="600519" observeDate="2026-05-01" />, { wrapper: wrapper() });

		await expect(screen.findByText("技术证据快照")).resolves.toBeInTheDocument();
		await waitFor(() => {
			expect(receivedBody).toMatchObject({
				as_of: "2026-05-01T09:00:00+08:00",
				knowledge_cutoff: "2026-05-01T09:00:00+08:00",
				publication_cutoff: "2026-05-01T09:00:00+08:00",
			});
		});
	});

	it("uses live QueryClock liveDate and livePhase when observeDate is omitted", async () => {
		useQueryClockStore.getState().setLiveBoundary("2026-06-05", "PRE_OPEN");
		render(<InstrumentTechnicalView id="600519" />, { wrapper: wrapper() });

		await expect(screen.findByText("技术证据快照")).resolves.toBeInTheDocument();
		await waitFor(() => {
			expect(receivedBody).toMatchObject({
				as_of: "2026-06-05T09:00:00+08:00",
				knowledge_cutoff: "2026-06-05T09:00:00+08:00",
				publication_cutoff: "2026-06-05T09:00:00+08:00",
			});
		});
	});

	it("binds the ETF instrument identity without client-side snapshot resolution", async () => {
		server.use(
			http.get("/api/v1/metadata/instruments/2001724", () =>
				HttpResponse.json({
					data: {
						asset_class: "etf",
						exchange: "SSE",
						instrument_id: 2001724,
						is_active: true,
						list_date: "2013-07-29",
						name: "华安易富黄金ETF",
						ticker: "518880",
					},
				}),
			),
		);

		render(<InstrumentTechnicalView id="2001724" observeDate={OBSERVE_DATE} />, { wrapper: wrapper() });

		await expect(screen.findByText("技术证据快照")).resolves.toBeInTheDocument();
		await waitFor(() => {
			expect(receivedBody).toMatchObject({
				instrument_code: "518880.SH",
				instrument_id: 2001724,
				source_snapshot_ids: [],
			});
		});
	});

	it("renders the exact reasons when a technical snapshot is degraded", async () => {
		server.use(
			http.post("/api/v1/technical-analysis/snapshots/query", async ({ request }) => {
				receivedBody = (await request.json()) as TechnicalAnalysisQueryBody;
				return HttpResponse.json({
					data: {
						...snapshot,
						missing_inputs: ["daily:relative_return_benchmark:missing_reference_series"],
						status: "degraded",
					},
				});
			}),
		);

		render(<InstrumentTechnicalView id="600519" observeDate={OBSERVE_DATE} />, { wrapper: wrapper() });

		await expect(screen.findByText("MISSING INPUTS")).resolves.toBeInTheDocument();
		expect(screen.getByText("daily:relative_return_benchmark:missing_reference_series")).toBeInTheDocument();
	});
});
