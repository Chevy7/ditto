import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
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

function delayedRead() {
	let resolve: () => void = () => undefined;
	const promise = new Promise<void>((release) => {
		resolve = release;
	});
	return { promise, resolve };
}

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

	it("reveals a partially visible tab on keyboard focus without centering the page", () => {
		mockUseLocation.mockReturnValue({ pathname: "/portfolio/accounts" });
		render(<DomainSubNav activeDomain="portfolio" />);
		const link = screen.getByRole("link", { name: "组合风险" });
		link.scrollIntoView = vi.fn();
		link.focus();
		expect(link.scrollIntoView).toHaveBeenCalledWith({ block: "nearest", inline: "nearest" });
	});

	it("indicates only directions with hidden tabs as the strip scrolls and resizes", () => {
		render(<DomainSubNav activeDomain="portfolio" />);
		const nav = screen.getByRole("navigation");
		const left = () => screen.queryByTitle("向左滚动查看更多导航");
		const right = () => screen.queryByTitle("向右滚动查看更多导航");
		expect(left()).toBeNull();
		expect(right()).toBeNull();
		Object.defineProperties(nav, {
			scrollWidth: { value: 350, configurable: true },
			clientWidth: { value: 140, configurable: true },
		});
		fireEvent.scroll(nav);
		expect(right()).toBeVisible();
		expect(left()).toBeNull();
		nav.scrollLeft = 100;
		fireEvent.scroll(nav);
		expect(left()).toBeVisible();
		expect(right()).toBeVisible();
		nav.scrollLeft = 210;
		fireEvent.scroll(nav);
		expect(left()).toBeVisible();
		expect(right()).toBeNull();
		nav.scrollLeft = 0;
		Object.defineProperty(nav, "clientWidth", { value: 350 });
		fireEvent.scroll(nav);
		expect(left()).toBeNull();
		expect(right()).toBeNull();
	});

	it("keeps focus visible when a late badge changes a sibling's width", () => {
		let resize = () => {};
		const observe = vi.fn();
		const disconnect = vi.fn();
		vi.stubGlobal(
			"ResizeObserver",
			class {
				constructor(callback: () => void) {
					resize = callback;
				}
				observe = observe;
				disconnect = disconnect;
			},
		);
		try {
			const { unmount } = render(<DomainSubNav activeDomain="portfolio" />);
			const review = screen.getByRole("link", { name: "深度复盘" });
			review.scrollIntoView = vi.fn();
			review.focus();
			expect(observe).toHaveBeenCalledWith(screen.getByRole("link", { name: "次日信号" }));
			expect(observe).toHaveBeenCalledWith(screen.getByRole("navigation"));
			resize();
			expect(review.scrollIntoView).toHaveBeenCalledTimes(2);
			review.blur();
			resize();
			expect(review.scrollIntoView).toHaveBeenCalledTimes(2);
			unmount();
			expect(disconnect).toHaveBeenCalled();
		} finally {
			vi.unstubAllGlobals();
		}
	});

	it("shows cross-day counts only after a successful live read, including a quick return from history", async () => {
		const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
		const plans = [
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
		];
		const url = "/api/v1/portfolio/signal-plans";
		server.use(http.get(url, () => HttpResponse.json({ plans })));
		const badge = () => screen.queryByTestId("sub-nav-signals-pending-badge");
		render(
			<QueryClientProvider client={client}>
				<DomainSubNav activeDomain="portfolio" />
			</QueryClientProvider>,
		);
		await waitFor(() => expect(badge()).toHaveTextContent("跨日 2"));
		act(() => useQueryClockStore.getState().enterHistorical("2026-06-01", "PRE_OPEN"));
		expect(badge()).toBeNull();
		expect(screen.getByRole("link", { name: "次日信号" })).toHaveAttribute("href", "/portfolio/signals");
		const retry = delayedRead();
		server.use(
			http.get(url, async () => {
				await retry.promise;
				return new HttpResponse(null, { status: 503 });
			}),
		);
		act(() => useQueryClockStore.getState().returnToLive());
		expect(badge()).toBeNull();
		retry.resolve();
		await waitFor(() => expect(client.getQueryState(signalPlanKeys.list())?.status).toBe("error"));
		expect(badge()).toBeNull();
		server.use(http.get(url, () => HttpResponse.json({ plans: plans.slice(0, 1) })));
		act(() => useQueryClockStore.getState().enterHistorical("2026-06-01", "PRE_OPEN"));
		act(() => useQueryClockStore.getState().returnToLive());
		await waitFor(() => expect(badge()).toHaveTextContent("跨日 1"));
		expect(badge()).toHaveAttribute("title", "全账户跨日有未确认余量的计划，含已停执余量，排除已否决");
	});

	it("discards a live response started before the trip through history", async () => {
		const late = delayedRead();
		let reads = 0;
		server.use(
			http.get("/api/v1/portfolio/signal-plans", async () => {
				const previous = ++reads === 1;
				if (previous) await late.promise;
				const plan = { plan_id: "p", instrument_id: 42, status: "pending", progress: { remaining_shares: 100 } };
				return HttpResponse.json({ plans: previous ? [plan, { ...plan, plan_id: "late" }] : [plan] });
			}),
		);
		const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
		render(
			<QueryClientProvider client={client}>
				<DomainSubNav activeDomain="portfolio" />
			</QueryClientProvider>,
		);
		await waitFor(() => expect(reads).toBe(1));
		act(() => useQueryClockStore.getState().enterHistorical("2026-06-01", "PRE_OPEN"));
		act(() => useQueryClockStore.getState().returnToLive());
		late.resolve();
		expect(await screen.findByTestId("sub-nav-signals-pending-badge")).toHaveTextContent("跨日 1");
	});

	it("renders all persistent System sub-navigation tabs", () => {
		mockUseLocation.mockReturnValue({ pathname: "/system/settings" });
		render(<DomainSubNav activeDomain="system" />);
		expect(screen.getByRole("link", { name: "偏好设置" })).toHaveAttribute("aria-current", "page");
		expect(screen.getByRole("link", { name: "数据与调度" })).toHaveAttribute("href", "/system");
	});
});
