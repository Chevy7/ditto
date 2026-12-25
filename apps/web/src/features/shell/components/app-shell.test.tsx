import { render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { resetCompatibilityStateForTests, verifyBackendCompatibility } from "@/api/bootstrap";
import { CONTRACT_MISMATCH_BANNER_MESSAGE } from "@/api/compatibility";
import type { ApiClient } from "@/api/transport";
import { useNavigationTrailStore } from "@/features/navigation";
import { useUIPreferences } from "../stores/ui-preferences-store";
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

describe("WorkspaceShell (V15 52px rail + 44px topbar + 28px status bar)", () => {
	beforeEach(() => {
		vi.clearAllMocks();
		mockUseLocation.mockReturnValue({ pathname: "/" });
		useNavigationTrailStore.getState().clearTrail();
		useUIPreferences.setState({ theme: "mist", density: "standard", marketRegion: "cn" });
	});

	it("renders V15 CSS grid with 52px 5-domain left rail, 44px single-row topbar, and 28px unified status bar", () => {
		const { container } = render(<WorkspaceShell>Page Content</WorkspaceShell>);
		const shell = container.firstChild as HTMLElement;
		expect(shell.className).toContain("grid");
		expect(shell.className).toContain("grid-cols-[var(--width-rail)_minmax(0,1fr)]");
		expect(shell.className).toContain("grid-rows-[var(--height-topbar)_minmax(0,1fr)_var(--height-status-bar)]");
		expect(shell.className).toContain("h-screen");
		expect(shell.className).toContain("w-screen");
		expect(shell.className).toContain("overflow-hidden");

		expect(container.querySelector("[data-slot='rail']")).toBeInTheDocument();
		expect(screen.getByRole("navigation", { name: "主导航" })).toBeInTheDocument();
		expect(screen.getByRole("banner")).toBeInTheDocument();
		expect(container.querySelector("[data-slot='status-bar']")).toBeInTheDocument();
		expect(container.querySelector("[data-slot='status-bar']")?.className).not.toContain("fixed");
		expect(container.querySelector("[data-slot='noise-layer']")).toBeNull();
		expect(screen.getByText("Page Content")).toBeInTheDocument();
	});

	it("provides a single main scroll container without nested double overflow-y-auto on <main>", () => {
		const { container } = render(<WorkspaceShell>Long Portfolio Ledger</WorkspaceShell>);
		const main = screen.getByRole("main");
		expect(main.className).toContain("overflow-hidden");
		expect(main.className).not.toContain("overflow-y-auto");
		const scrollPane = container.querySelector("[data-scroll-pane='main']") as HTMLElement;
		expect(scrollPane).toBeInTheDocument();
		expect(scrollPane.className).toContain("overflow-y-auto");
		expect(scrollPane.className).toContain("min-h-0");
		expect(scrollPane.className).toContain("flex-1");
	});

	it("renders domain sub-tabs inside the single 44px topbar and Today label on '/'", () => {
		const { rerender } = render(<WorkspaceShell>Today</WorkspaceShell>);
		expect(screen.queryByRole("navigation", { name: /子导航/ })).not.toBeInTheDocument();
		expect(screen.getByTestId("today-subtab")).toHaveTextContent("今日驾驶舱");

		mockUseLocation.mockReturnValue({ pathname: "/research/strategies/strat-001" });
		rerender(<WorkspaceShell>Strategy</WorkspaceShell>);
		expect(document.documentElement).toHaveAttribute("data-domain", "research");
		expect(screen.getByRole("navigation", { name: "研究子导航" })).toBeInTheDocument();
	});

	afterEach(() => {
		resetCompatibilityStateForTests();
	});

	it("renders optional timeTravelBanner inside main viewport and overlays slot", () => {
		render(
			<WorkspaceShell
				timeTravelBanner={<div data-testid="time-travel-banner">历史时点视图 · 2026-06-15 POST_CLOSE</div>}
				overlays={<div data-testid="shell-overlays" />}
			>
				Content
			</WorkspaceShell>,
		);
		expect(screen.getByTestId("time-travel-banner")).toHaveTextContent("历史时点视图");
		expect(screen.getByTestId("shell-overlays")).toBeInTheDocument();
	});

	it("renders the top-bar contract-version-mismatch-banner when apiContractSha256 drifts", async () => {
		const get = vi.fn().mockResolvedValue({
			status: "running",
			version: "0.1.0",
			product_version: "0.1.0",
			git_sha: "a".repeat(40),
			api_contract_version: "v1",
			api_contract_sha256: "f".repeat(64),
			environment: "development",
			features: { data_collection: true, data_validation: true, backtest: true, trading: true },
			observability: { level: "INFO", structured: true },
		});
		await verifyBackendCompatibility({
			build: {
				productVersion: "0.1.0",
				gitSha: "a".repeat(40),
				apiContractVersion: "v1",
				apiContractSha256: "b".repeat(64),
			},
			client: { get: get as ApiClient["get"] },
		});
		render(<WorkspaceShell>Content</WorkspaceShell>);
		const banner = screen.getByTestId("contract-version-mismatch-banner");
		expect(banner).toHaveTextContent(CONTRACT_MISMATCH_BANNER_MESSAGE);
		expect(screen.getByRole("button", { name: "立即刷新" })).toBeInTheDocument();
	});
});
