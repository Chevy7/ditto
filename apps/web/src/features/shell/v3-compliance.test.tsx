import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { aiHandlers } from "@/mocks/handlers/ai";
import { backtestHandlers } from "@/mocks/handlers/backtest";
import { homeHandlers } from "@/mocks/handlers/home";
import { instrumentsHandlers } from "@/mocks/handlers/instruments";
import { intelligenceHandlers } from "@/mocks/handlers/intelligence";
import { marketsHandlers } from "@/mocks/handlers/markets";
import { portfolioHandlers } from "@/mocks/handlers/portfolio";
import { researchHandlers } from "@/mocks/handlers/research";
import { strategyHandlers } from "@/mocks/handlers/strategy";
import { systemHandlers } from "@/mocks/handlers/system";
import { server } from "@/test/setup-msw";

vi.mock("@tanstack/react-router", async () => {
	const actual = await vi.importActual<typeof import("@tanstack/react-router")>("@tanstack/react-router");
	return {
		...actual,
		Link: ({
			to,
			params,
			search,
			children,
			...rest
		}: {
			to: string;
			params?: Record<string, string>;
			search?: Record<string, string>;
			children?: ReactNode;
			[key: string]: unknown;
		}) => {
			let href = to;
			if (params) {
				for (const [k, v] of Object.entries(params)) href = href.replace(`$${k}`, v);
			}
			if (search && Object.keys(search).length > 0) href = `${href}?${new URLSearchParams(search).toString()}`;
			return (
				<a href={href} {...rest}>
					{children}
				</a>
			);
		},
	};
});

const complianceTestTimeoutMs = 15_000;

function createQueryClient(): QueryClient {
	return new QueryClient({
		defaultOptions: {
			queries: { retry: false, refetchOnWindowFocus: false },
		},
	});
}

function createWrapper() {
	const qc = createQueryClient();
	return function Wrapper({ children }: { children: ReactNode }) {
		return <QueryClientProvider client={qc}>{children}</QueryClientProvider>;
	};
}

/**
 * v3 Interaction Framework Compliance Tests
 *
 * Validates cross-page consistency of v3 design decisions:
 * - D1: L1/L2/L3 information hierarchy
 * - D2: Collapsed sidebar enriched info (MiniSparkline)
 * - D3: Drawer width (440px)
 * - D4: Cross-page consistency
 */
describe("v3 Interaction Framework Compliance", () => {
	beforeAll(() => {
		server.use(
			...homeHandlers,
			...portfolioHandlers,
			...aiHandlers,
			...systemHandlers,
			...instrumentsHandlers,
			...strategyHandlers,
			...marketsHandlers,
			...researchHandlers,
			...intelligenceHandlers,
			...backtestHandlers,
		);
	});

	beforeEach(() => {
		const qc = createQueryClient();
		qc.clear();
	});

	describe("Drawer width token", () => {
		it("drawer component uses --width-drawer (440px) token", async () => {
			const { Drawer, DrawerContent, DrawerHeader, DrawerTitle } = await import("@/components/ui/drawer");
			render(
				<Drawer open={true} onOpenChange={() => {}}>
					<DrawerContent>
						<DrawerHeader>
							<DrawerTitle>Test</DrawerTitle>
						</DrawerHeader>
						Content
					</DrawerContent>
				</Drawer>,
			);
			await waitFor(() => {
				const content = document.querySelector("[data-slot='sheet-content']") as HTMLElement;
				expect(content).toBeTruthy();
				expect(content.className).toContain("w-(--width-drawer)");
			});
		});
	});

	describe("MiniSparkline component", () => {
		it("MiniSparkline is exported from data-viz barrel", async () => {
			const mod = await import("@/components/data-viz");
			expect(mod.MiniSparkline).toBeDefined();
		});
	});

	describe("L1/L2/L3 annotation coverage", () => {
		it(
			"Home page has at least one L1 unit",
			async () => {
				const { HomePage } = await import("@/features/today/components/home-page");
				const wrapper = createWrapper();
				render(<HomePage />, { wrapper });
				await waitFor(() => {
					const l1Units = document.querySelectorAll("[data-info-level='l1']");
					expect(l1Units.length).toBeGreaterThanOrEqual(1);
				});
			},
			complianceTestTimeoutMs,
		);

		it("Factor Lab v2 has at least one L1 unit", async () => {
			const { FactorLabPage } = await import("@/features/research");
			const wrapper = createWrapper();
			render(<FactorLabPage />, { wrapper });
			await waitFor(() => {
				const l1Units = document.querySelectorAll("[data-info-level='l1']");
				expect(l1Units.length).toBeGreaterThanOrEqual(1);
			});
		});

		it("Platform page has at least one L1 unit", async () => {
			const { SystemPage } = await import("@/features/system/components/system-page");
			const wrapper = createWrapper();
			render(<SystemPage />, { wrapper });
			await waitFor(() => {
				const l1Units = document.querySelectorAll("[data-info-level='l1']");
				expect(l1Units.length).toBeGreaterThanOrEqual(1);
			});
		});

		it("Unified Accounts page has at least one L1 unit", async () => {
			const { UnifiedAccountsPage } = await import("@/features/portfolio/components/unified-accounts-page");
			const wrapper = createWrapper();
			render(<UnifiedAccountsPage activeTab="manual" onTabChange={() => {}} />, { wrapper });
			await waitFor(() => {
				const l1Units = document.querySelectorAll("[data-info-level='l1']");
				expect(l1Units.length).toBeGreaterThanOrEqual(1);
			});
		});

		it("Signals page has at least one L1 unit", async () => {
			const { SignalsPage } = await import("@/features/portfolio/components/signals-page");
			const wrapper = createWrapper();
			render(<SignalsPage />, { wrapper });
			await waitFor(() => {
				const l1Units = document.querySelectorAll("[data-info-level='l1']");
				expect(l1Units.length).toBeGreaterThanOrEqual(1);
			});
		});

		it("all annotated units have data-info-unit attribute", async () => {
			const { HomePage } = await import("@/features/today/components/home-page");
			const wrapper = createWrapper();
			render(<HomePage />, { wrapper });
			await waitFor(() => {
				const annotated = document.querySelectorAll("[data-info-level]");
				for (const el of annotated) {
					expect(
						el.getAttribute("data-info-unit"),
						`Element with data-info-level="${el.getAttribute("data-info-level")}" is missing data-info-unit`,
					).toBeTruthy();
				}
			});
		});
	});
});
