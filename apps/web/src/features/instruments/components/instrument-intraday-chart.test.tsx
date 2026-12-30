import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { upsertSignalPlan } from "@/entities/account";
import { useQueryClockStore } from "@/features/shell";
import { server } from "@/test/setup-msw";
import { InstrumentChartView } from "./instrument-chart-view";

vi.mock("@/components/chart", async () => {
	const actual = await vi.importActual<typeof import("@/components/chart")>("@/components/chart");
	return {
		...actual,
		ChartCockpit: ({
			chartId,
			ariaLabel,
			exportName,
			timeVisible,
			series,
			referenceLines,
			priceLabels,
			trialLevels,
			volumeProfile,
			offsetBracket,
			identity,
		}: {
			readonly chartId: string;
			readonly ariaLabel: string;
			readonly exportName: string;
			readonly timeVisible?: boolean;
			readonly series: readonly { readonly bars: readonly { readonly close: number | null }[] }[];
			readonly referenceLines?: readonly { readonly id: string }[];
			readonly priceLabels?: readonly { readonly id: string }[];
			readonly trialLevels?: { readonly entry?: number | null } | null;
			readonly volumeProfile?: unknown;
			readonly offsetBracket?: { readonly label: string } | null;
			readonly identity: {
				readonly period?: string | null;
				readonly dataSourceName: string;
				readonly asOfIso?: string | null;
			};
		}) => (
			<div
				data-testid={`mock-cockpit-${chartId}`}
				data-aria={ariaLabel}
				data-export={exportName}
				data-export-source={identity.dataSourceName}
				data-export-time={identity.asOfIso}
				data-time-visible={String(Boolean(timeVisible))}
				data-bracket={offsetBracket?.label}
				data-trial={trialLevels?.entry}
				data-levels={[...(referenceLines ?? []), ...(priceLabels ?? [])].map((x) => x.id).join(",")}
				data-period={identity.period ?? ""}
				data-bar-count={String(series[0]?.bars.length ?? 0)}
				data-last-close={series[0]?.bars.at(-1)?.close}
				data-ref-count={String(referenceLines?.length ?? 0)}
				data-has-vp={String(Boolean(volumeProfile))}
			/>
		),
	};
});

function renderWithQuery(ui: React.ReactElement) {
	const client = new QueryClient({
		defaultOptions: { queries: { retry: false } },
	});
	return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

afterEach(() => {
	vi.restoreAllMocks();
	server.resetHandlers();
	useQueryClockStore.getState().reset();
});

beforeEach(() => {
	useQueryClockStore.getState().setLiveBoundary("2026-12-25", "POST_CLOSE");
});

describe("InstrumentChartView intraday 5-tier switcher, overlays, replay & fallback", () => {
	it("switches a live plan to historical pre-open without borrowing the live order book or the same-day bar", async () => {
		const day = "2026-12-15";
		vi.spyOn(Date, "now").mockReturnValue(Date.parse(`${day}T14:55:00+08:00`));
		server.use(
			http.get("/api/v1/portfolio/accounts/manual-a/ledger", () =>
				HttpResponse.json({
					data: {
						snapshot: {
							account_id: "manual-a",
							account_kind: "manual",
							as_of: "2026-12-14",
							ledger_hash: "account-ledger:sha256:189c7d3e5f284f55",
						},
					},
				}),
			),
		);
		useQueryClockStore.getState().setLiveBoundary(day, "PRE_OPEN");
		const plan = await upsertSignalPlan({
			plan_id: "pm-stock",
			signal_id: "smic",
			account_id: "manual-a",
			signal_date: day,
			basis_close_date: "2026-12-14",
			earliest_executable_date: day,
			instrument_id: 1000001,
			side: "buy",
			planned_shares: 1600,
			plan_price: 94.8,
			stop_price: 87.4,
		});
		renderWithQuery(
			<InstrumentChartView
				id="1000001"
				source="signals"
				planId={plan.plan_id}
				planVersion={plan.plan_version}
				accountId={plan.account_id}
				initialPeriod="15m"
				observeDate={day}
			/>,
		);
		const basis = await screen.findByTestId("chart-quote-basis");
		await waitFor(() => expect(basis).toHaveTextContent("计划用价 94.80"));
		await waitFor(() => expect(basis).toHaveTextContent("12-15 15:00"));
		const chart = screen.getByTestId("mock-cockpit-instrument-candles-1000001");
		await screen.findByTestId("order-book-depth-ladder");
		expect(chart).toHaveAttribute("data-bracket", "偏离 +1.50%");
		expect(basis).toHaveTextContent("盘中参考 · 15m 12-15 15:00 96.22 · 未完柱");
		expect(basis).toHaveTextContent("采集 12-15 14:55");
		expect(chart).toHaveAttribute("data-export-source", expect.stringContaining("盘中参考 · 未完柱"));
		expect(chart).toHaveAttribute("data-export-time", "2026-12-15T14:55:00+08:00");
		await act(async () => useQueryClockStore.getState().enterHistorical(day, "PRE_OPEN"));
		await waitFor(() => expect(basis).toHaveTextContent("历史盘前 · 15m 12-14 15:00"));
		expect(basis).not.toHaveTextContent("12-15 15:00");
		await waitFor(() => expect(basis).toHaveTextContent("计划用价 94.80 · 依据 12-14"));
		expect(screen.queryByTestId("order-book-depth-ladder")).toBeNull();
		const history = screen.getByTestId("mock-cockpit-instrument-candles-1000001");
		expect(history).toHaveAttribute("data-export-source", expect.stringContaining("历史盘前 · 已完柱"));
		expect(history).toHaveAttribute("data-export-time", "2026-12-14T07:00:00Z");
		expect(history).toHaveAttribute("data-bracket", "偏离 +1.50%");
	});

	it.each([
		["2026-12-25", "PRE_OPEN", "PRE_OPEN"],
		["2026-12-25", "POST_CLOSE", "POST_CLOSE"],
		["2026-12-24", "POST_CLOSE", "POST_CLOSE"],
		["2026-12-22", "PRE_OPEN", "POST_CLOSE"],
	] as const)("limits minutes on %s by both historical clock and observation %s", async (day, phase, expected) => {
		useQueryClockStore.getState().enterHistorical("2026-12-25", phase);
		const reads: URLSearchParams[] = [];
		server.use(
			http.get("/api/v1/instruments/:id/intraday/bars", ({ request }) => {
				reads.push(new URL(request.url).searchParams);
			}),
		);
		renderWithQuery(<InstrumentChartView id="1" initialPeriod="15m" observeDate={day} />);
		await waitFor(() => expect(reads.length).toBeGreaterThan(0));
		expect(reads[0]?.get("as_of_date")).toBe(day);
		expect(reads[0]?.get("phase")).toBe(expected);
	});
	it.each([
		["1+2", "daily", true],
		["single", "15m", true],
		["single", "15m", false],
	] as const)("shows independently sourced ETF readings in %s %s complete=%s", async (layout, period, complete) => {
		const date = "2026-12-25";
		const daily = {
			trade_date: date,
			first_trade_date: date,
			last_trade_date: date,
			partial: false,
			open: 4.006,
			high: 4.007,
			low: 3.97,
			close: 3.978,
			amount: 18000,
			volume: 4200,
			published_at: `${date}T15:40:00+08:00`,
			available_at: `${date}T17:45:00+08:00`,
			source_snapshot_ids: ["bar-1326"],
		};
		const minute = {
			trade_date: date,
			bar_end: `${date}T07:00:00Z`,
			open: 3.978,
			high: 3.984,
			low: 3.971,
			close: 3.984,
			volume: 180,
			amount: 713,
			is_complete: complete,
		};
		server.use(
			http.get("/api/v1/instruments/:id/chart", () =>
				HttpResponse.json({
					data: {
						instrument_id: 1000004,
						period: "daily",
						adjustment: "none",
						bars: [daily],
						latest_price_date: date,
						sources: ["tushare"],
						timezone: "Asia/Shanghai",
						as_of: daily.available_at,
						publication_cutoff: daily.available_at,
						knowledge_cutoff: daily.available_at,
						source_snapshot_ids: ["bar-1326"],
						calendar_snapshot_ids: ["calendar-1"],
						missing_sessions: [],
						missing_adjustment_sessions: [],
						provisional_adjustment: false,
						stale_reason: null,
					},
				}),
			),
			http.get("/api/v1/instruments/:id/intraday/bars", () =>
				HttpResponse.json({
					data: {
						instrument_id: 1000004,
						ticker: "510300.SH",
						name: "沪深300ETF",
						period: "15m",
						adjustment: "none",
						bars: [minute],
						freshness_semantics: complete ? "intraday_cached_closed" : "intraday_live_overlay",
						source: "eltdx",
						fetched_at: `${date}T07:00:00Z`,
						cache_hit: true,
						is_partial_depth: false,
						fallback_to_daily: false,
					},
				}),
			),
		);
		renderWithQuery(<InstrumentChartView id="1000004" initialLayout={layout} initialPeriod={period} />);
		const primary = await screen.findByTestId("mock-cockpit-instrument-candles-1000004");
		await waitFor(() => expect(primary).toHaveAttribute("data-last-close", layout === "1+2" ? "3.978" : "3.984"));
		if (layout === "1+2")
			expect(await screen.findByTestId("mock-cockpit-instrument-multi-intraday-1000004")).toHaveAttribute(
				"data-last-close",
				"3.984",
			);
		const basis = await screen.findByTestId("chart-quote-basis");
		await waitFor(() => expect(basis).toHaveTextContent("日线 12-25 收盘 3.978"));
		expect(basis).toHaveTextContent("tushare");
		expect(basis).toHaveTextContent("15m 12-25 15:00 3.984");
		expect(basis).toHaveTextContent("eltdx");
		expect(basis).toHaveTextContent("分钟分界可能不同，量价仅供参考");
		expect(basis).toHaveTextContent("未复权");
		expect(basis).toHaveTextContent(complete ? "已完柱" : "未完柱");
		if (layout === "1+2") {
			const aux = screen.getByTestId("mock-cockpit-instrument-multi-intraday-1000004");
			expect(aux).toHaveAttribute("data-export-time", "2026-12-25T07:00:00Z");
			expect(aux).toHaveAttribute("data-export-source", expect.stringContaining("盘中参考 · 已完柱"));
			expect(aux).toHaveAttribute("data-export-source", expect.stringContaining("分钟分界可能不同，量价仅供参考"));
			await userEvent.setup().click(screen.getByTestId("instrument-bar-replay-toggle"));
			expect(screen.queryByTestId("chart-quote-basis")).not.toBeInTheDocument();
			expect(screen.queryByTestId("mock-cockpit-instrument-multi-intraday-1000004")).not.toBeInTheDocument();
		}
	});

	it.each(["daily", "minutes"] as const)(
		"separates a %s source failure from empty history and retries",
		async (source) => {
			let failed = true;
			const path = source === "minutes" ? "intraday/bars" : "chart";
			server.use(
				http.get(`/api/v1/instruments/:id/${path}`, () => {
					if (failed) return HttpResponse.json({ detail: "暂不可用" }, { status: 500 });
				}),
			);
			renderWithQuery(
				<InstrumentChartView
					id="1"
					initialLayout={source === "minutes" ? "1+2" : "single"}
					initialPeriod={source === "minutes" ? "daily" : "15m"}
				/>,
			);
			const basis = await screen.findByTestId("chart-quote-basis");
			const message = source === "minutes" ? "分钟读取失败" : "日线读取失败";
			await waitFor(() => expect(basis).toHaveTextContent(message));
			failed = false;
			const retry =
				source === "minutes"
					? screen.getByTestId("intraday-retry-button")
					: screen.getByRole("button", { name: "重读日线" });
			await userEvent.setup().click(retry);
			await waitFor(() => expect(basis).not.toHaveTextContent(message));
		},
	);

	it.each(["weekly", "monthly"] as const)("uses the published daily watermark in %s", async (period) => {
		useQueryClockStore.getState().setLiveBoundary("2026-03-10", "POST_CLOSE");
		server.use(
			http.get("/api/v1/instruments/:id/dual-context", () =>
				HttpResponse.json({
					data: {
						instrument_id: 1000001,
						ticker: "600519.SH",
						asset_class: "stock",
						clock: { as_of_date: "2026-03-10", phase: "POST_CLOSE" },
						candidate_object: null,
						today_plan_object: null,
						has_both_objects: false,
						is_trading_day: true,
						next_trading_date: "2026-03-11",
					},
				}),
			),
		);
		renderWithQuery(<InstrumentChartView id="1000001" initialPeriod={period} />);
		await waitFor(() => expect(screen.getByTestId("chart-save-observation-btn")).toBeEnabled());
		expect(screen.getByTestId("chart-observation-state")).not.toHaveTextContent("待 03-10 日线发布");
		expect(screen.getByTestId("chart-observation-state")).toHaveTextContent("03-10 未见筛选候选");
	});
	it("names each exported pane after the actual frequency", async () => {
		renderWithQuery(<InstrumentChartView id="1" initialLayout="1+2" initialPeriod="5m" />);
		expect(await screen.findByTestId("mock-cockpit-instrument-candles-1")).toHaveAttribute(
			"data-export",
			"instrument-1-daily",
		);
		expect(await screen.findByTestId("mock-cockpit-instrument-multi-intraday-1")).toHaveAttribute(
			"data-export",
			"instrument-1-5m",
		);
	});
	it.each([
		["daily", "single", false],
		["weekly", "single", false],
		["15m", "single", true],
		["15m", "1+2", false],
		["15m", "single", false],
	] as const)("keeps raw plan levels off adjusted %s charts in %s (fallback %s)", async (period, layout, fallback) => {
		const user = userEvent.setup();
		const date = "2026-12-15";
		const plan = await upsertSignalPlan({
			plan_id: "adjusted",
			signal_id: "pm",
			account_id: "manual-a",
			signal_date: date,
			basis_close_date: "2026-12-14",
			earliest_executable_date: date,
			instrument_id: 1000001,
			side: "buy",
			planned_shares: 1600,
			plan_price: 94.8,
			stop_price: 87.4,
			target_price: 115,
		});
		if (fallback)
			server.use(http.get("/api/v1/instruments/:id/intraday/bars", () => HttpResponse.json({}, { status: 503 })));
		server.use(
			http.get("/api/v1/instruments/:id/chart", ({ request }) => {
				const query = new URL(request.url).searchParams;
				const adjustment = query.get("adjustment");
				const close = adjustment === "hfq" ? 189.6 : 96.45;
				const timestamp = `${date}T17:45:00+08:00`;
				return HttpResponse.json({
					data: {
						instrument_id: 1000001,
						period: query.get("period"),
						adjustment,
						bars: [
							{
								trade_date: date,
								first_trade_date: date,
								last_trade_date: date,
								partial: false,
								open: close,
								high: close,
								low: close,
								close,
								volume: 1020,
								amount: 95000,
								published_at: timestamp,
								available_at: timestamp,
								source_snapshot_ids: ["bar"],
							},
						],
						latest_price_date: date,
						sources: ["tushare"],
						timezone: "Asia/Shanghai",
						as_of: timestamp,
						publication_cutoff: timestamp,
						knowledge_cutoff: timestamp,
						source_snapshot_ids: ["bar"],
						calendar_snapshot_ids: ["cal"],
						missing_sessions: [],
						missing_adjustment_sessions: [],
						provisional_adjustment: false,
						stale_reason: null,
					},
				});
			}),
		);
		renderWithQuery(
			<InstrumentChartView
				id="1000001"
				source="signals"
				planId={plan.plan_id}
				planVersion={plan.plan_version}
				accountId={plan.account_id}
				initialPeriod={period}
				initialLayout={layout}
				observeDate={date}
			/>,
		);
		const chart = () => screen.getByTestId("mock-cockpit-instrument-candles-1000001");
		const rawMinute = period === "15m" && layout === "single" && !fallback;
		async function select(label: string) {
			await user.click(screen.getByTestId("chart-range-adj-popover-trigger"));
			await user.click(screen.getByText(label));
			await user.keyboard("{Escape}");
		}
		const checkRaw = () => {
			expect(chart()).toHaveAttribute("data-bracket", rawMinute ? "偏离 +1.50%" : "偏离 +1.74%");
			expect(chart()).toHaveAttribute("data-trial", "94.8");
			expect(chart().dataset["levels"]).toContain("dual-plan-entry");
			expect(chart().dataset["levels"]).toContain("dual-lbl-stop");
			expect(screen.queryByText(/原价未换算/)).toBeNull();
		};
		await waitFor(checkRaw);
		await select("后复权");
		if (rawMinute) {
			await waitFor(checkRaw);
			await select("前复权");
			await waitFor(() => expect(chart().dataset["aria"]).toContain("前复权"));
		} else {
			await waitFor(() => expect(chart()).toHaveAttribute("data-last-close", "189.6"));
		}
		expect(chart()).not.toHaveAttribute("data-bracket");
		expect(chart()).not.toHaveAttribute("data-trial");
		expect(chart().dataset["levels"]).not.toContain("dual-");
		expect(screen.getByText(/原价未换算/)).toBeVisible();
		await select("原始");
		await waitFor(checkRaw);
	});

	it("retains the daily adjustment but announces unadjusted minutes", async () => {
		const user = userEvent.setup();
		renderWithQuery(<InstrumentChartView id="1" initialPeriod="15m" />);
		await user.click(await screen.findByTestId("chart-range-adj-popover-trigger"));
		await user.click(screen.getByText("后复权"));
		await user.keyboard("{Escape}");
		const main = await screen.findByTestId("mock-cockpit-instrument-candles-1");
		await waitFor(() => expect(main.getAttribute("data-aria")).toContain("15mK 线（原始价）"));
		expect(screen.getByTestId("chart-range-adj-popover-trigger")).toHaveTextContent("分钟原始 · 日线（后复权）");
	});

	it("先说明方括号作用域，逐根显示上海时间，Esc 退出后恢复全局交易日", async () => {
		const user = userEvent.setup();
		renderWithQuery(<InstrumentChartView id="1" initialPeriod="15m" />);
		await waitFor(() =>
			expect(screen.getByTestId("mock-cockpit-instrument-candles-1")).toHaveAttribute("data-period", "15m"),
		);
		const toolbar = screen.getByTestId("instrument-chart-toolbar-row2");
		const replay = screen.getByTestId("instrument-bar-replay-toggle");
		expect(toolbar).toHaveTextContent("[ / ] 全局交易日");
		await user.click(replay);
		expect(toolbar).toHaveTextContent("[ / ] 本图逐柱");
		expect(toolbar).not.toHaveTextContent("全局交易日");
		expect(screen.getByTestId("instrument-chart-toolbar-row1")).toHaveTextContent("13:30");
		fireEvent.keyDown(replay, { key: "[" });
		expect(screen.getByTestId("instrument-chart-toolbar-row1")).toHaveTextContent("13:15");
		fireEvent.keyDown(replay, { key: "Escape" });
		expect(replay).toHaveAttribute("aria-pressed", "false");
		expect(toolbar).toHaveTextContent("[ / ] 全局交易日");
	});

	it("switches 日 → 60m → 15m → 5m, toggles VPOC/VWAP/reference lines, and suppresses VPOC during minute replay", async () => {
		const user = userEvent.setup();
		renderWithQuery(<InstrumentChartView id="1" />);

		await waitFor(() => {
			expect(screen.getByTestId("mock-cockpit-instrument-candles-1")).toHaveAttribute("data-period", "daily");
		});

		await user.click(screen.getByRole("button", { name: "60m" }));
		await waitFor(() => {
			expect(screen.getByTestId("mock-cockpit-instrument-candles-1")).toHaveAttribute("data-period", "60m");
			expect(screen.getByTestId("mock-cockpit-instrument-candles-1")).toHaveAttribute("data-time-visible", "true");
		});

		await user.click(screen.getByRole("button", { name: "15m" }));
		await waitFor(() => {
			expect(screen.getByTestId("mock-cockpit-instrument-candles-1")).toHaveAttribute("data-period", "15m");
		});

		// Enable VPOC overlay
		await user.click(screen.getByTestId("intraday-toggle-vpoc"));
		await waitFor(() => {
			expect(screen.getByTestId("mock-cockpit-instrument-candles-1")).toHaveAttribute("data-has-vp", "true");
		});

		// Activate minute Bar Replay: full-day VPOC MUST be suppressed (anti-lookahead!)
		await user.click(screen.getByTestId("instrument-bar-replay-toggle"));
		expect(screen.getByTestId("mock-cockpit-instrument-candles-1")).toHaveAttribute("data-has-vp", "false");

		await user.click(screen.getByRole("button", { name: "5m" }));
		await waitFor(() => {
			expect(screen.getByTestId("mock-cockpit-instrument-candles-1")).toHaveAttribute("data-period", "5m");
		});
	});

	it("gracefully falls back to daily when intraday source fails while preserving 15m state, then recovers on retry", async () => {
		let failOnce = true;
		server.use(
			http.get("/api/v1/instruments/:id/intraday/bars", () => {
				if (failOnce) {
					return HttpResponse.json(
						{
							data: {
								instrument_id: 1,
								ticker: "600519.SH",
								name: "贵州茅台",
								period: "15m",
								adjustment: "none",
								freshness_semantics: "degraded_daily_fallback",
								source: "none",
								degraded_reason: "eltdx circuit open & tencent unreachable",
								fallback_to_daily: true,
								cache_hit: false,
								is_partial_depth: false,
								fetched_at: "2026-10-16T10:20:00+08:00",
								bars: [],
							},
						},
						{ status: 200 },
					);
				}
				return HttpResponse.json({
					data: {
						instrument_id: 1,
						ticker: "600519.SH",
						name: "贵州茅台",
						period: "15m",
						adjustment: "none",
						freshness_semantics: "intraday_live_overlay",
						source: "eltdx",
						fallback_to_daily: false,
						cache_hit: false,
						is_partial_depth: false,
						fetched_at: "2026-10-16T10:21:00+08:00",
						bars: [
							{
								trade_date: "2026-10-16",
								bar_end: "2026-10-16T09:45:00+08:00",
								open: 95,
								high: 96,
								low: 94.5,
								close: 95.8,
								volume: 120_000,
								amount: 11_496_000,
								is_complete: true,
							},
						],
					},
				});
			}),
		);

		const user = userEvent.setup();
		renderWithQuery(<InstrumentChartView id="1" />);
		await waitFor(() => {
			expect(screen.getByTestId("mock-cockpit-instrument-candles-1")).toHaveAttribute("data-period", "daily");
		});

		await user.click(screen.getByRole("button", { name: "15m" }));
		await waitFor(() => {
			expect(screen.getByTestId("intraday-fallback-banner")).toBeInTheDocument();
		});
		// Selected 15m button remains pressed while chart gracefully falls back to daily bars
		expect(screen.getByRole("button", { name: "15m" })).toHaveAttribute("aria-pressed", "true");
		expect(screen.getByTestId("mock-cockpit-instrument-candles-1")).toHaveAttribute("data-period", "daily");

		// Click "恢复分钟源" retry
		failOnce = false;
		await user.click(screen.getByTestId("intraday-retry-button"));
		await waitFor(() => {
			expect(screen.queryByTestId("intraday-fallback-banner")).not.toBeInTheDocument();
			expect(screen.getByTestId("mock-cockpit-instrument-candles-1")).toHaveAttribute("data-period", "15m");
		});
	});
});
