import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { createElement, type ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { instrumentsHandlers } from "@/mocks/handlers/instruments";
import { server } from "@/mocks/server";
import { InstrumentHubPage } from "./instrument-analysis-page";

vi.mock("@tanstack/react-router", async () => {
	const actual = await vi.importActual<typeof import("@tanstack/react-router")>("@tanstack/react-router");
	return {
		...actual,
		Link: ({ to, children, ...rest }: { to: string; children?: ReactNode; [k: string]: unknown }) => (
			<a href={to} {...rest}>
				{children}
			</a>
		),
		useParams: () => ({ id: "1000001" }),
	};
});

vi.mock("@/components/chart", () => ({
	ChartCockpit: () => createElement("div", { "data-testid": "cockpit-stub" }),
}));

function wrapper() {
	const qc = new QueryClient({
		defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false } },
	});
	return ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>;
}

describe("Instrument analysis workflow", () => {
	beforeEach(() => server.use(...instrumentsHandlers));

	it("composes InstrumentHubView with technical evidence slot and controlled onTabChange", async () => {
		const onTabChange = vi.fn();
		render(<InstrumentHubPage search={{ tab: "technical" }} onTabChange={onTabChange} />, { wrapper: wrapper() });
		expect(await screen.findByText("贵州茅台")).toBeInTheDocument();
		expect(screen.getByRole("tab", { name: "技术证据" })).toHaveAttribute("aria-selected", "true");
	});
});
