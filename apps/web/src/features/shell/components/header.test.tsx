import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useNavigationTrailStore } from "@/features/navigation";
import { useUIPreferences } from "../hooks/use-ui-preferences";
import { DomainNavRail } from "./domain-nav-rail";
import { ShellHeader } from "./header";
import { ShellHeaderExtension } from "./shell-header-extension";

const mockUseLocation = vi.fn().mockReturnValue({ pathname: "/portfolio/signals" });
const mockUseMatches = vi.fn().mockReturnValue([]);
const mockRoutesById: Record<string, { options?: { staticData?: { title?: string } } }> = {};

vi.mock("@tanstack/react-router", async () => {
	const actual = await vi.importActual<typeof import("@tanstack/react-router")>("@tanstack/react-router");
	return {
		...actual,
		useLocation: () => mockUseLocation(),
		useMatches: () => mockUseMatches(),
		useRouter: () => ({ routesById: mockRoutesById }),
		Link: ({ children, to, ...props }: { children: React.ReactNode; to: string; [key: string]: unknown }) => (
			<a href={to} {...props}>
				{children}
			</a>
		),
	};
});

describe("V15 DomainNavRail & ShellHeader", () => {
	beforeEach(() => {
		vi.clearAllMocks();
		mockUseLocation.mockReturnValue({ pathname: "/portfolio/signals" });
		useNavigationTrailStore.getState().clearTrail();
		useUIPreferences.setState({ theme: "mist", density: "standard", marketRegion: "cn" });
		for (const key of Object.keys(mockRoutesById)) {
			delete mockRoutesById[key];
		}
	});

	it("renders 52px DomainNavRail with D brand mark, 5 domain buttons, and bottom ⌘K trigger", async () => {
		const user = userEvent.setup();
		const onOpenCommand = vi.fn();
		const { container } = render(<DomainNavRail activeDomain="portfolio" onOpenCommand={onOpenCommand} />);
		const rail = container.firstChild as HTMLElement;
		expect(rail.className).toContain("w-(--width-rail)");

		expect(screen.getByRole("navigation", { name: "主导航" })).toBeInTheDocument();
		for (const label of ["今日", "市场", "研究", "组合", "系统"]) {
			expect(screen.getByRole("link", { name: label })).toBeInTheDocument();
		}
		expect(screen.getByRole("link", { name: "组合" })).toHaveAttribute("aria-current", "page");

		await user.click(screen.getByRole("button", { name: "打开命令面板" }));
		expect(onOpenCommand).toHaveBeenCalledOnce();
	});

	it("renders the single-row 44px flat top sub-bar with sub-tabs, ⌘K search box, clock slot, and theme pair", async () => {
		const user = userEvent.setup();
		const onOpenCommand = vi.fn();
		const { container } = render(
			<ShellHeader
				activeDomain="portfolio"
				onOpenCommand={onOpenCommand}
				clockPill={<button type="button">POST_CLOSE 2026-12-10</button>}
			/>,
		);
		const header = container.firstChild as HTMLElement;
		expect(header.className).toContain("h-(--height-topbar)");
		expect(header.className).not.toContain("backdrop-blur");

		expect(screen.getByRole("navigation", { name: "组合子导航" })).toBeInTheDocument();

		const cmdBtn = screen.getByRole("button", { name: "打开全局命令" });
		expect(cmdBtn).toHaveAttribute("data-shell-utility", "command");
		await user.click(cmdBtn);
		expect(onOpenCommand).toHaveBeenCalledOnce();

		expect(screen.getByRole("button", { name: "POST_CLOSE 2026-12-10" })).toBeInTheDocument();
		// V15 four-element top bar: nothing beyond search, the injected slot and the theme pair.
		expect(screen.queryByTestId("shell-account-switcher")).toBeNull();
		expect(screen.queryByRole("button", { name: "账户与视图偏好" })).toBeNull();

		// Inline V15 Mist / Carbon theme pair
		const mistBtn = screen.getByTestId("theme-pair-mist");
		const carbonBtn = screen.getByTestId("theme-pair-carbon");
		expect(mistBtn).toHaveAttribute("aria-pressed", "true");
		expect(carbonBtn).toHaveAttribute("aria-pressed", "false");
		await user.click(carbonBtn);
		expect(document.documentElement).toHaveAttribute("data-theme", "carbon");
		expect(carbonBtn).toHaveAttribute("aria-pressed", "true");
	});

	it("shows trail back button when navigation trail has frames and triggers onPopTrail", async () => {
		const user = userEvent.setup();
		const onPopTrail = vi.fn();
		useNavigationTrailStore.getState().pushFrame({
			route: "/markets/screener",
			label: "选股器",
			scrollTopByPane: { main: 40 },
		});
		render(<ShellHeader activeDomain="markets" onPopTrail={onPopTrail} />);
		const backBtn = screen.getByTestId("shell-trail-back");
		expect(backBtn).toHaveTextContent("选股器");
		await user.click(backBtn);
		expect(onPopTrail).toHaveBeenCalledOnce();
	});

	it("hosts route-specific controls without introducing a second header", () => {
		render(
			<>
				<ShellHeader activeDomain="research" />
				<ShellHeaderExtension>
					<button type="button">Alpha mode</button>
				</ShellHeaderExtension>
			</>,
		);

		expect(screen.getByRole("button", { name: "Alpha mode" })).toBeInTheDocument();
		expect(screen.getAllByRole("banner")).toHaveLength(1);
	});

	it("records route staticData title as an accessible heading", () => {
		mockRoutesById["/markets"] = { options: { staticData: { title: "市场" } } };
		mockUseMatches.mockReturnValue([{ routeId: "/markets" }]);
		render(<ShellHeader activeDomain="markets" />);
		expect(screen.getByRole("heading", { level: 1, name: "市场" })).toHaveAttribute("data-slot", "route-title");
	});
});
