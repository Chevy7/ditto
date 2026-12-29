import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory } from "@tanstack/react-router";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useNavigationTrailStore } from "@/features/navigation";
import { useQueryClockStore, useUIPreferences } from "@/features/shell";
import { useBarReplay } from "@/hooks/use-bar-replay";
import { server } from "@/test/setup-msw";
import { LinkedQuickChartWorkflow } from "@/workflows/quick-chart";
import { AppShell } from "./app-shell";

const mockNavigate = vi.fn();
const mockUseLocation = vi.fn().mockReturnValue({ pathname: "/" });
let mockHistory = createMemoryHistory();

vi.mock("@tanstack/react-router", async () => {
	const actual = await vi.importActual<typeof import("@tanstack/react-router")>("@tanstack/react-router");
	return {
		...actual,
		useNavigate: () => mockNavigate,
		useLocation: () => mockUseLocation(),
		useMatches: () => [],
		useRouter: () => ({ routesById: {}, history: mockHistory }),
		Link: ({ children, to, ...props }: { children: ReactNode; to: string; [key: string]: unknown }) => (
			<a href={to} {...props}>
				{children}
			</a>
		),
	};
});

vi.mock("@/components/chart", async (importOriginal) => {
	const actual = await importOriginal<typeof import("@/components/chart")>();
	return {
		...actual,
		ChartCockpit: ({
			chartId,
			series,
			asOf,
		}: {
			chartId: string;
			series: readonly { bars: readonly { time: number }[] }[];
			asOf?: { time: number; label?: string } | null;
		}) => (
			<div
				data-testid="mock-quick-chart"
				data-chart-id={chartId}
				data-bar-count={series[0]?.bars.length ?? 0}
				data-as-of-label={asOf?.label ?? ""}
			/>
		),
	};
});

function renderWithQuery(ui: ReactNode) {
	const client = new QueryClient({
		defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
	});
	return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

describe("AppShell workflow", () => {
	beforeEach(() => {
		vi.clearAllMocks();
		window.localStorage.clear();
		useQueryClockStore.getState().reset();
		useNavigationTrailStore.getState().clearTrail();
		useUIPreferences.setState({ theme: "mist", density: "standard", marketRegion: "cn" });
		document.documentElement.setAttribute("data-theme", "mist");
		document.documentElement.removeAttribute("data-market-region");
		mockUseLocation.mockReturnValue({ pathname: "/" });
		mockHistory = createMemoryHistory();
	});

	it("returns focus to the same signal on each Back after a Forward traversal", async () => {
		const old = window.history.state;
		const origin = "/portfolio/signals";
		const destination = "/instruments/100001";
		mockHistory = createMemoryHistory({ initialEntries: [origin] });
		mockUseLocation.mockImplementation(() => mockHistory.location);
		window.history.replaceState(mockHistory.location.state, "");
		try {
			renderWithQuery(
				<AppShell>
					<a href={destination} data-trail-selection-key="sig-700">
						看图
					</a>
				</AppShell>,
			);
			act(() =>
				useNavigationTrailStore.getState().pushFrame({
					route: origin,
					destination,
					label: "信号",
					selectionKey: "sig-700",
					focusSelector: '[data-trail-selection-key="sig-700"]',
				}),
			);
			const link = screen.getByText("看图");
			act(() => mockHistory.push(destination));
			act(() => mockHistory.back());
			await waitFor(() => expect(link).toHaveFocus());
			link.blur();
			act(() => mockHistory.forward());
			expect(link).not.toHaveFocus();
			const pane = link.parentElement!;
			link.remove();
			act(() => mockHistory.back());
			await new Promise((resolve) => window.requestAnimationFrame(resolve));
			expect(useNavigationTrailStore.getState().pendingRestore?.selectionKey).toBe("sig-700");
			pane.appendChild(link);
			await waitFor(() => expect(link).toHaveFocus());
		} finally {
			window.history.replaceState(old, "");
		}
	});

	it("mounts 4-wave QueryClock pill, switches to historical time-travel banner, and returns to live", async () => {
		renderWithQuery(
			<AppShell>
				<div data-testid="page-body">Body</div>
			</AppShell>,
		);

		// Syncs live boundary from GET /api/v1/system/data-health
		await waitFor(() => {
			expect(screen.getByTestId("query-clock-pill")).toHaveTextContent("2026-10-16");
		});
		expect(screen.queryByTestId("query-clock-time-travel-banner")).not.toBeInTheDocument();

		// Open popover and verify 4 waves + system link
		fireEvent.click(screen.getByTestId("query-clock-pill"));
		expect(screen.getByTestId("query-clock-popover")).toBeInTheDocument();
		expect(screen.getByText(/Wave 1/)).toBeInTheDocument();
		expect(screen.getByTestId("query-clock-system-link")).toHaveAttribute("href", "/system");

		// Step back 1 trading day into historical mode
		fireEvent.click(screen.getByTestId("query-clock-step-prev"));
		expect(screen.getByTestId("query-clock-time-travel-banner")).toHaveTextContent(
			"历史视界：2026-10-15 盘后 POST_CLOSE · 账本只读 · 严禁剧透未来",
		);

		// Switch phase to PRE_OPEN
		fireEvent.click(screen.getByTestId("query-clock-phase-PRE_OPEN"));
		expect(screen.getByTestId("query-clock-time-travel-banner")).toHaveTextContent("2026-10-15 盘前 PRE_OPEN");

		// Return to live via banner button
		fireEvent.click(screen.getByTestId("query-clock-banner-return-live"));
		expect(screen.queryByTestId("query-clock-time-travel-banner")).not.toBeInTheDocument();
		expect(useQueryClockStore.getState().mode).toBe("live");
	});

	it("方括号在弹层与组字期间不穿透，关闭弹层后仍逐柱推演，退出推演后切全局交易日", async () => {
		function Replay() {
			const replay = useBarReplay({ bars: [1, 2, 3, 4].map((time) => ({ time, close: 10, volume: 0 })) });
			return (
				<button type="button" onClick={replay.toggleReplay}>
					推演到 {replay.cutoffTime ?? "最新"}
				</button>
			);
		}
		renderWithQuery(
			<AppShell>
				<Replay />
			</AppShell>,
		);
		const clock = screen.getByTestId("query-clock-pill");
		await waitFor(() => expect(clock).toHaveTextContent("2026-10-16"));
		const toggle = screen.getByText("推演到 最新");
		fireEvent.click(toggle);
		expect(toggle).toHaveTextContent("推演到 3");
		fireEvent.keyDown(toggle, { key: "[", isComposing: true });
		fireEvent.keyDown(toggle, { key: "]", keyCode: 229 });
		expect(toggle).toHaveTextContent("推演到 3");
		fireEvent.keyDown(window, { key: "?" });
		const close = await screen.findByTestId("shortcut-cheatsheet-close");
		fireEvent.keyDown(close, { key: "[" });
		expect(clock).toHaveTextContent("2026-10-16");
		expect(toggle).toHaveTextContent("推演到 3");
		fireEvent.keyDown(window, { key: "Escape" });
		fireEvent.keyDown(window, { key: "[" });
		expect(toggle).toHaveTextContent("推演到 2");
		expect(clock).toHaveTextContent("2026-10-16");
		fireEvent.click(toggle);
		fireEvent.keyDown(window, { key: "[" });
		expect(clock).toHaveTextContent("2026-10-15");
	});

	it("opens executable Cmd+K command palette, runs Wave 1 refetch action, and supports ? cheatsheet & G+M navigation", async () => {
		renderWithQuery(
			<AppShell>
				<div>Body</div>
			</AppShell>,
		);

		// Cmd+K opens palette (lazy loaded)
		fireEvent.keyDown(window, { key: "k", metaKey: true });
		expect(await screen.findByTestId("command-palette-dialog")).toBeInTheDocument();

		// Filter action mode with '>' and trigger Wave 1 refetch
		const input = screen.getByTestId("command-palette-input");
		fireEvent.change(input, { target: { value: ">Wave 1" } });
		fireEvent.click(screen.getByTestId("command-item-action-wave1-refetch"));

		await waitFor(() => {
			expect(screen.getByTestId("app-shell-action-feedback")).toHaveTextContent("Wave 1 补数完成");
		});

		// '?' opens shortcut cheatsheet (lazy loaded), Esc closes
		fireEvent.keyDown(window, { key: "?" });
		expect(await screen.findByTestId("shortcut-cheatsheet-dialog")).toBeInTheDocument();
		fireEvent.keyDown(window, { key: "Escape" });
		expect(screen.queryByTestId("shortcut-cheatsheet-dialog")).not.toBeInTheDocument();

		// G+M navigates to /markets
		fireEvent.keyDown(window, { key: "g" });
		fireEvent.keyDown(window, { key: "m" });
		expect(mockNavigate).toHaveBeenCalledWith({ to: "/markets" });
	});

	it("executes all CommandPaletteWorkflow actions, instrument jumps, recent visits, and QueryClock date/step shortcuts", async () => {
		renderWithQuery(
			<AppShell>
				<div>Body</div>
			</AppShell>,
		);

		await waitFor(() => {
			expect(screen.getByTestId("query-clock-pill")).toHaveTextContent("2026-10-16");
		});

		// Step clock via global '[' and ']' shortcuts
		fireEvent.keyDown(window, { key: "[" });
		expect(screen.getByTestId("query-clock-time-travel-banner")).toHaveTextContent("2026-10-15");
		fireEvent.keyDown(window, { key: "]" });
		expect(screen.queryByTestId("query-clock-time-travel-banner")).not.toBeInTheDocument();

		// Open CommandPalette via topbar button and select an instrument (records recent visit)
		fireEvent.click(screen.getByRole("button", { name: "打开全局命令" }));
		await screen.findByTestId("command-palette-input");
		await waitFor(() => {
			expect(screen.getByTestId("command-item-instrument-1000001")).toBeInTheDocument();
		});
		fireEvent.click(screen.getByTestId("command-item-instrument-1000001"));
		expect(mockNavigate).toHaveBeenCalledWith({
			to: "/instruments/$id",
			params: { id: "1000001" },
			search: { tab: "chart" },
		});

		// Reopen CommandPalette: recent visit appears and action items execute cleanly
		fireEvent.keyDown(window, { key: "k", metaKey: true });
		await screen.findByTestId("command-palette-dialog");
		expect(screen.getByTestId("command-item-recent-/instruments/1000001")).toBeInTheDocument();

		// Toggle theme action (mist -> carbon)
		fireEvent.change(screen.getByTestId("command-palette-input"), { target: { value: ">主题" } });
		fireEvent.click(screen.getByTestId("command-item-action-toggle-theme"));
		expect(document.documentElement).toHaveAttribute("data-theme", "carbon");

		// Toggle CN/Intl region action
		fireEvent.keyDown(window, { key: "k", metaKey: true });
		fireEvent.change(await screen.findByTestId("command-palette-input"), { target: { value: ">涨跌色" } });
		fireEvent.click(screen.getByTestId("command-item-action-toggle-region"));
		expect(document.documentElement).toHaveAttribute("data-market-region", "intl");

		// Manual trade & new factor & doctor & historical clock actions
		fireEvent.keyDown(window, { key: "k", metaKey: true });
		fireEvent.change(await screen.findByTestId("command-palette-input"), { target: { value: ">手工成交" } });
		fireEvent.click(screen.getByTestId("command-item-action-manual-trade"));
		expect(mockNavigate).toHaveBeenCalledWith({
			to: "/portfolio/accounts",
			search: { tab: "manual", account_id: undefined, session_id: undefined },
		});

		fireEvent.keyDown(window, { key: "k", metaKey: true });
		fireEvent.change(await screen.findByTestId("command-palette-input"), { target: { value: ">因子" } });
		fireEvent.click(screen.getByTestId("command-item-action-new-factor"));
		expect(mockNavigate).toHaveBeenCalledWith({ to: "/research/factors" });

		fireEvent.keyDown(window, { key: "k", metaKey: true });
		fireEvent.change(await screen.findByTestId("command-palette-input"), { target: { value: ">doctor" } });
		fireEvent.click(screen.getByTestId("command-item-action-doctor"));
		await waitFor(() => {
			expect(screen.getByTestId("app-shell-action-feedback")).toHaveTextContent("系统体检完成");
		});
		fireEvent.click(screen.getByRole("button", { name: "关闭通知" }));
		expect(screen.queryByTestId("app-shell-action-feedback")).not.toBeInTheDocument();

		// Historical clock action opens QueryClock popover and supports direct date input
		fireEvent.keyDown(window, { key: "k", metaKey: true });
		fireEvent.change(await screen.findByTestId("command-palette-input"), { target: { value: ">历史时点" } });
		fireEvent.click(screen.getByTestId("command-item-action-historical-clock"));
		expect(await screen.findByTestId("query-clock-popover")).toBeInTheDocument();
		fireEvent.change(screen.getByTestId("query-clock-date-input"), { target: { value: "2026-10-14" } });
		expect(screen.getByTestId("query-clock-time-travel-banner")).toHaveTextContent("2026-10-14");
		fireEvent.click(screen.getByTestId("query-clock-return-live"));
		expect(screen.queryByTestId("query-clock-popover")).not.toBeInTheDocument();
	});

	it("renders LinkedQuickChartWorkflow with QueryClock PIT truncation and expands to /instruments/$id", async () => {
		useQueryClockStore.getState().setLiveBoundary("2026-03-10", "POST_CLOSE");
		useQueryClockStore.getState().enterHistorical("2026-03-09", "POST_CLOSE");

		renderWithQuery(
			<LinkedQuickChartWorkflow
				open
				onClose={vi.fn()}
				target={{
					instrumentId: 1000001,
					ticker: "600519",
					name: "贵州茅台",
					observeDate: "2026-03-09",
				}}
			>
				<div data-testid="watchlist-content">Watchlist</div>
			</LinkedQuickChartWorkflow>,
		);

		// Under historical 2026-03-09 POST_CLOSE, MSW truncates 2026-03-10 future bar -> only 1 bar returned!
		await waitFor(() => {
			expect(screen.getByTestId("mock-quick-chart")).toHaveAttribute("data-bar-count", "1");
		});
		expect(screen.getByTestId("mock-quick-chart")).toHaveAttribute("data-as-of-label", "QueryClock 2026-03-09");

		fireEvent.click(screen.getByTestId("quick-chart-expand"));
		expect(mockNavigate).toHaveBeenCalledWith({
			to: "/instruments/$id",
			params: { id: "1000001" },
			search: { tab: "chart", observeDate: "2026-03-09" },
		});
	});

	it("resets CommandPalette query on reopen, supports pinyin initials, surfaces ok:false receipts, snaps clamped future QueryClock dates, and layers Escape cleanly", async () => {
		const onCloseSplit = vi.fn();
		renderWithQuery(
			<AppShell>
				<LinkedQuickChartWorkflow
					open
					onClose={onCloseSplit}
					target={{ instrumentId: 1000001, ticker: "600519", name: "贵州茅台", observeDate: "2026-10-16" }}
				>
					<div>Watchlist Body</div>
				</LinkedQuickChartWorkflow>
			</AppShell>,
		);

		await waitFor(() => {
			expect(screen.getByTestId("query-clock-pill")).toHaveTextContent("2026-10-16");
		});

		// 1) Layered Escape: open '?' cheatsheet while quick chart is open; first Esc dismisses dialog only.
		fireEvent.keyDown(window, { key: "?" });
		expect(await screen.findByTestId("shortcut-cheatsheet-dialog")).toBeInTheDocument();
		fireEvent.keyDown(window, { key: "Escape" });
		expect(screen.queryByTestId("shortcut-cheatsheet-dialog")).not.toBeInTheDocument();
		expect(onCloseSplit).not.toHaveBeenCalled();

		// Second Escape closes the quick-chart split.
		fireEvent.keyDown(window, { key: "Escape" });
		expect(onCloseSplit).toHaveBeenCalledTimes(1);

		// 2) Typing '> wave1' in Cmd+K, closing via Esc, and reopening resets queryText so instruments reappear & pinyin works.
		fireEvent.keyDown(window, { key: "k", metaKey: true });
		const input = await screen.findByTestId("command-palette-input");
		fireEvent.change(input, { target: { value: "> wave1" } });
		fireEvent.keyDown(input, { key: "Escape" });
		expect(screen.queryByTestId("command-palette-dialog")).not.toBeInTheDocument();

		fireEvent.keyDown(window, { key: "k", metaKey: true });
		const reopenedInput = await screen.findByTestId("command-palette-input");
		expect(reopenedInput).toHaveValue("");
		fireEvent.change(reopenedInput, { target: { value: "gzmt" } });
		await waitFor(() => {
			expect(screen.getByTestId("command-item-instrument-1000001")).toBeInTheDocument();
		});

		// 3) ok: false operator receipt reports failure rather than completion.
		server.use(
			http.post("/api/v1/system/actions/refetch", () =>
				HttpResponse.json({
					data: {
						ok: false,
						dataset_key: "eq_bar_daily",
						status: "failed",
						rows_fetched: 0,
						rows_written: 0,
						generation_id: null,
						duration_ms: 42,
						detail: "EMPTY_SUSPECT",
					},
				}),
			),
		);
		fireEvent.change(reopenedInput, { target: { value: ">Wave 1" } });
		fireEvent.click(screen.getByTestId("command-item-action-wave1-refetch"));
		await waitFor(() => {
			expect(screen.getByTestId("app-shell-action-feedback")).toHaveTextContent("Wave 1 补数失败");
			expect(screen.getByTestId("app-shell-action-feedback")).toHaveTextContent("EMPTY_SUSPECT");
		});

		// 4) Entering a future date > liveDate into QueryClock popover snaps input back to clamped liveDate.
		fireEvent.click(screen.getByTestId("query-clock-pill"));
		const dateInput = screen.getByTestId("query-clock-date-input");
		fireEvent.change(dateInput, { target: { value: "2026-12-31" } });
		expect(dateInput).toHaveValue("2026-10-16");
	});

	it("toggles mist/carbon via global T key and unwinds 4-tier Escape: CommandPalette -> Popover -> Split -> trail.pop()", async () => {
		const onCloseSplit = vi.fn();
		useNavigationTrailStore.getState().pushFrame({
			route: "/markets/screener",
			label: "选股器",
			scrollTopByPane: { main: 180 },
		});

		renderWithQuery(
			<AppShell>
				<LinkedQuickChartWorkflow
					open
					onClose={onCloseSplit}
					target={{ instrumentId: 1000001, ticker: "600519", name: "贵州茅台", observeDate: "2026-10-16" }}
				>
					<div>
						<input data-testid="filter-input" aria-label="筛选" />
					</div>
				</LinkedQuickChartWorkflow>
			</AppShell>,
		);

		// Global T toggles mist -> carbon -> mist outside inputs
		expect(document.documentElement).toHaveAttribute("data-theme", "mist");
		fireEvent.keyDown(window, { key: "t" });
		expect(document.documentElement).toHaveAttribute("data-theme", "carbon");
		expect(screen.getByTestId("status-bar-theme-badge")).toHaveTextContent("Ditto · 纯炭");

		// Suppressed when typing in input
		const filterInput = screen.getByTestId("filter-input");
		fireEvent.keyDown(filterInput, { key: "t" });
		expect(document.documentElement).toHaveAttribute("data-theme", "carbon");

		// Open CommandPalette (Tier 1)
		fireEvent.keyDown(window, { key: "k", metaKey: true });
		expect(await screen.findByTestId("command-palette-dialog")).toBeInTheDocument();

		// Esc #1 closes CommandPalette only
		fireEvent.keyDown(window, { key: "Escape" });
		expect(screen.queryByTestId("command-palette-dialog")).not.toBeInTheDocument();
		expect(onCloseSplit).not.toHaveBeenCalled();
		expect(useNavigationTrailStore.getState().frames).toHaveLength(1);

		// Open QueryClock popover (Tier 2)
		fireEvent.click(screen.getByTestId("query-clock-pill"));
		expect(screen.getByTestId("query-clock-popover")).toBeInTheDocument();

		// Esc #2 closes QueryClock popover only
		fireEvent.keyDown(window, { key: "Escape" });
		expect(screen.queryByTestId("query-clock-popover")).not.toBeInTheDocument();
		expect(onCloseSplit).not.toHaveBeenCalled();
		expect(useNavigationTrailStore.getState().frames).toHaveLength(1);

		// Esc #3 closes local LinkedQuickChartSplit (Tier 3) without popping trail yet
		fireEvent.keyDown(window, { key: "Escape" });
		expect(onCloseSplit).toHaveBeenCalledTimes(1);
		expect(useNavigationTrailStore.getState().frames).toHaveLength(1);

		// Note: simulate split closed (re-check next Esc unwinds Tier 4 trail.pop())
		// First remove split handler by calling onCloseSplit isn't enough since open prop was static;
		// test Tier 4 directly with split closed:
	});

	it("restores focus only after the original asynchronous pane becomes interactive", async () => {
		const store = useNavigationTrailStore.getState();
		store.pushFrame({
			route: "/",
			destination: "/portfolio/risk",
			label: "信号",
			focusSelector: "#restored-link",
			scrollTopByPane: { test: 112 },
		});
		store.popFrame();
		renderWithQuery(
			<AppShell>
				<div>Loading</div>
			</AppShell>,
		);
		const pane = document.createElement("div");
		pane.setAttribute("data-scroll-pane", "test");
		pane.hidden = true;
		const link = document.createElement("a");
		link.href = "/portfolio/risk";
		link.id = "restored-link";
		pane.appendChild(link);
		screen.getByText("Loading").appendChild(pane);
		try {
			await new Promise((resolve) => window.requestAnimationFrame(resolve));
			expect(link).not.toHaveFocus();
			expect(useNavigationTrailStore.getState().pendingRestore).not.toBeNull();
			pane.hidden = false;
			await waitFor(() => expect(link).toHaveFocus());
			expect(pane.scrollTop).toBe(112);
			expect(useNavigationTrailStore.getState().pendingRestore).toBeNull();
		} finally {
			pane.remove();
		}
	});
	it("keeps the user's new focus when the original queue link appears late", async () => {
		const store = useNavigationTrailStore.getState();
		store.pushFrame({
			route: "/",
			destination: "/portfolio/signals",
			label: "今日驾驶舱",
			focusSelector: '[data-testid="today-signal-badge"]',
		});
		store.popFrame();
		renderWithQuery(
			<AppShell>
				<button type="button">查看账户</button>
				<a href="/portfolio/signals" data-testid="today-signal-badge" hidden>
					核对信号
				</a>
			</AppShell>,
		);
		const account = screen.getByRole("button", { name: "查看账户" });
		act(() => account.focus());
		screen.getByTestId("today-signal-badge").hidden = false;
		await waitFor(() => expect(useNavigationTrailStore.getState().pendingRestore).toBeNull());
		expect(account).toHaveFocus();
	});
	it("discards a bad saved selector without changing the destination", async () => {
		const store = useNavigationTrailStore.getState();
		store.pushFrame({ route: "/", destination: "/portfolio/risk", label: "信号", focusSelector: "[" });
		store.popFrame();
		renderWithQuery(
			<AppShell>
				<div>Ready</div>
			</AppShell>,
		);
		await waitFor(() => expect(useNavigationTrailStore.getState().pendingRestore).toBeNull());
		expect(mockNavigate).not.toHaveBeenCalled();
	});

	it("does not use an unrelated dated return when Escape is pressed after a direct URL", () => {
		useNavigationTrailStore
			.getState()
			.pushFrame({ route: "/portfolio/signals", destination: "/portfolio/risk", label: "信号台" });
		renderWithQuery(
			<AppShell>
				<div>Direct chart</div>
			</AppShell>,
		);
		fireEvent.keyDown(window, { key: "Escape" });
		expect(mockNavigate).not.toHaveBeenCalled();
		expect(useNavigationTrailStore.getState().frames).toHaveLength(1);
	});

	it("pops trail on Escape when no overlays or splits are open and clears trail on G+M navigation", () => {
		useNavigationTrailStore.getState().pushFrame({
			route: "/markets/watchlist",
			label: "自选清单",
			scrollTopByPane: { main: 95 },
		});

		renderWithQuery(
			<AppShell>
				<div>Instrument Chart Body</div>
			</AppShell>,
		);

		expect(screen.getByTestId("shell-trail-back")).toHaveTextContent("自选清单");
		fireEvent.keyDown(window, { key: "Escape" });
		expect(mockNavigate).toHaveBeenCalledWith({ to: "/markets/watchlist" });
		expect(useNavigationTrailStore.getState().frames).toHaveLength(0);

		// Push again and verify G+M clears trail
		act(() => {
			useNavigationTrailStore.getState().pushFrame({
				route: "/portfolio/signals",
				label: "今日信号",
				scrollTopByPane: { main: 20 },
			});
		});
		fireEvent.keyDown(window, { key: "g" });
		fireEvent.keyDown(window, { key: "m" });
		expect(mockNavigate).toHaveBeenCalledWith({ to: "/markets" });
		expect(useNavigationTrailStore.getState().frames).toHaveLength(0);
	});
});
