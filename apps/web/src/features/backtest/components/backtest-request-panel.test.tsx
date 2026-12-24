import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { beforeEach, expect, it } from "vitest";
import { server } from "@/test/setup-msw";
import type { BacktestRun } from "../types";
import { BacktestRequestPanel } from "./backtest-request-panel";

const run: BacktestRun = {
	runId: "history-old",
	strategyId: "etf",
	strategyVersion: "1",
	mode: "backtest",
	status: "failed",
	startedAt: "",
	completedAt: "",
	errorMessage: "missing fund_adj",
	parentRunId: "",
	benchmarkReturn: null,
	progressPct: 0,
	currentStep: "",
	completedDays: 0,
	totalDays: 0,
};
const request = {
	run_id: run.runId,
	purpose: "historical_reconstruction",
	start_date: "2014-10-13",
	end_date: "2014-11-07",
	initial_cash: 1000000,
	universe: "declared-pool",
	input_status: "blocked",
	frozen_at: "2026-11-09T01:00:00+00:00",
	reason: "missing fund_adj",
	members: ["510300.SH"],
	limitations: ["历史可得性未认证"],
	sources: [
		{
			dataset: "etf_daily",
			source: "tushare",
			snapshot_id: "snapshot:original",
			checksum: "abc",
			request_start: "2014-01-01",
			request_end: "2014-12-31",
			received_at: "2026-10-12T00:00:00+00:00",
			observed_at: "2026-10-12T00:00:00+00:00",
			rows: 100,
			verified: true,
		},
	],
};
function wrapper({ children }: { readonly children: ReactNode }) {
	return (
		<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
			{children}
		</QueryClientProvider>
	);
}
beforeEach(() => {
	sessionStorage.clear();
	server.use(http.get("/api/v1/backtests/runs/:id/request", () => HttpResponse.json({ data: request })));
});

it("reopens 2014 scope with real 2026 receipt and recovers once after a lost response/reload", async () => {
	const user = userEvent.setup();
	const keys: (string | null)[] = [];
	server.use(
		http.post("/api/v1/backtests/runs/:id/retry", ({ request: req }) => {
			keys.push(req.headers.get("Idempotency-Key"));
			return keys.length === 1
				? HttpResponse.error()
				: HttpResponse.json(
						{
							data: { run_id: "history-new", parent_run_id: run.runId, status: "pending" },
						},
						{ status: 202 },
					);
		}),
	);
	const first = render(<BacktestRequestPanel run={run} />, { wrapper });
	await screen.findByText(/请求区间 2014-10-13/);
	expect(screen.queryByText(/实际入库 2026-10-12/)).not.toBeInTheDocument();
	await user.click(screen.getByText("供应商回执 1 条"));
	expect(await screen.findByText(/实际入库 2026-10-12/)).toBeVisible();
	await user.click(screen.getByText("冻结证券 1 只"));
	expect(screen.getByText(/510300.SH/)).toBeVisible();
	await user.click(screen.getByRole("button", { name: "补证后沿原配置新建运行" }));
	await screen.findByText(/再次点击将核对同一次恢复/);
	first.unmount();
	const second = render(<BacktestRequestPanel run={run} />, { wrapper });
	await user.click(await screen.findByRole("button", { name: "补证后沿原配置新建运行" }));
	const link = await screen.findByRole("link", { name: "打开补证后的新运行" });
	expect(link).toHaveAttribute("href", "/research/backtests/history-new");
	expect(keys[0]).toBeTruthy();
	expect(keys[1]).toBe(keys[0]);
	expect(screen.getByText("missing fund_adj")).toBeVisible();
	second.unmount();
	render(<BacktestRequestPanel run={run} />, { wrapper });
	expect(await screen.findByRole("link", { name: "打开补证后的新运行" })).toBeVisible();
	expect(screen.queryByRole("button", { name: "补证后沿原配置新建运行" })).not.toBeInTheDocument();
});

it("keeps an unreadable request explicit and lets the user retry reading", async () => {
	const user = userEvent.setup();
	let calls = 0;
	server.use(
		http.get("/api/v1/backtests/runs/:id/request", () =>
			++calls === 1
				? HttpResponse.json({ detail: "暂时无法读取", error_code: "UNAVAILABLE" }, { status: 503 })
				: HttpResponse.json({ data: request }),
		),
	);
	render(<BacktestRequestPanel run={run} />, { wrapper });
	await user.click(await screen.findByRole("button", { name: "重试请求读取" }));
	expect(await screen.findByText(/请求区间 2014-10-13/)).toBeVisible();
});

it("shows issuer notices and verified empty receipts with their own dates and identifiers", async () => {
	const [provider] = request.sources;
	const notice = {
		source: "cninfo:issuer-disclosure",
		dataset: "dividend",
		snapshot_id: "notice:issuer",
		checksum: "notice-sha",
		notice_url: "https://example.test/notice.pdf",
		knowledge_date: "2014-10-10",
		received_at: "2026-10-12T00:00:00+00:00",
		observed_at: "2026-10-12T00:00:00+00:00",
		verified: true,
	};
	server.use(
		http.get("/api/v1/backtests/runs/:id/request", () =>
			HttpResponse.json({
				data: {
					...request,
					sources: [
						{ ...provider, rows: 0, source_ticker: "601083.SH", snapshot_layer: "verified_empty_provider_observation" },
					],
					issuer_notices: [
						{
							...notice,
							reference_cash: 0.5472,
							reference_share_ratio: 0.397966,
							ordinary_holder_cash: 0.55,
							ordinary_holder_share_ratio: 0.4,
						},
						{ ...notice, dataset: "warmup_suspensions" },
					],
				},
			}),
		),
	);
	render(<BacktestRequestPanel run={run} />, { wrapper });
	expect(await screen.findByText(/dividend.*公告可知日 2014-10-10/)).toBeVisible();
	expect(screen.getByText(/warmup_suspensions.*公告可知日 2014-10-10/)).toBeVisible();
	expect(screen.getAllByText(/来源身份 notice:issuer/)).toHaveLength(2);
	expect(screen.getByText(/参考 0.5472 元 \/ 0.397966 股.*持有人 0.55 元 \/ 0.4 股/)).toBeVisible();
	await userEvent.setup().click(screen.getByText("供应商回执 1 条"));
	expect(await screen.findByText(/601083.SH.*已核验的空回执/)).toBeVisible();
});

it.each([
	{ parent_run_id: run.runId, status: "pending" },
	{ run_id: 123, parent_run_id: run.runId, status: "pending" },
	{ run_id: "", parent_run_id: run.runId, status: "pending" },
	{ run_id: "new", parent_run_id: "different", status: "pending" },
	{ run_id: "new", parent_run_id: run.runId, status: "unknown" },
])("rejects malformed recovery receipts without saving a successful link: %j", async (receipt) => {
	server.use(
		http.post("/api/v1/backtests/runs/:id/retry", () => HttpResponse.json({ data: receipt }, { status: 202 })),
	);
	render(<BacktestRequestPanel run={run} />, { wrapper });
	await userEvent.setup().click(await screen.findByRole("button", { name: "补证后沿原配置新建运行" }));
	await screen.findByText(/恢复响应无效/);
	expect(screen.queryByRole("link", { name: "打开补证后的新运行" })).not.toBeInTheDocument();
	expect(new URLSearchParams(sessionStorage.getItem(`ditto:backtest-recovery:${run.runId}`) ?? "").has("runId")).toBe(
		false,
	);
});

it("shows current revocation restrictions on a saved run", async () => {
	server.use(
		http.get("/api/v1/backtests/runs/:id/request", () =>
			HttpResponse.json({
				data: {
					...request,
					input_status: "restricted",
					reason: "canonical version revoked: incorrect source",
					limitations: ["incorrect source"],
					data_version_id: "a".repeat(64),
				},
			}),
		),
	);
	render(<BacktestRequestPanel run={run} />, { wrapper });
	await screen.findByText(/版本受限/);
	expect(screen.getByText(/canonical version revoked: incorrect source/)).toBeVisible();
});

it("shows the fixed version of each run when a correction shares the old digest prefix", async () => {
	const original = `${"a".repeat(56)}11223344`;
	const corrected = `${"a".repeat(56)}55667788`;
	const correctedRun = { ...run, runId: "corrected-run" };
	server.use(
		http.get("/api/v1/backtests/runs/:id/request", ({ params }) =>
			HttpResponse.json({
				data: {
					...request,
					run_id: params["id"],
					data_version_id: params["id"] === correctedRun.runId ? corrected : original,
				},
			}),
		),
	);
	const view = render(<BacktestRequestPanel run={run} />, { wrapper });
	expect(await screen.findByTitle(original)).toHaveTextContent("aaaaaaaaaaaa…11223344");
	view.rerender(<BacktestRequestPanel run={correctedRun} />);
	expect(await screen.findByTitle(corrected)).toHaveTextContent("aaaaaaaaaaaa…55667788");
	view.rerender(<BacktestRequestPanel run={run} />);
	expect(await screen.findByTitle(original)).toHaveTextContent("aaaaaaaaaaaa…11223344");
	expect(screen.queryByTitle(corrected)).not.toBeInTheDocument();
});

it.each([{ run_id: "another-run" }, { purpose: "unknown" }, { input_status: "unknown" }])(
	"rejects mismatched request identity or semantics: %j",
	async (invalid) => {
		server.use(
			http.get("/api/v1/backtests/runs/:id/request", () => HttpResponse.json({ data: { ...request, ...invalid } })),
		);
		render(<BacktestRequestPanel run={run} />, { wrapper });
		await screen.findByText(/请求来源响应无效/);
		expect(screen.queryByRole("button", { name: "补证后沿原配置新建运行" })).not.toBeInTheDocument();
		expect(screen.queryByText(/实际入库/)).not.toBeInTheDocument();
	},
);

it("shows an old request without optional scope evidence as unrecorded", async () => {
	server.use(
		http.get("/api/v1/backtests/runs/:id/request", () =>
			HttpResponse.json({
				data: {
					run_id: run.runId,
					purpose: "unclassified",
					input_status: "unrecorded",
					universe: "",
					frozen_at: "",
					reason: "",
					start_date: null,
					end_date: null,
					initial_cash: null,
				},
			}),
		),
	);
	render(<BacktestRequestPanel run={run} />, { wrapper });
	await screen.findByText(/旧请求未记录用途.*未记录冻结预检/);
	expect(screen.getByText(/请求区间 未记录 → 未记录.*初始资金 未记录/)).toBeVisible();
	expect(screen.getByText("证券池 未记录")).toBeVisible();
	expect(screen.getByText("冻结证券尚未解析。")).toBeVisible();
	expect(screen.getByText("尚无已保存的冻结来源。")).toBeVisible();
	expect(screen.queryByText(/载荷校验通过/)).not.toBeInTheDocument();
});

const identity = "a".repeat(64);
const row = {
	instrument_id: 1,
	symbol: "000001.SZ",
	trade_date: "2014-10-13",
	status: "warmup",
	warmup_available: 3,
	warmup_required: 60,
	evaluated: false,
	execution_rule: "XSHE/main/2014-10-13 · 涨跌幅 10% · 买入 100 股 · 报价 0.01 元 · T+1",
};
function serveSummary() {
	server.use(
		http.get("/api/v1/backtests/runs/:id/request", () =>
			HttpResponse.json({
				data: {
					...request,
					participation_summary: {
						identity,
						rows: 17800000,
						start_date: "2014-10-13",
						end_date: "2026-11-16",
						statuses: { warmup: 17800000 },
					},
				},
			}),
		),
	);
}
it("loads only a bounded summary until asked, then pages a pinned date without omissions", async () => {
	serveSummary();
	const calls: URL[] = [];
	server.use(
		http.get("/api/v1/backtests/runs/:id/participation", ({ request: req }) => {
			const url = new URL(req.url);
			calls.push(url);
			const offset = Number(url.searchParams.get("offset"));
			const day = url.searchParams.get("trade_date");
			return HttpResponse.json({
				data: {
					identity,
					offset,
					total: 101,
					items: Array.from({ length: Math.min(100, 101 - offset) }, (_, index) => ({
						...row,
						instrument_id: offset + index + 1,
						symbol: `${offset + index + 1}.SZ`,
						trade_date: day,
					})),
				},
			});
		}),
	);
	const user = userEvent.setup();
	render(<BacktestRequestPanel run={run} />, { wrapper });
	await screen.findByText(/逐日参与 17,800,000 条/);
	expect(calls).toHaveLength(0);
	await user.click(screen.getByRole("button", { name: "查看逐日明细" }));
	await screen.findByText(/本页 1–100/);
	expect(screen.getAllByText("3 / 60 交易日")).toHaveLength(100);
	expect(screen.getAllByText("预检；尚无执行证据")).toHaveLength(100);
	expect(screen.getAllByText(/XSHE\/main\/2014-10-13/)).toHaveLength(100);
	expect(calls[0]?.searchParams.get("identity")).toBe(identity);
	expect(calls[0]?.searchParams.get("limit")).toBe("100");
	await user.click(screen.getByRole("button", { name: "下一页" }));
	await screen.findByText("101.SZ");
	expect(screen.queryByText("1.SZ")).not.toBeInTheDocument();
	expect(screen.getByRole("button", { name: "下一页" })).toBeDisabled();
	const date = screen.getByLabelText("逐日参与日期");
	date.focus();
	fireEvent.change(date, { target: { value: "2014-10-14" } });
	await screen.findByText(/本页 1–100/);
	expect(date).toHaveFocus();
	expect(calls.at(-1)?.searchParams.get("trade_date")).toBe("2014-10-14");
	expect(calls.at(-1)?.searchParams.get("offset")).toBe("0");
});
it.each([1, 3])("displays validated factor coverage and the source issue (%i available)", async (available) => {
	serveSummary();
	server.use(
		http.get("/api/v1/backtests/runs/:id/participation", () =>
			HttpResponse.json({
				data: {
					identity,
					offset: 0,
					total: 2,
					factor_candidates: 2,
					factor_available: available,
					items: [
						{ ...row, status: "eligible", missing_factors: "value_pe", execution_gap: "invalid_quote" },
						{ ...row, status: "eligible", instrument_id: 2, symbol: "000002.SZ" },
					],
				},
			}),
		),
	);
	render(<BacktestRequestPanel run={run} />, { wrapper });
	await userEvent.click(await screen.findByRole("button", { name: "查看逐日明细" }));
	if (available === 1) {
		expect(await screen.findByText("调仓候选 2 只，因子可用 1 只。")).toBeVisible();
		expect(screen.getByText("因子缺失，已排除（value_pe）")).toBeVisible();
		expect(screen.getByText("供应商报价异常，已隔离")).toBeVisible();
	} else {
		expect(await screen.findByText(/逐日参与分页响应无效/)).toBeVisible();
	}
});
it.each([{ evaluated: "false" }, { evaluated: true, execution_rule: 10 }])(
	"rejects malformed page evidence: %j",
	async (invalid) => {
		serveSummary();
		server.use(
			http.get("/api/v1/backtests/runs/:id/participation", () =>
				HttpResponse.json({
					data: {
						identity,
						offset: 0,
						total: 1,
						items: [{ ...row, ...invalid }],
					},
				}),
			),
		);
		render(<BacktestRequestPanel run={run} />, { wrapper });
		await userEvent.click(await screen.findByRole("button", { name: "查看逐日明细" }));
		expect(await screen.findByText(/逐日参与记录无效/)).toBeVisible();
		expect(screen.queryByText("当日已执行")).not.toBeInTheDocument();
	},
);
it.each([
	["suspended", "已确认停牌；保留估值、不成交"],
	["zero_volume", "零成交；保留报价、不成交"],
	["outside_universe", "当日不在证券池"],
])("keeps saved state %s and actual execution evidence", async (status, label) => {
	serveSummary();
	server.use(
		http.get("/api/v1/backtests/runs/:id/participation", () =>
			HttpResponse.json({
				data: {
					identity,
					offset: 0,
					total: 1,
					items: [{ ...row, status, evaluated: true }],
				},
			}),
		),
	);
	render(<BacktestRequestPanel run={run} />, { wrapper });
	await userEvent.click(await screen.findByRole("button", { name: "查看逐日明细" }));
	expect(await screen.findByText(label)).toBeVisible();
	expect(screen.getByText("当日已执行")).toBeVisible();
});

it("bounds mounted provider receipts and keeps the entire ledger navigable", async () => {
	const [source] = request.sources;
	server.use(
		http.get("/api/v1/backtests/runs/:id/request", () =>
			HttpResponse.json({
				data: {
					...request,
					sources: Array.from({ length: 101 }, (_, index) => ({
						...source,
						...(index === 100 ? { dataset: "reconstructed_paid_rights", source: "fuyao" } : {}),
						snapshot_id: `source:test-${index}`,
					})),
				},
			}),
		),
	);
	const user = userEvent.setup();
	render(<BacktestRequestPanel run={run} />, { wrapper });
	await user.click(await screen.findByText("供应商回执 101 条"));
	expect(await screen.findByText(/source:test-99 ·/)).toBeVisible();
	expect(screen.queryByText(/source:test-100 ·/)).not.toBeInTheDocument();
	await user.click(screen.getByRole("button", { name: "下一页回执" }));
	expect(screen.getByText(/source:test-100 ·/)).toBeVisible();
	expect(screen.getByText(/留存事件日期范围/)).toBeVisible();
	expect(screen.queryByText(/source:test-0 ·/)).not.toBeInTheDocument();
	expect(screen.getByRole("button", { name: "下一页回执" })).toBeDisabled();
	await user.click(screen.getByRole("button", { name: "上一页回执" }));
	expect(screen.getByText(/source:test-0 ·/)).toBeVisible();
});

it("shows the recorded PIT cutoff and separate financial denominators", async () => {
	server.use(
		http.get("/api/v1/backtests/runs/:id/request", () =>
			HttpResponse.json({
				data: {
					...request,
					financial_coverage: [
						{
							decision_date: "2014-10-13",
							knowledge_cutoff: "2014-10-12",
							candidate_count: 203,
							eligible_candidate_count: 192,
							common_count: 109,
							statement_qualification: ["ROE 同报告期 123/203"],
						},
					],
				},
			}),
		),
	);
	const user = userEvent.setup();
	render(<BacktestRequestPanel run={run} />, { wrapper });
	await user.click(await screen.findByText("财务输入核对"));
	expect(screen.getByText("信息截止 2014-10-12 · 池内成员 203 只")).toBeVisible();
	expect(screen.getByText("可参与证券 192 · 财务共同覆盖 109 只")).toBeVisible();
	expect(screen.getByText("ROE 同报告期 123/203")).toBeVisible();
});
