import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { type ReactNode, useEffect } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { ChartCockpitProps } from "@/components/chart";
import { bookSignalPlanLeg, confirmSignalPlanLeg, upsertSignalPlan, vetoSignalPlan } from "@/entities/account";
import { screenerVisitKeys } from "@/entities/instrument";
import { useNavigationTrailStore } from "@/features/navigation";
import { useQueryClockStore } from "@/features/shell";
import { attachGlobalShortcuts } from "@/lib/keyboard-registry";
import { server } from "@/test/setup-msw";
import { InstrumentChartView } from "./instrument-chart-view";
import { InstrumentMetaStrip } from "./instrument-meta-strip";

const router = vi.hoisted(() => ({ navigate: vi.fn(), active: false }));
vi.mock("@tanstack/react-router", async () => ({
	...(await vi.importActual<typeof import("@tanstack/react-router")>("@tanstack/react-router")),
	useRouter: () => (router.active ? router : null),
}));

vi.mock("@/components/chart", async () => {
	const actual = await vi.importActual<typeof import("@/components/chart")>("@/components/chart");
	return {
		...actual,
		ChartCockpit: function TestChart({
			chartId,
			height,
			series,
			referenceLines,
			trialLevels,
			priceLabels,
			identity,
			initialView,
			onViewClose,
		}: {
			readonly initialView?: ChartCockpitProps["initialView"];
			readonly onViewClose?: ChartCockpitProps["onViewClose"];
			readonly chartId: string;
			readonly height?: number;
			readonly series: readonly { readonly bars: readonly unknown[] }[];
			readonly trialLevels?: {
				readonly entryLabel?: string;
				readonly onTrialLevelChange?: (kind: "entry", value: number) => void;
			} | null;
			readonly referenceLines?: readonly { readonly id: string; readonly label: string }[];
			readonly priceLabels?: readonly { readonly id: string; readonly label: string; readonly valueText: string }[];
			readonly identity: { readonly period?: string | null };
		}) {
			useEffect(
				() => () =>
					onViewClose?.({
						seriesDatasetKey: "fixture",
						range: { from: -12.5, to: 2.1 },
						pinnedTime: 1773100800,
					}),
				[onViewClose],
			);
			return (
				<div
					data-view={JSON.stringify(initialView)}
					data-testid={`mock-cockpit-${chartId}`}
					data-chart-interaction-contract={chartId}
					style={{ height }}
					data-period={identity.period ?? ""}
					data-bar-count={String(series[0]?.bars.length ?? 0)}
					data-ref-labels={(referenceLines ?? []).map((l) => l.label).join("|")}
					data-price-labels={(priceLabels ?? []).map((l) => `${l.label} ${l.valueText}`).join("|")}
				>
					<button type="button" onClick={() => trialLevels?.onTrialLevelChange?.("entry", 60.01)}>
						微调{trialLevels?.entryLabel}
					</button>
				</div>
			);
		},
	};
});

function createWrapper(client = new QueryClient({ defaultOptions: { queries: { retry: false } } })) {
	return ({ children }: { children: ReactNode }) => (
		<QueryClientProvider client={client}>{children}</QueryClientProvider>
	);
}

afterEach(() => {
	router.active = false;
	router.navigate.mockClear();
	server.resetHandlers();
	useQueryClockStore.getState().reset();
});

describe("InstrumentChartView & MetaStrip Stage N3B — Dual-Object In-Place Switch, SQLite Observation, Focus Mode F & Plan Progress Sync", () => {
	it("历史钟打开更早的即时筛选只接受该行的原命中，不借最新已存结果", async () => {
		const date = "2026-06-01";
		const day = "2026-06-05";
		useQueryClockStore.getState().enterHistorical(day, "POST_CLOSE");
		const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
		const wrapper = createWrapper(client);
		const visitKey = (visit: string) =>
			screenerVisitKeys.visit(visit, 1000001, screenerVisitKeys.clock("historical", day, "POST_CLOSE"));
		const key = visitKey("run-a");
		const original = {
			run_id: "a",
			screener_id: "mom",
			screener_name: "当次即时结果",
			trade_date: date,
			as_of_phase: "POST_CLOSE",
			temporal_context: { observation_date: date, basis_close_date: date, earliest_executable_date: "2026-06-02" },
			candidates: [{ instrument_id: 1000001, rank: 8, score: 0.19 }],
		};
		client.setQueryData(key, { snapshot: original });
		client.setQueryData(visitKey("run-b"), { snapshot: { ...original, run_id: "b", screener_name: "另一次条件" } });
		const reads: string[] = [];
		server.use(
			http.get("/api/v1/instruments/:id/dual-context", ({ request }) => {
				const params = new URL(request.url).searchParams;
				reads.push(`${params.get("as_of_date")} ${params.get("phase")}`);
				return HttpResponse.json({
					data: {
						instrument_id: 1000001,
						ticker: "600519.SH",
						name: "贵州茅台",
						asset_class: "stock",
						clock: { mode: "historical", as_of_date: day, phase: "POST_CLOSE", display_label: day },
						is_trading_day: true,
						has_both_objects: false,
						is_suspended: false,
						candidate_object: {
							source: "screener",
							screener_id: "mom",
							screener_name: "最新已存结果",
							rank: 1,
							thesis: "",
							invalidation_condition: "",
							screening_phase: "POST_CLOSE",
							temporal_context: {
								observation_date: day,
								basis_close_date: day,
								earliest_executable_date: "2026-06-08",
							},
						},
						today_plan_object: null,
					},
				});
			}),
		);
		const view = <InstrumentChartView id="1000001" source="screener" observeDate={date} visit="run-a" />;
		const first = render(view, { wrapper });
		const rail = await screen.findByTestId("chart-decision-rail");
		expect(rail).not.toHaveTextContent("最新已存结果");
		expect(rail).toHaveTextContent(/当次即时结果.*#8/);
		expect(rail).toHaveTextContent("06-01 盘后候选已确认");
		expect(reads).toEqual(["2026-06-01 POST_CLOSE"]);
		const chart = () => screen.getByTestId("mock-cockpit-instrument-candles-1000001");
		await userEvent.setup().click(screen.getByRole("button", { name: "周" }));
		await waitFor(() => expect(chart()).toHaveAttribute("data-period", "weekly"));
		first.rerender(<InstrumentChartView id="1000001" source="screener" observeDate={date} visit="run-b" />);
		await waitFor(() => expect(chart()).toHaveAttribute("data-period", "daily"));
		expect(chart()).not.toHaveAttribute("data-view");
		expect(screen.getByTestId("chart-decision-rail")).toHaveTextContent("另一次条件");
		first.rerender(view);
		await waitFor(() => expect(chart()).toHaveAttribute("data-period", "weekly"));
		expect(chart().getAttribute("data-view")).toContain('"pinnedTime":1773100800');
		first.unmount();
		await client.invalidateQueries({ queryKey: key });
		render(view, { wrapper });
		const expired = await screen.findByTestId("chart-decision-rail");
		expect(expired).not.toHaveTextContent(/最新已存结果|当次即时结果/);
		expect(expired).toHaveTextContent("原筛选未恢复");
	});
	it("单图为折行读数和展开的键盘帮助留出实际高度", async () => {
		useQueryClockStore.getState().setLiveBoundary("2026-12-15", "PRE_OPEN");
		render(<InstrumentChartView id="1000001" initialPeriod="weekly" />, { wrapper: createWrapper() });
		const plot = await screen.findByTestId("mock-cockpit-instrument-candles-1000001");
		const container = plot.parentElement;
		if (!container) throw new Error("missing chart container");
		const top = window.innerHeight - 640;
		vi.spyOn(plot, "getBoundingClientRect").mockReturnValue(new DOMRect(0, top + 60, 1100, 480));
		const frame = vi.spyOn(container, "getBoundingClientRect").mockReturnValue(new DOMRect(0, top, 1100, 564));
		fireEvent.resize(window);
		expect(plot.style.height).toBe("520px");
		frame.mockReturnValue(new DOMRect(0, top, 1100, 584));
		fireEvent.resize(window);
		expect(plot.style.height).toBe("500px");
	});

	it("从选股行重新进入保留周线，独立研究、其他观察日和显式日线互不继承", async () => {
		const user = userEvent.setup();
		useQueryClockStore.getState().setLiveBoundary("2026-12-15", "PRE_OPEN");
		const wrapper = createWrapper();
		const input = { id: "1000001", source: "screener", observeDate: "2026-12-14" } as const;
		const first = render(<InstrumentChartView {...input} />, { wrapper });
		await screen.findByTestId("chart-decision-rail");
		await user.click(screen.getByRole("button", { name: "周" }));
		const expectPeriod = async (period: string) => {
			await waitFor(() =>
				expect(screen.getByTestId("mock-cockpit-instrument-candles-1000001")).toHaveAttribute("data-period", period),
			);
		};
		await expectPeriod("weekly");
		first.unmount();
		const independent = render(<InstrumentChartView id={input.id} observeDate={input.observeDate} />, { wrapper });
		await expectPeriod("daily");
		independent.unmount();
		const otherDay = render(<InstrumentChartView {...input} observeDate="2026-12-15" />, { wrapper });
		await expectPeriod("daily");
		otherDay.unmount();
		const reopened = render(<InstrumentChartView {...input} />, { wrapper });
		await expectPeriod("weekly");
		const chart = () => screen.getByTestId("mock-cockpit-instrument-candles-1000001");
		expect(chart().getAttribute("data-view")).toContain('"pinnedTime":1773100800');
		reopened.unmount();
		render(<InstrumentChartView {...input} initialPeriod="daily" />, { wrapper });
		await expectPeriod("daily");
		expect(chart()).not.toHaveAttribute("data-view");
	});

	it("同一路由切到无来源研究也重置周期，返回原证券还原", async () => {
		const user = userEvent.setup();
		useQueryClockStore.getState().setLiveBoundary("2026-12-15", "PRE_OPEN");
		const task = <InstrumentChartView id="1000001" source="screener" observeDate="2026-12-12" />;
		const mounted = render(task, { wrapper: createWrapper() });
		await screen.findByTestId("chart-decision-rail");
		await user.click(screen.getByRole("button", { name: "周" }));
		const chart = () => screen.getByTestId("mock-cockpit-instrument-candles-1000001");
		await waitFor(() => expect(chart()).toHaveAttribute("data-period", "weekly"));
		mounted.rerender(<InstrumentChartView id="1000001" observeDate="2026-12-12" />);
		await waitFor(() => expect(chart()).toHaveAttribute("data-period", "daily"));
		expect(chart()).not.toHaveAttribute("data-view");
		mounted.rerender(task);
		await waitFor(() => expect(chart()).toHaveAttribute("data-period", "weekly"));
	});
	it("同一入口换数据版本后，旧视窗、周期和锚点同时失效", async () => {
		useQueryClockStore.getState().setLiveBoundary("2026-12-15", "PRE_OPEN");
		const task = { id: "1000001", source: "screener", observeDate: "2026-12-11" } as const;
		const first = render(<InstrumentChartView {...task} initialPeriod="weekly" />, { wrapper: createWrapper() });
		await screen.findByTestId("chart-decision-rail");
		await screen.findByTestId("mock-cockpit-instrument-candles-1000001");
		first.unmount();
		server.use(
			http.get("/api/v1/instruments/:id/chart", ({ request }) =>
				HttpResponse.json({
					data: {
						instrument_id: 1000001,
						period: new URL(request.url).searchParams.get("period"),
						adjustment: "none",
						bars: [],
						sources: ["tushare"],
						source_snapshot_ids: ["new-version"],
						calendar_snapshot_ids: ["calendar-exact-1"],
						as_of: "2026-12-15T08:00:00Z",
						knowledge_cutoff: "2026-12-15T08:00:00Z",
						publication_cutoff: "2026-12-15T08:00:00Z",
						missing_sessions: [],
						missing_adjustment_sessions: [],
						latest_price_date: null,
						stale_reason: null,
					},
				}),
			),
		);
		render(<InstrumentChartView {...task} />, { wrapper: createWrapper() });
		await screen.findByText(/数据快照已变化/);
		const chart = () => screen.getByTestId("mock-cockpit-instrument-candles-1000001");
		await waitFor(() => expect(chart()).toHaveAttribute("data-period", "daily"));
		expect(chart()).not.toHaveAttribute("data-view");
	});
	it("defaults to '明日候选' from Screener, saves observation to SQLite, switches to '已有计划' in-place preserving timeframe/window, and hides switcher when only one object exists", async () => {
		const user = userEvent.setup();
		useQueryClockStore.getState().setLiveBoundary("2026-12-15", "PRE_OPEN");
		// Seed a today plan for instrument 1000001 so dual-context has BOTH tomorrow candidate + today plan
		await upsertSignalPlan({
			plan_id: "plan-chart-700",
			signal_id: "signal-december-700",
			account_id: "manual-a",
			signal_date: "2026-12-15",
			basis_close_date: "2026-12-14",
			earliest_executable_date: "2026-12-15",
			instrument_id: 1000001,
			side: "sell",
			planned_shares: 700,
			plan_price: 60.0,
			stop_price: 55.0,
			target_price: 70.0,
		});
		await confirmSignalPlanLeg("plan-chart-700", { shares: 400, price: 60.0, executed_at: "10:15:00" });
		await bookSignalPlanLeg("plan-chart-700", {
			actor: "trader",
			trade_date: "2026-12-15",
			settlement_date: "2026-12-15",
		});

		render(
			<>
				<InstrumentMetaStrip id="1000001" observeDate="2026-12-15" />
				<InstrumentChartView id="1000001" source="screener" observeDate="2026-12-15" />
			</>,
			{ wrapper: createWrapper() },
		);

		// View 4 of 7-view sync in InstrumentMetaStrip
		await waitFor(() => {
			expect(screen.getByTestId("instrument-meta-plan-progress")).toHaveTextContent("已登记 400 / 700 股 · 余 300 股");
		});

		// From Screener -> defaults to "明日候选" with explicit triad dates
		const rail = await screen.findByTestId("chart-decision-rail");
		expect(rail).toHaveAttribute("data-object-mode", "tomorrow_candidate");
		expect(rail).toHaveTextContent("待 12-15 收盘 · 最早 12-16");
		expect(screen.queryByTestId("chart-create-plan-draft-link")).toBeNull();
		expect(screen.queryByTestId("chart-trial-1r-card")?.textContent ?? "").not.toContain("60.00 / 55.00");

		// Save observation to SQLite
		fireEvent.change(screen.getByTestId("chart-observation-note-input"), {
			target: { value: "突破 K1 关注明日开盘量能" },
		});
		await user.click(screen.getByTestId("chart-save-observation-btn"));
		await waitFor(() => {
			expect(rail).toHaveTextContent("突破 K1 关注明日开盘量能");
		});

		// Switch timeframe to weekly first -> switching dual-object MUST keep period="weekly" unchanged!
		await user.click(screen.getByRole("button", { name: "周" }));
		await waitFor(() => {
			expect(screen.getByTestId("mock-cockpit-instrument-candles-1000001")).toHaveAttribute("data-period", "weekly");
		});

		// Switcher "查看 12-15 已有计划" is visible because has_both_objects === true
		const switchBtn = screen.getByTestId("chart-dual-object-switch-btn");
		expect(switchBtn).toHaveTextContent("查看 12-15 已有计划");
		await user.click(switchBtn);

		// In-place switch: right rail switches to today_plan, referenceLines update, period stays "weekly"
		expect(rail).toHaveAttribute("data-object-mode", "today_plan");
		expect(rail).toHaveTextContent("计划卖出价");
		expect(rail).toHaveTextContent("试算卖出 / 止损");
		expect(rail).toHaveTextContent("12-15 计划 · 依据 12-14 收盘");
		expect(rail).toHaveTextContent("已登记 400 / 700 股 · 余 300 股");
		expect(screen.queryByTestId("chart-create-plan-draft-link")).toBeNull();
		await waitFor(() =>
			expect(screen.getByTestId("chart-review-plan")).toHaveAttribute(
				"href",
				expect.stringContaining("plan_id=plan-chart-700"),
			),
		);
		expect(screen.getByTestId("mock-cockpit-instrument-candles-1000001")).toHaveAttribute("data-period", "weekly");
		expect(screen.getByTestId("mock-cockpit-instrument-candles-1000001").getAttribute("data-ref-labels")).toContain(
			"计划卖出",
		);
		expect(screen.getByTestId("chart-dual-object-switch-btn")).toHaveTextContent("切回明日候选");

		const readLabels = () =>
			screen.getByTestId("mock-cockpit-instrument-candles-1000001").getAttribute("data-price-labels");
		expect(readLabels()).toContain("计划+试算卖出 60.00");
		expect(readLabels()).toContain("计划+试算止损 55.00");
		await user.click(screen.getByRole("button", { name: "微调试算卖出" }));
		expect(readLabels()).toContain("计划卖出 60.00");
		expect(readLabels()).not.toContain("计划+试算卖出");
		expect(readLabels()).toContain("计划+试算止损 55.00");

		// When only ONE object exists (no today plan), switcher MUST NOT render
		server.use(
			http.get("/api/v1/instruments/:instrumentId/dual-context", ({ params }) =>
				HttpResponse.json({
					data: {
						instrument_id: Number(params["instrumentId"]),
						ticker: "300750.SZ",
						name: "宁德时代",
						asset_class: "stock",
						clock: {
							mode: "live",
							as_of_date: "2026-12-15",
							phase: "POST_CLOSE",
							display_label: "实时 · 2026-12-15",
						},
						has_both_objects: false,
						is_suspended: false,
						candidate_object: {
							source: "screener",
							screener_id: "mom-20",
							screener_name: "动量精选",
							rank: 5,
							prev_rank: 14,
							score: 0.9,
							planned_entry: 210.0,
							thesis: "",
							invalidation_condition: "",
							temporal_context: {
								observation_date: "2026-12-15",
								basis_close_date: "2026-12-15",
								earliest_executable_date: "2026-12-16",
							},
						},
						today_plan_object: null,
					},
				}),
			),
		);
		render(<InstrumentChartView id="1000002" source="screener" observeDate="2026-12-15" />, {
			wrapper: createWrapper(),
		});
		await waitFor(() => {
			expect(screen.getAllByTestId("chart-decision-rail")).toHaveLength(2);
		});
		// Only the first instance (1000001) has the switcher button; 1000002 does not!
		expect(screen.getAllByTestId("chart-dual-object-switch-btn")).toHaveLength(1);
	});

	it.each([
		"no-plan",
		"no-id",
		"no-version",
		"no-account",
		"vetoed",
		"historical",
		"late-booking",
		"wrong-date",
		"future-close",
		"wrong-version",
		"screener-return",
		"screener-stale",
		"live",
	] as const)("keeps the source decision and prohibits a second draft for %s", async (kind) => {
		router.active = kind === "screener-return" || kind === "live";
		const date = "2026-12-15";
		const returnTo = "/portfolio/signals?account_id=manual-a&signal_id=src&signal_date=2026-12-15";
		const chartReads: URLSearchParams[] = [];
		const reads: URLSearchParams[] = [];
		server.use(
			http.get("/api/v1/instruments/:id/dual-context", ({ request }) => {
				chartReads.push(new URL(request.url).searchParams);
			}),
			http.get("/api/v1/portfolio/signal-plans", ({ request }) => {
				reads.push(new URL(request.url).searchParams);
			}),
		);
		useQueryClockStore.getState().setLiveBoundary(date, "POST_CLOSE");
		if (kind === "future-close") useQueryClockStore.getState().setLiveBoundary(date, "PRE_OPEN");
		if (kind.startsWith("screener") || kind === "live")
			useQueryClockStore.getState().setLiveBoundary("2026-12-16", "PRE_OPEN");
		if (kind === "historical" || kind === "late-booking") {
			useQueryClockStore.getState().enterHistorical(date, "POST_CLOSE");
			server.use(
				http.get("/api/v1/portfolio/accounts/manual-a/ledger", ({ request }) => {
					const query = new URL(request.url).searchParams;
					if (
						query.get("ledger_view") !== "historical" ||
						query.get("phase") !== "POST_CLOSE" ||
						query.get("as_of_date") !== date
					)
						return HttpResponse.error();
					return HttpResponse.json({
						data: {
							snapshot: {
								account_id: "manual-a",
								account_kind: "manual",
								as_of: date,
								ledger_hash: kind === "late-booking" ? "before" : "account-ledger:sha256:189c7d3e5f284f55",
							},
						},
					});
				}),
			);
		}
		if (kind !== "no-plan") {
			await upsertSignalPlan({
				plan_id: "chart-plan",
				signal_id: "src",
				account_id: "manual-a",
				signal_date: kind === "wrong-date" ? "2026-12-14" : date,
				basis_close_date: kind === "future-close" ? date : "2026-12-14",
				earliest_executable_date: date,
				instrument_id: 1000001,
				side: "sell",
				planned_shares: 700,
				plan_price: 60,
				stop_price: 55,
				status: "pending",
			});
			if (kind === "vetoed") await vetoSignalPlan("chart-plan");
		}
		const identity = {
			id: "1000001",
			source: kind.startsWith("screener") ? ("screener" as const) : ("signals" as const),
			accountId: kind === "no-account" ? undefined : "manual-a",
			observeDate: date,
			returnTo,
			planId: kind === "no-plan" || kind === "no-id" ? undefined : "chart-plan",
			planVersion: kind === "no-version" ? undefined : kind === "wrong-version" || kind === "screener-stale" ? 5 : 1,
		};
		render(
			<>
				<InstrumentMetaStrip {...identity} />
				<InstrumentChartView {...identity} />
			</>,
			{ wrapper: createWrapper() },
		);
		const rail = await screen.findByTestId("chart-decision-rail");
		expect(rail).toHaveAttribute("data-object-mode", "today_plan");
		const expected = {
			"no-plan": "未找到与来源匹配",
			"no-id": "未找到与来源匹配",
			"no-version": "原计划已过期",
			"no-account": "原计划已过期",
			vetoed: "该计划已否决",
			historical: "历史只读",
			"late-booking": "计划或候选读取失败",
			"wrong-date": "原计划已过期",
			"future-close": "原计划已过期",
			"wrong-version": "原计划已过期",
			"screener-return": "12-15 计划 · 依据 12-14 收盘",
			"screener-stale": "原计划已过期",
			live: "12-15 计划 · 依据 12-14 收盘",
		};
		await waitFor(() => expect(rail).toHaveTextContent(expected[kind]));
		if (kind === "live" || kind === "historical" || kind === "screener-return") {
			expect(screen.getByTestId("chart-plan-owner")).toHaveTextContent(/manual-a.*v1/);
		} else if (kind !== "vetoed") {
			expect(screen.queryByTestId("chart-plan-owner")).not.toBeInTheDocument();
		}
		if (kind === "late-booking") expect(screen.queryByTestId("instrument-meta-plan-progress")).not.toBeInTheDocument();
		if (kind === "live" || kind === "historical") {
			expect(chartReads.length).toBeGreaterThan(0);
			for (const r of chartReads) expect([r.get("as_of_date"), r.get("phase")]).toEqual([date, "POST_CLOSE"]);
			expect(reads.map((read) => [read.get("account_id"), read.get("as_of_date"), read.get("phase")])).toEqual([
				["manual-a", kind === "live" ? "2026-12-16" : date, kind === "live" ? "PRE_OPEN" : "POST_CLOSE"],
			]);
			expect(await screen.findByTestId("instrument-meta-plan-progress")).toHaveTextContent("12-15 计划");
		}
		if (kind === "screener-return") {
			expect(screen.getByTestId("chart-review-plan")).toHaveAttribute(
				"href",
				expect.stringContaining("plan_id=chart-plan"),
			);
			const oldHref = window.location.href;
			try {
				window.history.replaceState(null, "", "/instruments/1000001?source=screener&observeDate=2026-12-15");
				const link = screen.getByTestId("chart-review-plan");
				fireEvent.click(link);
				// B4 (local-240): do NOT overwrite chart URL with plan_id; trail frame retains plan identity
				const query = new URL(window.location.href).searchParams;
				expect([query.get("plan_id"), query.get("plan_version"), query.get("account_id")]).toEqual([null, null, null]);
				expect(query.get("observeDate")).toBe(date);
				expect(useNavigationTrailStore.getState().popFrame()).toMatchObject({
					planId: "chart-plan",
					planVersion: 1,
					accountId: "manual-a",
					focusSelector: '[data-testid="chart-review-plan"]',
				});
				expect(router.navigate).toHaveBeenCalledWith({ href: link.getAttribute("href") });
			} finally {
				window.history.replaceState(null, "", oldHref);
				useNavigationTrailStore.getState().clearTrail();
			}
		} else if (kind === "live") {
			const link = screen.getByTestId("chart-review-plan");
			expect(link).toHaveAttribute("href", returnTo);
			link.addEventListener("click", (e) => e.preventDefault());
			fireEvent.click(link);
			expect(router.navigate).not.toHaveBeenCalled();
		} else if (kind === "screener-stale") {
			expect(screen.queryByTestId("chart-review-plan")).toBeNull();
			expect(rail).not.toHaveTextContent("60.00");
		} else expect(screen.getByTestId("chart-review-plan")).toHaveAttribute("href", returnTo);
		expect(screen.queryByTestId("chart-transfer-manual-draft")).toBeNull();
		expect(screen.queryByTestId("chart-create-plan-draft-link")).toBeNull();
		if (
			["no-plan", "no-id", "no-version", "no-account", "wrong-date", "future-close", "wrong-version"].includes(kind)
		) {
			expect(screen.queryByTestId("instrument-meta-plan-progress")).toBeNull();
			expect(rail).not.toHaveTextContent("60.00");
			expect(screen.queryByTestId("chart-dual-object-switch-btn")).toBeNull();
		}
	});

	it.each([
		"stopped",
		"blocked",
		"available",
		"failure",
		"stale",
		"holiday",
		"missing",
		"tomorrow",
		"carried",
	] as const)("only transfers actionable quantity from a fresh plan for %s", async (kind) => {
		useQueryClockStore
			.getState()
			.setLiveBoundary(kind === "stale" ? "2026-12-16" : "2026-12-15", kind === "tomorrow" ? "POST_CLOSE" : "PRE_OPEN");
		const saved = await upsertSignalPlan({
			plan_id: "direct-chart",
			account_id: "manual-a",
			signal_date: kind === "carried" ? "2026-12-14" : "2026-12-15",
			basis_close_date: "2026-12-14",
			earliest_executable_date: kind === "tomorrow" ? "2026-12-16" : "2026-12-15",
			instrument_id: 1000001,
			side: "sell",
			planned_shares: 700,
			plan_price: 60,
			stop_price: 55,
			status: kind === "blocked" ? "blocked" : "pending",
		});
		if (kind === "holiday" || kind === "missing") {
			server.use(
				http.get("/api/v1/instruments/:id/dual-context", () =>
					HttpResponse.json({
						data: {
							instrument_id: 1000001,
							name: "茅台",
							ticker: "600519.SH",
							asset_class: "stock",
							is_suspended: false,
							clock: { as_of_date: "2026-12-15", phase: "PRE_OPEN" },
							is_trading_day: kind === "holiday" ? false : null,
							next_trading_date: null,
							candidate_object: null,
							has_both_objects: false,
							today_plan_object: saved,
						},
					}),
				),
			);
		}
		let down = kind === "failure";
		server.use(
			http.get("/api/v1/portfolio/signal-plans", () => {
				if (down) return HttpResponse.json({ error: { message: "重读失败" } }, { status: 500 });
				const stopped = kind === "stopped" ? 300 : 0;
				const progress = {
					...saved.progress,
					booked_shares: 400,
					remaining_shares: 300,
					stopped_remaining_shares: stopped,
					actionable_remaining_shares: 300 - stopped,
				};
				return HttpResponse.json({ data: { plans: [{ ...saved, progress }], ledger_hash: "checked" } });
			}),
		);
		render(<InstrumentChartView id="1000001" observeDate="2026-12-15" accountId="manual-a" />, {
			wrapper: createWrapper(),
		});
		if (down) {
			const retry = await screen.findByRole("button", { name: "重查账户进度" });
			expect(screen.queryByTestId("chart-transfer-manual-draft")).toBeNull();
			down = false;
			fireEvent.click(retry);
		}
		if (kind === "holiday" || kind === "missing" || kind === "stale" || kind === "tomorrow") {
			await waitFor(() =>
				expect(screen.getByTestId("chart-decision-rail")).toHaveTextContent(
					kind === "holiday" ? "休市" : kind === "missing" ? "日历待核" : "非当前交易日",
				),
			);
			expect(screen.queryByTestId("chart-transfer-manual-draft")).toBeNull();
		} else if (kind === "available" || kind === "carried" || kind === "failure") {
			expect(await screen.findByTestId("chart-transfer-manual-draft")).toHaveAttribute(
				"href",
				expect.stringContaining("draft_quantity=300"),
			);
		} else {
			await waitFor(() =>
				expect(screen.getByTestId("chart-decision-rail")).toHaveTextContent(
					kind === "blocked" ? "已拦截" : "余量已停执",
				),
			);
			expect(screen.queryByTestId("chart-transfer-manual-draft")).toBeNull();
		}
	});
	it("toggles Focus Mode with 'F', keeps persistent halt indicator visible across timeframes, and exits Focus Mode on Esc BEFORE trail.pop()", async () => {
		useQueryClockStore.getState().setLiveBoundary("2026-12-15", "POST_CLOSE");
		const user = userEvent.setup();
		const fallbackTrailPop = vi.fn(() => true);
		const detachFallback = attachGlobalShortcuts({
			priority: "fallback",
			onEscape: fallbackTrailPop,
		});

		server.use(
			http.get("/api/v1/instruments/:instrumentId/dual-context", ({ params }) =>
				HttpResponse.json({
					data: {
						instrument_id: Number(params["instrumentId"]),
						ticker: "600519.SH",
						name: "贵州茅台",
						asset_class: "stock",
						clock: {
							mode: "live",
							as_of_date: "2026-10-15",
							phase: "POST_CLOSE",
							display_label: "实时 · 2026-10-15",
						},
						has_both_objects: false,
						is_suspended: true,
						candidate_object: {
							source: "screener",
							screener_id: "mom-20",
							screener_name: "动量精选",
							rank: 3,
							prev_rank: 12,
							score: 0.95,
							planned_entry: 60.0,
							thesis: "",
							invalidation_condition: "",
							temporal_context: {
								observation_date: "2026-10-15",
								basis_close_date: "2026-10-15",
								earliest_executable_date: "2026-10-16",
							},
						},
						today_plan_object: null,
					},
				}),
			),
		);

		try {
			render(<InstrumentChartView id="1000001" source="screener" observeDate="2026-10-15" />, {
				wrapper: createWrapper(),
			});

			const layout = await screen.findByTestId("chart-workspace-layout");
			expect(layout).toHaveAttribute("data-focus-mode", "false");
			expect(await screen.findByTestId("chart-decision-rail")).toBeInTheDocument();
			expect(screen.getByTestId("chart-persistent-halt-indicator")).toHaveTextContent("停牌");

			// Press F -> enters focus mode, collapses right rail, KEEPS halt indicator visible!
			fireEvent.keyDown(window, { key: "f" });
			expect(layout).toHaveAttribute("data-focus-mode", "true");
			expect(screen.queryByTestId("chart-decision-rail")).not.toBeInTheDocument();
			expect(screen.getByTestId("chart-persistent-halt-indicator")).toBeVisible();

			// Switching timeframe while in focus mode STILL keeps halt indicator visible
			await user.click(screen.getByRole("button", { name: "周" }));
			expect(screen.getByTestId("chart-persistent-halt-indicator")).toBeVisible();

			// First Esc -> exits focus mode ONLY (does NOT invoke fallback trail.pop()!)
			fireEvent.keyDown(window, { key: "Escape" });
			expect(layout).toHaveAttribute("data-focus-mode", "false");
			expect(screen.getByTestId("chart-decision-rail")).toBeInTheDocument();
			expect(fallbackTrailPop).not.toHaveBeenCalled();

			// Second Esc -> now focus mode is off, so fallback trail.pop() runs!
			fireEvent.keyDown(window, { key: "Escape" });
			expect(fallbackTrailPop).toHaveBeenCalledTimes(1);
		} finally {
			detachFallback();
		}
	});
});

it.each(["图上计划与候选", "账户进度"] as const)(
	"rechecks only the failed %s and shows the original position",
	async (target) => {
		const date = "2026-12-15";
		useQueryClockStore.getState().setLiveBoundary(date, "PRE_OPEN");
		await upsertSignalPlan({
			plan_id: "plan-retry",
			account_id: "manual-a",
			signal_id: "src",
			signal_date: date,
			basis_close_date: "2026-12-14",
			earliest_executable_date: date,
			instrument_id: 1000001,
			side: "sell",
			planned_shares: 700,
			plan_price: 60,
			stop_price: 55,
		});
		const reads = { 图上计划与候选: 0, 账户进度: 0 };
		const read = (name: keyof typeof reads) => {
			reads[name]++;
			if (target === name && reads[name] === 1) return HttpResponse.json({ detail: "private" }, { status: 503 });
			return undefined;
		};
		server.use(
			http.get("/api/v1/instruments/:id/dual-context", () => read("图上计划与候选")),
			http.get("/api/v1/portfolio/signal-plans", () => read("账户进度")),
		);
		render(
			<InstrumentChartView
				id="1000001"
				source="signals"
				accountId="manual-a"
				observeDate={date}
				planId="plan-retry"
				planVersion={1}
			/>,
			{ wrapper: createWrapper() },
		);
		const retry = await screen.findByRole("button", { name: `重查${target}` });
		expect(screen.getByText(new RegExp(`${target}读取失败`))).toHaveTextContent("2026-12-15 盘前");
		expect(screen.queryByTestId("chart-create-plan-draft-link")).toBeNull();
		await userEvent.click(retry);
		await waitFor(() => expect(screen.getByTestId("chart-decision-rail")).toHaveTextContent("12-15 计划"));
		expect(reads[target]).toBe(2);
		expect(reads[target === "账户进度" ? "图上计划与候选" : "账户进度"]).toBe(1);
	},
);
