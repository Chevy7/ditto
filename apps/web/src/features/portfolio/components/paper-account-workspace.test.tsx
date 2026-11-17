import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { describe, expect, it, vi } from "vitest";
import { server } from "@/mocks/server";
import { singleSegmentRiskPayload } from "../api/account-risk.fixture";
import type { PaperAccountLedger as PaperLedger, PaperSessionRead } from "../api/paper-accounts";
import { PaperAccountWorkspace } from "./paper-account-workspace";

const sessionRead: PaperSessionRead = {
	session: {
		account_id: "paper-a",
		created_at: "2026-08-31T09:00:00+08:00",
		pause_reason: null,
		revision: 1,
		session_id: "paper-s-1",
		status: "running",
		strategy_id: "strategy-1",
		trade_date: "2026-08-31",
		updated_at: "2026-08-31T09:01:00+08:00",
	},
	executions: [
		{
			execution_id: "paper-execution:filled",
			fill: {
				assumption_hash: "fill-assumption:sha256:assumption-1",
				commission: 5,
				direction: "buy",
				event_time: "2026-08-31T15:00:00+08:00",
				fill_id: "paper-fill:1",
				fill_price: 10.01,
				instrument_id: 600519,
				market_lineage_hash: "market-lineage:sha256:lineage-1",
				market_snapshot_hash: "market-snapshot:sha256:snapshot-1",
				order_id: "paper-order-1",
				quantity: 100,
				reference_price: 10,
				settlement_date: "2026-09-01",
				slippage: 1,
				tax: 0,
				total_cost: 5.01,
				trade_date: "2026-08-31",
				transfer_fee: 0.01,
			},
			idempotency_key: "operate-1",
			ledger_event_id: "account-event:paper-1",
			market_source: "operator-snapshot",
			order_id: "paper-order-1",
			order_status: "filled",
			reality_status: "filled",
			reason: null,
			request_hash: "paper-request:sha256:request-1",
			status: "replayed",
		},
		{
			execution_id: "paper-execution:deferred",
			fill: null,
			idempotency_key: "operate-2",
			ledger_event_id: null,
			market_source: "operator-snapshot",
			order_id: "paper-order-2",
			order_status: "submitted",
			reality_status: "deferred",
			reason: "limit_up_no_buy",
			request_hash: "paper-request:sha256:request-2",
			status: "replayed",
		},
	],
	latest_reconciliation: {
		balanced: true,
		checksum: "paper-eod:sha256:eod-1",
		fill_count: 1,
		ledger_fill_count: 1,
		order_count: 2,
		reconciled_at: "2026-08-31T16:00:00+08:00",
		reconciliation_id: "paper-reconciliation:1",
		session_id: "paper-s-1",
		trade_date: "2026-08-31",
	},
};

const ledger: PaperLedger = {
	account: {
		account_id: "paper-a",
		account_kind: "paper",
		currency: "CNY",
		name: "主 Paper 账户",
		opened_at: "2026-08-31T09:00:00+08:00",
	},
	events: [],
	snapshot: {
		account_id: "paper-a",
		account_kind: "paper",
		as_of: "2026-08-31",
		cash: { available: "98994.00", frozen: "0.00", settled: "98994.00", total: "98994.00" },
		currency: "CNY",
		event_count: 2,
		ledger_hash: "account-ledger:sha256:paper-ledger-1",
		positions: [],
		realized_pnl: "0.00",
		total_fees: "5.01",
		total_value: "99995.00",
		unrealized_pnl: "0.00",
		valuation_complete: true,
	},
};

function createWrapper() {
	const queryClient = new QueryClient({
		defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false }, mutations: { retry: false } },
	});
	return function Wrapper({ children }: { readonly children: ReactNode }) {
		return <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>;
	};
}

function useReadHandlers() {
	server.use(
		http.get("/api/v1/paper/sessions/paper-s-1", () => HttpResponse.json({ data: sessionRead })),
		http.get("/api/v1/paper/accounts/paper-a/ledger", () => HttpResponse.json({ data: ledger })),
	);
}

describe("PaperAccountWorkspace", () => {
	it("shows session health, execution exceptions, fill lineage, and drift attribution", async () => {
		useReadHandlers();
		render(<PaperAccountWorkspace accountId="paper-a" sessionId="paper-s-1" asOf="2026-08-31" />, {
			wrapper: createWrapper(),
		});

		await screen.findByText("PAPER 模拟账户");
		expect(screen.getByText("RUNNING")).toBeInTheDocument();
		expect(screen.getByText("日终已平衡")).toBeInTheDocument();
		expect(screen.getByText("limit_up_no_buy")).toBeInTheDocument();
		expect(screen.getByText("成交假设与快照血缘")).toBeInTheDocument();
		expect(screen.getByText("fill-assumption:sha256:assumption-1")).toBeInTheDocument();
		expect(screen.getByText("执行偏差归因")).toBeInTheDocument();
		expect(screen.getByText("1 笔未成交 / 推迟")).toBeInTheDocument();
		expect(screen.getByText("account-ledger:sha256:paper-ledger-1")).toBeInTheDocument();
	});

	it("exposes pause, recovery, and EOD reconciliation as explicit operational actions", async () => {
		const user = userEvent.setup();
		const calls = { pause: vi.fn(), recover: vi.fn(), reconcile: vi.fn() };
		useReadHandlers();
		server.use(
			http.post("/api/v1/paper/sessions/paper-s-1/pause", async ({ request }) => {
				calls.pause(await request.json());
				return HttpResponse.json({
					data: { action: "pause", session: { ...sessionRead.session, status: "paused" }, status: "created" },
				});
			}),
			http.post("/api/v1/paper/sessions/paper-s-1/recover", async ({ request }) => {
				const body = (await request.json()) as { idempotency_key: string };
				calls.recover(body);
				return HttpResponse.json({ data: { idempotency_key: body.idempotency_key, recovered_execution_count: 2 } });
			}),
			http.post("/api/v1/paper/sessions/paper-s-1/reconcile", async ({ request }) => {
				calls.reconcile(await request.json());
				return HttpResponse.json({ data: sessionRead.latest_reconciliation });
			}),
		);

		render(<PaperAccountWorkspace accountId="paper-a" sessionId="paper-s-1" asOf="2026-08-31" />, {
			wrapper: createWrapper(),
		});
		await screen.findByText("会话控制");
		await user.click(screen.getByRole("button", { name: "日终对账" }));
		await screen.findByText("日终对账通过：1/1 笔成交已入账");
		await user.click(screen.getByRole("button", { name: "恢复账本缺口" }));
		await screen.findByText("恢复检查完成：2 条执行记录已核验");
		await user.click(screen.getByRole("button", { name: "暂停会话" }));
		await waitFor(() => expect(calls.pause).toHaveBeenCalled());
		expect(calls.recover).toHaveBeenCalled();
		expect(calls.reconcile).toHaveBeenCalled();
	});

	it("submits a complete deterministic A-share reality input", async () => {
		const user = userEvent.setup();
		let posted: unknown;
		useReadHandlers();
		server.use(
			http.post("/api/v1/paper/sessions/paper-s-1/orders", async ({ request }) => {
				const body = (await request.json()) as {
					idempotency_key: string;
					instrument_id: number;
					order_id: string;
					settlement_date: string;
					side: "buy" | "sell";
					trade_date: string;
				};
				posted = body;
				return HttpResponse.json(
					{
						data: {
							...sessionRead.executions[0],
							fill: {
								...sessionRead.executions[0]?.fill,
								direction: body.side,
								instrument_id: body.instrument_id,
								order_id: body.order_id,
								settlement_date: body.settlement_date,
								trade_date: body.trade_date,
							},
							idempotency_key: body.idempotency_key,
							order_id: body.order_id,
						},
					},
					{ status: 201 },
				);
			}),
		);

		render(<PaperAccountWorkspace accountId="paper-a" sessionId="paper-s-1" asOf="2026-08-31" />, {
			wrapper: createWrapper(),
		});
		await screen.findByText("模拟订单");
		await user.click(screen.getByRole("button", { name: "提交模拟订单" }));

		await waitFor(() =>
			expect(posted).toMatchObject({
				instrument_id: 600519,
				quantity: 100,
				side: "buy",
				trade_date: "2026-08-31",
				assumption: { assumption_id: "paper-default-v1", slippage_bps: 1, version: 1 },
				market: {
					dataset_id: "stock_daily",
					source: "operator-snapshot",
					source_snapshot_id: "paper-ui:2026-08-31:600519",
				},
				rules: { lot_size: 100, settlement_cycle: 1, stamp_duty_rate: 0.0005 },
			}),
		);
		expect(posted).not.toHaveProperty("available_quantity");
		expect(posted).not.toHaveProperty("position_quantity");
	});

	it("submits ETF-specific dataset and fee rules without stock-tax leakage", async () => {
		const user = userEvent.setup();
		let posted: unknown;
		useReadHandlers();
		server.use(
			http.post("/api/v1/paper/sessions/paper-s-1/orders", async ({ request }) => {
				const body = (await request.json()) as {
					idempotency_key: string;
					instrument_id: number;
					order_id: string;
					settlement_date: string;
					side: "buy" | "sell";
					trade_date: string;
				};
				posted = body;
				return HttpResponse.json(
					{
						data: {
							...sessionRead.executions[0],
							fill: {
								...sessionRead.executions[0]?.fill,
								direction: body.side,
								instrument_id: body.instrument_id,
								order_id: body.order_id,
								settlement_date: body.settlement_date,
								trade_date: body.trade_date,
							},
							idempotency_key: body.idempotency_key,
							order_id: body.order_id,
						},
					},
					{ status: 201 },
				);
			}),
		);

		render(<PaperAccountWorkspace accountId="paper-a" sessionId="paper-s-1" asOf="2026-08-31" />, {
			wrapper: createWrapper(),
		});
		await screen.findByText("模拟订单");
		await user.selectOptions(screen.getByLabelText("Paper 资产类型"), "etf");
		await user.clear(screen.getByLabelText("Paper Instrument ID"));
		await user.type(screen.getByLabelText("Paper Instrument ID"), "510300");
		await user.click(screen.getByRole("button", { name: "提交模拟订单" }));

		await waitFor(() =>
			expect(posted).toMatchObject({
				instrument_id: 510300,
				market: { dataset_id: "etf_daily" },
				rules: {
					asset_class: "etf",
					board_segment: "fund",
					stamp_duty_rate: 0,
				},
			}),
		);
	});

	it("renders the simulated-scope history panel bound to the session", async () => {
		const user = userEvent.setup();
		let historyHref: string | undefined;
		useReadHandlers();
		server.use(
			http.get("/api/v1/paper/accounts/paper-a/history", ({ request }) => {
				const url = new URL(request.url);
				historyHref = url.toString();
				const query = (key: string) => url.searchParams.get(key) ?? "";
				return HttpResponse.json({
					data: {
						result_id: "paper-history:sha256:paper-1",
						account_id: "paper-a",
						currency: "CNY",
						start_date: query("start_date"),
						end_date: query("end_date"),
						knowledge_cutoff: query("knowledge_cutoff"),
						publication_cutoff: query("publication_cutoff"),
						source_snapshot_ids: ["snapshot:stock_daily:1"],
						ledger_revision: {
							event_count: 2,
							ledger_hash: "account-ledger:sha256:paper-ledger-1",
						},
						method: "twr-linked-v1",
						valuation_policy_version: "account-valuation-published-v2",
						data_version_ids: ["snapshot:stock_daily:1"],
						data_limitations: [],
						points: [
							{
								on_date: "2026-08-31",
								valuation_instant: "2026-08-31T23:59:59.999999+08:00",
								total_value: "99995.00",
								cash: "98994.00",
								external_flow: "0",
								period_return: null,
								cumulative_return: "0",
								segment_id: 0,
								price_time: "2026-08-31T07:00:00Z",
								stale: false,
								source_snapshot_ids: ["snapshot:stock_daily:1"],
								quality: [],
							},
						],
						segments: [
							{
								segment_id: 0,
								start_date: "2026-08-31",
								end_date: "2026-08-31",
								start_value: "99995.00",
								end_value: "99995.00",
								linked_return: null,
								closed_reason: "range_end",
								quality: [],
							},
						],
						risk: singleSegmentRiskPayload("0", {
							point_count: 1,
							window_twr: null,
							window_twr_reason: "return_unknown",
							segments: [
								{
									segment_id: 0,
									start_date: "2026-08-31",
									end_date: "2026-08-31",
									point_count: 1,
									chain_point_count: 1,
									return_count: 0,
									annualized_volatility: null,
									max_drawdown: null,
									max_drawdown_peak_date: null,
									max_drawdown_trough_date: null,
									window_return: null,
								},
							],
						}),
					},
				});
			}),
		);

		render(<PaperAccountWorkspace accountId="paper-a" sessionId="paper-s-1" asOf="2026-08-31" />, {
			wrapper: createWrapper(),
		});

		await screen.findByText("模拟成交（Paper）");
		expect(screen.getByText(/会话 paper-s-1 已绑定账户/)).toBeInTheDocument();
		expect(screen.queryByText("实盘记录（Manual）")).not.toBeInTheDocument();
		await user.type(screen.getByLabelText("规范数据版本"), "snapshot:stock_daily:1");
		await user.click(screen.getByRole("button", { name: "查询历史" }));

		await screen.findByText(/paper-history:sha256:paper-1/);
		const url = new URL(historyHref ?? "");
		expect(url.searchParams.get("session_id")).toBe("paper-s-1");
		expect(url.searchParams.get("ledger_event_count")).toBe("2");
		expect(url.searchParams.get("ledger_hash")).toBe("account-ledger:sha256:paper-ledger-1");
	});

	it("marks manual-condition simulation semantics without market-verification claims", async () => {
		useReadHandlers();
		render(<PaperAccountWorkspace accountId="paper-a" sessionId="paper-s-1" asOf="2026-08-31" />, {
			wrapper: createWrapper(),
		});

		await screen.findByText("PAPER 模拟账户");
		// 下单面与执行列表都以「人工条件模拟」命名当前模式（票 774）。
		expect(screen.getAllByText("人工条件模拟").length).toBeGreaterThanOrEqual(2);
		expect(screen.getByText(/收盘价、昨收、涨跌停、费用规则与行情快照 ID 全部由人工给定/u)).toBeInTheDocument();
		// 成交检查器声明 operator-snapshot 血统；会话健康区与历史区声明未经行情核验。
		expect(screen.getByText(/快照与规则为人工给定（operator-snapshot/u)).toBeInTheDocument();
		expect(screen.getAllByText(/未经行情核验/u).length).toBeGreaterThanOrEqual(3);
		// 全工作面不得出现行情认证类表述（票 774：不显示行情认证）。
		expect(screen.queryAllByText(/行情认证|已认证|已核验/u)).toHaveLength(0);
	});

	it("labels governed ETF handoff sessions as market-snapshot sourced, never operator-snapshot", async () => {
		// ETF 交接会话可经配置复盘编辑器深链进入同一工作台；其执行来自行情快照，
		// 对它声明「人工给定 operator-snapshot」是虚假血统（票 774 correctness）。
		// 逐单血统按回执 market_source 标注（票 local-005）。
		const governedRead: PaperSessionRead = {
			...sessionRead,
			session: { ...sessionRead.session, strategy_id: "etf-allocation:alloc-1:v1" },
			executions: sessionRead.executions.map((execution) => ({
				...execution,
				market_source: "tushare",
			})),
		};
		server.use(
			http.get("/api/v1/paper/sessions/paper-s-1", () => HttpResponse.json({ data: governedRead })),
			http.get("/api/v1/paper/accounts/paper-a/ledger", () => HttpResponse.json({ data: ledger })),
		);
		render(<PaperAccountWorkspace accountId="paper-a" sessionId="paper-s-1" asOf="2026-08-31" />, {
			wrapper: createWrapper(),
		});

		await screen.findByText("PAPER 模拟账户");
		expect(screen.queryAllByText("人工条件模拟")).toHaveLength(0);
		expect(screen.queryAllByText(/operator-snapshot/u)).toHaveLength(0);
		expect(screen.getAllByText("ETF 受管交接").length).toBeGreaterThanOrEqual(2);
		expect(screen.getAllByText(/本会话由 ETF 配置交接链创建/u).length).toBeGreaterThanOrEqual(2);
		// 逐单血统与检查器声明都以回执 market_source 为准（票 local-005）。
		expect(screen.getByText(/快照与规则来自受管行情源 tushare（非人工给定）/u)).toBeInTheDocument();
		expect(screen.getAllByText(/行情源 tushare/u).length).toBeGreaterThanOrEqual(2);
		// 人工模拟订单对受管会话 fail-closed：提交入口禁用并说明原因。
		const submit = screen.getByRole("button", { name: "提交模拟订单" });
		expect(submit).toBeDisabled();
		expect(screen.getByText(/人工条件模拟订单被服务端拒绝（fail-closed）/u)).toBeInTheDocument();
	});

	it("uses a neutral summary for a governed session with zero executions", async () => {
		// 空执行列表不得回退「模拟撮合产物」人工语义（对抗轴 F2）：
		// 零回执时没有逐单事实可声明，用中性占位。
		const emptyRead: PaperSessionRead = {
			...sessionRead,
			session: { ...sessionRead.session, strategy_id: "etf-allocation:alloc-1:v1" },
			executions: [],
		};
		server.use(
			http.get("/api/v1/paper/sessions/paper-s-1", () => HttpResponse.json({ data: emptyRead })),
			http.get("/api/v1/paper/accounts/paper-a/ledger", () => HttpResponse.json({ data: ledger })),
		);
		render(<PaperAccountWorkspace accountId="paper-a" sessionId="paper-s-1" asOf="2026-08-31" />, {
			wrapper: createWrapper(),
		});

		await screen.findByText("PAPER 模拟账户");
		expect(screen.getByText(/尚无执行记录；逐单来源将按回执 market\.source 标注。/u)).toBeInTheDocument();
		expect(screen.queryByText(/模拟撮合产物/u)).not.toBeInTheDocument();
	});

	it("labels each execution by its own receipt market source in mixed-flow sessions", async () => {
		// 混流回归（票 local-005 AC3）：逐单血统以回执 market_source 事实为准，
		// 不再按会话 strategy_id 前缀对整列执行做同一断言。
		const user = userEvent.setup();
		const mixedRead: PaperSessionRead = {
			...sessionRead,
			executions: [
				sessionRead.executions[0]!,
				{
					...sessionRead.executions[0]!,
					execution_id: "paper-execution:governed",
					fill:
						sessionRead.executions[0]!.fill !== null
							? { ...sessionRead.executions[0]!.fill, order_id: "paper-order-2" }
							: null,
					idempotency_key: "operate-governed",
					market_source: "fuyao",
					order_id: "paper-order-2",
					request_hash: "paper-request:sha256:request-governed",
				},
			],
		};
		server.use(
			http.get("/api/v1/paper/sessions/paper-s-1", () => HttpResponse.json({ data: mixedRead })),
			http.get("/api/v1/paper/accounts/paper-a/ledger", () => HttpResponse.json({ data: ledger })),
		);
		render(<PaperAccountWorkspace accountId="paper-a" sessionId="paper-s-1" asOf="2026-08-31" />, {
			wrapper: createWrapper(),
		});

		await screen.findByText("PAPER 模拟账户");
		// 每行按自身回执标注：第一笔人工给定，第二笔受管行情源。
		expect(screen.getByText("人工给定 operator-snapshot")).toBeInTheDocument();
		expect(screen.getByText("行情源 fuyao")).toBeInTheDocument();
		// 列表汇总如实声明混合来源，不选边。
		expect(screen.getByText(/本会话存在人工给定与受管行情快照混合来源/u)).toBeInTheDocument();
		// 检查器跟随所选执行的回执：默认选中第一笔（人工给定）。
		expect(screen.getByText(/快照与规则为人工给定（operator-snapshot/u)).toBeInTheDocument();
		// 选中第二笔后切换为受管行情源声明。
		await user.click(screen.getByText("paper-order-2"));
		expect(screen.getByText(/快照与规则来自受管行情源 fuyao（非人工给定）/u)).toBeInTheDocument();
	});

	it("binds the order id and idempotency key to the draft lifecycle", async () => {
		const user = userEvent.setup();
		const postedKeys: { idempotency_key: string; order_id: string }[] = [];
		let attempts = 0;
		useReadHandlers();
		server.use(
			http.post("/api/v1/paper/sessions/paper-s-1/orders", async ({ request }) => {
				const body = (await request.json()) as { idempotency_key: string; order_id: string };
				postedKeys.push(body);
				attempts += 1;
				if (attempts === 1) {
					return HttpResponse.json({ error: "Internal Server Error", detail: "写入中途失败" }, { status: 500 });
				}
				return HttpResponse.json(
					{
						data: {
							...sessionRead.executions[0],
							fill: sessionRead.executions[0]?.fill
								? { ...sessionRead.executions[0].fill, order_id: body.order_id }
								: null,
							status: attempts === 2 ? "replayed" : "created",
							idempotency_key: body.idempotency_key,
							order_id: body.order_id,
						},
					},
					{ status: 201 },
				);
			}),
		);

		render(<PaperAccountWorkspace accountId="paper-a" sessionId="paper-s-1" asOf="2026-08-31" />, {
			wrapper: createWrapper(),
		});
		await screen.findByText("模拟订单");

		await user.click(screen.getByRole("button", { name: "提交模拟订单" }));
		// 失败消息以 alert 语义与错误样式呈现，与成功通知区分（票 774 视觉门）。
		await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("写入中途失败"));

		// 同一草稿重试：订单号与幂等键都复用，服务端按既有回执精确重放，不重复写入（票 774）。
		await user.click(screen.getByRole("button", { name: "提交模拟订单" }));
		await waitFor(() => expect(screen.getByRole("status").textContent).toContain("模拟订单已重放（未重复写入）"));
		expect(postedKeys).toHaveLength(2);
		expect(postedKeys[1]?.idempotency_key).toBe(postedKeys[0]?.idempotency_key);
		expect(postedKeys[1]?.order_id).toBe(postedKeys[0]?.order_id);

		// 成功重放后启用新草稿：再次提交是新模拟意图，换新订单号与幂等键。
		await user.click(screen.getByRole("button", { name: "提交模拟订单" }));
		await waitFor(() => expect(postedKeys).toHaveLength(3));
		expect(postedKeys[2]?.idempotency_key).not.toBe(postedKeys[1]?.idempotency_key);
		expect(postedKeys[2]?.order_id).not.toBe(postedKeys[1]?.order_id);

		// 修改任一字段也是新草稿：避免同键不同载荷撞服务端 payload 冲突。
		await user.clear(screen.getByLabelText("Paper 数量"));
		await user.type(screen.getByLabelText("Paper 数量"), "200");
		await user.click(screen.getByRole("button", { name: "提交模拟订单" }));
		await waitFor(() => expect(postedKeys).toHaveLength(4));
		expect(postedKeys[3]?.order_id).not.toBe(postedKeys[2]?.order_id);
	});

	it("creates an isolated PAPER account and running session during onboarding", async () => {
		const user = userEvent.setup();
		const selected = vi.fn();
		const bodies: unknown[] = [];
		server.use(
			http.post("/api/v1/paper/accounts", async ({ request }) => {
				bodies.push(await request.json());
				return HttpResponse.json(
					{
						data: {
							account_id: "paper-a",
							account_kind: "paper",
							name: "主 Paper 账户",
							opening_event_id: "event-1",
							status: "created",
						},
					},
					{ status: 201 },
				);
			}),
			http.post("/api/v1/paper/sessions", async ({ request }) => {
				bodies.push(await request.json());
				return HttpResponse.json(
					{ data: { action: "start", session: sessionRead.session, status: "created" } },
					{ status: 201 },
				);
			}),
		);

		render(<PaperAccountWorkspace asOf="2026-08-31" onWorkspaceSelected={selected} />, {
			wrapper: createWrapper(),
		});
		await user.type(screen.getByLabelText("Paper 账户 ID"), "paper-a");
		await user.type(screen.getByLabelText("Paper 账户名称"), "主 Paper 账户");
		await user.type(screen.getByLabelText("Paper 会话 ID"), "paper-s-1");
		await user.type(screen.getByLabelText("策略 ID"), "strategy-1");
		await user.type(screen.getByLabelText("期初现金"), "100000");
		await user.click(screen.getByRole("button", { name: "创建 PAPER 账户并启动会话" }));

		await waitFor(() => expect(bodies).toHaveLength(2));
		expect(bodies[0]).toMatchObject({ account_id: "paper-a", initial_cash: "100000" });
		expect(bodies[1]).toMatchObject({ account_id: "paper-a", session_id: "paper-s-1", start_immediately: true });
		expect(selected).toHaveBeenCalledWith("paper-a", "paper-s-1");
	});

	it("hands off a published strategy version into a bound running session", async () => {
		const user = userEvent.setup();
		const selected = vi.fn();
		const posted: { url: string; body: Record<string, unknown> }[] = [];
		server.use(
			http.get("/api/v1/paper/accounts", () =>
				HttpResponse.json({
					data: {
						accounts: [
							{
								account_id: "paper-a",
								account_kind: "paper",
								account_name: "主 Paper 账户",
								currency: "CNY",
								opened_at: "2026-08-31T09:00:00+08:00",
							},
						],
					},
				}),
			),
			http.post("/api/v1/strategies/:id/versions/:version/paper-authorizations", async ({ request }) => {
				posted.push({
					url: "/paper-authorizations",
					body: (await request.json()) as Record<string, unknown>,
				});
				return HttpResponse.json(
					{
						data: {
							strategy_id: "seed_etf_industry_rotation",
							version: 3,
							authorization_id: "strategy:seed_etf_industry_rotation:v3:paper:test-key-hash",
						},
					},
					{ status: 201 },
				);
			}),
			http.post("/api/v1/strategies/:id/versions/:version/paper-handoffs", async ({ request }) => {
				const body = (await request.json()) as Record<string, unknown>;
				posted.push({ url: "/paper-handoffs", body });
				return HttpResponse.json(
					{
						data: {
							status: "created",
							action: "start",
							session: {
								session_id: body["session_id"],
								account_id: body["account_id"],
								strategy_id: "strategy:seed_etf_industry_rotation:v3",
								trade_date: body["intended_trade_date"],
								status: "running",
								revision: 1,
								created_at: "2026-09-02T09:00:00+08:00",
								updated_at: "2026-09-02T09:00:00+08:00",
								pause_reason: null,
							},
						},
					},
					{ status: 201 },
				);
			}),
		);

		render(<PaperAccountWorkspace asOf="2026-09-02" onWorkspaceSelected={selected} />, {
			wrapper: createWrapper(),
		});
		await user.click(screen.getByRole("tab", { name: "策略交接会话" }));
		const strategySelect = await screen.findByLabelText("交接策略");
		await waitFor(() =>
			expect(strategySelect.querySelector('option[value="seed_etf_industry_rotation"]')).not.toBeNull(),
		);
		await user.selectOptions(strategySelect, "seed_etf_industry_rotation");
		const versionSelect = screen.getByLabelText("交接版本");
		await waitFor(() => expect(versionSelect.querySelector('option[value="4"]')).not.toBeNull());
		// 未发布版本禁选并在选项中说明原因（review/deprecated 均不可交接）。
		expect((versionSelect.querySelector('option[value="4"]') as HTMLOptionElement).disabled).toBe(true);
		expect(versionSelect.querySelector('option[value="4"]')?.textContent).toContain("未发布不可交接");
		await user.selectOptions(versionSelect, "3");
		const accountSelect = screen.getByLabelText("交接 Paper 账户");
		await waitFor(() => expect(accountSelect.querySelector('option[value="paper-a"]')).not.toBeNull());
		await user.selectOptions(accountSelect, "paper-a");
		await user.type(screen.getByLabelText("策略 Paper 授权人"), "browser operator");
		await user.type(screen.getByLabelText("策略 Paper 授权理由"), "hand off published version");
		await user.click(screen.getByRole("button", { name: "授权此版本进入 Paper" }));

		await screen.findByText(/已授权，授权工件 strategy:seed_etf_industry_rotation:v3:paper:/);
		await user.click(screen.getByRole("button", { name: "创建策略 Paper 会话" }));

		await screen.findByText("策略 Paper 会话已创建并启动");
		expect(screen.getByText(/会话身份：/u)).toBeInTheDocument();
		expect(screen.getByText("strategy:seed_etf_industry_rotation:v3")).toBeInTheDocument();
		const sessionId = (posted.find((item) => item.url === "/paper-handoffs")?.body["session_id"] ?? "") as string;
		expect(sessionId).toMatch(/^strategy-session-/);
		await user.click(screen.getByRole("button", { name: "进入 Paper 工作台" }));
		expect(selected).toHaveBeenCalledWith("paper-a", sessionId);
	});

	it("surfaces the structured refusal evidence without swallowing the detail", async () => {
		const user = userEvent.setup();
		server.use(
			http.get("/api/v1/paper/accounts", () =>
				HttpResponse.json({
					data: {
						accounts: [
							{
								account_id: "paper-a",
								account_kind: "paper",
								account_name: "主 Paper 账户",
								currency: "CNY",
								opened_at: "2026-08-31T09:00:00+08:00",
							},
						],
					},
				}),
			),
			// 服务端拒绝证据：版本状态在读取后被治理面改动（并发 deprecate 等）。
			http.post("/api/v1/strategies/:id/versions/:version/paper-authorizations", () =>
				HttpResponse.json(
					{
						success: false,
						error_code: "STRATEGY_VERSION_NOT_PUBLISHED",
						detail:
							"Strategy version is not published for Paper handoff: seed_etf_industry_rotation v3 is deprecated/approved",
					},
					{ status: 422 },
				),
			),
		);

		render(<PaperAccountWorkspace asOf="2026-09-02" />, { wrapper: createWrapper() });
		await user.click(screen.getByRole("tab", { name: "策略交接会话" }));
		const strategySelect = await screen.findByLabelText("交接策略");
		await waitFor(() =>
			expect(strategySelect.querySelector('option[value="seed_etf_industry_rotation"]')).not.toBeNull(),
		);
		await user.selectOptions(strategySelect, "seed_etf_industry_rotation");
		const versionSelect = screen.getByLabelText("交接版本");
		await waitFor(() => expect(versionSelect.querySelector('option[value="3"]')).not.toBeNull());
		await user.selectOptions(versionSelect, "3");
		const accountSelect = screen.getByLabelText("交接 Paper 账户");
		await waitFor(() => expect(accountSelect.querySelector('option[value="paper-a"]')).not.toBeNull());
		await user.selectOptions(accountSelect, "paper-a");
		await user.type(screen.getByLabelText("策略 Paper 授权人"), "browser operator");
		await user.type(screen.getByLabelText("策略 Paper 授权理由"), "authorize now");
		await user.click(screen.getByRole("button", { name: "授权此版本进入 Paper" }));

		const alert = await screen.findByRole("alert");
		expect(alert.textContent).toContain("STRATEGY_VERSION_NOT_PUBLISHED");
		expect(alert.textContent).toContain("not published for Paper handoff");
	});

	it("freezes actor and reason once authorized so the handoff stays reachable", async () => {
		// 票 775 对抗轴 F2：授权成功后改授权人曾把已建授权的交接入口变成不可达死区；
		// 修复=重试域收敛为服务端 claim 域，授权人与理由随工件固化为不可变证据。
		const user = userEvent.setup();
		server.use(
			http.get("/api/v1/paper/accounts", () =>
				HttpResponse.json({
					data: {
						accounts: [
							{
								account_id: "paper-a",
								account_kind: "paper",
								account_name: "主 Paper 账户",
								currency: "CNY",
								opened_at: "2026-08-31T09:00:00+08:00",
							},
						],
					},
				}),
			),
			http.post("/api/v1/strategies/:id/versions/:version/paper-authorizations", () =>
				HttpResponse.json(
					{
						data: {
							strategy_id: "seed_etf_industry_rotation",
							version: 3,
							authorization_id: "strategy:seed_etf_industry_rotation:v3:paper:test-key-hash",
						},
					},
					{ status: 201 },
				),
			),
		);

		render(<PaperAccountWorkspace asOf="2026-09-02" />, { wrapper: createWrapper() });
		await user.click(screen.getByRole("tab", { name: "策略交接会话" }));
		const strategySelect = await screen.findByLabelText("交接策略");
		await waitFor(() =>
			expect(strategySelect.querySelector('option[value="seed_etf_industry_rotation"]')).not.toBeNull(),
		);
		await user.selectOptions(strategySelect, "seed_etf_industry_rotation");
		const versionSelect = screen.getByLabelText("交接版本");
		await waitFor(() => expect(versionSelect.querySelector('option[value="3"]')).not.toBeNull());
		await user.selectOptions(versionSelect, "3");
		const accountSelect = screen.getByLabelText("交接 Paper 账户");
		await waitFor(() => expect(accountSelect.querySelector('option[value="paper-a"]')).not.toBeNull());
		await user.selectOptions(accountSelect, "paper-a");
		const actorInput = screen.getByLabelText("策略 Paper 授权人");
		const reasonInput = screen.getByLabelText("策略 Paper 授权理由");
		await user.type(actorInput, "browser operator");
		await user.type(reasonInput, "hand off published version");
		expect(actorInput).toBeEnabled();
		await user.click(screen.getByRole("button", { name: "授权此版本进入 Paper" }));

		await screen.findByText(/已授权，授权工件 strategy:seed_etf_industry_rotation:v3:paper:/);
		// 授权工件固化后授权人与理由不可编辑，且交接入口保持可用（无死区）。
		expect(actorInput).toBeDisabled();
		expect(reasonInput).toBeDisabled();
		expect(screen.getByText(/授权人与理由已随工件固化不可更改/u)).toBeInTheDocument();
		expect(screen.getByRole("button", { name: "创建策略 Paper 会话" })).toBeEnabled();
	});

	it("labels strategy handoff sessions with honest manual-simulation semantics", async () => {
		const strategyRead: PaperSessionRead = {
			...sessionRead,
			session: { ...sessionRead.session, strategy_id: "strategy:momentum:v3" },
		};
		server.use(
			http.get("/api/v1/paper/sessions/paper-s-1", () => HttpResponse.json({ data: strategyRead })),
			http.get("/api/v1/paper/accounts/paper-a/ledger", () => HttpResponse.json({ data: ledger })),
		);
		render(<PaperAccountWorkspace accountId="paper-a" sessionId="paper-s-1" asOf="2026-08-31" />, {
			wrapper: createWrapper(),
		});

		await screen.findByText("PAPER 模拟账户");
		expect(screen.getByText(/本会话由策略交接链创建并绑定已发布策略版本/u)).toBeInTheDocument();
		// 策略交接会话沿用人工条件模拟路径：不声称行情核验，也不冒充 ETF 受管执行。
		expect(screen.queryAllByText(/ETF 受管交接/u)).toHaveLength(0);
		expect(screen.getAllByText("人工条件模拟").length).toBeGreaterThanOrEqual(2);
		expect(screen.getAllByText(/未经行情核验/u).length).toBeGreaterThanOrEqual(3);
		expect(screen.getByRole("button", { name: "提交模拟订单" })).toBeEnabled();
	});

	it("triages the session readback into causes and next steps (ticket 776 wording)", async () => {
		useReadHandlers();
		render(<PaperAccountWorkspace accountId="paper-a" sessionId="paper-s-1" asOf="2026-08-31" />, {
			wrapper: createWrapper(),
		});

		await screen.findByText("会话分诊");
		// 读数来自 GET /paper/sessions/{id}：1 笔已入账 + 1 笔推迟（limit_up_no_buy）。
		expect(screen.getByText(/未执行 1 · 回执丢失 0 · 已入账 1 · 服务端拒绝 0 · 日终对账：平衡/u)).toBeInTheDocument();
		expect(screen.getByText("原因：limit_up_no_buy")).toBeInTheDocument();
		// 下一步文案与草稿键语义一致：成功（含推迟）后已换新键，再次提交是新订单。
		expect(
			screen.getByText(
				/下一步：撮合条件未满足而推迟，未生成成交与账本事件；以相同或修正后的条件再次提交是一笔新订单（可能真实成交），仅响应丢失后的重试按幂等键重放不重复写入。/u,
			),
		).toBeInTheDocument();
		expect(screen.getByText(/日终对账平衡：1\/1 笔成交已入账，账本与执行一一对应。/u)).toBeInTheDocument();
	});

	it("renders in-page recovery for a durable unledgered fill (missing receipt)", async () => {
		// 票 776 对抗轴阻断项：fill 已持久化而账本链接为空是服务端一等持久状态，
		// 运行时校验曾对其抛错使整页变加载失败——恢复按钮与「回执丢失」分诊行
		// 在最需要页面内自救的状态反而不可达。
		const filledExecution = sessionRead.executions[0];
		const deferredExecution = sessionRead.executions[1];
		if (!filledExecution || !deferredExecution) throw new Error("fixture executions missing");
		const unledgered: PaperSessionRead = {
			...sessionRead,
			executions: [
				{
					...filledExecution,
					ledger_event_id: null,
				},
				deferredExecution,
			],
			latest_reconciliation: null,
		};
		server.use(
			http.get("/api/v1/paper/sessions/paper-s-1", () => HttpResponse.json({ data: unledgered })),
			http.get("/api/v1/paper/accounts/paper-a/ledger", () => HttpResponse.json({ data: ledger })),
		);
		render(<PaperAccountWorkspace accountId="paper-a" sessionId="paper-s-1" asOf="2026-08-31" />, {
			wrapper: createWrapper(),
		});

		await screen.findByText("会话分诊");
		expect(
			screen.getByText(/未执行 1 · 回执丢失 1 · 已入账 0 · 服务端拒绝 0 · 日终对账：尚未执行/u),
		).toBeInTheDocument();
		expect(screen.getByText("回执丢失")).toBeInTheDocument();
		expect(
			screen.getByText(/执行已持久化但账本链接缺失（响应丢失或写入中断）；点上方「恢复账本缺口」补齐/u),
		).toBeInTheDocument();
		expect(screen.getByRole("button", { name: "恢复账本缺口" })).toBeEnabled();
	});

	it("keeps the refusal evidence of a refused submission in the triage panel", async () => {
		const user = userEvent.setup();
		useReadHandlers();
		server.use(
			http.post("/api/v1/paper/sessions/paper-s-1/orders", () =>
				HttpResponse.json(
					{
						success: false,
						error_code: "PAPER_CONFLICT",
						detail: "paper session must be running to execute orders",
					},
					{ status: 409 },
				),
			),
		);

		render(<PaperAccountWorkspace accountId="paper-a" sessionId="paper-s-1" asOf="2026-08-31" />, {
			wrapper: createWrapper(),
		});
		await screen.findByText("模拟订单");
		await user.click(screen.getByRole("button", { name: "提交模拟订单" }));

		await screen.findByText("服务端拒绝");
		// 消息条带中文事件标签前缀，不裸露服务端 detail（票 776 视觉门）。
		expect(screen.getByRole("alert").textContent).toContain(
			"服务端拒绝：［PAPER_CONFLICT］paper session must be running to execute orders",
		);
		expect(screen.getByText(/未执行 1 · 回执丢失 0 · 已入账 1 · 服务端拒绝 1 · 日终对账：平衡/u)).toBeInTheDocument();
		// 拒绝证据不吞结构化码：代码与服务端 detail 一并呈现（票 775 词汇）。
		expect(
			screen.getByText(/证据：［PAPER_CONFLICT］paper session must be running to execute orders/u),
		).toBeInTheDocument();
		expect(
			screen.getByText(/下一步：本次提交被服务端拒绝，未写入执行记录；按原因修正后以新草稿重新提交，不会重复写入。/u),
		).toBeInTheDocument();
	});

	it("resumes an existing session from the onboarding catalog after a restart", async () => {
		const user = userEvent.setup();
		const selected = vi.fn();
		server.use(
			http.get("/api/v1/paper/accounts", () =>
				HttpResponse.json({
					data: {
						accounts: [
							{
								account_id: "paper-a",
								account_kind: "paper",
								account_name: "主 Paper 账户",
								currency: "CNY",
								opened_at: "2026-08-31T09:00:00+08:00",
							},
						],
					},
				}),
			),
			http.get("/api/v1/paper/accounts/paper-a/sessions", () =>
				HttpResponse.json({
					data: {
						sessions: [
							{
								session_id: "paper-s-1",
								account_id: "paper-a",
								strategy_id: "strategy-1",
								trade_date: "2026-08-31",
								status: "running",
								revision: 1,
								created_at: "2026-08-31T09:00:00+08:00",
								updated_at: "2026-08-31T09:01:00+08:00",
							},
						],
					},
				}),
			),
		);

		render(<PaperAccountWorkspace asOf="2026-08-31" onWorkspaceSelected={selected} />, {
			wrapper: createWrapper(),
		});
		// 重启找回入口在 onboarding 顶部；账户 → 会话 → 进入，免手填内部 ID。
		await screen.findByText("重启后找回已有会话");
		await screen.findByText("主 Paper 账户");
		await user.click(screen.getByRole("button", { name: "查看会话 paper-a" }));

		expect(await screen.findByText("paper-s-1")).toBeInTheDocument();
		expect(screen.getByText(/2026-08-31 · 运行中 · strategy-1/u)).toBeInTheDocument();
		await user.click(screen.getByRole("button", { name: "进入 paper-s-1" }));

		expect(selected).toHaveBeenCalledWith("paper-a", "paper-s-1");
	});

	it("states the empty catalog honestly when no paper account exists yet", async () => {
		render(<PaperAccountWorkspace asOf="2026-08-31" />, { wrapper: createWrapper() });
		await screen.findByText(/还没有 PAPER 账户；可在下方创建第一个，之后重启也能从这里找回。/u);
	});

	const strategySessionRead: PaperSessionRead = {
		...sessionRead,
		session: { ...sessionRead.session, strategy_id: "strategy:momentum:v3" },
	};

	function useStrategySessionHandlers(suggestions: unknown) {
		server.use(
			http.get("/api/v1/paper/sessions/paper-s-1", () => HttpResponse.json({ data: strategySessionRead })),
			http.get("/api/v1/paper/accounts/paper-a/ledger", () => HttpResponse.json({ data: ledger })),
			http.get("/api/v1/paper/sessions/paper-s-1/signal-suggestions", () => HttpResponse.json({ data: suggestions })),
		);
	}

	it("replays strategy signals as per-row confirmable suggestions that prefill the draft only", async () => {
		const user = userEvent.setup();
		let posted: unknown = null;
		useStrategySessionHandlers({
			session_id: "paper-s-1",
			strategy_id: "momentum",
			version: 3,
			signal_date: "2026-08-31",
			reason: "ok",
			package_artifact_id: "signal-package-momentum-v3-2026-08-31-eod-x",
			package_checksum: "sha256:abc123",
			suggestions: [
				{
					intent_id: "sig-eod-2026-08-31-momentum-3-2026-08-31-r-3-sell",
					instrument_id: 3,
					direction: "sell",
					target_weight: 0,
					current_weight: 0.2,
					delta_weight: -0.2,
					rounded_quantity: 2000,
					lot_size: 100,
					reference_price: 10,
					cash_impact: 20000,
					sizing_readiness: "ready",
					sizing_reason: null,
				},
				{
					// 现金封顶到 0 的合法意图（local-006 对抗轴）：行必须呈现且不可确认。
					intent_id: "sig-eod-2026-08-31-momentum-3-2026-08-31-r-5-buy",
					instrument_id: 5,
					direction: "buy",
					target_weight: 0.1,
					current_weight: 0,
					delta_weight: 0.1,
					rounded_quantity: 0,
					lot_size: 100,
					reference_price: 10,
					cash_impact: 0,
					sizing_readiness: "review",
					sizing_reason: "capped_by_cash",
				},
			],
		});
		const postedKeys: string[] = [];
		server.use(
			http.post("/api/v1/paper/sessions/paper-s-1/orders", async ({ request }) => {
				const body = (await request.json()) as {
					idempotency_key: string;
					instrument_id: number;
					order_id: string;
					settlement_date: string;
					side: "buy" | "sell";
					trade_date: string;
				};
				posted = body;
				postedKeys.push(body.idempotency_key);
				return HttpResponse.json(
					{
						data: {
							...sessionRead.executions[0],
							fill: {
								...sessionRead.executions[0]?.fill,
								direction: body.side,
								instrument_id: body.instrument_id,
								order_id: body.order_id,
								settlement_date: body.settlement_date,
								trade_date: body.trade_date,
							},
							idempotency_key: body.idempotency_key,
							order_id: body.order_id,
						},
					},
					{ status: 201 },
				);
			}),
		);
		render(<PaperAccountWorkspace accountId="paper-a" sessionId="paper-s-1" asOf="2026-08-31" />, {
			wrapper: createWrapper(),
		});
		await screen.findByText(/momentum v3 · 信号日 2026-08-31/u);
		expect(screen.getByText("signal-package-momentum-v3-2026-08-31-eod-x")).toBeInTheDocument();
		expect(screen.getByText(/卖出\s+3/u)).toBeInTheDocument();
		expect(screen.getByText(/建议 2000 股/u)).toBeInTheDocument();
		expect(screen.getByText(/sig-eod-2026-08-31-momentum-3-2026-08-31-r-3-sell/u)).toBeInTheDocument();
		// 0 数量行如实呈现且不可确认（不因校验误报整体加载失败）。
		expect(screen.getByText(/建议 0 股/u)).toBeInTheDocument();
		expect(screen.getByTitle("capped_by_cash")).toBeDisabled();

		// 确认=填入草稿，不自动提交：订单面板字段被建议值替换，幂等草稿键换新。
		await user.click(
			screen.getAllByRole("button", { name: "确认并填入草稿" }).find((button) => !button.hasAttribute("disabled")) ??
				screen.getByRole("button", { name: "确认并填入草稿" }),
		);
		expect((screen.getByLabelText("Paper Instrument ID") as HTMLInputElement).value).toBe("3");
		expect((screen.getByLabelText("Paper 方向") as HTMLSelectElement).value).toBe("sell");
		expect((screen.getByLabelText("Paper 数量") as HTMLInputElement).value).toBe("2000");
		expect((screen.getByLabelText("Paper 收盘价") as HTMLInputElement).value).toBe("10");
		expect((screen.getByLabelText("Paper 昨收") as HTMLInputElement).value).toBe("10");
		expect((screen.getByLabelText("Paper 行情快照 ID") as HTMLInputElement).value).toBe("paper-ui:2026-08-31:3");

		// 提交仍由人工在订单面板完成；确认的建议以 intent_id 为草稿键种子，
		// 订单号/幂等键携带信号证据身份，可回溯策略版本+信号日（票 local-006 AC1）。
		await user.click(screen.getByRole("button", { name: "提交模拟订单" }));
		await waitFor(() => expect(posted).not.toBeNull());
		const submitted = posted as { idempotency_key: string; order_id: string };
		expect(submitted.order_id).toBe("paper-order:signal:sig-eod-2026-08-31-momentum-3-2026-08-31-r-3-sell");
		expect(submitted.idempotency_key).toBe("paper-operate:signal:sig-eod-2026-08-31-momentum-3-2026-08-31-r-3-sell");

		// 已提交的种子键被消费：改订单类型后再次确认同一建议，必须换键提交，
		// 不得以同键携带不同载荷撞服务端幂等冲突（票 774 生命周期，local-006 对抗轴）。
		await user.selectOptions(screen.getByLabelText("Paper 订单类型"), "limit");
		await user.type(screen.getByLabelText("Paper 限价"), "10.6");
		await user.click(screen.getByTitle("确认该建议并填入模拟订单草稿"));
		await user.click(screen.getByRole("button", { name: "提交模拟订单" }));
		await waitFor(() => expect(postedKeys).toHaveLength(2));
		expect(postedKeys[1]).toMatch(/^paper-operate:signal:sig-eod-2026-08-31-momentum-3-2026-08-31-r-3-sell:.+$/u);
	});

	it("discards an unsubmitted confirmed draft when the session switches", async () => {
		const user = userEvent.setup();
		let switchPosted: unknown = null;
		useStrategySessionHandlers({
			session_id: "paper-s-1",
			strategy_id: "momentum",
			version: 3,
			signal_date: "2026-08-31",
			reason: "ok",
			package_artifact_id: "signal-package-momentum-v3-2026-08-31-eod-x",
			package_checksum: "sha256:abc123",
			suggestions: [
				{
					intent_id: "sig-eod-2026-08-31-momentum-3-2026-08-31-r-3-sell",
					instrument_id: 3,
					direction: "sell",
					target_weight: 0,
					current_weight: 0.2,
					delta_weight: -0.2,
					rounded_quantity: 2000,
					lot_size: 100,
					reference_price: 10,
					cash_impact: 20000,
					sizing_readiness: "ready",
					sizing_reason: null,
				},
			],
		});
		server.use(
			http.get("/api/v1/paper/sessions/paper-s-2", () =>
				HttpResponse.json({
					data: {
						...sessionRead,
						session: { ...sessionRead.session, session_id: "paper-s-2" },
						latest_reconciliation: sessionRead.latest_reconciliation
							? { ...sessionRead.latest_reconciliation, session_id: "paper-s-2" }
							: null,
					},
				}),
			),
			http.post("/api/v1/paper/sessions/paper-s-2/orders", async ({ request }) => {
				const body = (await request.json()) as {
					idempotency_key: string;
					instrument_id: number;
					order_id: string;
					settlement_date: string;
					side: "buy" | "sell";
					trade_date: string;
				};
				switchPosted = body;
				return HttpResponse.json(
					{
						data: {
							...sessionRead.executions[0],
							fill: {
								...sessionRead.executions[0]?.fill,
								direction: body.side,
								instrument_id: body.instrument_id,
								order_id: body.order_id,
								settlement_date: body.settlement_date,
								trade_date: body.trade_date,
							},
							idempotency_key: body.idempotency_key,
							order_id: body.order_id,
						},
					},
					{ status: 201 },
				);
			}),
		);
		const wrapper = createWrapper();
		const view = render(<PaperAccountWorkspace accountId="paper-a" sessionId="paper-s-1" asOf="2026-08-31" />, {
			wrapper,
		});
		await screen.findByText(/momentum v3 · 信号日 2026-08-31/u);
		await user.click(screen.getByTitle("确认该建议并填入模拟订单草稿"));

		// 切换到另一会话：确认草稿（含信号种子键）必须作废，提交不得携带
		// 旧会话的信号证据身份（local-006 对抗轴：血缘不得跨会话）。
		view.rerender(<PaperAccountWorkspace accountId="paper-a" sessionId="paper-s-2" asOf="2026-08-31" />);
		await screen.findByText("会话控制");
		await user.click(await screen.findByRole("button", { name: "提交模拟订单" }));
		await waitFor(() => expect(switchPosted).not.toBeNull());
		const switched = switchPosted as { idempotency_key: string; order_id: string };
		expect(switched.idempotency_key.startsWith("paper-operate:signal:")).toBe(false);
		expect(switched.order_id.startsWith("paper-order:signal:")).toBe(false);
	});

	it("states the absent signal package honestly without fabricating suggestions", async () => {
		useStrategySessionHandlers({
			session_id: "paper-s-1",
			strategy_id: "momentum",
			version: 3,
			signal_date: "2026-08-31",
			reason: "signal_package_absent",
			package_artifact_id: null,
			package_checksum: null,
			suggestions: [],
		});
		render(<PaperAccountWorkspace accountId="paper-a" sessionId="paper-s-1" asOf="2026-08-31" />, {
			wrapper: createWrapper(),
		});
		await screen.findByText(/该信号日没有可回放的信号包：不虚构建议。/u);
		expect(screen.queryByRole("button", { name: "确认并填入草稿" })).not.toBeInTheDocument();
	});
});
