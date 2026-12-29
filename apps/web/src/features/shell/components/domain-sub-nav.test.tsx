import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { signalPlanKeys } from "@/entities/account";
import { useQueryClockStore } from "@/entities/query-clock";
import { server } from "@/test/setup-msw";
import { DomainSubNav } from "./domain-sub-nav";

const mockUseLocation = vi.fn().mockReturnValue({ pathname: "/markets" });

vi.mock("@tanstack/react-router", async () => {
	const actual = await vi.importActual<typeof import("@tanstack/react-router")>("@tanstack/react-router");
	return {
		...actual,
		useLocation: () => mockUseLocation(),
		Link: ({ children, to, ...props }: { children: React.ReactNode; to: string; [key: string]: unknown }) => (
			<a href={to} {...props}>
				{children}
			</a>
		),
	};
});

describe("DomainSubNav", () => {
	beforeEach(() => {
		vi.clearAllMocks();
	});

	afterEach(() => useQueryClockStore.getState().reset());

	it("does not render on Today (home) domain", () => {
		mockUseLocation.mockReturnValue({ pathname: "/" });
		const { container } = render(<DomainSubNav activeDomain="home" />);
		expect(container.firstChild).toBeNull();
	});

	it("renders all persistent Markets sub-navigation tabs and marks active link", () => {
		mockUseLocation.mockReturnValue({ pathname: "/markets/watchlist" });
		render(<DomainSubNav activeDomain="markets" />);
		expect(screen.getByRole("navigation", { name: "市场子导航" })).toBeInTheDocument();
		expect(screen.getByRole("link", { name: "混合自选" })).toHaveAttribute("aria-current", "page");
		expect(screen.getByRole("link", { name: "事件日历" })).toHaveAttribute("href", "/markets/calendar");
		expect(screen.getByRole("link", { name: "市场全景" })).not.toHaveAttribute("aria-current");
	});

	it("renders all persistent Portfolio sub-navigation tabs for v2 4-route IA", () => {
		mockUseLocation.mockReturnValue({ pathname: "/portfolio/accounts" });
		render(<DomainSubNav activeDomain="portfolio" />);
		expect(screen.getByRole("link", { name: "三账户账本" })).toHaveAttribute("aria-current", "page");
		expect(screen.getByRole("link", { name: "次日信号" })).toHaveAttribute("href", "/portfolio/signals");
		expect(screen.getByRole("link", { name: "组合风险" })).toHaveAttribute("href", "/portfolio/risk");
		expect(screen.getByRole("link", { name: "深度复盘" })).toHaveAttribute("href", "/portfolio/review");
	});

	it("hides cached live pending counts in historical mode and restores them on return until refresh fails", async () => {
		const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
		client.setQueryData(signalPlanKeys.list(), [
			{ plan_id: "future", instrument_id: 42, status: "pending", progress: { remaining_shares: 700 } },
			{
				plan_id: "stopped",
				instrument_id: 43,
				status: "partially_booked",
				stopped_remaining_shares: 300,
				progress: { remaining_shares: 300 },
			},
			{
				plan_id: "confirmed",
				instrument_id: 44,
				status: "pending",
				progress: { remaining_shares: 0, confirmed_pending_shares: 700 },
			},
			{ plan_id: "blocked", instrument_id: 45, status: "vetoed", progress: { remaining_shares: 100 } },
		]);
		const badge = () => screen.queryByTestId("sub-nav-signals-pending-badge");
		render(
			<QueryClientProvider client={client}>
				<DomainSubNav activeDomain="portfolio" />
			</QueryClientProvider>,
		);
		expect(badge()).toHaveTextContent("跨日 2");
		act(() => useQueryClockStore.getState().enterHistorical("2026-06-01", "PRE_OPEN"));
		expect(badge()).toBeNull();
		expect(screen.getByRole("link", { name: "次日信号" })).toHaveAttribute("href", "/portfolio/signals");
		act(() => useQueryClockStore.getState().returnToLive());
		expect(badge()).toHaveTextContent("跨日 2");
		expect(badge()).toHaveAttribute("title", "全账户跨日有未确认余量的计划，含已停执余量，排除已否决");
		server.use(http.get("/api/v1/portfolio/signal-plans", () => new HttpResponse(null, { status: 503 })));
		await client.refetchQueries({ queryKey: signalPlanKeys.list() });
		await waitFor(() => expect(badge()).toBeNull());
	});

	it("renders all persistent System sub-navigation tabs", () => {
		mockUseLocation.mockReturnValue({ pathname: "/system/settings" });
		render(<DomainSubNav activeDomain="system" />);
		expect(screen.getByRole("link", { name: "偏好设置" })).toHaveAttribute("aria-current", "page");
		expect(screen.getByRole("link", { name: "数据与调度" })).toHaveAttribute("href", "/system");
	});
});
