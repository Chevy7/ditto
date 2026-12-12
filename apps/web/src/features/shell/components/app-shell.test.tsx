import { render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { WorkspaceShell } from "./workspace-shell";

const mockUseLocation = vi.fn().mockReturnValue({ pathname: "/" });
const mockUseMatches = vi.fn().mockReturnValue([]);

vi.mock("@tanstack/react-router", async () => {
	const actual = await vi.importActual<typeof import("@tanstack/react-router")>("@tanstack/react-router");
	return {
		...actual,
		useLocation: () => mockUseLocation(),
		useMatches: () => mockUseMatches(),
		useRouter: () => ({ routesById: {} }),
		Link: ({ children, to, ...props }: { children: React.ReactNode; to: string; [key: string]: unknown }) => (
			<a href={to} data-testid={`link-${to}`} {...props}>
				{children}
			</a>
		),
	};
});

describe("WorkspaceShell", () => {
	beforeEach(() => {
		vi.clearAllMocks();
		mockUseLocation.mockReturnValue({ pathname: "/" });
	});

	it("renders vertical flex layout with 48px top header, zero left Rail, and zero NoiseLayer", () => {
		const { container } = render(<WorkspaceShell>Page Content</WorkspaceShell>);
		const shell = container.firstChild as HTMLElement;
		expect(shell.className).toContain("flex");
		expect(shell.className).toContain("flex-col");
		expect(shell.className).toContain("h-screen");
		expect(shell.className).toContain("w-screen");

		expect(screen.getByRole("banner")).toBeInTheDocument();
		expect(screen.getByRole("navigation", { name: "主导航" })).toBeInTheDocument();
		expect(container.querySelector("[data-slot='rail']")).toBeNull();
		expect(container.querySelector("[data-slot='noise-layer']")).toBeNull();
		expect(screen.getByText("Page Content")).toBeInTheDocument();
	});

	it("provides a scrollable main viewport (min-h-0 flex-1 overflow-y-auto) to prevent Portfolio clipping", () => {
		render(<WorkspaceShell>Long Portfolio Ledger</WorkspaceShell>);
		const main = screen.getByRole("main");
		expect(main.className).toContain("min-h-0");
		expect(main.className).toContain("flex-1");
		expect(main.className).toContain("overflow-y-auto");
	});

	it("renders persistent 36px sub-navigation for non-Today domains and hides it on Today", () => {
		const { rerender } = render(<WorkspaceShell>Today</WorkspaceShell>);
		expect(screen.queryByRole("navigation", { name: /子导航/ })).not.toBeInTheDocument();

		mockUseLocation.mockReturnValue({ pathname: "/research/strategies/strat-001" });
		rerender(<WorkspaceShell>Strategy</WorkspaceShell>);
		expect(document.documentElement).toHaveAttribute("data-domain", "research");
		expect(screen.getByRole("navigation", { name: "研究子导航" })).toBeInTheDocument();
	});

	it("renders optional timeTravelBanner and overlays slots", () => {
		render(
			<WorkspaceShell
				timeTravelBanner={<div role="status">历史时点视图 · 2026-06-15 POST_CLOSE</div>}
				overlays={<div data-testid="shell-overlays" />}
			>
				Content
			</WorkspaceShell>,
		);
		expect(screen.getByRole("status")).toHaveTextContent("历史时点视图");
		expect(screen.getByTestId("shell-overlays")).toBeInTheDocument();
	});
});
