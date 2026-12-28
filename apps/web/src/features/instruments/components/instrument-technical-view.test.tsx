import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useQueryClockStore } from "@/features/shell";
import { instrumentsHandlers } from "@/mocks/handlers/instruments";
import { server } from "@/test/setup-msw";
import type { TechnicalAnalysisRequest, TechnicalAnalysisSnapshot } from "../api/technical-analysis";
import { InstrumentHubPage } from "./instrument-hub-page";
import { InstrumentTechnicalView } from "./instrument-technical-view";

vi.mock("@tanstack/react-router", async (original) => ({
	...(await original<typeof import("@tanstack/react-router")>()),
	useParams: () => ({ id: "600519" }),
}));

const OBSERVE_DATE = "2026-08-31";
const CUTOFF_ISO = "2026-08-31T15:00:00+08:00";
let receivedBody: TechnicalAnalysisRequest | null = null;
let receivedInstrumentId: number | null = null;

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
	source_snapshot_ids: ["lake:eq_bar_daily:gen-1"],
	spec_hash: "a".repeat(64),
	status: "ready",
	timeframe_summaries: [
		{ breakout: "neutral", momentum: "bullish", timeframe: "daily", trend: "bullish" },
		{ breakout: "neutral", momentum: "neutral", timeframe: "weekly", trend: "bearish" },
	],
	warnings: [],
} satisfies TechnicalAnalysisSnapshot;

function testClient() {
	return new QueryClient({ defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false } } });
}
function wrapper(client = testClient()) {
	return ({ children }: { children: ReactNode }) => (
		<QueryClientProvider client={client}>{children}</QueryClientProvider>
	);
}

beforeEach(() => {
	receivedBody = null;
	receivedInstrumentId = null;
	useQueryClockStore.getState().reset();
	server.use(
		...instrumentsHandlers,
		http.post("/api/v1/instruments/:instrument_id/technical-analysis", async ({ params, request }) => {
			receivedInstrumentId = Number(params["instrument_id"]);
			receivedBody = (await request.json()) as TechnicalAnalysisRequest;
			return HttpResponse.json({
				data: {
					...snapshot,
					instrument_id: receivedInstrumentId,
					instrument_name: receivedBody.instrument_name,
					source_snapshot_ids: receivedBody.source_snapshot_ids,
				},
			});
		}),
	);
});

describe("InstrumentTechnicalView", () => {
	it.each([422, 503])(
		"withdraws a stale snapshot from research on %s and sends only the recovered reading",
		async (status) => {
			const current = useQueryClockStore.getState();
			current.enterHistorical(OBSERVE_DATE, "POST_CLOSE");
			const client = testClient();
			const user = userEvent.setup();
			const newer = `technical-analysis:sha256:${"b".repeat(64)}`;
			let reads = 0;
			server.use(
				http.post("/api/v1/instruments/:instrument_id/technical-analysis", async () => {
					reads++;
					if (reads === 2)
						return HttpResponse.json(
							{ error: { code: "TECHNICAL_ANALYSIS_INVALID", message: "行情版本已变化" } },
							{ status },
						);
					return HttpResponse.json({ data: { ...snapshot, snapshot_id: reads === 1 ? snapshot.snapshot_id : newer } });
				}),
			);
			const page = <InstrumentHubPage search={{ tab: "technical", observeDate: "2026-09-30" }} />;
			const view = render(page, { wrapper: wrapper(client) });
			await screen.findByText("技术证据快照");
			await user.click(screen.getByRole("button", { name: "加入自选" }));
			const watchlist = await screen.findByRole("dialog");
			expect(watchlist).toHaveTextContent(snapshot.snapshot_id);
			expect(watchlist).toHaveTextContent(OBSERVE_DATE);
			expect(watchlist).not.toHaveTextContent("2026-09-30");
			await user.keyboard("{Escape}");
			view.rerender(null);
			await client.invalidateQueries();
			view.rerender(page);
			const retry = await screen.findByRole("button", { name: "重试" });
			await user.click(screen.getByRole("button", { name: "发送研究" }));
			const lab = () => screen.queryByRole("link", { name: "打开因子实验室" });
			expect(lab()).toBeNull();
			await user.keyboard("{Escape}");
			await user.click(retry);
			await screen.findByText("技术证据快照");
			await user.click(screen.getByRole("button", { name: "发送研究" }));
			expect(lab()).toHaveAttribute("href", expect.stringContaining(encodeURIComponent(newer)));
			expect(lab()).toHaveAttribute("href", expect.stringContaining(`observeDate=${OBSERVE_DATE}`));
			expect(reads).toBe(3);
		},
	);

	it("clears the active research identity when unmounting the technical page", async () => {
		const receive = vi.fn();
		const view = render(
			<InstrumentTechnicalView id="600519" observeDate={OBSERVE_DATE} onSnapshotIdentity={receive} />,
			{ wrapper: wrapper() },
		);
		await screen.findByText("技术证据快照");
		expect(receive).toHaveBeenLastCalledWith({
			instrumentId: "600519",
			observeDate: OBSERVE_DATE,
			snapshotId: snapshot.snapshot_id,
		});
		view.unmount();
		expect(receive).toHaveBeenLastCalledWith(null);
	});

	it("retains blocked evidence for inspection without exporting it", async () => {
		const receive = vi.fn();
		server.use(
			http.post("/api/v1/instruments/:instrument_id/technical-analysis", () =>
				HttpResponse.json({ data: { ...snapshot, status: "blocked", missing_inputs: ["未取得有效行情"] } }),
			),
		);
		render(<InstrumentTechnicalView id="600519" observeDate={OBSERVE_DATE} onSnapshotIdentity={receive} />, {
			wrapper: wrapper(),
		});
		await screen.findByText("未取得有效行情");
		expect(receive).toHaveBeenLastCalledWith(null);
	});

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
			expect(onSnapshotIdentity).toHaveBeenLastCalledWith({
				instrumentId: "600519",
				observeDate: OBSERVE_DATE,
				snapshotId: snapshot.snapshot_id,
			});
			expect(receivedInstrumentId).toBe(600519);
			expect(receivedBody).toMatchObject({
				as_of_date: OBSERVE_DATE,
				phase: "POST_CLOSE",
				ticker: "600519.SH",
				selection_run_id: null,
				source_snapshot_ids: [],
			});
		});
	});

	it("keeps a pending historical analysis separate from live on the same observation date", async () => {
		const current = useQueryClockStore.getState();
		current.setLiveBoundary("2026-09-01", "PRE_OPEN");
		current.enterHistorical(OBSERVE_DATE, "POST_CLOSE");
		const replies: string[] = [];
		let earlierFinished = false;
		const client = testClient();
		let release = () => {};
		const pending = new Promise<void>((resolve) => {
			release = resolve;
		});
		server.use(
			http.post<{ instrument_id: string }, TechnicalAnalysisRequest>(
				"/api/v1/instruments/:instrument_id/technical-analysis",
				async ({ request }) => {
					const body: TechnicalAnalysisRequest = await request.json();
					const historical = replies.length === 0;
					replies.push(`${body.as_of_date}|${body.phase}`);
					if (historical) {
						await pending;
						earlierFinished = true;
					}
					return HttpResponse.json({
						data: {
							...snapshot,
							missing_inputs: historical ? ["before refresh"] : ["after refresh"],
							status: "degraded",
						},
					});
				},
			),
		);
		render(<InstrumentTechnicalView id="600519" observeDate={OBSERVE_DATE} />, { wrapper: wrapper(client) });
		try {
			await waitFor(() => expect(replies).toHaveLength(1));
			act(() => current.returnToLive());
			await screen.findByText("after refresh");
		} finally {
			release();
		}
		await waitFor(() => expect(earlierFinished).toBe(true));
		await waitFor(() => expect(client.isFetching()).toBe(0));
		expect(screen.getByText("after refresh")).toBeInTheDocument();
		expect(replies).toEqual([`${OBSERVE_DATE}|POST_CLOSE`, `${OBSERVE_DATE}|POST_CLOSE`]);
		expect(screen.queryByText("before refresh")).toBeNull();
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
			expect(receivedInstrumentId).toBe(600519);
			expect(receivedBody).toMatchObject({
				as_of_date: "2026-08-28",
				phase: "PRE_OPEN",
				source_snapshot_ids: [],
			});
		});
	});

	it("clamps observeDate exceeding historical QueryClock asOfDate and preserves PRE_OPEN cutoff", async () => {
		useQueryClockStore.getState().enterHistorical("2026-05-01", "PRE_OPEN");
		render(<InstrumentTechnicalView id="600519" observeDate="2026-08-31" />, { wrapper: wrapper() });

		await expect(screen.findByText("技术证据快照")).resolves.toBeInTheDocument();
		await waitFor(() => {
			expect(receivedInstrumentId).toBe(600519);
			expect(receivedBody).toMatchObject({
				as_of_date: "2026-05-01",
				phase: "PRE_OPEN",
			});
		});
	});

	it("clamps same-day observeDate to PRE_OPEN when historical QueryClock is PRE_OPEN", async () => {
		useQueryClockStore.getState().enterHistorical("2026-05-01", "PRE_OPEN");
		render(<InstrumentTechnicalView id="600519" observeDate="2026-05-01" />, { wrapper: wrapper() });

		await expect(screen.findByText("技术证据快照")).resolves.toBeInTheDocument();
		await waitFor(() => {
			expect(receivedBody).toMatchObject({
				as_of_date: "2026-05-01",
				phase: "PRE_OPEN",
			});
		});
	});

	it("uses live QueryClock liveDate and livePhase when observeDate is omitted", async () => {
		useQueryClockStore.getState().setLiveBoundary("2026-06-05", "PRE_OPEN");
		render(<InstrumentTechnicalView id="600519" />, { wrapper: wrapper() });

		await expect(screen.findByText("技术证据快照")).resolves.toBeInTheDocument();
		await waitFor(() => {
			expect(receivedBody).toMatchObject({
				as_of_date: "2026-06-05",
				phase: "PRE_OPEN",
			});
		});
	});

	it("binds the ETF instrument identity without client-side snapshot resolution", async () => {
		server.use(
			http.get("/api/v1/instruments/2001724", () =>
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
			expect(receivedInstrumentId).toBe(2001724);
			expect(receivedBody).toMatchObject({
				ticker: "518880.SH",
				source_snapshot_ids: [],
			});
		});
	});

	it("renders the exact reasons when a technical snapshot is degraded", async () => {
		server.use(
			http.post("/api/v1/instruments/:instrument_id/technical-analysis", async ({ request }) => {
				receivedBody = (await request.json()) as TechnicalAnalysisRequest;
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

		await expect(screen.findByText("缺失输入")).resolves.toBeInTheDocument();
		expect(screen.getByText("daily:relative_return_benchmark:missing_reference_series")).toBeInTheDocument();
	});
});
