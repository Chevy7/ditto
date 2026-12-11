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
		expect(screen.getByRole("link", { name: "市场总览" })).not.toHaveAttribute("aria-current");
	});

	it("renders all persistent Portfolio sub-navigation tabs including Manual ledger", () => {
		mockUseLocation.mockReturnValue({ pathname: "/portfolio/manual" });
		render(<DomainSubNav activeDomain="portfolio" />);
		expect(screen.getByRole("link", { name: "手工账本" })).toHaveAttribute("aria-current", "page");
		expect(screen.getByRole("link", { name: "Paper 模拟" })).toHaveAttribute("href", "/portfolio/paper");
		expect(screen.getByRole("link", { name: "Model 目标" })).toHaveAttribute("href", "/portfolio/model");
	});

	it("renders all persistent System sub-navigation tabs", () => {
		mockUseLocation.mockReturnValue({ pathname: "/system/settings" });
		render(<DomainSubNav activeDomain="system" />);
		expect(screen.getByRole("link", { name: "工作台设置" })).toHaveAttribute("aria-current", "page");
		expect(screen.getByRole("link", { name: "数据湖运维" })).toHaveAttribute("href", "/system");
	});
});
