import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { expect, it } from "vitest";
import { type CalendarEventItemResponse, type MarketsCalendarResponse, marketsCalendarKeys } from "../api/calendar";
import { MarketsCalendarPage } from "./markets-calendar-page";
import "@/styles/globals.css";

it("keeps the month heading and date targets in place when a long day fills and pages", async () => {
	const client = new QueryClient({ defaultOptions: { queries: { enabled: false } } });
	render(
		<QueryClientProvider client={client}>
			<div style={{ width: 1314, height: 696 }}>
				<MarketsCalendarPage initialMonth="2026-12" />
			</div>
		</QueryClientProvider>,
	);
	const heading = screen.getByRole("heading", { name: "本月事件倒计时" });
	const target = screen.getByTestId("calendar-grid-day-2026-12-11");
	const initialTop = heading.getBoundingClientRect().top;
	const dayTop = target.getBoundingClientRect().top;
	client.setQueriesData<MarketsCalendarResponse>(
		{ queryKey: marketsCalendarKeys.all },
		{
			start_date: "2026-12-01",
			end_date: "2026-12-31",
			clock: { as_of_date: "2026-12-26", phase: "PRE_OPEN" },
			lake_generation_id: 26,
			unavailable_sources: [],
			active_holding_alert_count: 0,
			exited_holding_event_count: 0,
			events: Array.from(
				{ length: 29 },
				(_, i): CalendarEventItemResponse => ({
					event_id: String(i),
					event_date: "2026-12-28",
					days_remaining: 2,
					source: "lake_corporate",
					category: "repurchase",
					title: `公告 #${i}`,
					summary: "A".repeat(120),
					notes: "",
					disclosure_status: "disclosure",
					has_full_summary: false,
					holding_alert_active: false,
					holding_alert_status: "none",
					editable: false,
					current_shares: 0,
					importance: "medium",
				}),
			),
		},
	);
	await screen.findByText("共 29 项");
	expect(heading.getBoundingClientRect().top).toBe(initialTop);
	expect(target.getBoundingClientRect().top).toBe(dayTop);
	const day = screen.getByTestId("calendar-selected-day-detail");
	expect(day.scrollWidth).toBe(day.clientWidth);
	fireEvent.keyDown(within(day).getByRole("button", { name: "当日第 1 项" }), { key: "End" });
	const last = within(day).getByRole("button", { name: "当日第 29 项" });
	expect(document.activeElement).toBe(last);
	expect(last.getBoundingClientRect().bottom).toBeLessThan(heading.getBoundingClientRect().top);
	expect(heading.getBoundingClientRect().top).toBe(initialTop);

	client.setQueriesData<MarketsCalendarResponse>({ queryKey: marketsCalendarKeys.all }, (current) =>
		current ? { ...current, unavailable_sources: ["repurchase"] } : current,
	);
	await screen.findByRole("button", { name: "重试股份回购" });
	expect(target.getBoundingClientRect().top).toBe(dayTop);
});
