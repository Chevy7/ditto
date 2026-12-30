import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { afterEach, expect, it, vi } from "vitest";
import { server } from "@/test/setup-msw";
import { fetchManualAccountLedger } from "../../api/manual-accounts";
import { ReviewCockpitPage } from "../../reviews/components/review-cockpit-page";
import { RiskPage } from "../../risk/components/risk-page";
import { SignalsPage } from "../../signals/components/signals-page";
import { manualAccountChoice } from "../hooks/use-manual-account-choice";
import { UnifiedAccountsPage } from "./unified-accounts-page";

vi.mock("@tanstack/react-router", async (importOriginal) => ({
	...(await importOriginal<typeof import("@tanstack/react-router")>()),
	Link: ({ to, children }: { to: string; children: ReactNode }) => <a href={to}>{children}</a>,
}));

afterEach(() => manualAccountChoice.setState(undefined));

function portfolio(ids: readonly string[]) {
	server.use(
		http.get("/api/v1/portfolio/accounts", () =>
			HttpResponse.json({
				data: {
					accounts: ids.map((account_id) => ({
						account_id,
						account_name: account_id === "manual-a" ? "乙" : "丁",
						account_kind: "manual",
						currency: "CNY",
						opened_at: "2026-04-16",
						event_count: 3,
					})),
				},
			}),
		),
	);
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	return render(<UnifiedAccountsPage activeTab="manual" />, {
		wrapper: ({ children }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>,
	});
}

it("opens risk, signals and review twice from the manual ledger without switching to the first account", async () => {
	const page = portfolio(["manual-b", "manual-a"]);
	fireEvent.click(await screen.findByRole("button", { name: "打开 乙" }));
	for (let round = 0; round < 2; round++) {
		page.rerender(<RiskPage />);
		await waitFor(() => expect(screen.getByLabelText("评估账户")).toHaveValue("manual-a"));
		page.rerender(<SignalsPage />);
		await waitFor(() => expect(screen.getByLabelText("对照 Manual 账户")).toHaveValue("manual-a"));
		page.rerender(<ReviewCockpitPage />);
		expect(screen.getByLabelText("复盘账户")).toHaveValue("manual-a");
		await screen.findByTestId("review-cash-identity");
	}
});

it("reviews an explicit account without retargeting the working ledger", async () => {
	const page = portfolio(["manual-b", "manual-a"]);
	fireEvent.click(await screen.findByRole("button", { name: "打开 丁" }));
	page.rerender(<ReviewCockpitPage initialAccountId="manual-a" initialAccountKind="manual" />);
	expect(screen.getByLabelText("复盘账户")).toHaveValue("manual-a");
	await screen.findByTestId("review-cash-identity");
	page.rerender(<SignalsPage />);
	expect(screen.getByLabelText("对照 Manual 账户")).toHaveValue("manual-b");
});

it("pins the original account but never substitutes a surviving manual account after removal", async () => {
	const ids = ["manual-b", "manual-a"];
	const page = portfolio(ids);
	page.rerender(<RiskPage initialAccountId="manual-a" />);
	await waitFor(() => expect(screen.getByLabelText("评估账户")).toHaveValue("manual-a"));
	ids.pop();
	page.rerender(<SignalsPage />);
	expect(await screen.findByText(/原实盘账户已不可用/)).toBeVisible();
	expect(screen.getByLabelText("对照 Manual 账户")).toHaveValue("");
	page.rerender(<ReviewCockpitPage />);
	expect(await screen.findByText(/原复盘账户已不可用/)).toBeVisible();
	expect(screen.getByLabelText("复盘账户")).toHaveValue("");
	expect(screen.queryByTestId("review-cash-identity")).toBeNull();
	expect(screen.getByTestId("review-open-blind-replay")).toBeDisabled();
	page.rerender(<RiskPage />);
	expect(await screen.findByText(/原实盘账户已不可用/)).toBeVisible();
	expect(screen.getByLabelText("评估账户")).toHaveValue("");
	expect(screen.queryByTestId("risk-account-state-banner")).toBeNull();
	fireEvent.change(screen.getByLabelText("评估账户"), { target: { value: "manual-b" } });
	expect(screen.queryByText(/原实盘账户已不可用/)).toBeNull();
});

it("requires a choice with two accounts, including after Paper, and honors a linked plan owner", async () => {
	const page = portfolio(["manual-a", "manual-b"]);
	page.rerender(<ReviewCockpitPage />);
	await screen.findByRole("option", { name: /Manual · 乙/ });
	expect(screen.getByLabelText("复盘账户")).toHaveValue("");
	expect(screen.getByText(/请选择复盘账户/)).toBeVisible();
	page.rerender(<SignalsPage />);
	await screen.findByRole("option", { name: /Manual · 乙/ });
	expect(screen.getByLabelText("对照 Manual 账户")).toHaveValue("");
	fireEvent.change(screen.getByLabelText("对照 Manual 账户"), { target: { value: "manual-b" } });
	page.rerender(<RiskPage initialPlanId="prior" initialAccountId="manual-a" />);
	expect(screen.getByLabelText("评估账户")).toHaveValue("manual-a");
	page.rerender(<UnifiedAccountsPage activeTab="paper" initialAccountId="paper-1" />);
	page.rerender(<RiskPage />);
	expect(screen.getByLabelText("评估账户")).toHaveValue("");
	expect(await screen.findByText(/请先选择实盘账户/)).toBeVisible();
});

it.each([false, true])(
	"keeps the returned ledger day and missing-price limit beside manual equity (complete=%s)",
	async (complete) => {
		const ledger = await fetchManualAccountLedger("manual-a", "2026-08-31");
		server.use(
			http.get("/api/v1/portfolio/accounts/manual-a/ledger", () =>
				HttpResponse.json({
					data: { ...ledger, snapshot: { ...ledger.snapshot, valuation_complete: complete } },
				}),
			),
		);
		portfolio(["manual-b", "manual-a"]);
		fireEvent.click(await screen.findByRole("button", { name: "打开 乙" }));
		const total = screen.getByTestId("accounts-hero-equity");
		await waitFor(() => expect(total).toHaveTextContent("账本截至 2026-08-31"));
		if (complete) expect(total).not.toHaveTextContent("缺价");
		else expect(total).toHaveTextContent("缺价 · 含成本占位");
	},
);
