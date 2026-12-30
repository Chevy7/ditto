import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useQueryClockStore, useUIPreferences } from "@/features/shell";
import { systemDataHealthKeys, useSystemDataHealth } from "@/features/system";
import { todaySummaryHandler } from "@/mocks/handlers/home";
import { systemHandlers } from "@/mocks/handlers/system";
import { server } from "@/test/setup-msw";
import { HomePage } from "./home-dashboard";

vi.mock("@tanstack/react-router", () => ({
	useNavigate: () => vi.fn(),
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
}));

function wrapper() {
	const client = new QueryClient({
		defaultOptions: { queries: { refetchOnWindowFocus: false, retry: false } },
	});
	return ({ children }: { children: ReactNode }) => (
		<QueryClientProvider client={client}>{children}</QueryClientProvider>
	);
}

beforeEach(() => {
	window.localStorage.clear();
	useQueryClockStore.getState().reset();
	useUIPreferences.setState({ defaultHomeAccount: "model" });
	server.use(
		todaySummaryHandler,
		http.get("*/api/v1/portfolio/accounts", () =>
			HttpResponse.json({
				success: true,
				data: {
					accounts: [
						{
							account_id: "manual-main",
							account_name: "主手工实盘",
							account_kind: "manual",
							currency: "CNY",
							opened_at: "2026-01-01T00:00:00Z",
						},
					],
				},
			}),
		),
		http.get("*/api/v1/portfolio/paper/accounts", () =>
			HttpResponse.json({
				success: true,
				data: {
					accounts: [
						{
							account_id: "paper-main",
							account_name: "模拟趋势账户",
							account_kind: "paper",
							currency: "CNY",
							opened_at: "2026-01-01T00:00:00Z",
						},
					],
				},
			}),
		),
	);
});

function ClockConsumer() {
	useSystemDataHealth();
	return null;
}

describe("Home dashboard workflow", () => {
	it.each(["ready", "503", "unknown-phase", "missing-phase", "bad-date"] as const)(
		"waits for one live boundary before reading Today (%s)",
		async (scenario) => {
			const fails = scenario !== "ready";
			let release = () => {};
			const pending = new Promise<void>((resolve) => {
				release = resolve;
			});
			let healthReads = 0,
				summaryReads = 0;
			server.use(
				http.get("*/api/v1/system/data-health", async () => {
					healthReads++;
					if (healthReads === 1) {
						await pending;
						if (scenario === "503") return HttpResponse.json({ detail: "not ready" }, { status: 503 });
						if (fails)
							return HttpResponse.json({
								data: {
									datasets: [],
									current_clock: {
										as_of_date: scenario === "bad-date" ? "2026-09-31" : "2026-10-16",
										phase: scenario === "missing-phase" ? null : scenario === "unknown-phase" ? "TODAY" : "PRE_OPEN",
									},
								},
							});
					}
					return undefined;
				}),
				http.get("*/api/v1/today/summary", () => {
					summaryReads++;
					return undefined;
				}),
			);
			const client = new QueryClient({ defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false } } });
			render(
				<QueryClientProvider client={client}>
					<ClockConsumer />
					<HomePage />
				</QueryClientProvider>,
			);
			try {
				await waitFor(() => expect(client.isFetching()).toBe(1));
				expect(healthReads).toBe(1);
				expect(summaryReads).toBe(0);
				expect(screen.getByText(/正在核对业务日期/)).toBeVisible();
			} finally {
				release();
			}
			if (fails) {
				const retry = await screen.findByRole("button", { name: "重试业务时钟" });
				expect(summaryReads).toBe(0);
				fireEvent.click(retry);
			}
			expect(await screen.findByTestId("today-breadth-primary")).toHaveTextContent("60.0%");
			await waitFor(() => expect(client.isFetching()).toBe(0));
			expect(summaryReads).toBe(1);
			expect(healthReads).toBe(fails ? 2 : 1);
			expect(useQueryClockStore.getState().liveDate).toBe("2026-10-16");
		},
	);
	it("keeps the confirmed snapshot read-only when a later health poll fails, then recovers in place", async () => {
		const client = new QueryClient({ defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false } } });
		let summaryReads = 0;
		let healthReads = 0;
		server.use(
			http.get("*/api/v1/system/data-health", () => {
				healthReads++;
				if (healthReads === 2) return HttpResponse.json({ detail: "private poll detail" }, { status: 503 });
				return undefined;
			}),
			http.get("*/api/v1/today/summary", () => {
				summaryReads++;
				return undefined;
			}),
		);
		render(
			<QueryClientProvider client={client}>
				<HomePage />
			</QueryClientProvider>,
		);
		const check = await screen.findByTestId("today-preopen-check-btn");
		await waitFor(() => expect(check).toBeEnabled());
		expect(healthReads).toBe(1);
		await act(async () => {
			await client.invalidateQueries({ queryKey: systemDataHealthKeys.all });
		});
		await waitFor(() => expect(screen.getByTestId("today-preopen-check-btn")).toBeDisabled());
		expect(screen.getByTestId("today-breadth-primary")).toHaveTextContent("60.0%");
		expect(screen.getByRole("alert", { name: "业务时钟" })).toHaveTextContent(/上次核实/);
		expect(screen.queryByText(/private poll detail/)).toBeNull();
		expect(screen.queryByText(/摘要已读取/)).toBeNull();
		fireEvent.click(screen.getByRole("button", { name: "重试业务时钟" }));
		await waitFor(() => expect(screen.getByTestId("today-preopen-check-btn")).toBeEnabled());
		expect(screen.queryByRole("alert", { name: "业务时钟" })).toBeNull();
		expect(healthReads).toBe(3);
		expect(summaryReads).toBe(1);
	});
	it("keeps a historical account read independent of live clock recovery", async () => {
		useQueryClockStore.setState({ mode: "historical", asOfDate: "2026-10-12", phase: "PRE_OPEN" });
		const reads: string[][] = [];
		server.use(
			http.get("*/api/v1/system/data-health", () => HttpResponse.json({ detail: "down" }, { status: 503 })),
			http.get("*/api/v1/today/summary", ({ request }) => {
				const q = new URL(request.url).searchParams;
				reads.push([q.get("as_of_date") ?? "", q.get("phase") ?? ""]);
				return undefined;
			}),
		);
		render(<HomePage />, { wrapper: wrapper() });
		await screen.findByTestId("today-breadth-primary");
		expect(reads).toEqual([["2026-10-12", "PRE_OPEN"]]);
		expect(screen.queryByRole("button", { name: "重试业务时钟" })).toBeNull();
	});

	it("composes Today v2 summary with real manual/paper accounts and continuous canvas", async () => {
		render(<HomePage />, { wrapper: wrapper() });

		expect(await screen.findByTestId("today-breadth-primary")).toHaveTextContent("60.0%");
		expect(screen.getByTestId("today-account-pnl-primary")).toHaveTextContent("+390.00");
		expect(screen.getByTestId("today-macro-pulse-strip")).toHaveAttribute("href", "/markets?view=macro");
		expect(screen.getByRole("link", { name: "偏好设置切换首页默认账户" })).toHaveAttribute("href", "/system/settings");
		expect(screen.queryByTestId("today-accounts-degraded")).toBeNull();
	});

	it("目录失败只核对失效账户来源，保留用户指定账户", async () => {
		useUIPreferences.setState({ defaultHomeAccount: "manual-main" });
		let reads = 0;
		const selected: (string | null)[] = [];
		const observe = (event: { request: Request }) => {
			const url = new URL(event.request.url);
			if (url.pathname === "/api/v1/today/summary") selected.push(url.searchParams.get("account_id"));
			if (url.pathname === "/api/v1/portfolio/paper/accounts") reads++;
		};
		server.events.on("request:start", observe);
		try {
			server.use(
				http.get("*/api/v1/portfolio/accounts", () => HttpResponse.json({ detail: "private" }, { status: 503 }), {
					once: true,
				}),
			);
			render(<HomePage />, { wrapper: wrapper() });
			const retry = await screen.findByRole("button", { name: "重试实盘账户" });
			expect(await screen.findByTestId("today-account-pnl-primary")).toHaveTextContent("+390.00");
			expect(screen.queryByText(/已自动回退展示/)).toBeNull();
			expect(screen.queryByRole("link", { name: "建立手工账户" })).toBeNull();
			fireEvent.click(retry);
			await waitFor(() => expect(screen.queryByTestId("today-accounts-degraded")).toBeNull());
			expect(selected).toEqual(["manual-main"]);
			expect(reads).toBe(1);
		} finally {
			server.events.removeListener("request:start", observe);
		}
	});
	it("surfaces an explicit degraded notice when account directory fetch fails", async () => {
		server.use(http.get("*/api/v1/portfolio/accounts", () => HttpResponse.json({ detail: "boom" }, { status: 500 })));
		render(<HomePage />, { wrapper: wrapper() });

		expect(await screen.findByTestId("today-accounts-degraded")).toBeInTheDocument();
		expect(screen.getByTestId("today-breadth-primary")).toHaveTextContent("60.0%");
	});
});

it("finds the failing wave from today before visiting system", async () => {
	server.use(...systemHandlers);
	render(<HomePage />, { wrapper: wrapper() });
	fireEvent.click(await screen.findByText(/数据用途 · .*20:15 · 目标数据日/));
	const summary = await screen.findByRole("region", { name: "波次核对" });
	expect(summary).toHaveTextContent("ETF 净值");
	expect(summary).toHaveTextContent("末次心跳");
});
