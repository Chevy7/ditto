import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { type ReactNode, useState } from "react";
import { afterEach, expect, it, vi } from "vitest";
import type { UnifiedAccountTab } from "@/features/portfolio";
import { useQueryClockStore } from "@/features/shell";
import { systemDataHealthKeys } from "@/features/system";
import { server } from "@/test/setup-msw";
import { PortfolioAccountsWorkflow } from "./portfolio-accounts-workflow";

vi.mock("@tanstack/react-router", async (original) => ({
	...(await original<typeof import("@tanstack/react-router")>()),
	Link: ({ children }: { children: ReactNode }) => <span>{children}</span>,
}));

afterEach(() => {
	useQueryClockStore.getState().reset();
	window.history.replaceState({}, "", "/");
});

function openAccount() {
	const reads: URL[] = [];
	server.use(
		http.get("/api/v1/portfolio/accounts/manual-a/:operation", ({ request }) => {
			reads.push(new URL(request.url));
			return undefined;
		}),
	);
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	render(
		<QueryClientProvider client={client}>
			<PortfolioAccountsWorkflow tab="manual" accountId="manual-a" />
		</QueryClientProvider>,
	);
	return { client, reads };
}

it("waits for the first live clock, retries in place and preserves edits on later health failure", async () => {
	let fails = true;
	server.use(
		http.get("/api/v1/system/data-health", () =>
			fails
				? new HttpResponse(null, { status: 503 })
				: HttpResponse.json({ data: { current_clock: { as_of_date: "2026-12-29", phase: "PRE_OPEN" }, datasets: [] } }),
		),
	);
	const { client, reads } = openAccount();
	expect(screen.queryByTestId("unified-accounts-page")).toBeNull();
	const retry = await screen.findByRole("button", { name: "重试同步" });
	expect(screen.queryByTestId("manual-event-submit-btn")).toBeNull();
	expect(reads).toEqual([]);
	fails = false;
	fireEvent.click(retry);
	const quantity = await screen.findByLabelText("数量");
	fireEvent.change(quantity, { target: { value: "100" } });
	fails = true;
	await act(async () => {
		await client.refetchQueries({ queryKey: systemDataHealthKeys.all });
	});
	expect(screen.getByLabelText("数量")).toHaveValue("100");
	expect(reads.some((u) => u.pathname.endsWith("/ledger"))).toBe(true);
	expect(reads.map((u) => u.searchParams.get("phase"))).not.toContain("POST_CLOSE");
});

it("keeps an explicit historical account read-only when live health is unavailable", async () => {
	useQueryClockStore.getState().enterHistorical("2026-10-13", "PRE_OPEN");
	server.use(http.get("/api/v1/system/data-health", () => new HttpResponse(null, { status: 503 })));
	const { reads } = openAccount();
	await screen.findByText("我的实盘记录");
	const ledger = reads.find((url) => url.pathname.endsWith("/ledger"));
	expect(ledger?.searchParams.get("as_of_date")).toBe("2026-10-13");
	expect(ledger?.searchParams.get("phase")).toBe("PRE_OPEN");
	expect(ledger?.searchParams.get("ledger_view")).toBe("historical");
	expect(screen.getByTestId("manual-event-submit-btn")).toBeDisabled();
});

it("loads a pinned comparison during a live outage but gates switching to manual", async () => {
	const params = new URLSearchParams({
		tab: "model",
		mode: "comparison",
		strategy_id: "strategy-1",
		model_portfolio_id: "model-main",
		paper_account_id: "paper-main",
		manual_account_id: "manual-a",
		paper_session_id: "session-1",
		as_of_date: "2026-06-01",
		phase: "PRE_OPEN",
		data_version_ids: "snapshot:stock",
	});
	window.history.replaceState({}, "", `/portfolio/accounts?${params}`);
	const reads: URLSearchParams[] = [];
	server.use(
		http.get("/api/v1/system/data-health", () => new HttpResponse(null, { status: 503 })),
		http.get("/api/v1/portfolio/comparison", ({ request }) => {
			reads.push(new URL(request.url).searchParams);
			return new HttpResponse(null, { status: 404 });
		}),
	);
	function Accounts() {
		const [tab, setTab] = useState<UnifiedAccountTab>("model");
		return <PortfolioAccountsWorkflow tab={tab} onTabChange={setTab} />;
	}
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	render(
		<QueryClientProvider client={client}>
			<Accounts />
		</QueryClientProvider>,
	);
	await screen.findByRole("button", { name: "重试精确快照" });
	expect(reads).toHaveLength(1);
	expect(reads[0]?.get("as_of_date")).toBe("2026-06-01");
	expect(reads[0]?.get("phase")).toBe("PRE_OPEN");
	expect(reads[0]?.getAll("data_version_ids")).toEqual(["snapshot:stock"]);
	fireEvent.click(screen.getByTestId("accounts-tab-manual"));
	await screen.findByRole("button", { name: "重试同步" });
	expect(screen.queryByTestId("manual-event-submit-btn")).toBeNull();
});
