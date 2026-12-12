import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useQueryClockStore, useUIPreferences } from "@/features/shell";
import { todaySummaryHandler } from "@/mocks/handlers/home";
import { server } from "@/mocks/server";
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
		http.get("*/api/v1/manual/accounts", () =>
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
		http.get("*/api/v1/paper/accounts", () =>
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

describe("Home dashboard workflow", () => {
	it("composes Today v2 summary with real manual/paper account options and continuous canvas", async () => {
		render(<HomePage />, { wrapper: wrapper() });

		expect(await screen.findByTestId("today-breadth-primary")).toHaveTextContent("60.0%");
		expect(screen.getByTestId("today-account-pnl-primary")).toHaveTextContent("+390.00");
		expect(screen.getByTestId("today-macro-pulse-strip")).toHaveAttribute("href", "/markets?view=macro");
		const select = await screen.findByTestId("today-default-account-select");
		expect(select).toHaveTextContent("主手工实盘（手工）");
		expect(select).toHaveTextContent("模拟趋势账户（模拟）");
	});
});
