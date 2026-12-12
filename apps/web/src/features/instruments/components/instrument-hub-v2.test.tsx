import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { createElement, type ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useQueryClockStore } from "@/features/shell";
import { instrumentsHandlers } from "@/mocks/handlers/instruments";
import { server } from "@/mocks/server";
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
		server.use(...instrumentsHandlers);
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

		// Press W global shortcut toggles local watchlist on and off
		fireEvent.keyDown(window, { key: "w" });
		expect(screen.getByText(/已加入本机自选/)).toBeInTheDocument();
		fireEvent.keyDown(window, { key: "w" });
		expect(screen.getByText(/已移出本机自选/)).toBeInTheDocument();

		// Click fundamentals tab -> triggers controlled onTabChange("fundamentals")
		await user.click(screen.getByRole("tab", { name: "财务与事件" }));
		expect(onTabChange).toHaveBeenCalledWith("fundamentals");

		// External search.tab update reflects immediately (controlled Tabs!)
		rerender(<InstrumentHubPage search={{ tab: "fundamentals" }} onTabChange={onTabChange} />);
		expect(screen.getByRole("tab", { name: "财务与事件" })).toHaveAttribute("aria-selected", "true");
		expect(await screen.findByTestId("instrument-fundamentals-ttm")).toBeInTheDocument();
		expect(await screen.findByText("2026-09-30")).toBeInTheDocument();
		expect(await screen.findByText("首发限售股东甲")).toBeInTheDocument();
		expect(screen.getByText(/股份回购/)).toBeInTheDocument();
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
		expect(earningsDetail).toHaveTextContent("净利变动");

		await user.click(screen.getByRole("button", { name: "收起" }));
		expect(screen.queryByTestId("risk-minefield-detail")).toBeNull();
	});

	it("renders non-blocking adj_status quarantine disclosure banner linking to /system", async () => {
		mockRouteId = "1000002";
		render(<InstrumentHubPage search={{ tab: "chart" }} />, { wrapper: createWrapper() });

		const banner = await screen.findByTestId("instrument-quarantine-banner");
		expect(banner).toHaveTextContent("复权异常隔离披露");
		expect(banner).toHaveTextContent("2026-12-09");
		expect(banner).toHaveTextContent("ADJ_FACTOR_UNEXPLAINED_JUMP");
		expect(screen.getByRole("link", { name: /查看系统隔离表/ })).toHaveAttribute("href", "/system");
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

	it("handles fundamentals error retry and empty state cleanly", async () => {
		let failFirst = true;
		server.use(
			http.get("*/api/v1/fundamental/indicators", () => {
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
});
