import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { delay, HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { beforeEach, expect, it } from "vitest";
import { QueryProvider } from "@/providers/query-provider";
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
	purpose: "ordinary_backtest",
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

it.each(["failed", "cancelled", "pending", "running", "completed"] as const)(
	"never presents %s intent as a verified result before completion",
	async (status) => {
		const reason = "策略、交易日、数据代际和执行程序均与原运行一致。";
		server.use(
			http.get("/api/v1/backtests/runs/:id/request", () =>
				HttpResponse.json({
					data: { ...request, input_diff: { parent_run_id: "source-id", origin: "system", reason } },
				}),
			),
		);
		render(<BacktestRequestPanel run={{ ...run, status, parentRunId: "previous-attempt", rerunMode: "reproduce" }} />, {
			wrapper,
		});
		if (status !== "failed" && status !== "cancelled") await userEvent.click(screen.getByText("请求与冻结来源"));
		expect(await screen.findByText("source-id")).toBeVisible();
		if (status === "completed") {
			expect(screen.getByText("本次为原样复现")).toBeVisible();
			expect(screen.getByText(reason)).toBeVisible();
		} else {
			expect(screen.queryByText("本次为原样复现")).toBeNull();
			expect(screen.queryByText(reason)).toBeNull();
			expect(screen.getByText(/尚无可核实的复算结果/)).toBeVisible();
		}
	},
);

it.each([
	[{ origin: "user", reason: "原样复现" }, "我的修改说明", "原样复现"],
	[{ origin: "system", reason: "数据代际从 1 变更为 2" }, "复算依据", "数据代际从 1 变更为 2"],
	[{ origin: "unverified" }, "复算原因无法核实", null],
] as const)("identifies the saved mode and parent independently of the description %s", async (diff, label, value) => {
	server.use(
		http.get("/api/v1/backtests/runs/:id/request", () =>
			HttpResponse.json({ data: { ...request, input_diff: { parent_run_id: "source-id", ...diff } } }),
		),
	);
	render(
		<BacktestRequestPanel
			run={{ ...run, status: "completed", parentRunId: "source-id", rerunMode: "modified_rerun" }}
		/>,
		{ wrapper },
	);
	await userEvent.click(screen.getByText("请求与冻结来源"));
	await screen.findByText(label);
	if (diff.origin === "unverified") expect(screen.queryByText("本次为修正重算")).toBeNull();
	else expect(screen.getByText("本次为修正重算")).toBeVisible();
	expect(screen.getByText("source-id")).toBeInTheDocument();
	expect(screen.getByText(label)).toBeInTheDocument();
	if (value) expect(screen.getByText(value)).toBeInTheDocument();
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
	await user.click(screen.getByRole("button", { name: "下一页" }));
	await screen.findByText("101.SZ");
	await user.click(screen.getByRole("button", { name: "末日 2026-11-16" }));
	await screen.findByText(/本页 1–100/);
	expect(date).toHaveValue("2026-11-16");
	expect(calls.at(-1)?.searchParams.get("trade_date")).toBe("2026-11-16");
	expect(calls.at(-1)?.searchParams.get("offset")).toBe("0");
	await user.click(screen.getByRole("button", { name: "首日 2014-10-13" }));
	expect(date).toHaveValue("2014-10-13");
});
it("displays factor coverage and source issues on participation items", async () => {
	serveSummary();
	server.use(
		http.get("/api/v1/backtests/runs/:id/participation", () =>
			HttpResponse.json({
				data: {
					identity,
					offset: 0,
					total: 2,
					factor_candidates: 2,
					factor_available: 1,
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
	expect(await screen.findByText("调仓候选 2 只，因子可用 1 只。")).toBeVisible();
	expect(screen.getByText("因子缺失，已排除（value_pe）")).toBeVisible();
	expect(screen.getByText("供应商报价异常，已隔离")).toBeVisible();
});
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

it.each([
	{ mode: "modified_rerun", now: 125, action: "修正重算", reason: "数据代际从 124 变更为 125" },
	{ mode: "reproduce", now: 124, action: "原样复现", reason: "已核对策略和行情" },
	{ mode: null, now: null, action: null, reason: "缺少可读取的原始行情" },
])("presents only the verified rerun operation for $reason", async ({ mode, now, action, reason }) => {
	const calls: URL[] = [];
	server.use(
		http.get("/api/v1/backtests/runs/:id/request", () =>
			HttpResponse.json({
				data: {
					...request,
					input_status: mode === "reproduce" ? "ready" : "restricted",
					rerun_reason: reason,
					rerun_available: mode === "reproduce",
					data_generation: 124,
					current_generation: now,
					rerun_fingerprint: "e".repeat(64),
					available_rerun_mode: mode,
				},
			}),
		),
		http.post("/api/v1/backtests/runs/:id/retry", ({ request: req }) => {
			calls.push(new URL(req.url));
			return HttpResponse.json(
				{ data: { run_id: "retry-child", parent_run_id: run.runId, status: "pending" } },
				{ status: 202 },
			);
		}),
	);
	const user = userEvent.setup();
	render(<BacktestRequestPanel run={{ ...run, status: "completed", errorMessage: "" }} />, { wrapper });
	await user.click(screen.getByText("请求与冻结来源"));
	expect(await screen.findByText(reason)).toBeVisible();
	expect(calls).toHaveLength(0);
	if (!action) {
		expect(screen.queryByRole("button", { name: /原样复现|修正重算/ })).toBeNull();
		return;
	}
	expect(screen.queryByRole("button", { name: mode === "reproduce" ? "修正重算" : "原样复现" })).toBeNull();
	await user.click(screen.getByRole("button", { name: action }));
	expect(await screen.findByRole("link", { name: /打开.*新运行/ })).toHaveAttribute(
		"href",
		"/research/backtests/retry-child",
	);
	expect(calls).toHaveLength(1);
	expect(calls[0]?.searchParams.get("mode")).toBe(mode);
	expect(calls[0]?.searchParams.get("expected_generation")).toBe(String(now));
	expect(calls[0]?.searchParams.get("expected_rerun_fingerprint")).toBe("e".repeat(64));
});

const completed = { ...run, status: "completed", errorMessage: "" } as const;
const qualified = {
	...request,
	input_status: "ready",
	reason: "",
	rerun_available: true,
	available_rerun_mode: "reproduce",
	rerun_reason: "原始凭证可核对",
	data_generation: 124,
	current_generation: 124,
	rerun_fingerprint: "f".repeat(64),
	as_of_date: "2014-11-07",
	phase: "PRE_OPEN",
	effective_start_date: "2014-10-13",
	effective_end_date: "2014-11-06",
};
const changed = {
	...qualified,
	input_status: "restricted",
	rerun_available: false,
	available_rerun_mode: "modified_rerun",
	rerun_reason: "执行程序已更新",
};

it.each([
	{ current_generation: null },
	{ rerun_fingerprint: null },
	{ rerun_fingerprint: "F".repeat(64) },
	{ rerun_fingerprint: "f".repeat(63) },
	{ current_generation: 0 },
	{ data_generation: null },
	{ data_generation: 123 },
	{ data_generation: 1.5, current_generation: 1.5 },
	{ data_generation: 2 ** 54, current_generation: 2 ** 54 },
	{ input_status: "blocked" },
	{ rerun_available: false },
	{ ...changed, rerun_available: true },
	{ ...changed, input_status: "ready" },
	{ ...changed, rerun_reason: " " },
	{ ...changed, current_generation: null },
])("blocks a contradictory or incomplete qualification %#", async (patch) => {
	server.use(
		http.get("/api/v1/backtests/runs/:id/request", () => HttpResponse.json({ data: { ...qualified, ...patch } })),
	);
	const user = userEvent.setup();
	render(<BacktestRequestPanel run={completed} />, { wrapper });
	await user.click(screen.getByText("请求与冻结来源"));
	await screen.findByText(/已核交易窗口/);
	expect(screen.queryByRole("button", { name: /原样复现|修正重算/ })).toBeNull();
	expect(screen.getByText(/无法核对复算条件/)).toBeVisible();
});

it("does not attach another run's request to an open report", async () => {
	server.use(
		http.get("/api/v1/backtests/runs/:id/request", () =>
			HttpResponse.json({ data: { ...qualified, run_id: "another" } }),
		),
	);
	const user = userEvent.setup();
	render(<BacktestRequestPanel run={completed} />, { wrapper });
	await user.click(screen.getByText("请求与冻结来源"));
	expect(await screen.findByRole("alert")).toHaveTextContent("与当前运行不符");
	expect(screen.queryByText(/原始凭证可核对/)).toBeNull();
});

it("reads the terminal qualification even within the normal query cache lifetime", async () => {
	let reads = 0;
	server.use(
		http.get("/api/v1/backtests/runs/:id/request", () =>
			HttpResponse.json({ data: ++reads === 1 ? { ...request, input_status: "pending" } : qualified }),
		),
	);
	const user = userEvent.setup();
	const { rerender } = render(<BacktestRequestPanel run={{ ...run, status: "running" }} />, { wrapper: QueryProvider });
	await user.click(screen.getByText("请求与冻结来源"));
	await screen.findByText(/等待冻结与预检/);
	rerender(<BacktestRequestPanel run={completed} />);
	await screen.findByRole("button", { name: "原样复现" });
	expect(screen.getByText(/观察截止/)).toHaveTextContent("2014-11-07 盘前");
	expect(screen.getByText(/已核交易窗口/)).toHaveTextContent("2014-10-13 → 2014-11-06");
	expect(reads).toBe(2);
});

it.each(["unverified", "revoked", "missing-id"] as const)(
	"does not offer an unverified original report after a conflict (%s)",
	async (scenario) => {
		let reads = 0;
		server.use(
			http.get("/api/v1/backtests/runs/:id/request", () =>
				HttpResponse.json({
					data: {
						...request,
						reason: ++reads === 1 ? "等待核对" : "已重读凭证",
						input_diff:
							scenario === "missing-id"
								? { origin: "system", reason: "原样复现" }
								: scenario === "revoked" && reads === 1
									? { origin: "system", parent_run_id: "original", reason: "原样复现" }
									: { origin: "unverified", parent_run_id: "previous-cancellation" },
					},
				}),
			),
			http.post("/api/v1/backtests/runs/:id/retry", () =>
				HttpResponse.json({ error_code: "BACKTEST_RERUN_CHANGED", detail: "来源无法核实" }, { status: 409 }),
			),
		);
		render(<BacktestRequestPanel run={{ ...run, status: "cancelled", parentRunId: "previous-cancellation" }} />, {
			wrapper,
		});
		await userEvent.click(await screen.findByRole("button", { name: "补证后沿原配置新建运行" }));
		await screen.findByText(/已重读凭证/);
		expect(screen.getByText(/来源无法核实/)).toBeVisible();
		expect(screen.queryByText(/相对原运行/)).toBeNull();
		expect(screen.queryByRole("link", { name: "回到原报告核对复算条件" })).toBeNull();
	},
);
it.each(["failed", "cancelled"] as const)(
	"keeps the %s replay conflict visible after a delayed refresh and offers the original report",
	async (status) => {
		let reads = 0;
		let retries = 0;
		const original = "source/verified";
		server.use(
			http.get("/api/v1/backtests/runs/:id/request", async () => {
				if (++reads > 1) await delay(80);
				return HttpResponse.json({
					data: {
						...request,
						input_diff: { origin: "system", parent_run_id: original, reason: "原样复现" },
						reason: reads === 1 ? "等待核对" : "仅供回看",
					},
				});
			}),
			http.post("/api/v1/backtests/runs/:id/retry", () => {
				retries++;
				return HttpResponse.json(
					{ error_code: "BACKTEST_RERUN_CHANGED", detail: "排队期间行情代际改变" },
					{ status: 409 },
				);
			}),
		);
		const user = userEvent.setup();
		render(<BacktestRequestPanel run={{ ...run, status, parentRunId: "attempt" }} />, { wrapper });
		await user.click(await screen.findByRole("button", { name: "补证后沿原配置新建运行" }));
		await screen.findByText(/仅供回看/);
		expect(screen.getByText(/排队期间行情代际改变/)).toHaveAttribute("role", "alert");
		expect(screen.queryByRole("button", { name: "补证后沿原配置新建运行" })).toBeNull();
		expect(screen.getByRole("link", { name: "回到原报告核对复算条件" })).toHaveAttribute(
			"href",
			"/research/backtests/source%2Fverified",
		);
		expect([reads, retries]).toEqual([2, 1]);
	},
);

it("rechecks a 409 without submitting the replacement operation on the user's behalf", async () => {
	let reads = 0;
	const modes: string[] = [];
	server.use(
		http.get("/api/v1/backtests/runs/:id/request", () =>
			HttpResponse.json({ data: ++reads === 1 ? qualified : changed }),
		),
		http.post("/api/v1/backtests/runs/:id/retry", ({ request: req }) => {
			modes.push(new URL(req.url).searchParams.get("mode") ?? "");
			if (modes.length === 1)
				return HttpResponse.json({ error_code: "BACKTEST_RERUN_CHANGED", detail: "执行程序已更新" }, { status: 409 });
			return HttpResponse.json({ data: { parent_run_id: run.runId, run_id: "new-child" } }, { status: 202 });
		}),
	);
	const user = userEvent.setup();
	render(<BacktestRequestPanel run={completed} />, { wrapper: QueryProvider });
	await user.click(screen.getByText("请求与冻结来源"));
	await user.click(await screen.findByRole("button", { name: "原样复现" }));
	const replacement = await screen.findByRole("button", { name: "修正重算" });
	expect(reads).toBe(2);
	expect(modes).toEqual(["reproduce"]);
	expect(screen.queryByRole("button", { name: "原样复现" })).toBeNull();
	expect(screen.getByText("执行程序已更新")).toBeVisible();
	await user.click(replacement);
	expect(await screen.findByRole("link", { name: "打开新运行" })).toHaveAttribute(
		"href",
		"/research/backtests/new-child",
	);
	expect(modes).toEqual(["reproduce", "modified_rerun"]);
});

it("never follows a mismatched retry receipt, keeps the intent and shows the actual evidence parent", async () => {
	const original = `origin:${"c".repeat(64)}`;
	const keys: (string | null)[] = [];
	server.use(
		http.get("/api/v1/backtests/runs/:id/request", () =>
			HttpResponse.json({ data: { ...qualified, input_diff: { parent_run_id: original, reason: "数据已更新" } } }),
		),
		http.post("/api/v1/backtests/runs/:id/retry", ({ request: req }) => {
			keys.push(req.headers.get("idempotency-key"));
			return HttpResponse.json(
				{
					data:
						keys.length === 1
							? { parent_run_id: "another", run_id: "child" }
							: { parent_run_id: run.runId, run_id: keys.length === 2 ? run.runId : "child" },
				},
				{ status: 202 },
			);
		}),
	);
	const user = userEvent.setup();
	render(<BacktestRequestPanel run={{ ...completed, parentRunId: "cancelled" }} />, { wrapper });
	await user.click(screen.getByText("请求与冻结来源"));
	await user.click(await screen.findByRole("button", { name: "原样复现" }));
	expect(await screen.findByRole("alert")).toHaveTextContent("回执");
	expect(screen.queryByRole("link", { name: "打开新运行" })).toBeNull();
	await user.click(screen.getByTitle(original));
	expect(screen.getByText(original)).toBeVisible();
	await user.click(screen.getByRole("button", { name: "原样复现" }));
	expect(await screen.findByRole("alert")).toHaveTextContent("回执");
	expect(screen.queryByRole("link", { name: "打开新运行" })).toBeNull();
	await user.click(screen.getByRole("button", { name: "原样复现" }));
	expect(await screen.findByRole("link", { name: "打开新运行" })).toHaveAttribute("href", "/research/backtests/child");
	expect(keys[0]).toBeTruthy();
	expect(keys).toEqual([keys[0], keys[0], keys[0]]);
});

it.each([false, true])(
	"retains a previous child while allowing newly verified same-generation inputs (lost receipt %s)",
	async (lost) => {
		const user = userEvent.setup();
		let fingerprint = "1".repeat(64);
		const attempts: { key: string | null; fingerprint: string | null }[] = [];
		server.use(
			http.get("/api/v1/backtests/runs/:id/request", ({ params }) =>
				HttpResponse.json({
					data:
						params["id"] === run.runId
							? { ...changed, rerun_fingerprint: fingerprint }
							: {
									...request,
									run_id: "cancelled-child",
									input_diff: { origin: "system", parent_run_id: run.runId, reason: "数据已更新" },
								},
				}),
			),
			http.post("/api/v1/backtests/runs/:id/retry", ({ params, request: req }) => {
				if (params["id"] !== run.runId)
					return HttpResponse.json({ error_code: "BACKTEST_RERUN_CHANGED", detail: "复算输入已变更" }, { status: 409 });
				const reviewed = new URL(req.url).searchParams.get("expected_rerun_fingerprint");
				attempts.push({ key: req.headers.get("Idempotency-Key"), fingerprint: reviewed });
				if (lost && attempts.length === 1) return HttpResponse.error();
				return HttpResponse.json(
					{
						data: {
							parent_run_id: run.runId,
							run_id: reviewed === "2".repeat(64) ? "updated-child" : "cancelled-child",
						},
					},
					{ status: 202 },
				);
			}),
		);
		const openParent = async () => {
			const view = render(<BacktestRequestPanel run={completed} />, { wrapper });
			await user.click(screen.getByText("请求与冻结来源"));
			return view;
		};
		const parent = await openParent();
		await user.click(await screen.findByRole("button", { name: "修正重算" }));
		if (lost) await screen.findByText(/再次点击将核对同一次恢复/);
		else await screen.findByRole("link", { name: "打开新运行" });
		parent.unmount();
		fingerprint = "2".repeat(64);
		if (!lost) {
			const child = render(
				<BacktestRequestPanel
					run={{ ...run, runId: "cancelled-child", status: "cancelled", parentRunId: run.runId }}
				/>,
				{ wrapper },
			);
			await user.click(await screen.findByRole("button", { name: "补证后沿原配置新建运行" }));
			expect(await screen.findByRole("link", { name: "回到原报告核对复算条件" })).toHaveAttribute(
				"href",
				`/research/backtests/${run.runId}`,
			);
			child.unmount();
		}
		await openParent();
		if (lost) {
			expect(screen.queryByRole("button", { name: "修正重算" })).toBeNull();
			await user.click(await screen.findByRole("button", { name: "核对上次复算回执" }));
			expect(attempts[1]).toEqual(attempts[0]);
		}
		expect(await screen.findByRole("link", { name: "打开上次运行" })).toHaveAttribute(
			"href",
			"/research/backtests/cancelled-child",
		);
		const fresh = await screen.findByRole("button", { name: "修正重算" });
		expect(attempts).toHaveLength(lost ? 2 : 1);
		await user.click(fresh);
		expect(await screen.findByRole("link", { name: "打开新运行" })).toHaveAttribute(
			"href",
			"/research/backtests/updated-child",
		);
		expect(attempts.at(-1)?.key).not.toBe(attempts[0]?.key);
		expect(attempts[0]?.fingerprint).toBe("1".repeat(64));
		expect(attempts.at(-1)?.fingerprint).toBe(fingerprint);
	},
);
