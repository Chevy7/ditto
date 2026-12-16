import { render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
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

	it("does not render on Today (home) domain", () => {
		mockUseLocation.mockReturnValue({ pathname: "/" });
		const { container } = render(<DomainSubNav activeDomain="home" />);
		expect(container.firstChild).toBeNull();
	});

	it("renders all persistent Markets sub-navigation tabs and marks active link", () => {
		mockUseLocation.mockReturnValue({ pathname: "/markets/watchlist" });
		render(<DomainSubNav activeDomain="markets" />);
		expect(screen.getByRole("navigation", { name: "市场子导航" })).toBeInTheDocument();
		expect(screen.getByRole("link", { name: "自选清单" })).toHaveAttribute("aria-current", "page");
		expect(screen.getByRole("link", { name: "事件日历" })).toHaveAttribute("href", "/markets/calendar");
		expect(screen.getByRole("link", { name: "市场总览" })).not.toHaveAttribute("aria-current");
	});

	it("renders all persistent Portfolio sub-navigation tabs for v2 4-route IA", () => {
		mockUseLocation.mockReturnValue({ pathname: "/portfolio/accounts" });
		render(<DomainSubNav activeDomain="portfolio" />);
		expect(screen.getByRole("link", { name: "三账户账本" })).toHaveAttribute("aria-current", "page");
		expect(screen.getByRole("link", { name: "今日信号" })).toHaveAttribute("href", "/portfolio/signals");
		expect(screen.getByRole("link", { name: "深度复盘" })).toHaveAttribute("href", "/portfolio/review");
		expect(screen.getByRole("link", { name: "组合风险" })).toHaveAttribute("href", "/portfolio/risk");
	});

	it("renders all persistent System sub-navigation tabs", () => {
		mockUseLocation.mockReturnValue({ pathname: "/system/settings" });
		render(<DomainSubNav activeDomain="system" />);
		expect(screen.getByRole("link", { name: "工作台设置" })).toHaveAttribute("aria-current", "page");
		expect(screen.getByRole("link", { name: "数据湖运维" })).toHaveAttribute("href", "/system");
	});
});
