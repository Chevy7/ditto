import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { afterEach, expect, it } from "vitest";
import { useQueryClockStore } from "@/entities/query-clock";
import { instrumentsHandlers } from "@/mocks/handlers/instruments";
import { server } from "@/test/setup-msw";
import { InstrumentCapitalView } from "./instrument-capital-view";

afterEach(() => useQueryClockStore.getState().reset());

it("does not request latest facts while the business clock loads, then uses the visible date and phase", async () => {
	const seen: URLSearchParams[] = [];
	server.use(
		...instrumentsHandlers,
		http.get("/api/v1/instruments/:id/capital-profile", ({ request }) => {
			seen.push(new URL(request.url).searchParams);
			return HttpResponse.json({ error: "probe" }, { status: 503 });
		}),
	);
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	render(
		<QueryClientProvider client={client}>
			<InstrumentCapitalView id="1000001" />
		</QueryClientProvider>,
	);
	expect(screen.getByText(/等待业务时钟/)).toBeVisible();
	act(() => useQueryClockStore.getState().setLiveBoundary("2026-05-15", "PRE_OPEN"));
	await screen.findByText(/资金画像不可用/);
	expect(screen.getByLabelText("截至日期")).toHaveValue("2026-05-14");
	expect(seen.map((q) => [q.get("as_of_date"), q.get("phase"), q.get("end_date")])).toEqual([
		["2026-05-15", "PRE_OPEN", "2026-05-14"],
	]);
	act(() => useQueryClockStore.getState().setLiveBoundary("2026-05-15", "POST_CLOSE"));
	expect(screen.getByLabelText("截至日期")).toHaveValue("2026-05-15");
	client.clear();
});

it("展示降序响应中最新十条，显式刷新仅更新当前资金画像", async () => {
	useQueryClockStore.getState().setLiveBoundary("2026-12-04", "POST_CLOSE");
	let corrected = false;
	const days = [
		"11-03",
		"11-02",
		"10-30",
		"10-29",
		"10-28",
		"10-27",
		"10-26",
		"10-23",
		"10-22",
		"10-21",
		"10-20",
		"10-19",
	];
	const empty = { rows: [], latest_trade_date: null, data_coverage: null };
	const seat = { trade_date: "2026-11-03", exalter: "机构专用", side: "0", buy: 1000, sell: null };
	server.use(
		...instrumentsHandlers,
		http.get("/api/v1/instruments/:id/capital-profile", () =>
			HttpResponse.json({
				data: {
					instrument_id: 1000001,
					window: { start: "2026-10-19", end: "2026-11-03" },
					moneyflow: empty,
					top_list: empty,
					top_inst: corrected
						? empty
						: { ...empty, rows: [seat, { ...seat, buy: 2000 }, seat], latest_trade_date: seat.trade_date },
					margin_trading: {
						rows: days.map((day) => ({ trade_date: `2026-${day}`, margin_buy_balance: corrected ? 200 : 100 })),
						latest_trade_date: "2026-11-03",
						pending_trade_dates: ["2026-11-04"],
						read_error: corrected ? "源暂不可用" : null,
						freshness_promise: "下一交易日 09:15",
						data_coverage: null,
					},
					pledge_ratio: {
						as_of_date: "2026-12-06",
						expected_report_date: "2026-12-04",
						read_semantics: "pit_asof",
						latest: {
							report_date: "2026-11-27",
							pledge_ratio: 0.0963,
							observed_at: "2026-11-29T18:01:07Z",
							available_at: "2026-11-29T18:02:00Z",
							source_snapshot_id: "snapshot:pledge",
							data_version_id: "a".repeat(64),
						},
					},
				},
			}),
		),
	);
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	render(
		<QueryClientProvider client={client}>
			<InstrumentCapitalView id="1000001" />
		</QueryClientProvider>,
	);
	expect(await screen.findAllByText(/机构专用/)).toHaveLength(3);
	expect(screen.getByText("2026-10-21")).toBeInTheDocument();
	expect(screen.queryByText("2026-10-20")).not.toBeInTheDocument();
	expect(screen.queryByText("2026-10-19")).not.toBeInTheDocument();
	const pledge = screen.getByRole("region", { name: "股权质押" });
	expect(within(pledge).getByText("9.63%")).toBeInTheDocument();
	expect(pledge).toHaveTextContent("最近合格期 2026-11-27");
	expect(pledge).toHaveTextContent("应核期 2026-12-04 · 暂无合格值");
	expect(within(pledge).getByText(/02:01:07/)).toBeInTheDocument();
	expect(within(pledge).getByText(/02:02:00/)).toBeInTheDocument();
	corrected = true;
	await userEvent.click(screen.getByRole("button", { name: "刷新资金画像" }));
	await screen.findByText(/源暂不可用/);
	expect(screen.queryByText(/机构专用/)).not.toBeInTheDocument();
	expect(within(screen.getByTestId("capital-margin-pending")).getByText(/2026-11-04/)).toBeInTheDocument();
	client.clear();
});
