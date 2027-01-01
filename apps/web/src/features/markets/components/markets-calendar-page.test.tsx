import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { useNavigationTrailStore } from "@/features/navigation";
import { useQueryClockStore } from "@/features/shell";
import { server } from "@/test/setup-msw";
import { MarketsCalendarPage } from "./markets-calendar-page";

vi.mock("@tanstack/react-router", async () => {
	const actual = await vi.importActual<typeof import("@tanstack/react-router")>("@tanstack/react-router");
	return {
		...actual,
		Link: ({
			to,
			params,
			children,
			...rest
		}: {
			to: string;
			params?: Record<string, string>;
			children?: ReactNode;
			[key: string]: unknown;
		}) => {
			let href = to;
			if (params) {
				for (const [k, v] of Object.entries(params)) href = href.replace(`$${k}`, v);
			}
			return (
				<a href={href} {...rest}>
					{children}
				</a>
			);
		},
	};
});

function createWrapper() {
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	return ({ children }: { children: ReactNode }) => (
		<QueryClientProvider client={client}>{children}</QueryClientProvider>
	);
}

afterEach(() => {
	server.resetHandlers();
	useNavigationTrailStore.getState().clearTrail();
	useQueryClockStore.getState().returnToLive();
});

describe("MarketsCalendarPage (/markets/calendar)", () => {
	it("keeps the server reference date across months and surfaces overlapping holding events before macro news", async () => {
		const common = {
			event_date: "2027-01-01",
			days_remaining: 2,
			category: "share_unlock",
			source: "lake_corporate",
			summary: "预告",
			importance: "medium",
			holding_alert_active: true,
			holding_alert_status: "holding",
			instrument_id: 123,
			current_shares: 100,
			editable: false,
		};
		let planRequests = 0;
		server.use(
			http.get("/api/v1/portfolio/signal-plans", () => {
				planRequests++;
				return HttpResponse.json({
					data: {
						plans: [
							{
								instrument_id: 123,
								plan_id: "discarded",
								side: "sell",
								status: "vetoed",
								progress: { status: "vetoed" },
							},
						],
					},
				});
			}),
			http.get("/api/v1/markets/calendar", () =>
				HttpResponse.json({
					data: {
						clock: { as_of_date: "2026-12-30", phase: "POST_CLOSE" },
						start_date: "2027-01-01",
						end_date: "2027-01-31",
						events: [
							{
								...common,
								event_id: "m",
								instrument_id: null,
								source: "macro_calendar",
								category: "pmi",
								holding_alert_active: false,
								holding_alert_status: "none",
								title: "宏观报告",
							},
							{
								...common,
								event_id: "e1",
								title: "甲股解禁",
								float_share: 0,
								float_ratio: null,
								estimated_unlock_value_cny: 0,
							},
							{
								...common,
								event_id: "e2",
								category: "earnings",
								title: "甲股业绩",
								plan_progress: {
									plan_id: "owned",
									side: "sell",
									planned_shares: 700,
									booked_shares: 300,
									confirmed_pending_shares: 0,
									remaining_shares: 400,
									status: "partially_booked",
									progress_label: "已登记 300 / 700 股 · 余 400 股",
								},
							},
						],
						active_holding_alert_count: 2,
						exited_holding_event_count: 0,
					},
				}),
			),
		);
		render(<MarketsCalendarPage initialMonth="2027-01" />, { wrapper: createWrapper() });
		const list = screen.getByRole("region", { name: "即将到来事件倒计时清单" });
		await within(list).findByText("甲股业绩");
		expect(list).toHaveTextContent("距 2026-12-30");
		expect(list).toHaveTextContent("解禁 0 股 · 解禁占比 — · 约 ¥0");
		expect(list).toHaveTextContent("占比待核，无法判断是否达到 5%");
		expect(list).toHaveTextContent("2 天后");
		expect(planRequests).toBe(0);
		expect(within(list).getAllByText("已登记 300 / 700 股 · 余 400 股")).toHaveLength(1);
		expect(list).not.toHaveTextContent("已否决");
		const first = screen.getByTestId("calendar-grid-day-2027-01-01");
		expect(first).toHaveTextContent("持仓 解禁");
		expect(first).toHaveTextContent("持仓 业绩");
		expect(within(first).getByTitle("甲股解禁")).toBeInTheDocument();
		expect(within(first).getByTitle("甲股业绩")).toBeInTheDocument();
		expect(first).toHaveTextContent("持仓冲突待核");
		expect(screen.getByTestId("calendar-selected-day-detail")).toHaveTextContent("同一持仓 2 项");
		expect(within(list).getAllByRole("listitem")[0]).toHaveAttribute("data-holding-alert-active", "true");
	});
	it("renders macro, dividend with estimated payout, unlock, earnings, synced exit progress, and exited holding without active alert", async () => {
		render(<MarketsCalendarPage initialMonth="2026-10" />, { wrapper: createWrapper() });

		const list = screen.getByRole("region", { name: "即将到来事件倒计时清单" });
		expect(await within(list).findByText("美联储 FOMC 利率决议")).toBeInTheDocument();
		expect(within(list).getByText("贵州茅台 现金分红除权除息")).toBeInTheDocument();
		expect(within(list).getByText(/预计派息 ¥16,716/)).toBeInTheDocument();
		expect(within(list).getByText(/已登记 400 \/ 700 股 · 余 300 股/)).toBeInTheDocument();

		// Exited holding (宁德时代) stays in calendar without active holding alert
		const unlockCard = within(list).getByTestId("calendar-event-unlock-1000002-2026-10-24");
		expect(unlockCard).toHaveTextContent("宁德时代 限售股解禁");
		expect(unlockCard).toHaveTextContent("解禁 12,000,000 股 · 解禁占比 2.40% · 约 ¥25.80亿");
		expect(unlockCard).not.toHaveTextContent("占比待核");
		expect(unlockCard).toHaveTextContent("已退出 · 警示已解除");
		expect(unlockCard).toHaveAttribute("data-holding-alert-active", "false");

		// Active holding event has active alert flag
		const divCard = within(list).getByTestId("calendar-event-div-1000001-2026-10-20");
		expect(divCard).toHaveAttribute("data-holding-alert-active", "true");

		// Month calendar grid renders clickable days synced with events
		const day20 = screen.getByTestId("calendar-grid-day-2026-10-20");
		fireEvent.click(day20);
		expect(screen.getByTestId("calendar-selected-day-detail")).toHaveTextContent("贵州茅台 现金分红除权除息");
	});

	it("supports creating, editing, and deleting personal calendar events", async () => {
		render(<MarketsCalendarPage initialMonth="2026-10" />, { wrapper: createWrapper() });

		const list = screen.getByRole("region", { name: "即将到来事件倒计时清单" });
		expect(await within(list).findByText("美联储 FOMC 利率决议")).toBeInTheDocument();

		// Add a personal event via on-demand drawer
		fireEvent.click(screen.getByTestId("calendar-open-personal-drawer"));
		fireEvent.change(screen.getByLabelText("个人事件日期"), { target: { value: "2026-10-22" } });
		fireEvent.change(screen.getByLabelText("事件标题"), { target: { value: "调仓复查日" } });
		fireEvent.change(screen.getByLabelText("事件备注"), { target: { value: "核对半导体持仓止损" } });
		fireEvent.click(screen.getByTestId("calendar-personal-submit"));

		expect(await within(list).findByText("调仓复查日")).toBeInTheDocument();

		// Edit the created personal event
		const customCard = within(list).getByText("调仓复查日").closest("[data-event-editable='true']") as HTMLElement;
		expect(customCard).toBeTruthy();
		fireEvent.click(within(customCard).getByRole("button", { name: "编辑" }));

		fireEvent.change(screen.getByLabelText("事件标题"), { target: { value: "调仓复查日（已更新）" } });
		fireEvent.click(screen.getByTestId("calendar-personal-submit"));
		expect(await within(list).findByText("调仓复查日（已更新）")).toBeInTheDocument();

		// Delete the personal event requires two-step inline confirmation (V-07)
		const updatedCard = within(list)
			.getByText("调仓复查日（已更新）")
			.closest("[data-event-editable='true']") as HTMLElement;
		fireEvent.click(within(updatedCard).getByRole("button", { name: "删除" }));
		expect(within(list).getByText("调仓复查日（已更新）")).toBeInTheDocument();
		fireEvent.click(within(updatedCard).getByRole("button", { name: "取消" }));
		expect(within(updatedCard).queryByRole("button", { name: "确认删除" })).not.toBeInTheDocument();

		fireEvent.click(within(updatedCard).getByRole("button", { name: "删除" }));
		fireEvent.click(within(updatedCard).getByRole("button", { name: "确认删除" }));
		await waitFor(() => expect(within(list).queryByText("调仓复查日（已更新）")).not.toBeInTheDocument());
	});

	it("filters by category/holdings-only and shows Q10 read-only notice in historical QueryClock mode", async () => {
		useQueryClockStore.getState().setLiveBoundary("2026-10-15", "POST_CLOSE");
		useQueryClockStore.getState().enterHistorical("2026-10-10", "POST_CLOSE");

		const calendarQueries: string[] = [];
		const onRequest = ({ request }: { request: Request }) => {
			if (new URL(request.url).pathname === "/api/v1/markets/calendar") {
				calendarQueries.push(new URL(request.url).search);
			}
		};
		server.events.on("request:start", onRequest);
		try {
			render(<MarketsCalendarPage initialMonth="2026-10" />, { wrapper: createWrapper() });
			const list = screen.getByRole("region", { name: "即将到来事件倒计时清单" });
			expect(await screen.findByTestId("calendar-historical-notice")).toHaveTextContent("独立时段 · 账本与计划只读");
			expect(screen.getByTestId("calendar-open-personal-drawer")).toBeDisabled();

			fireEvent.click(screen.getByRole("button", { name: "宏观" }));
			await waitFor(() => expect(within(list).queryByText("贵州茅台 现金分红除权除息")).not.toBeInTheDocument());
			expect(within(list).getByText("美联储 FOMC 利率决议")).toBeInTheDocument();

			// A snapshot pins its clock, as a pair; live mode sends none (the test above).
			const query = new URLSearchParams(calendarQueries.at(-1));
			expect(query.get("as_of_date")).toBe("2026-10-10");
			expect(query.get("phase")).toBe("POST_CLOSE");
		} finally {
			server.events.removeListener("request:start", onRequest);
		}
	});

	it("re-keys on the live boundary so today follows a rollover without a reload", async () => {
		let serverToday = "2026-10-15";
		useQueryClockStore.getState().setLiveBoundary(serverToday, "POST_CLOSE");
		let requests = 0;
		server.use(
			http.get("/api/v1/markets/calendar", ({ request }) => {
				requests += 1;
				const params = new URL(request.url).searchParams;
				return HttpResponse.json({
					data: {
						start_date: params.get("start_date"),
						end_date: params.get("end_date"),
						clock: { as_of_date: serverToday, phase: "POST_CLOSE" },
						events: [],
						active_holding_alert_count: 0,
						exited_holding_event_count: 0,
					},
				});
			}),
		);
		render(<MarketsCalendarPage initialMonth="2026-10" />, { wrapper: createWrapper() });
		await waitFor(() =>
			expect(screen.getByTestId(`calendar-grid-day-${serverToday}`)).toHaveAttribute("aria-current", "date"),
		);
		expect(requests).toBe(1);

		// The health poll moves the boundary (midnight, the close): "today" follows.
		serverToday = "2026-10-16";
		act(() => {
			useQueryClockStore.getState().setLiveBoundary(serverToday, "POST_CLOSE");
		});
		await waitFor(() =>
			expect(screen.getByTestId("calendar-grid-day-2026-10-16")).toHaveAttribute("aria-current", "date"),
		);
		expect(screen.getByTestId("calendar-grid-day-2026-10-15")).not.toHaveAttribute("aria-current");
		expect(requests).toBe(2);
	});

	it.each([
		{ label: "a stale live boundary", boundary: ["2026-10-13", "PRE_OPEN"] as const },
		{ label: "no live boundary", boundary: null },
	])("lets the server anchor the live calendar when the store has $label", async ({ boundary }) => {
		if (boundary) {
			useQueryClockStore.getState().setLiveBoundary(boundary[0], boundary[1]);
		} else {
			useQueryClockStore.getState().reset();
		}
		const serverToday = "2026-10-15";
		const calendarQueries: string[] = [];
		const onRequest = ({ request }: { request: Request }) => {
			const url = new URL(request.url);
			if (url.pathname === "/api/v1/markets/calendar") calendarQueries.push(url.search);
		};
		server.events.on("request:start", onRequest);
		server.use(
			http.get("/api/v1/markets/calendar", ({ request }) => {
				const params = new URL(request.url).searchParams;
				const asOfDate = params.get("as_of_date") ?? serverToday;
				const row = (eventId: string, category: string, eventDate: string, title: string): Record<string, unknown> => ({
					event_id: eventId,
					source: category === "share_unlock" ? "lake_corporate" : "macro_calendar",
					category,
					event_date: eventDate,
					days_remaining: Math.round(
						(Date.parse(`${eventDate}T00:00:00Z`) - Date.parse(`${asOfDate}T00:00:00Z`)) / 86_400_000,
					),
					title,
					summary: title,
					importance: "medium",
					holding_alert_active: false,
					holding_alert_status: "none",
					current_shares: 0,
					editable: false,
					notes: "",
				});
				return HttpResponse.json({
					data: {
						start_date: params.get("start_date"),
						end_date: params.get("end_date"),
						clock: { as_of_date: asOfDate, phase: params.get("phase") ?? "POST_CLOSE" },
						events: [
							row("past-fomc", "fomc", "2026-10-12", "美联储 10 月议息"),
							row("today-lpr", "lpr", "2026-10-15", "中国 10 月 LPR 报价"),
							row("soon-cpi", "cpi_ppi", "2026-10-19", "中国 9 月 CPI / PPI"),
							row("far-pmi", "pmi", "2026-10-31", "中国 10 月官方 PMI"),
							row("unlock", "share_unlock", "2026-10-20", "宁德时代 限售股解禁"),
						],
						active_holding_alert_count: 0,
						exited_holding_event_count: 0,
					},
				});
			}),
		);
		try {
			render(<MarketsCalendarPage initialMonth="2026-10" />, { wrapper: createWrapper() });
			const list = screen.getByRole("region", { name: "即将到来事件倒计时清单" });
			await within(list).findAllByText("中国 10 月 LPR 报价");

			// Live mode sends no clock pair; the server's clock decides which day is "today".
			const query = new URLSearchParams(calendarQueries.at(-1));
			expect(query.has("as_of_date")).toBe(false);
			expect(query.has("phase")).toBe(false);

			expect(within(list).getByText("3 天前")).toBeInTheDocument();
			expect(within(list).getByText("今天")).toBeInTheDocument();
			expect(within(list).getByText("4 天后")).toBeInTheDocument();
			for (const label of ["美联储议息", "LPR 报价", "通胀 CPI/PPI", "PMI", "限售解禁"]) {
				expect(within(list).getByText(label)).toBeInTheDocument();
			}
			expect(list).not.toHaveTextContent(/\b(fomc|lpr|cpi_ppi|pmi|share_unlock)\b/);

			const today = screen.getByTestId("calendar-grid-day-2026-10-15");
			expect(today).toHaveAttribute("aria-current", "date");
			expect(today).toHaveTextContent("今天");
			expect(screen.getByTestId("calendar-grid-day-2026-10-16")).not.toHaveAttribute("aria-current");
		} finally {
			server.events.removeListener("request:start", onRequest);
		}
	});

	it("shows role=alert with retry on calendar query error and recovers on retry (V-07)", async () => {
		let failOnce = true;
		server.use(
			http.get("/api/v1/markets/calendar", () => {
				if (failOnce) {
					failOnce = false;
					return HttpResponse.json({ detail: "calendar query error" }, { status: 500 });
				}
				return HttpResponse.json({
					data: {
						month: "2026-10",
						start_date: "2026-10-01",
						end_date: "2026-10-31",
						clock: { as_of_date: "2026-10-15", phase: "POST_CLOSE" },
						active_holding_alert_count: 0,
						exited_holding_event_count: 0,
						events: [],
					},
				});
			}),
		);

		render(<MarketsCalendarPage initialMonth="2026-10" />, { wrapper: createWrapper() });
		const alert = await screen.findByRole("alert");
		expect(alert).toHaveTextContent("日历加载失败");
		fireEvent.click(within(alert).getByRole("button", { name: "重试" }));
		expect(await screen.findByText("当前月份及筛选条件下暂无事件。")).toBeInTheDocument();
	});

	it("resets stale selectedDate when navigating to the next month", async () => {
		server.use(
			http.get("/api/v1/markets/calendar", ({ request }) => {
				const params = new URLSearchParams(new URL(request.url).search);
				const startDate = params.get("start_date") ?? "2026-06-01";
				const endDate = params.get("end_date") ?? "2026-06-30";
				return HttpResponse.json({
					data: {
						start_date: startDate,
						end_date: endDate,
						clock: { as_of_date: "2026-06-15", phase: "POST_CLOSE" },
						active_holding_alert_count: 0,
						exited_holding_event_count: 0,
						events: [],
					},
				});
			}),
		);
		render(<MarketsCalendarPage initialMonth="2026-06" />, { wrapper: createWrapper() });
		const juneDay = await screen.findByTestId("calendar-grid-day-2026-06-15");
		fireEvent.click(juneDay);
		fireEvent.click(screen.getByRole("button", { name: "下一月" }));
		await screen.findByTestId("calendar-grid-day-2026-07-01");
		expect(screen.getByTestId("calendar-selected-day-detail")).toHaveTextContent("2026-07-01 联动明细");
		expect(screen.getByTestId("calendar-selected-day-detail")).not.toHaveTextContent("2026-06-15");
		expect(screen.getByText(/距 2026-06-15/)).toBeInTheDocument();
	});
});

function busyMonth(count = 2590) {
	const events = Array.from({ length: count }, (_, i) => {
		const day = i < 202 ? 1 : 2 + ((i - 202) % 30);
		return {
			event_id: `lake:test:${i}`,
			event_date: `2026-12-${String(day).padStart(2, "0")}`,
			days_remaining: day - 1,
			title: `公告 #${i}`,
			instrument_id: 314,
			source: "lake_corporate",
			category: i < 242 ? "share_unlock" : "earnings",
			summary: i === 201 ? "持有人摘录…" : "已披露",
			has_full_summary: i === 201,
			disclosure_status: i === 200 ? "unresolved" : "disclosure",
			holding_alert_active: false,
			holding_alert_status: "none",
			current_shares: 0,
		};
	});
	return {
		start_date: "2026-12-01",
		end_date: "2026-12-31",
		clock: { as_of_date: "2026-12-01", phase: "PRE_OPEN" },
		lake_generation_id: 77,
		active_holding_alert_count: 0,
		exited_holding_event_count: 0,
		unavailable_sources: [],
		events,
	};
}
describe("calendar source boundaries and navigation", () => {
	it("keeps 2590 monthly and 202 daily items reachable without mounting them together", async () => {
		const sample = busyMonth();
		const sorted = [...sample.events].sort((a, b) => a.days_remaining - b.days_remaining);
		server.use(
			http.get("/api/v1/markets/calendar", ({ request }) => {
				const params = new URL(request.url).searchParams;
				return HttpResponse.json({
					data: params.get("category") === "unlock" ? { ...sample, events: sample.events.slice(0, 242) } : sample,
				});
			}),
		);
		render(<MarketsCalendarPage initialMonth="2026-12" />, { wrapper: createWrapper() });
		const month = screen.getByRole("region", { name: "即将到来事件倒计时清单" });
		const day = screen.getByTestId("calendar-selected-day-detail");
		expect(await within(month).findByText("共 2590 项")).toBeVisible();
		expect(day).toHaveTextContent("202 项");
		expect(within(month).getAllByRole("listitem").length).toBeLessThanOrEqual(24);
		expect(within(day).getAllByRole("article").length).toBeLessThanOrEqual(10);
		expect(screen.getByTestId("calendar-grid-day-2026-12-01")).toHaveTextContent("202");
		const first = within(day).getByRole("button", { name: "当日第 1 项" });
		fireEvent.keyDown(first, { key: "End" });
		const last = within(day).getByRole("button", { name: "当日第 202 项" });
		expect(last).toHaveFocus();
		expect(day).toHaveTextContent("公告 #201");
		expect(day).toHaveTextContent("披露关系待核");
		fireEvent.keyDown(last, { key: "ArrowUp" });
		expect(within(day).getByRole("button", { name: "当日第 201 项" })).toHaveFocus();
		fireEvent.keyDown(document.activeElement ?? last, { key: "PageUp" });
		expect(within(day).getByRole("button", { name: "当日第 193 项" })).toHaveFocus();
		fireEvent.click(screen.getByTestId("calendar-grid-day-2026-12-02"));
		fireEvent.click(screen.getByTestId("calendar-grid-day-2026-12-01"));
		expect(within(day).getByRole("button", { name: "当日第 193 项" })).toHaveAttribute("aria-current", "true");
		fireEvent.keyDown(within(month).getAllByRole("button", { name: /本月第 .* 项/ })[0] ?? first, { key: "End" });
		expect(within(month).getByRole("button", { name: "本月第 2590 项" })).toHaveFocus();
		expect(day).toHaveTextContent(sorted.at(-1)?.title ?? "missing");
		fireEvent.keyDown(document.activeElement ?? last, { key: "Home" });
		expect(within(month).getByRole("button", { name: "本月第 1 项" })).toHaveFocus();
		fireEvent.click(within(screen.getByRole("group", { name: "事件类别筛选" })).getByRole("button", { name: "解禁" }));
		expect(await within(month).findByText("共 242 项")).toBeVisible();
	});
	it("only requests the full visible publication on demand and rejects a changed generation", async () => {
		const requests: URLSearchParams[] = [];
		const sample = busyMonth(202);
		const full = "证据".repeat(165000);
		server.use(
			http.get("/api/v1/markets/calendar", () => HttpResponse.json({ data: sample })),
			http.get("/api/v1/markets/calendar/detail", ({ request }) => {
				requests.push(new URL(request.url).searchParams);
				return HttpResponse.json({
					data: {
						lake_generation_id: requests.length === 1 ? 78 : 77,
						event_id: "lake:test:201",
						summary: full,
						unlock_batches: [
							{ batch_id: "first", ann_date: "2026-11-27", share_type: "首发", record_count: 1, float_ratio: null },
							{ batch_id: "second", ann_date: "2026-11-27", share_type: "激励", record_count: 2, float_ratio: 0.03 },
						],
					},
				});
			}),
		);
		useNavigationTrailStore.setState({
			pendingRestore: { route: "/markets/calendar", label: "日历", selectionKey: "lake:test:201", scrollTopByPane: {} },
		});
		render(<MarketsCalendarPage initialMonth="2026-12" />, { wrapper: createWrapper() });
		const day = screen.getByTestId("calendar-selected-day-detail");
		const open = await within(day).findByRole("button", { name: "展开披露全文" });
		expect(requests).toHaveLength(0);
		expect(day.querySelector('[data-trail-selection-key="lake:test:201"]')).toHaveFocus();
		fireEvent.click(open);
		expect(await within(day).findByText(/披露版本已变/)).toBeVisible();
		expect(day.textContent?.includes(full)).toBe(false);
		expect(Object.fromEntries(requests[0] ?? [])).toMatchObject({
			event_id: "lake:test:201",
			category: "share_unlock",
			event_date: "2026-12-01",
			as_of_date: "2026-12-01",
			phase: "PRE_OPEN",
			lake_generation_id: "77",
		});
		fireEvent.click(within(day).getByRole("button", { name: "重试全文" }));
		await waitFor(() => expect(day.textContent?.includes(full)).toBe(true));
		const firstBatch = within(day).getByText("2026-11-27 · 首发");
		expect(within(day).getByText(/不同批次可能重叠/)).toHaveTextContent("总股本");
		const secondBatch = within(day).getByText("2026-11-27 · 激励");
		fireEvent.click(firstBatch);
		expect(within(day).getByText("1 条来源记录 · 占比待核")).toBeVisible();
		expect(within(day).getByText("2 条来源记录 · 占比 3.00%")).not.toBeVisible();
		fireEvent.click(secondBatch);
		expect(within(day).getByText("2 条来源记录 · 占比 3.00%")).toBeVisible();
		expect(requests).toHaveLength(2);
		fireEvent.click(within(day).getByRole("button", { name: "收起披露全文" }));
		expect(day.textContent?.includes(full)).toBe(false);
	});
	it("keeps unknown counts pending, retries the missing source then refreshes one coherent month", async () => {
		const sample = busyMonth(1);
		const memo = {
			...sample.events[0],
			event_id: "memo",
			source: "custom",
			category: "personal",
			title: "私人提醒",
			editable: true,
		};
		const requests: string[] = [];
		let allow: () => void = () => {};
		const firstRead = new Promise<void>((resolve) => {
			allow = resolve;
		});
		server.use(
			http.get("/api/v1/markets/calendar", async ({ request }) => {
				const category = new URL(request.url).searchParams.get("category") ?? "all";
				requests.push(category);
				if (requests.length === 1) {
					await firstRead;
					return HttpResponse.json({
						data: {
							...sample,
							events: [memo],
							unavailable_sources: ["share_unlock"],
							active_holding_alert_count: null,
							exited_holding_event_count: null,
						},
					});
				}
				return HttpResponse.json({
					data: category === "all" ? { ...sample, events: [memo, ...sample.events] } : sample,
				});
			}),
		);
		render(<MarketsCalendarPage initialMonth="2026-12" />, { wrapper: createWrapper() });
		expect(screen.getByTestId("markets-calendar-page")).not.toHaveTextContent(/持仓警示\s*0|共 0 项|无记录事件/);
		await waitFor(() => expect(requests).toHaveLength(1));
		allow();
		const retry = await screen.findByRole("button", { name: "重试限售解禁" });
		expect(screen.getByTestId("calendar-event-memo")).toHaveTextContent("私人提醒");
		expect(screen.getByTestId("markets-calendar-page")).not.toHaveTextContent(/持仓警示\s*0|共 1 项|无记录事件/);
		fireEvent.click(retry);
		expect(await screen.findByText("共 2 项")).toBeVisible();
		expect(requests).toEqual(["all", "share_unlock", "all"]);
		expect(screen.getByTestId("calendar-event-memo")).toBeVisible();
		expect(screen.getByTestId("markets-calendar-page")).toHaveTextContent(/持仓警示\s*0/);
	});
	it("does not present a broken holdings filter as an empty month", async () => {
		const sample = busyMonth(0);
		server.use(
			http.get("/api/v1/markets/calendar", () =>
				HttpResponse.json({
					data: {
						...sample,
						unavailable_sources: ["holdings"],
						active_holding_alert_count: null,
						exited_holding_event_count: null,
					},
				}),
			),
		);
		render(<MarketsCalendarPage initialMonth="2026-12" />, { wrapper: createWrapper() });
		fireEvent.click(screen.getByText("仅看持仓关联"));
		expect(await screen.findByText(/无法核实持仓筛选/)).toBeVisible();
		expect(screen.getByTestId("markets-calendar-page")).not.toHaveTextContent(
			/持仓警示\s*0|共 0 项|无记录事件|暂无事件/,
		);
	});
});
