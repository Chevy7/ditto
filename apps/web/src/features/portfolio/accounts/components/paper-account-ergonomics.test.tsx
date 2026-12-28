import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { singleSegmentRiskPayload } from "@/test/fixtures/account-risk.fixture";
import { server } from "@/test/setup-msw";
import type { PaperAccountLedger, PaperSessionRead } from "../../api/paper-accounts";
import { PaperAccountWorkspace } from "./paper-account-workspace";

vi.mock("@/components/chart", () => ({
	ChartCockpit: ({ ariaLabel }: { readonly ariaLabel?: string }) => (
		<section data-testid="mock-chart-cockpit" aria-label={ariaLabel} />
	),
}));

function createWrapper() {
	const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
	return ({ children }: { children: ReactNode }) => (
		<QueryClientProvider client={client}>{children}</QueryClientProvider>
	);
}

const SESSION_READ: PaperSessionRead = {
	session: {
		account_id: "paper-auto-1",
		created_at: "2026-08-31T09:00:00+08:00",
		pause_reason: null,
		revision: 1,
		session_id: "session-auto-1",
		status: "running",
		strategy_id: "strat-v3-alpha",
		trade_date: "2026-08-31",
		updated_at: "2026-08-31T09:01:00+08:00",
	},
	executions: [],
	latest_reconciliation: null,
};

const PAPER_LEDGER: PaperAccountLedger = {
	account: {
		account_id: "paper-auto-1",
		account_kind: "paper",
		currency: "CNY",
		name: "动量专属模拟盘",
		opened_at: "2026-08-31T09:00:00+08:00",
	},
	events: [],
	snapshot: {
		account_id: "paper-auto-1",
		account_kind: "paper",
		as_of: "2026-08-31",
		cash: { available: "250000.00", frozen: "0.00", settled: "250000.00", total: "250000.00" },
		currency: "CNY",
		event_count: 1,
		ledger_hash: "account-ledger:sha256:auto-1",
		positions: [],
		realized_pnl: "0.00",
		total_fees: "0.00",
		total_value: "250000.00",
		unrealized_pnl: "0.00",
		valuation_complete: true,
	},
};

afterEach(() => {
	server.resetHandlers();
	vi.restoreAllMocks();
});

describe("Paper Ergonomics & TWR History Zero Raw IDs (Stage N1C)", () => {
	it("creates Paper account and session via strategy dropdown without requiring raw account/session/strategy ID hand-typing", async () => {
		const postedAccounts: unknown[] = [];
		const postedSessions: unknown[] = [];
		const onWorkspaceSelected = vi.fn();

		server.use(
			http.post("/api/v1/portfolio/paper/accounts", async ({ request }) => {
				const body = (await request.json()) as { account_id: string; name: string };
				postedAccounts.push(body);
				return HttpResponse.json(
					{
						data: {
							account: {
								account_id: body.account_id,
								account_kind: "paper",
								currency: "CNY",
								name: body.name,
								opened_at: "2026-08-31T09:00:00+08:00",
							},
							event: null,
							status: "created",
						},
					},
					{ status: 201 },
				);
			}),
			http.post("/api/v1/portfolio/paper/sessions", async ({ request }) => {
				const body = (await request.json()) as { account_id: string; session_id?: string; strategy_id?: string };
				postedSessions.push(body);
				return HttpResponse.json(
					{
						data: {
							action: "start",
							session: {
								...SESSION_READ.session,
								account_id: body.account_id,
								session_id: body.session_id ?? "session-srv-auto",
								strategy_id: body.strategy_id ?? "strat-v3-alpha",
							},
							status: "created",
						},
					},
					{ status: 201 },
				);
			}),
		);

		render(
			<PaperAccountWorkspace
				asOf="2026-08-31"
				strategyOptions={[
					{ strategyId: "strat-v3-alpha", name: "动量轮动核心", version: 3 },
					{ strategyId: "strat-v3-beta", name: "ETF 轮动", version: 1 },
				]}
				onWorkspaceSelected={onWorkspaceSelected}
			/>,
			{ wrapper: createWrapper() },
		);

		// Raw internal ID fields are gone from the main onboarding form
		expect(screen.queryByLabelText("Paper 账户 ID")).not.toBeInTheDocument();
		expect(screen.queryByLabelText("Paper 会话 ID")).not.toBeInTheDocument();
		expect(screen.queryByLabelText("策略 ID")).not.toBeInTheDocument();

		// User only picks account name, strategy by name from dropdown, and initial cash
		fireEvent.change(screen.getByLabelText("Paper 账户名称"), { target: { value: "动量专属模拟盘" } });
		fireEvent.change(screen.getByLabelText("选择跟跑策略"), { target: { value: "strat-v3-alpha" } });
		fireEvent.change(screen.getByLabelText("期初现金"), { target: { value: "250000" } });
		const create = screen.getByRole("button", { name: "创建 PAPER 账户并启动会话" });
		await waitFor(() => expect(create).toBeEnabled());
		fireEvent.click(create);

		await waitFor(() => expect(postedAccounts).toHaveLength(1));
		await waitFor(() => expect(postedSessions).toHaveLength(1));
		expect(postedSessions[0]).toMatchObject({
			strategy_id: "strat-v3-alpha",
			start_immediately: true,
		});
		expect(onWorkspaceSelected).toHaveBeenCalledTimes(1);
	});

	it("queries Paper TWR history without requiring manual comma-separated canonical version IDs", async () => {
		let capturedUrl = "";
		server.use(
			http.get("/api/v1/portfolio/paper/sessions/session-auto-1", () => HttpResponse.json({ data: SESSION_READ })),
			http.get("/api/v1/portfolio/paper/accounts/paper-auto-1/ledger", () => HttpResponse.json({ data: PAPER_LEDGER })),
			http.get("/api/v1/portfolio/paper/accounts/paper-auto-1/history", ({ request }) => {
				capturedUrl = request.url;
				return HttpResponse.json({
					data: {
						result_id: "paper-history:sha256:auto-resolved-1",
						account_id: "paper-auto-1",
						currency: "CNY",
						start_date: "2026-08-01",
						end_date: "2026-08-31",
						knowledge_cutoff: "2026-08-31T23:59:59+08:00",
						publication_cutoff: "2026-08-31T23:59:59+08:00",
						source_snapshot_ids: ["canonical:auto-v1"],
						ledger_revision: { event_count: 1, ledger_hash: "account-ledger:sha256:auto-1" },
						method: "twr-linked-v1",
						valuation_policy_version: "account-valuation-published-v2",
						data_version_ids: ["canonical:auto-v1"],
						data_limitations: [],
						points: [],
						segments: [],
						risk: singleSegmentRiskPayload("0.042", { point_count: 2 }),
					},
				});
			}),
		);

		render(<PaperAccountWorkspace accountId="paper-auto-1" sessionId="session-auto-1" asOf="2026-08-31" />, {
			wrapper: createWrapper(),
		});

		await screen.findByText("模拟成交（Paper）");

		// Button is immediately enabled with zero manual version ID typing!
		const submitBtn = screen.getByRole("button", { name: "查询历史" });
		expect(submitBtn).toBeEnabled();
		fireEvent.click(submitBtn);

		await screen.findByText(/paper-history:sha256:auto-resolved-1/);
		const url = new URL(capturedUrl);
		expect(url.searchParams.getAll("data_version_ids")).toEqual([]);
	});
});
