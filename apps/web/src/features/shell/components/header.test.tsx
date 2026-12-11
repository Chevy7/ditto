import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ShellHeader } from "./header";
import { ShellHeaderExtension } from "./shell-header-extension";

const mockUseMatches = vi.fn().mockReturnValue([]);
const mockRoutesById: Record<string, { options?: { staticData?: { title?: string } } }> = {};

vi.mock("@tanstack/react-router", async () => {
	const actual = await vi.importActual<typeof import("@tanstack/react-router")>("@tanstack/react-router");
	return {
		...actual,
		useMatches: () => mockUseMatches(),
		useRouter: () => ({ routesById: mockRoutesById }),
		Link: ({ children, to, ...props }: { children: React.ReactNode; to: string; [key: string]: unknown }) => (
			<a href={to} {...props}>
				{children}
			</a>
		),
	};
});

describe("ShellHeader", () => {
	beforeEach(() => {
		vi.clearAllMocks();
		for (const key of Object.keys(mockRoutesById)) {
			delete mockRoutesById[key];
		}
	});

	it("renders the single-row 48px flat header with five-domain horizontal navigation", () => {
		const { container } = render(<ShellHeader activeDomain="portfolio" />);
		const header = container.firstChild as HTMLElement;
		expect(header.className).toContain("min-h-(--height-header)");
		expect(header.className).not.toContain("backdrop-blur");

		expect(screen.getByRole("navigation", { name: "主导航" })).toBeInTheDocument();
		for (const label of ["今日", "市场", "研究", "组合", "系统"]) {
			expect(screen.getByRole("link", { name: label })).toBeInTheDocument();
		}
		expect(screen.getByRole("link", { name: "组合" })).toHaveAttribute("aria-current", "page");
	});

	it("exposes executable ⌘K button, optional clock pill, and preferences without fake disabled icons", async () => {
		const user = userEvent.setup();
		const onOpenCommand = vi.fn();
		render(
			<ShellHeader onOpenCommand={onOpenCommand} clockPill={<button type="button">POST_CLOSE 2026-12-10</button>} />,
		);

		const cmdBtn = screen.getByRole("button", { name: "打开全局命令" });
		expect(cmdBtn).toHaveAttribute("data-shell-utility", "command");
		expect(cmdBtn).not.toHaveAttribute("aria-disabled", "true");
		await user.click(cmdBtn);
		expect(onOpenCommand).toHaveBeenCalledOnce();

		expect(screen.getByRole("button", { name: "POST_CLOSE 2026-12-10" })).toBeInTheDocument();
		expect(screen.getByRole("button", { name: "账户与视图偏好" })).toHaveAttribute("data-shell-utility", "account");

		// Fake disabled buttons are completely eliminated
		expect(screen.queryByRole("button", { name: "打开 Agent 工作入口" })).not.toBeInTheDocument();
		expect(screen.queryByRole("button", { name: "通知" })).not.toBeInTheDocument();
		expect(screen.queryByRole("button", { name: "帮助" })).not.toBeInTheDocument();
	});

	it("hosts route-specific controls without introducing a second header", () => {
		render(
			<>
				<ShellHeader />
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
		render(<ShellHeader />);
		expect(screen.getByRole("heading", { level: 1, name: "市场" })).toHaveAttribute("data-slot", "route-title");
	});
});
