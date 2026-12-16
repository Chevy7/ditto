import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { useQueryClockStore } from "@/features/shell";
import { server } from "@/mocks/server";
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
	useQueryClockStore.getState().returnToLive();
});

describe("MarketsCalendarPage (/markets/calendar)", () => {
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

		// Add a personal event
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

		render(<MarketsCalendarPage initialMonth="2026-10" />, { wrapper: createWrapper() });
		const list = screen.getByRole("region", { name: "即将到来事件倒计时清单" });
		expect(await screen.findByTestId("calendar-historical-notice")).toHaveTextContent("独立时段 · 账本与计划只读");
		expect(screen.getByTestId("calendar-personal-submit")).toBeDisabled();

		fireEvent.click(screen.getByRole("button", { name: "宏观" }));
		await waitFor(() => expect(within(list).queryByText("贵州茅台 现金分红除权除息")).not.toBeInTheDocument());
		expect(within(list).getByText("美联储 FOMC 利率决议")).toBeInTheDocument();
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
});
