import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { createElement, type ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { upsertSignalPlan } from "@/entities/account";
import { useQueryClockStore } from "@/features/shell";
import { attachGlobalShortcuts } from "@/lib/keyboard-registry";
import { instrumentsHandlers } from "@/mocks/handlers/instruments";
import { server } from "@/test/setup-msw";
import { fetchInstrumentRiskProfile } from "../api/instrument-risk";
import { InstrumentHubPage } from "./instrument-hub-page";

let mockRouteId = "1000001";

vi.mock("@tanstack/react-router", async () => {
	const actual = await vi.importActual<typeof import("@tanstack/react-router")>("@tanstack/react-router");
	return {
		...actual,
		Link: ({ to, children, ...rest }: { to: string; children?: ReactNode; [k: string]: unknown }) => (
			<a href={to} {...rest}>
				{children}
			</a>
		),
		useParams: () => ({ id: mockRouteId }),
	};
});

vi.mock("@/components/chart", () => ({
	ChartCockpit: (props: unknown) =>
		createElement("div", {
			"data-testid": "cockpit-stub",
			"data-chart-aria": (props as { ariaLabel: string }).ariaLabel,
		}),
}));

function createWrapper() {
	const qc = new QueryClient({
		defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false } },
	});
	return ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>;
}

describe("InstrumentHubPage v2 (Batch 1B-2 P4)", () => {
	beforeEach(() => {
		mockRouteId = "1000001";
		window.localStorage.clear();
		useQueryClockStore.getState().reset();
		useQueryClockStore.getState().setLiveBoundary("2026-12-15", "POST_CLOSE");
		server.use(...instrumentsHandlers);
	});

	it("keeps an earlier signal clock local to the chart and header and locks writes", async () => {
		useQueryClockStore.getState().setLiveBoundary("2026-12-16", "PRE_OPEN");
		await upsertSignalPlan({
			plan_id: "earlier",
			signal_id: "earlier-s",
			account_id: "manual-a",
			signal_date: "2026-12-15",
			basis_close_date: "2026-12-14",
			earliest_executable_date: "2026-12-15",
			instrument_id: 1000001,
			side: "sell",
			planned_shares: 700,
			plan_price: 60,
			stop_price: 55,
			status: "pending",
		});
		const reads: URLSearchParams[] = [];
		server.use(
			http.get("/api/v1/portfolio/accounts/manual-a/ledger", ({ request }) => {
				const q = new URL(request.url).searchParams;
				if (
					q.get("ledger_view") !== "historical" ||
					q.get("as_of_date") !== "2026-12-15" ||
					q.get("phase") !== "POST_CLOSE"
				)
					return HttpResponse.error();
				return HttpResponse.json({
					data: {
						snapshot: {
							account_id: "manual-a",
							account_kind: "manual",
							as_of: "2026-12-15",
							ledger_hash: "account-ledger:sha256:189c7d3e5f284f55",
						},
					},
				});
			}),
			http.get("/api/v1/portfolio/signal-plans", ({ request }) => {
				reads.push(new URL(request.url).searchParams);
			}),
		);
		const returnTo =
			"/portfolio/signals?signal_id=earlier-s&account_id=manual-a&plan_id=earlier&plan_version=1&signal_date=2026-12-15&as_of_date=2026-12-15&phase=POST_CLOSE&historical=1";
		render(
			<InstrumentHubPage
				search={{
					tab: "chart",
					source: "signals",
					account_id: "manual-a",
					plan_id: "earlier",
					plan_version: 1,
					observeDate: "2026-12-15",
					returnTo,
				}}
			/>,
			{ wrapper: createWrapper() },
		);
		await screen.findByTestId("instrument-meta-plan-progress");
		expect(reads.map((read) => [read.get("as_of_date"), read.get("phase")])).toEqual([["2026-12-15", "POST_CLOSE"]]);
		expect(await screen.findByTestId("chart-decision-rail")).toHaveTextContent("历史只读");
		expect(useQueryClockStore.getState().mode).toBe("live");
		fireEvent.click(screen.getByTestId("chart-dual-object-switch-btn"));
		expect(await screen.findByTestId("chart-save-observation-btn")).toBeDisabled();
	});

	it("renders controlled tabs with bidirectional ?tab= sync, naked K-line primary first, W watchlist toggle, and deduplicated PIT fundamentals tab", async () => {
		const user = userEvent.setup();
		const onTabChange = vi.fn();
		const { rerender } = render(<InstrumentHubPage search={{ tab: "overview" }} onTabChange={onTabChange} />, {
			wrapper: createWrapper(),
		});

		// Legacy "overview" normalizes to "chart" so naked K-line chart is primary visual first
		expect(await screen.findByTestId("cockpit-stub")).toBeInTheDocument();
		expect(screen.queryByRole("tab", { name: "概览" })).toBeNull();
		expect(screen.getByRole("tab", { name: "行情" })).toHaveAttribute("aria-selected", "true");

		// Press W global shortcut toggles watchlist on and off
		fireEvent.keyDown(window, { key: "w" });
		expect(screen.getByText(/已加入自选股/)).toBeInTheDocument();
		fireEvent.keyDown(window, { key: "w" });
		expect(screen.getByText(/已移出自选股/)).toBeInTheDocument();

		// Click fundamentals tab -> triggers controlled onTabChange("fundamentals")
		await user.click(screen.getByRole("tab", { name: "财务与事件" }));
		expect(onTabChange).toHaveBeenCalledWith("fundamentals");

		// External search.tab update reflects immediately (controlled Tabs!)
		rerender(<InstrumentHubPage search={{ tab: "fundamentals" }} onTabChange={onTabChange} />);
		expect(screen.getByRole("tab", { name: "财务与事件" })).toHaveAttribute("aria-selected", "true");
		const fundamentals = await screen.findByTestId("instrument-fundamentals-ttm");
		expect(fundamentals).toBeInTheDocument();
		expect(await screen.findByText("2026-09-30")).toBeInTheDocument();
		// Decimal TTM ratios scale by 100 under (%) headers (0.246 -> 24.60, 0.912 -> 91.20)
		expect(fundamentals).toHaveTextContent("24.60");
		expect(fundamentals).toHaveTextContent("91.20");
		expect(await screen.findByText("首发限售股东甲")).toBeInTheDocument();
		expect(screen.getByText(/股份回购/)).toBeInTheDocument();
		// Earnings forecast events rendered in fundamentals structured events with decimal -> % scaling
		expect(fundamentals).toHaveTextContent("业绩预告与快报（1）");
		expect(fundamentals).toHaveTextContent("+12.5%~+18.0%");
	});

	it.each(["chart", "fundamentals"] as const)("keeps distinct buyback disclosures in %s", async (tab) => {
		const profile = await fetchInstrumentRiskProfile(mockRouteId);
		const event = { ann_date: "2026-12-03", proc: "实施 · 披露关系待核", amount: 1500, vol: 100 };
		server.use(
			http.get("/api/v1/instruments/:id/risk-profile", () =>
				HttpResponse.json({
					data: {
						...profile,
						repurchase_events: [
							{ ...event, end_date: "2026-12-01" },
							{ ...event, end_date: "2026-12-02" },
							{ ...event, amount: null, vol: null, exp_date: "2027-11-30" },
							{ ...event, amount: 0, vol: 0, exp_date: "2027-12-02" },
						],
					},
				}),
			),
		);
		render(<InstrumentHubPage search={{ tab }} />, { wrapper: createWrapper() });
		if (tab === "chart") fireEvent.click(await screen.findByTestId("risk-pill-holder-trade"));
		expect(await screen.findAllByText(/披露关系待核/)).toHaveLength(4);
		expect(screen.getByText(/进度截至 2026-12-01/)).toHaveTextContent("金额 1,500 元");
		expect(screen.getByText(/进度截至 2026-12-02/)).toHaveTextContent("数量 100 股");
		expect(screen.getByText(/期限至 2027-11-30/)).toHaveTextContent("金额待核");
		expect(screen.getByText(/期限至 2027-12-02/)).toHaveTextContent("金额 0 元");
	});

	it.each([0.035714, null])("keeps each unlock day separate including missing ratios (%s)", async (ratio) => {
		const profile = await fetchInstrumentRiskProfile(mockRouteId);
		const event = { ann_date: "2026-12-02", holder_name: "甲", share_type: "首发" };
		server.use(
			http.get("/api/v1/instruments/:id/risk-profile", () =>
				HttpResponse.json({
					data: {
						...profile,
						share_float_events: [
							{ ...event, float_date: "2026-12-18", float_share: 50, float_ratio: 0.049999 },
							{ ...event, float_date: "2026-12-21", float_share: null, float_ratio: ratio },
						],
					},
				}),
			),
		);
		render(<InstrumentHubPage search={{ tab: "chart" }} />, { wrapper: createWrapper() });
		const pill = await screen.findByTestId("risk-pill-share-float");
		expect(pill).toHaveTextContent(ratio === null ? "占比待核" : "单日最高 4.9999%");
		fireEvent.click(pill);
		const details = screen.getByTestId("risk-minefield-detail");
		expect(details).toHaveTextContent("50 股（4.9999%）");
		expect(details).toHaveTextContent(ratio === null ? "— 股（—）" : "— 股（3.5714%）");
	});

	it("displays structured 30-day risk-minefield pills and expands/collapses all 3 categories", async () => {
		const user = userEvent.setup();
		render(<InstrumentHubPage search={{ tab: "chart" }} />, { wrapper: createWrapper() });

		const unlockPill = await screen.findByTestId("risk-pill-share-float");
		expect(unlockPill).toHaveTextContent("解禁");
		expect(unlockPill).toHaveTextContent("3.20%");
		const holderPill = screen.getByTestId("risk-pill-holder-trade");
		expect(holderPill).toHaveTextContent("增减持");
		const earningsPill = screen.getByTestId("risk-pill-earnings");
		expect(earningsPill).toHaveTextContent("业绩");

		// Expand share_float -> holder_trade -> earnings -> collapse via 收起 button
		await user.click(unlockPill);
		expect(screen.getByTestId("risk-minefield-detail")).toHaveTextContent("首发限售股东甲");

		await user.click(holderPill);
		const holderDetail = screen.getByTestId("risk-minefield-detail");
		expect(holderDetail).toHaveTextContent("减持");
		expect(holderDetail).toHaveTextContent("股份回购");

		await user.click(earningsPill);
		const earningsDetail = screen.getByTestId("risk-minefield-detail");
		expect(earningsDetail).toHaveTextContent("业绩预告");
		expect(earningsDetail).toHaveTextContent("净利变动 +12.5% ~ +18.0%");

		await user.click(screen.getByRole("button", { name: "收起" }));
		expect(screen.queryByTestId("risk-minefield-detail")).toBeNull();
	});

	it("renders non-blocking adj_status quarantine disclosure banner linking to /system", async () => {
		const user = userEvent.setup();
		mockRouteId = "1000002";
		render(<InstrumentHubPage search={{ tab: "chart" }} />, { wrapper: createWrapper() });

		const banner = await screen.findByTestId("instrument-quarantine-banner");
		expect(banner).toHaveTextContent("复权异常已隔离");
		expect(banner).toHaveTextContent("12-09");
		expect(banner).toHaveTextContent("ADJ_FACTOR_UNEXPLAINED_JUMP");
		expect(screen.getByRole("link", { name: /系统隔离表/ })).toHaveAttribute("href", "/system");
		await user.click(screen.getByTestId("quarantine-anomaly-toggle"));
		expect(screen.getByTestId("quarantine-anomaly-drawer")).toHaveTextContent("2026-12-09");
		fireEvent.keyDown(window, { key: "Escape" });
		expect(screen.queryByTestId("quarantine-anomaly-drawer")).toBeNull();
	});

	it("keeps the live ETF clock on both the daily chart and NAV risk, including a manual rollback", async () => {
		mockRouteId = "1000004";
		const clock = useQueryClockStore.getState();
		clock.reset();
		const reads: string[] = [];
		for (const endpoint of ["risk-profile", "chart"]) {
			server.use(
				http.get(`/api/v1/instruments/:id/${endpoint}`, ({ request }) => {
					const q = new URL(request.url).searchParams;
					reads.push(`${endpoint} ${q.get("as_of_date")} ${q.get("phase")}`);
				}),
			);
		}
		render(<InstrumentHubPage search={{ tab: "chart", observeDate: "2026-12-23" }} />, { wrapper: createWrapper() });
		await screen.findByText(/等待业务时钟/);
		expect(reads).toEqual([]);
		act(() => clock.setLiveBoundary("2026-12-23", "PRE_OPEN"));
		await screen.findByTestId("instrument-qdii-lag-badge");
		const pair = (when: string) => [`risk-profile ${when}`, `chart ${when}`];
		await vi.waitFor(() => expect(reads).toEqual(expect.arrayContaining(pair("2026-12-23 PRE_OPEN"))));
		act(() => clock.enterHistorical("2026-12-22", "POST_CLOSE"));
		await vi.waitFor(() => expect(reads).toEqual(expect.arrayContaining(pair("2026-12-22 POST_CLOSE"))));
	});

	it("renders cross-border QDII NAV lag and clear risk pills for clean ETFs", async () => {
		mockRouteId = "1000004";
		render(<InstrumentHubPage search={{ tab: "chart" }} />, { wrapper: createWrapper() });

		const qdiiBadge = await screen.findByTestId("instrument-qdii-lag-badge");
		expect(qdiiBadge).toHaveTextContent("QDII 滞后 T-2");
		expect(qdiiBadge).toHaveTextContent("2026-12-09");
		expect(qdiiBadge).toHaveTextContent("+1.85%");
		expect(screen.getByTestId("risk-pills-clear")).toBeInTheDocument();
	});

	it("collapses an instrument missing from the master table into one recovery state and starts no secondary request", async () => {
		mockRouteId = "1000009";
		const measure = vi.spyOn(performance, "measure");
		const paths: string[] = [];
		const onRequest = ({ request }: { request: Request }) => {
			paths.push(new URL(request.url).pathname);
		};
		server.events.on("request:start", onRequest);
		try {
			render(<InstrumentHubPage search={{ tab: "chart" }} />, { wrapper: createWrapper() });

			const missing = await screen.findByTestId("instrument-missing");
			expect(missing).toHaveTextContent("标的主表里没有这只标的");
			expect(missing).toHaveTextContent("#1000009");
			// Every dependent view would have fetched on mount, before identity resolved.
			expect(paths).toEqual(["/api/v1/instruments/1000009"]);
			expect(measure).toHaveBeenCalledWith(
				"ditto.instrument",
				expect.objectContaining({
					detail: expect.objectContaining({
						business: "expected_missing",
						page: "empty",
						attempts: [expect.objectContaining({ status: 404 })],
					}),
				}),
			);
			expect(screen.getAllByTestId("instrument-missing")).toHaveLength(1);
			expect(screen.queryAllByTestId("error-state-icon")).toHaveLength(0);
			expect(screen.queryByTestId("cockpit-stub")).toBeNull();
			expect(screen.getByRole("button", { name: "返回上一页（Esc）" })).toBeInTheDocument();
			// The label promises Esc: exactly one back, and the shell's trail fallback (mounted first) is not reached.
			const fallbackTrailPop = vi.fn(() => true);
			const detachFallback = attachGlobalShortcuts({ priority: "fallback", onEscape: fallbackTrailPop });
			const back = vi.spyOn(window.history, "back").mockImplementation(() => {});
			try {
				fireEvent.keyDown(window, { key: "Escape" });
				expect(back).toHaveBeenCalledOnce();
				expect(fallbackTrailPop).not.toHaveBeenCalled();
				// Holding the key auto-repeats: one press is still one step back.
				fireEvent.keyDown(window, { key: "Escape", repeat: true });
				expect(back).toHaveBeenCalledOnce();
				// A modal (the command palette) unwinds first and leaves the page in place.
				const closePalette = vi.fn(() => true);
				const detachModal = attachGlobalShortcuts({ priority: "modal", onEscape: closePalette });
				fireEvent.keyDown(window, { key: "Escape" });
				expect(closePalette).toHaveBeenCalledOnce();
				expect(back).toHaveBeenCalledOnce();
				detachModal();
			} finally {
				back.mockRestore();
				detachFallback();
			}
			expect(screen.getByRole("link", { name: "前往系统页" })).toHaveAttribute("href", "/system");

			// The watchlist shortcut is a dead control for an unknown instrument.
			fireEvent.keyDown(window, { key: "w" });
			expect(window.localStorage.getItem("ditto.market-watchlist.v1")).toBeNull();
		} finally {
			measure.mockRestore();
			server.events.removeListener("request:start", onRequest);
		}
	});

	it("shows one retryable error while the identity lookup itself fails", async () => {
		let failIdentity = true;
		const measure = vi.spyOn(performance, "measure");
		const paths: string[] = [];
		const onRequest = ({ request }: { request: Request }) => {
			paths.push(new URL(request.url).pathname);
		};
		server.events.on("request:start", onRequest);
		server.use(
			http.get("/api/v1/instruments/:id", ({ params }) => {
				if (failIdentity) return HttpResponse.json({ detail: "database is locked" }, { status: 500 });
				return HttpResponse.json({
					data: {
						asset_class: "stock",
						exchange: "SSE",
						instrument_id: Number(params["id"]),
						is_active: true,
						list_date: "2001-08-27",
						name: "贵州茅台",
						ticker: "600519",
					},
				});
			}),
		);
		try {
			render(<InstrumentHubPage search={{ tab: "chart" }} />, { wrapper: createWrapper() });

			expect(await screen.findByText("标的身份读取失败")).toBeInTheDocument();
			expect(screen.getAllByTestId("error-state-icon")).toHaveLength(1);
			expect(paths).toEqual(["/api/v1/instruments/1000001"]);

			failIdentity = false;
			fireEvent.click(screen.getByRole("button", { name: "重试" }));
			expect(await screen.findByTestId("cockpit-stub")).toBeInTheDocument();
			expect(measure).toHaveBeenCalledWith(
				"ditto.instrument",
				expect.objectContaining({
					detail: expect.objectContaining({
						business: "ready",
						page: "usable",
						recoveredMs: expect.any(Number),
						attempts: [
							expect.objectContaining({ status: 500, retry: "initial" }),
							expect.objectContaining({ status: 200, retry: "user" }),
						],
					}),
				}),
			);
		} finally {
			measure.mockRestore();
			server.events.removeListener("request:start", onRequest);
		}
	});

	it("keeps a known instrument on the page when a background identity refetch fails", async () => {
		let failRefetch = false;
		server.use(
			http.get("/api/v1/instruments/:id", () => {
				if (failRefetch) return HttpResponse.json({ detail: "database is locked" }, { status: 500 });
				return HttpResponse.json({
					data: {
						asset_class: "stock",
						exchange: "SSE",
						instrument_id: 1000001,
						is_active: true,
						list_date: "2001-08-27",
						name: "贵州茅台",
						ticker: "600519",
					},
				});
			}),
		);
		const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
		render(<InstrumentHubPage search={{ tab: "chart" }} />, {
			wrapper: ({ children }) => <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>,
		});
		expect(await screen.findByTestId("cockpit-stub")).toBeInTheDocument();

		failRefetch = true;
		await act(() => queryClient.refetchQueries());
		expect(screen.getByTestId("cockpit-stub")).toBeInTheDocument();
		expect(screen.queryByText("标的身份读取失败")).toBeNull();
	});

	it("handles fundamentals error retry and empty state cleanly", async () => {
		let failFirst = true;
		server.use(
			http.get("*/api/v1/instruments/:id/fundamentals", () => {
				if (failFirst) {
					failFirst = false;
					return HttpResponse.json({ detail: "pit error" }, { status: 500 });
				}
				return HttpResponse.json({
					success: true,
					data: { instrument_id: 1000001, total: 0, rows: [] },
				});
			}),
		);

		render(<InstrumentHubPage search={{ tab: "fundamentals" }} />, { wrapper: createWrapper() });
		expect(await screen.findByText("PIT 财务指标读取失败")).toBeInTheDocument();
		fireEvent.click(screen.getByRole("button", { name: /重试/ }));
		expect(await screen.findByText(/暂无可见 PIT 财务指标记录/)).toBeInTheDocument();
	});

	it("computes valid start_date <= end_date on >3Y historical & leap-day clocks, forwards observeDate to risk-profile, and displays newest quarters first", async () => {
		const fundamentalRequests: Array<{ start: string | null; end: string | null; asOf: string | null }> = [];
		const riskRequests: Array<{ asOf: string | null; phase: string | null }> = [];
		const ascending14Quarters = Array.from({ length: 14 }, (_, idx) => {
			const year = 2021 + Math.floor(idx / 4);
			const monthDay = ["03-31", "06-30", "09-30", "12-31"][idx % 4]!;
			return {
				end_date: `${year}-${monthDay}`,
				f_ann_date: `${year}-${monthDay}`,
				roe_ttm: 0.1 + idx * 0.005,
				gross_margin: 0.4,
				revenue_yoy_q: 0.08,
				net_profit_yoy_q: 0.1,
			};
		});

		server.use(
			http.get("*/api/v1/instruments/:id/fundamentals", ({ request }) => {
				const params = new URL(request.url).searchParams;
				fundamentalRequests.push({
					start: params.get("start_date"),
					end: params.get("end_date"),
					asOf: params.get("as_of_date"),
				});
				return HttpResponse.json({
					success: true,
					data: { read_semantics: "pit_asof", rows: ascending14Quarters },
				});
			}),
			http.get("*/api/v1/instruments/:id/risk-profile", ({ request }) => {
				const params = new URL(request.url).searchParams;
				riskRequests.push({ asOf: params.get("as_of_date"), phase: params.get("phase") });
				return HttpResponse.json({
					success: true,
					data: {
						clock: { as_of_date: params.get("as_of_date") ?? "2024-02-29", phase: params.get("phase") ?? "POST_CLOSE" },
						data_available: true,
						window_days: 30,
						instrument_id: 1000001,
						ticker: "600519.SH",
						name: "贵州茅台",
						asset_class: "stock",
						exchange: "SSE",
						board: "主板",
						etf_category: null,
						settlement_cycle: 1,
						limit_pct: 0.1,
						nav_lag_days: null,
						nav_as_of_date: null,
						nav_premium_rate: null,
						lagged_premium_rate: null,
						latest_trade_date: "2024-02-29",
						latest_close: 1500,
						is_st: false,
						is_suspended: false,
						adj_status: "OK",
						is_quarantined: false,
						quarantine_reasons: [],
						risk_level: "normal",
						risk_flags: [],
						share_float_events: [],
						holder_trade_events: [],
						repurchase_events: [],
						earnings_events: [],
						open_dq_anomalies: [],
					},
				});
			}),
		);

		// Historical leap day >2.5Y ago (2024-02-29): start_date must be valid ISO "2021-03-01", NOT "2021-02-29"
		act(() => {
			useQueryClockStore.getState().enterHistorical("2024-02-29", "POST_CLOSE");
		});
		const { rerender } = render(<InstrumentHubPage search={{ tab: "fundamentals" }} />, {
			wrapper: createWrapper(),
		});

		expect(await screen.findByTestId("instrument-meta-price")).toHaveTextContent(/收盘.*1,?500/);
		// Newest quarter (2024-06-30) MUST appear first even though backend sent 14 rows ascending
		expect((await screen.findAllByText("2024-06-30")).length).toBeGreaterThan(0);
		const container = screen.getByTestId("instrument-fundamentals-ttm");
		expect(container.querySelector("tbody tr")).toHaveTextContent("2024-06-30");
		expect(container).not.toHaveTextContent("2021-03-31");
		expect(fundamentalRequests.at(-1)).toEqual({
			start: "2021-03-01",
			end: "2024-02-29",
			asOf: "2024-02-29",
		});

		// Historical date >4Y ago (2022-06-30) with observeDate earlier (2022-05-15): start <= end and observeDate forwarded
		act(() => {
			useQueryClockStore.getState().enterHistorical("2022-06-30", "POST_CLOSE");
		});
		rerender(<InstrumentHubPage search={{ tab: "fundamentals", observeDate: "2022-05-15" }} />);
		await vi.waitFor(() => {
			expect(fundamentalRequests.at(-1)).toEqual({
				start: "2019-05-15",
				end: "2022-05-15",
				asOf: "2022-05-15",
			});
			expect(riskRequests.some((r) => r.asOf === "2022-05-15")).toBe(true);
		});
	});

	it("fails closed on risk-profile error with retry buttons and resets expanded risk drawer on route $id switch", async () => {
		const user = userEvent.setup();
		const { rerender } = render(<InstrumentHubPage search={{ tab: "chart" }} />, { wrapper: createWrapper() });

		// Expand share-float drawer on 1000001
		await user.click(await screen.findByTestId("risk-pill-share-float"));
		expect(screen.getByTestId("risk-minefield-detail")).toBeInTheDocument();

		// Switch $id -> expanded drawer resets cleanly
		mockRouteId = "1000002";
		rerender(<InstrumentHubPage search={{ tab: "chart" }} />);
		expect(screen.queryByTestId("risk-minefield-detail")).toBeNull();

		// Risk profile 500 -> explicit fail-closed alert in meta strip & ErrorState in fundamentals tab
		let failRisk = true;
		server.use(
			http.get("*/api/v1/instruments/:id/risk-profile", () => {
				if (failRisk) {
					failRisk = false;
					return HttpResponse.json({ detail: "risk service error" }, { status: 500 });
				}
				return HttpResponse.json({ detail: "still failing" }, { status: 500 });
			}),
		);
		mockRouteId = "1000003";
		rerender(<InstrumentHubPage search={{ tab: "fundamentals" }} />);
		expect(await screen.findByTestId("instrument-risk-error")).toBeInTheDocument();
		expect(await screen.findByText("结构化事件档案读取失败")).toBeInTheDocument();
	});

	it("renders multiple same-day holder_trade events with distinct keys and stage badges without React duplicate-key warnings", async () => {
		const errorSpy = vi.spyOn(console, "error").mockImplementation(() => {});
		server.use(
			http.get("*/api/v1/instruments/:id/risk-profile", () =>
				HttpResponse.json({
					data: {
						clock: { as_of_date: "2026-12-11", phase: "POST_CLOSE" },
						data_available: true,
						window_days: 30,
						instrument_id: 1000001,
						ticker: "600519.SH",
						name: "贵州茅台",
						asset_class: "stock",
						exchange: "SSE",
						board: "main",
						etf_category: null,
						settlement_cycle: 1,
						limit_pct: 0.1,
						nav_lag_days: null,
						nav_as_of_date: null,
						nav_premium_rate: null,
						lagged_premium_rate: null,
						latest_trade_date: "2026-12-11",
						latest_close: 1528.5,
						is_st: false,
						is_suspended: false,
						adj_status: "OK",
						is_quarantined: false,
						quarantine_reasons: [],
						risk_level: "elevated",
						risk_flags: ["INSIDER_REDUCTION"],
						share_float_events: [],
						holder_trade_events: [
							{
								ann_date: "2026-12-05",
								holder_name: "大股东乙",
								holder_type: "C",
								in_de: "DE",
								change_vol: 5_000_000,
								change_ratio: 0.025,
								after_share: null,
								after_ratio: null,
								avg_price: null,
								begin_date: null,
								close_date: "2027-03-05",
								trade_stage: "plan",
							},
							{
								ann_date: "2026-12-05",
								holder_name: "大股东乙",
								holder_type: "C",
								in_de: "DE",
								change_vol: 1_000_000,
								change_ratio: 0.005,
								after_share: 50_000_000,
								after_ratio: 0.125,
								avg_price: 1510.0,
								begin_date: "2026-12-01",
								close_date: "2026-12-02",
								trade_stage: "actual",
							},
							{
								ann_date: "2026-12-05",
								holder_name: "大股东乙",
								holder_type: "C",
								in_de: "DE",
								change_vol: 1_500_000,
								change_ratio: 0.0075,
								after_share: 48_500_000,
								after_ratio: 0.121,
								avg_price: 1520.0,
								begin_date: "2026-12-03",
								close_date: "2026-12-04",
								trade_stage: "actual",
							},
						],
						repurchase_events: [],
						earnings_events: [],
						open_dq_anomalies: [],
					},
				}),
			),
		);
		const user = userEvent.setup();
		try {
			render(<InstrumentHubPage search={{ tab: "fundamentals" }} />, { wrapper: createWrapper() });
			const holderPill = await screen.findByTestId("risk-pill-holder-trade");
			expect(holderPill).toHaveTextContent("增减持 3");
			await user.click(holderPill);
			const detail = screen.getByTestId("risk-minefield-detail");
			expect(detail).toHaveTextContent("减持计划");
			expect(detail).toHaveTextContent("实际减持");
			const fundamentals = screen.getByTestId("instrument-fundamentals-ttm");
			expect(fundamentals).toHaveTextContent("减持计划");
			expect(fundamentals).toHaveTextContent("实际减持");
			const duplicateKeyWarnings = errorSpy.mock.calls.filter((args) =>
				args.some((arg) => typeof arg === "string" && arg.includes("same key")),
			);
			expect(duplicateKeyWarnings).toHaveLength(0);
		} finally {
			errorSpy.mockRestore();
		}
	});
});
