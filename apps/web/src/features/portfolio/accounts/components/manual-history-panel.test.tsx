import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { singleSegmentRiskPayload } from "@/test/fixtures/account-risk.fixture";
import { ManualHistoryPanel } from "./manual-history-panel";

vi.mock("@/components/chart", () => ({
	ChartCockpit: ({ ariaLabel }: { readonly ariaLabel?: string }) => (
		<section data-testid="mock-chart-cockpit" aria-label={ariaLabel} />
	),
}));

const LEDGER_REVISION = { event_count: 2, ledger_hash: "account-ledger:sha256:panel" };

function historyPayload() {
	return {
		result_id: "manual-history:sha256:panel-1",
		account_id: "manual-main",
		currency: "CNY",
		start_date: "2026-03-02",
		end_date: "2026-03-04",
		knowledge_cutoff: "2026-03-04T08:00:00Z",
		publication_cutoff: "2026-03-04T08:00:00Z",
		source_snapshot_ids: ["snapshot:stock_daily:1"],
		ledger_revision: LEDGER_REVISION,
		method: "twr-linked-v1",
		valuation_policy_version: "account-valuation-published-v2",
		data_version_ids: ["snapshot:stock_daily:1"],
		data_limitations: [],
		points: [
			{
				on_date: "2026-03-02",
				valuation_instant: "2026-03-02T23:59:59.999999+08:00",
				total_value: "100.00",
				cash: "0.00",
				external_flow: "0",
				period_return: null,
				cumulative_return: "0",
				segment_id: 0,
				price_time: "2026-03-02T07:00:00Z",
				stale: false,
				source_snapshot_ids: ["snapshot:stock_daily:1"],
				quality: [],
			},
			{
				on_date: "2026-03-03",
				valuation_instant: "2026-03-03T23:59:59.999999+08:00",
				total_value: "110.00",
				cash: "0.00",
				external_flow: "0",
				period_return: "0.1",
				cumulative_return: "0.1",
				segment_id: 0,
				price_time: "2026-03-03T07:00:00Z",
				stale: false,
				source_snapshot_ids: ["snapshot:stock_daily:1"],
				quality: [],
			},
			{
				on_date: "2026-03-04",
				valuation_instant: "2026-03-04T23:59:59.999999+08:00",
				total_value: "221.00",
				cash: "100.00",
				external_flow: "100.00",
				period_return: "0.05",
				cumulative_return: "0.155",
				segment_id: 0,
				price_time: "2026-03-04T07:00:00Z",
				stale: false,
				source_snapshot_ids: ["snapshot:stock_daily:1"],
				quality: [],
			},
		],
		segments: [
			{
				segment_id: 0,
				start_date: "2026-03-02",
				end_date: "2026-03-04",
				start_value: "100.00",
				end_value: "221.00",
				linked_return: "0.155",
				closed_reason: "range_end",
				quality: [],
			},
		],
		risk: singleSegmentRiskPayload("0.155", {
			point_count: 3,
			segments: [
				{
					segment_id: 0,
					start_date: "2026-03-02",
					end_date: "2026-03-04",
					point_count: 3,
					chain_point_count: 3,
					return_count: 2,
					annualized_volatility: "0.5344",
					max_drawdown: "0",
					max_drawdown_peak_date: "2026-03-02",
					max_drawdown_trough_date: "2026-03-02",
					window_return: "0.155",
				},
			],
		}),
	};
}

function renderPanel(asOf = "2026-03-04", phase?: "PRE_OPEN" | "POST_CLOSE") {
	return render(
		<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
			<ManualHistoryPanel
				phase={phase ?? "POST_CLOSE"}
				accountId="manual-main"
				asOf={asOf}
				ledgerRevision={LEDGER_REVISION}
			/>
		</QueryClientProvider>,
	);
}

afterEach(() => {
	vi.unstubAllGlobals();
});

describe("ManualHistoryPanel", () => {
	it("shows identity guidance before any query is committed", () => {
		renderPanel();
		expect(screen.getByText("实盘记录（Manual）")).toBeInTheDocument();
		expect(screen.queryByText("模拟成交（Paper）")).not.toBeInTheDocument();
		expect(screen.getByText(/填写区间与规范数据版本后查询/)).toBeInTheDocument();
		expect(screen.getByRole("button", { name: "查询历史" })).toBeDisabled();
	});

	it("bounds historical details to the completed day while sending the actual clock", async () => {
		const user = userEvent.setup();
		let request: URL | undefined;
		vi.stubGlobal(
			"fetch",
			vi.fn<typeof fetch>(async (input) => {
				request = new URL(input instanceof Request ? input.url : String(input));
				return Response.json({ data: historyPayload() });
			}),
		);
		renderPanel("2026-03-05", "PRE_OPEN");
		const end = screen.getByLabelText("历史结束日期");
		expect(end).toHaveValue("2026-03-04");
		expect(screen.getByLabelText("知识截止")).toHaveValue("2026-03-05T09:00:00+08:00");
		await user.type(screen.getByLabelText("规范数据版本"), "snapshot:stock_daily:1");
		await user.clear(end);
		await user.type(end, "2026-03-05");
		expect(screen.getByRole("button", { name: "查询历史" })).toBeDisabled();
		await user.clear(end);
		await user.type(end, "2026-03-04");
		await user.click(screen.getByRole("button", { name: "查询历史" }));
		await waitFor(() => expect(request?.searchParams.get("phase")).toBe("PRE_OPEN"));
		expect(request?.searchParams.get("as_of_date")).toBe("2026-03-05");
		expect(request?.searchParams.get("end_date")).toBe("2026-03-04");
	});
	it("fetches with the committed identity and renders backend numbers only", async () => {
		const user = userEvent.setup();
		let requestedHref: string | undefined;
		vi.stubGlobal(
			"fetch",
			vi.fn<typeof fetch>(async (input) => {
				requestedHref = input instanceof Request ? input.url : String(input);
				return new Response(JSON.stringify({ data: historyPayload() }), {
					status: 200,
					headers: { "Content-Type": "application/json" },
				});
			}),
		);
		renderPanel();

		await user.clear(screen.getByLabelText("历史开始日期"));
		await user.type(screen.getByLabelText("历史开始日期"), "2026-03-02");
		expect(screen.getByLabelText("知识截止")).toHaveAttribute("readonly");
		expect(screen.getByLabelText("知识截止")).toHaveValue("2026-03-04T20:30:00+08:00");
		await user.type(screen.getByLabelText("规范数据版本"), "snapshot:stock_daily:1");
		await user.click(screen.getByRole("button", { name: "查询历史" }));

		await waitFor(() => {
			expect(screen.getAllByText("15.50%").length).toBeGreaterThan(0);
		});
		const requestedUrl = new URL(requestedHref ?? "");
		expect(requestedUrl.pathname).toBe("/api/v1/portfolio/accounts/manual-main/history");
		expect(requestedUrl.searchParams.get("ledger_hash")).toBe(LEDGER_REVISION.ledger_hash);
		expect(requestedUrl.searchParams.get("ledger_event_count")).toBe("2");
		expect(screen.getAllByText("10.00%").length).toBeGreaterThan(0);
		expect(screen.getAllByText("5.00%").length).toBeGreaterThan(0);
		expect(screen.getAllByText("221.00").length).toBeGreaterThan(0);
		expect(screen.getByText(/区间结束/)).toBeInTheDocument();
		expect(screen.getByText(/manual-history:sha256:panel-1/)).toBeInTheDocument();
	});

	it("renders an error with retry when the query fails", async () => {
		const user = userEvent.setup();
		vi.stubGlobal(
			"fetch",
			vi.fn<typeof fetch>(async () => new Response("boom", { status: 500 })),
		);
		renderPanel();

		await user.type(screen.getByLabelText("规范数据版本"), "snapshot:stock_daily:1");
		await user.click(screen.getByRole("button", { name: "查询历史" }));

		await waitFor(() => {
			expect(screen.getByRole("alert")).toHaveTextContent(/历史收益查询失败/);
		});
		expect(screen.getByRole("button", { name: "重试" })).toBeInTheDocument();
	});
});
