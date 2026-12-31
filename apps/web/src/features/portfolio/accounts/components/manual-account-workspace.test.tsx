import { onlineManager, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { PageAction } from "@/api/operation-result";
import { useQueryClockStore } from "@/features/shell";
import { server } from "@/test/setup-msw";
import type {
	CorrectManualEventRequest,
	ManualAccountLedger as Ledger,
	ManualEventRequest,
	ReverseManualEventRequest,
} from "../../api/manual-accounts";
import { useManualDraftsStore } from "../stores/manual-drafts-store";
import { ManualAccountWorkspace } from "./manual-account-workspace";

const ledger: Ledger = {
	account: {
		account_id: "manual-a",
		kind: "manual",
		name: "我的实盘记录",
		opened_at: "2026-08-01T00:00:00+08:00",
		currency: "CNY",
	},
	events: [
		{
			account_id: "manual-a",
			account_kind: "manual",
			actor: "local-user",
			attachment_refs: ["broker-confirmation-001"],
			corrects_event_id: null,
			currency: "CNY",
			event_hash: `account-event:sha256:${"a".repeat(64)}`,
			event_id: "event-001",
			event_type: "opening_cash",
			external_reference: null,
			fees: "0.00",
			gross_amount: "100000.00",
			idempotency_key: "opening-cash-001",
			instrument_id: null,
			flow_position: null,
			net_cash: "100000.00",
			note: "券商对账单期初余额",
			price: "0.0000",
			quantity: "0",
			recorded_at: "2026-08-01T08:00:00+08:00",
			replacement_event_type: null,
			reverses_event_id: null,
			settlement_date: "2026-08-01",
			source: "manual_entry",
			tax: "0.00",
			trade_date: "2026-08-01",
		},
	],
	ledger_revision: {
		event_count: 3,
		ledger_hash: "account-ledger:sha256:ledger-001",
	},
	// 期初 100000 + 交易净现金流（买入 19110 + 费用 5）= 80885.00（票 771）。
	cash_flow: {
		opening_cash: "100000.00",
		external_inflows: "0",
		external_outflows: "0",
		fees: "0",
		taxes: "0",
		interest: "0",
		dividends: "0",
		trade_net_cash: "-19115.00",
		security_transfer_count: 0,
		corporate_action_count: 0,
		derived_cash_total: "80885.00",
		snapshot_cash_total: "80885.00",
		reconciles: true,
	},
	snapshot: {
		account_id: "manual-a",
		account_kind: "manual",
		as_of: "2026-08-31",
		cash: { available: "80885.00", frozen: "0.00", settled: "80885.00", total: "80885.00" },
		currency: "CNY",
		event_count: 3,
		ledger_hash: "account-ledger:sha256:ledger-001",
		positions: [
			{
				available_quantity: "100",
				average_cost: "191.1500",
				instrument_id: 42,
				last_price: "191.1500",
				market_value: "19115.00",
				quantity: "100",
				realized_pnl: "0.00",
				total_fees: "5.00",
				unrealized_pnl: "0.00",
			},
		],
		realized_pnl: "0.00",
		total_fees: "5.00",
		total_value: "100000.00",
		unrealized_pnl: "0.00",
		valuation_complete: true,
	},
};

function receiptFields(body: ManualEventRequest): Partial<Ledger["events"][number]> {
	const gross =
		Number(body.gross_amount) || (body.event_type === "buy" ? Number(body.price) * Number(body.quantity) : 0);
	return {
		actor: body.actor,
		trade_date: body.trade_date,
		settlement_date: body.settlement_date,
		instrument_id: body.instrument_id ?? null,
		flow_position: body.flow_position ?? null,
		price: String(body.price),
		quantity: String(body.quantity),
		gross_amount: gross.toFixed(2),
		fees: String(body.fees),
		tax: String(body.tax),
		net_cash: String(
			body.net_cash ?? (body.event_type === "buy" ? -gross : gross) - Number(body.fees) - Number(body.tax),
		),
		note: body.note,
		attachment_refs: body.attachment_refs,
		external_reference: body.external_reference ?? null,
		tags: body.tags ?? [],
		planned_entry: body.planned_entry?.toString(),
		planned_stop: body.planned_stop?.toString(),
		planned_target: body.planned_target?.toString(),
		risk_1r: body.risk_1r?.toString(),
		executed_at: body.executed_at,
		signal_id: body.signal_id,
	};
}

function responseEvent(overrides: Partial<Ledger["events"][number]>): Ledger["events"][number] {
	const original = ledger.events[0];
	if (original === undefined) throw new Error("manual account fixture requires an event");
	return {
		...original,
		event_hash: `account-event:sha256:${"a".repeat(64)}`,
		event_id: "response-event",
		...overrides,
	};
}

// 票 local-004 夹具：event-001 已被更正（未冲正）的账本读数。
const correctedLedger: Ledger = {
	...ledger,
	events: [
		...ledger.events,
		responseEvent({
			corrects_event_id: "event-001",
			event_id: "event-correction-001",
			event_type: "correction",
			gross_amount: "120000.00",
			idempotency_key: "manual-correction:key",
			net_cash: "120000.00",
			note: "",
			replacement_event_type: "opening_cash",
		}),
	],
	ledger_revision: { event_count: 4, ledger_hash: "account-ledger:sha256:ledger-002" },
	snapshot: { ...ledger.snapshot, event_count: 4, ledger_hash: "account-ledger:sha256:ledger-002" },
};

// 票 local-004 夹具：已更正的原事件又被再冲正（kill chain 落地后）的账本读数。
const correctedThenReversedLedger: Ledger = {
	...correctedLedger,
	events: [
		...correctedLedger.events,
		responseEvent({
			event_id: "event-reversal-001",
			event_type: "reversal",
			idempotency_key: "manual-reversal:key",
			net_cash: "0.00",
			note: "撤销错误更正",
			reverses_event_id: "event-001",
		}),
	],
	ledger_revision: { event_count: 5, ledger_hash: "account-ledger:sha256:ledger-004" },
	snapshot: { ...correctedLedger.snapshot, event_count: 5, ledger_hash: "account-ledger:sha256:ledger-004" },
};

// 票 local-004 审查轴夹具：更正事件自身被直接冲正（仅 API 可达）——更正惰性、
// 原事件按原始载荷复活，派生标注不得把死更正当作生效更正。
const correctionReversedLedger: Ledger = {
	...correctedLedger,
	events: [
		...correctedLedger.events,
		responseEvent({
			event_id: "event-reversal-corr-001",
			event_type: "reversal",
			idempotency_key: "manual-reversal:corr",
			net_cash: "0.00",
			note: "更正本身错了",
			reverses_event_id: "event-correction-001",
		}),
	],
	ledger_revision: { event_count: 5, ledger_hash: "account-ledger:sha256:ledger-005" },
	snapshot: { ...correctedLedger.snapshot, event_count: 5, ledger_hash: "account-ledger:sha256:ledger-005" },
};

function receiptAccount(accountId: string): Ledger["account"] {
	return { ...ledger.account, account_id: accountId };
}

function accountIdFromUrl(url: string): string {
	return new URL(url).pathname.split("/")[5] ?? "";
}

function createWrapper() {
	const queryClient = new QueryClient({
		defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false }, mutations: { retry: false } },
	});
	return function Wrapper({ children }: { readonly children: ReactNode }) {
		return <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>;
	};
}

const TEST_INSTRUMENTS = [{ instrumentId: 42, tsCode: "600519.SH", name: "贵州茅台", exchange: "SSE" }] as const;

async function pickInstrument42(user: ReturnType<typeof userEvent.setup>) {
	const combo = screen.getByRole("combobox", { name: "标的（代码 / 中文名 / 拼音）" });
	await user.clear(combo);
	await user.type(combo, "gzmt");
	await user.keyboard("{Enter}");
}

function previewFor(source: Ledger) {
	return http.post("/api/v1/portfolio/accounts/manual-a/reversals/preview", async ({ request }) => {
		const body = (await request.json()) as { reverses_event_id: string; as_of_date: string };
		return HttpResponse.json({
			data: {
				account_id: "manual-a",
				reverses_event_id: body.reverses_event_id,
				as_of: body.as_of_date,
				ledger_hash: source.ledger_revision.ledger_hash,
				can_reverse: true,
				reason: null,
				before_cash_available: "80885.00",
				after_cash_available: "100000.00",
				cash_delta: "19115.00",
				position_deltas: [],
			},
		});
	});
}

describe("ManualAccountWorkspace", () => {
	beforeEach(() => {
		window.sessionStorage.clear();
		useManualDraftsStore.getState().resetAll();
		server.use(previewFor(ledger));
	});
	it("shows the immutable identity, rebuilt balances, positions, and integrity evidence", async () => {
		server.use(http.get("/api/v1/portfolio/accounts/manual-a/ledger", () => HttpResponse.json({ data: ledger })));

		render(<ManualAccountWorkspace accountId="manual-a" asOf="2026-08-31" />, { wrapper: createWrapper() });

		await screen.findByText("MANUAL");
		// 快照可用现金与资金构成分解（推导期末/账面现金）三处同值（票 771）。
		expect(screen.getAllByText("80,885.00")).toHaveLength(3);
		expect(screen.getByText("资金构成与来源")).toBeInTheDocument();
		expect(screen.getByText("现金构成对平")).toBeInTheDocument();
		expect(await screen.findByText("待解析 #42")).toBeInTheDocument();
		expect(screen.getByText("account-ledger:sha256:ledger-001")).toBeInTheDocument();
		expect(screen.getByText("不可直接编辑；冲正和更正会追加新事件")).toBeInTheDocument();
	});

	it("previews and records a buy as an immutable event", async () => {
		const user = userEvent.setup();
		let posted: unknown;
		server.use(
			http.get("/api/v1/portfolio/accounts/manual-a/ledger", () => HttpResponse.json({ data: ledger })),
			http.post("/api/v1/portfolio/accounts/manual-a/events", async ({ request }) => {
				const body = (await request.json()) as ManualEventRequest;
				posted = body;
				return HttpResponse.json(
					{
						data: {
							account: ledger.account,
							event: responseEvent({
								...receiptFields(body),
								event_type: body.event_type,
								idempotency_key: request.headers.get("Idempotency-Key") ?? "",
							}),
							status: "created",
						},
					},
					{ status: 201 },
				);
			}),
		);

		render(<ManualAccountWorkspace accountId="manual-a" asOf="2026-08-31" instrumentOptions={TEST_INSTRUMENTS} />, {
			wrapper: createWrapper(),
		});
		await screen.findByText("流水与数据完整性");

		await user.selectOptions(screen.getByLabelText("事件类型"), "buy");
		await pickInstrument42(user);
		await user.clear(screen.getByLabelText("数量"));
		await user.type(screen.getByLabelText("数量"), "100");
		await user.clear(screen.getByLabelText("价格"));
		await user.type(screen.getByLabelText("价格"), "10.00");
		await user.clear(screen.getByLabelText("费用"));
		await user.type(screen.getByLabelText("费用"), "5.00");

		expect(screen.getByText("-1,005.00 CNY")).toBeInTheDocument();
		expect(screen.getByText("+100")).toBeInTheDocument();
		await user.click(screen.getByRole("button", { name: "记入不可变流水" }));

		await waitFor(() =>
			expect(posted).toMatchObject({
				event_type: "buy",
				instrument_id: 42,
				quantity: "100",
				price: "10.00",
				fees: "5.00",
			}),
		);
		expect(screen.getByText("事件已追加；原记录保持不变")).toBeInTheDocument();
	});

	it.each([false, true])(
		"replays the same buy with derived and explicit gross, first explicit %s",
		async (explicit) => {
			const requests: ManualEventRequest[] = [];
			const user = userEvent.setup();
			let attempts = 0;
			server.use(
				http.get("/api/v1/portfolio/accounts/manual-a/ledger", () => HttpResponse.json({ data: ledger })),
				http.post("/api/v1/portfolio/accounts/manual-a/events", async ({ request }) => {
					const body = (await request.json()) as ManualEventRequest;
					attempts += 1;
					requests.push({ ...body, idempotency_key: request.headers.get("Idempotency-Key") ?? "" });
					return HttpResponse.json(
						{
							data: {
								account: ledger.account,
								event: responseEvent({
									...receiptFields(body),
									event_type: body.event_type,
									idempotency_key: request.headers.get("Idempotency-Key") ?? "",
								}),
								status: attempts > 1 ? "replayed" : "created",
							},
						},
						{ status: 201 },
					);
				}),
			);

			render(<ManualAccountWorkspace accountId="manual-a" asOf="2026-08-31" instrumentOptions={TEST_INSTRUMENTS} />, {
				wrapper: createWrapper(),
			});
			await screen.findByText("流水与数据完整性");
			await user.selectOptions(screen.getByLabelText("事件类型"), "buy");
			await pickInstrument42(user);
			await user.clear(screen.getByLabelText("数量"));
			await user.type(screen.getByLabelText("数量"), "100");
			await user.clear(screen.getByLabelText("价格"));
			await user.type(screen.getByLabelText("价格"), "10.00");
			await user.click(screen.getByRole("button", { name: /展开高级字段/ }));
			if (explicit) fireEvent.change(screen.getByLabelText("总额"), { target: { value: "1000.00" } });
			await user.click(screen.getByRole("button", { name: "记入不可变流水" }));
			await waitFor(() => expect(screen.getByText("事件已追加；原记录保持不变")).toBeInTheDocument());

			fireEvent.change(screen.getByLabelText("总额"), { target: { value: explicit ? "" : "1000" } });
			await user.click(screen.getByRole("button", { name: "记入不可变流水" }));
			await waitFor(() => expect(screen.getByText("事件已重放（未重复入账）；原记录保持不变")).toBeInTheDocument());
			expect(requests).toHaveLength(2);
			expect(requests[0]?.idempotency_key).toMatch(/^manual-event:/);
			expect(requests[1]).toEqual(requests[0]);
			const changed = explicit ? "-0.001" : "1001";
			fireEvent.change(screen.getByLabelText("总额"), { target: { value: changed } });
			await user.click(screen.getByTestId("manual-event-submit-btn"));
			await waitFor(() => expect(requests).toHaveLength(3));
			expect(requests[2]?.idempotency_key).not.toBe(requests[0]?.idempotency_key);
			expect(requests[2]?.gross_amount).toBe(changed);
		},
	);

	it("refreshes the ledger after a failed submit so a committed-but-errored event is visible", async () => {
		const user = userEvent.setup();
		let ledgerReads = 0;
		server.use(
			http.get("/api/v1/portfolio/accounts/manual-a/ledger", () => {
				ledgerReads += 1;
				return HttpResponse.json({ data: ledger });
			}),
			http.post("/api/v1/portfolio/accounts/manual-a/events", () =>
				HttpResponse.json({ error: "Internal Server Error", detail: "响应丢失" }, { status: 500 }),
			),
		);

		render(<ManualAccountWorkspace accountId="manual-a" asOf="2026-08-31" instrumentOptions={TEST_INSTRUMENTS} />, {
			wrapper: createWrapper(),
		});
		await screen.findByText("流水与数据完整性");
		const readsAfterLoad = ledgerReads;

		await user.selectOptions(screen.getByLabelText("事件类型"), "buy");
		await pickInstrument42(user);
		await user.clear(screen.getByLabelText("数量"));
		await user.type(screen.getByLabelText("数量"), "100");
		await user.clear(screen.getByLabelText("价格"));
		await user.type(screen.getByLabelText("价格"), "10.00");
		await user.click(screen.getByRole("button", { name: "记入不可变流水" }));

		await waitFor(() => expect(screen.getByText(/入账结果未知/)).toBeInTheDocument());
		// 失败后账本被重读：已落账但响应丢失的事件立即可见，防不可见双记。
		await waitFor(() => expect(ledgerReads).toBeGreaterThan(readsAfterLoad));
	});

	it("reuses the draft idempotency key on retry and mints a new key only when the draft changes", async ({
		onTestFinished,
	}) => {
		const measured = vi.spyOn(PageAction.prototype, "visible");
		onTestFinished(() => {
			measured.mockRestore();
		});
		function results() {
			return measured.mock.results.flatMap((r) =>
				r.type === "return" && r.value.operation === "posting" ? [r.value] : [],
			);
		}
		const user = userEvent.setup();
		const postedKeys: string[] = [];
		let attempts = 0;
		server.use(
			http.get("/api/v1/portfolio/accounts/manual-a/ledger", () => HttpResponse.json({ data: ledger })),
			http.post("/api/v1/portfolio/accounts/manual-a/events", async ({ request }) => {
				const body = (await request.json()) as ManualEventRequest;
				const idempotencyKey = request.headers.get("Idempotency-Key") ?? "";
				postedKeys.push(idempotencyKey);
				attempts += 1;
				if (attempts === 1) {
					return HttpResponse.json({ error: "Internal Server Error", detail: "写入中途失败" }, { status: 500 });
				}
				return HttpResponse.json(
					{
						data: {
							account: ledger.account,
							event: responseEvent({
								...receiptFields(body),
								event_type: body.event_type,
								idempotency_key: idempotencyKey,
							}),
							status: "created",
						},
					},
					{ status: 201 },
				);
			}),
		);

		render(<ManualAccountWorkspace accountId="manual-a" asOf="2026-08-31" instrumentOptions={TEST_INSTRUMENTS} />, {
			wrapper: createWrapper(),
		});
		await screen.findByText("流水与数据完整性");

		await user.selectOptions(screen.getByLabelText("事件类型"), "buy");
		await pickInstrument42(user);
		await user.type(screen.getByLabelText("数量"), "100");
		await user.type(screen.getByLabelText("价格"), "10.00");
		await user.click(screen.getByRole("button", { name: "记入不可变流水" }));

		await waitFor(() => expect(screen.getByRole("status").textContent).toContain("入账结果未知"));

		// 同一草稿重试：复用同一幂等键，服务端精确重放，不重复入账（票 770）。
		await user.click(screen.getByRole("button", { name: "记入不可变流水" }));
		await waitFor(() => expect(screen.getByRole("status").textContent).toContain("事件已追加"));
		expect(postedKeys).toHaveLength(2);
		expect(new Set(postedKeys).size).toBe(1);
		const [failure, recovery] = results();
		expect(failure).toMatchObject({
			business: "unknown",
			page: "failed",
			attempts: [{ status: 500, retry: "initial" }],
		});
		expect(recovery).toMatchObject({
			actionId: failure?.actionId,
			business: "ready",
			page: "usable",
			recoveredMs: expect.any(Number),
			attempts: [{ status: 500 }, { status: 201, retry: "verify" }],
		});
		expect(JSON.stringify(recovery)).not.toContain(postedKeys[0] ?? "");

		// 修改任一字段即新草稿：换新键，避免同键不同载荷撞服务端 payload 冲突 409（票 770）。
		await user.clear(screen.getByLabelText("数量"));
		await user.type(screen.getByLabelText("数量"), "200");
		await user.click(screen.getByRole("button", { name: "记入不可变流水" }));
		await waitFor(() => expect(postedKeys).toHaveLength(3));
		expect(postedKeys[2]).not.toBe(postedKeys[1]);
		await waitFor(() => expect(results().length).toBe(3));
		expect(results()[2]?.actionId).not.toBe(recovery?.actionId);
	});

	it("shows available quantity beside sells, warns before an oversell, and still lets the ledger decide", async () => {
		const user = userEvent.setup();
		const posted: ManualEventRequest[] = [];
		server.use(
			http.get("/api/v1/portfolio/accounts/manual-a/ledger", () => HttpResponse.json({ data: ledger })),
			http.post("/api/v1/portfolio/accounts/manual-a/events", async ({ request }) => {
				const body = (await request.json()) as ManualEventRequest;
				posted.push(body);
				return HttpResponse.json(
					{ error: "Bad Request", detail: "insufficient available position for sell: 42" },
					{ status: 400 },
				);
			}),
		);

		render(<ManualAccountWorkspace accountId="manual-a" asOf="2026-08-31" instrumentOptions={TEST_INSTRUMENTS} />, {
			wrapper: createWrapper(),
		});
		await screen.findByText("流水与数据完整性");

		await user.selectOptions(screen.getByLabelText("事件类型"), "sell");
		await pickInstrument42(user);
		// 数量旁如实展示账本快照的可用数量（票 770）。
		expect(screen.getByText("当前可用 100")).toBeInTheDocument();
		await user.type(screen.getByLabelText("数量"), "100");
		expect(screen.queryByRole("alert")).not.toBeInTheDocument();

		await user.clear(screen.getByLabelText("数量"));
		await user.type(screen.getByLabelText("数量"), "150");
		const warning = screen.getByRole("alert");
		expect(warning.textContent).toContain("超过可用 100");

		// 预警不拦截提交：服务端账本重建是裁决者，拒绝原因如实上屏（票 770）。
		await user.click(screen.getByRole("button", { name: "记入不可变流水" }));
		expect(posted).toHaveLength(1);
		await waitFor(() =>
			expect(screen.getByRole("status").textContent).toContain("insufficient available position for sell: 42"),
		);
	});

	it("历史持仓不叠加次日补录的计划，改回同一账本时恢复", async () => {
		const date = "2026-08-31";
		useQueryClockStore.getState().setLiveBoundary("2026-12-26", "POST_CLOSE");
		try {
			useQueryClockStore.getState().enterHistorical(date, "PRE_OPEN");
			server.use(
				http.get("/api/v1/portfolio/accounts/manual-a/ledger", () => HttpResponse.json({ data: ledger })),
				http.get("/api/v1/portfolio/signal-plans", ({ request }) =>
					HttpResponse.json({
						data: {
							ledger_hash:
								new URL(request.url).searchParams.get("phase") === "POST_CLOSE" ? ledger.snapshot.ledger_hash : "late",
							plans: [
								{
									account_id: "manual-a",
									plan_id: "sell",
									instrument_id: 42,
									created_at: "2026-08-28T09:00:00Z",
									updated_at: "2026-08-31T02:00:00Z",
									progress: {
										planned_shares: 700,
										booked_shares: 300,
										confirmed_pending_shares: 0,
										remaining_shares: 400,
									},
								},
							],
						},
					}),
				),
			);
			render(<ManualAccountWorkspace accountId="manual-a" asOf={date} />, { wrapper: createWrapper() });
			expect(await screen.findByText(/无法核对历史计划与账本/)).toBeVisible();
			expect(screen.queryByTestId("manual-position-plan-progress-42")).toBeNull();
			act(() => useQueryClockStore.getState().enterHistorical(date, "POST_CLOSE"));
			expect(await screen.findByTestId("manual-position-plan-progress-42")).toHaveTextContent("300");
			expect(screen.queryByText(/无法核对历史计划与账本/)).toBeNull();
		} finally {
			useQueryClockStore.getState().reset();
		}
	});

	it("changes both ledger and plan phase when inspecting the same historical day", async () => {
		const phases: string[] = [];
		const planPhases: string[] = [];
		server.use(
			http.get("/api/v1/portfolio/signal-plans", ({ request }) => {
				planPhases.push(new URL(request.url).searchParams.get("phase") ?? "missing");
				return HttpResponse.json({ data: { plans: [] } });
			}),
			http.get("/api/v1/portfolio/accounts/manual-a/ledger", ({ request }) => {
				expect(new URL(request.url).searchParams.get("ledger_view")).toBe("historical");
				phases.push(new URL(request.url).searchParams.get("phase") ?? "POST_CLOSE");
				return HttpResponse.json({ data: ledger });
			}),
		);
		useQueryClockStore.getState().setLiveBoundary("2026-12-26", "POST_CLOSE");
		try {
			useQueryClockStore.getState().enterHistorical("2026-08-31", "PRE_OPEN");
			render(<ManualAccountWorkspace accountId="manual-a" asOf="2026-08-31" />, { wrapper: createWrapper() });
			expect(await screen.findByTestId("manual-composer-historical-lock")).toBeInTheDocument();
			expect(phases).toEqual(["PRE_OPEN"]);
			act(() => useQueryClockStore.getState().enterHistorical("2026-08-31", "POST_CLOSE"));
			await waitFor(() => expect(phases).toEqual(["PRE_OPEN", "POST_CLOSE"]));
			await waitFor(() => expect(planPhases).toEqual(phases));
		} finally {
			useQueryClockStore.getState().reset();
		}
	});
	it("keeps account selection but hides creation and onboarding during historical replay", async () => {
		useQueryClockStore.getState().setLiveBoundary("2026-12-26", "POST_CLOSE");
		try {
			useQueryClockStore.getState().enterHistorical("2026-08-31", "PRE_OPEN");
			render(<ManualAccountWorkspace initialOnboarding asOf="2026-08-31" />, { wrapper: createWrapper() });
			expect(screen.queryByLabelText("新建实盘账户")).toBeNull();
			expect(screen.getByText(/返回实时后可建账/)).toBeVisible();
			expect(screen.queryByTestId("toggle-day0-onboarding-wizard")).toBeNull();
			act(() => useQueryClockStore.getState().returnToLive());
			expect(screen.getByLabelText("新建实盘账户")).toBeVisible();
		} finally {
			useQueryClockStore.getState().reset();
		}
	});

	it("closes a pending reversal and hides manual writes in historical mode", async () => {
		server.use(http.get("/api/v1/portfolio/accounts/manual-a/ledger", () => HttpResponse.json({ data: ledger })));
		useQueryClockStore.getState().setLiveBoundary("2026-12-26", "POST_CLOSE");
		try {
			render(<ManualAccountWorkspace accountId="manual-a" asOf="2026-08-31" />, { wrapper: createWrapper() });
			fireEvent.click(await screen.findByRole("button", { name: "冲正 event-001" }));
			expect(screen.getByRole("button", { name: "确认追加冲正" })).toBeInTheDocument();
			act(() => useQueryClockStore.getState().enterHistorical("2026-08-31", "POST_CLOSE"));
			expect(await screen.findByTestId("manual-composer-historical-lock")).toBeInTheDocument();
			expect(screen.queryByRole("button", { name: /冲正|更正|交割单导入/ })).toBeNull();
			act(() => useQueryClockStore.getState().returnToLive());
			expect(screen.queryByRole("button", { name: "确认追加冲正" })).toBeNull();
		} finally {
			useQueryClockStore.getState().reset();
		}
	});
	it("requires a reason and appends a reversal instead of editing the original event", async () => {
		const user = userEvent.setup();
		const reverseRequest = vi.fn();
		server.use(
			http.get("/api/v1/portfolio/accounts/manual-a/ledger", () => HttpResponse.json({ data: ledger })),
			http.post("/api/v1/portfolio/accounts/manual-a/reversals", async ({ request }) => {
				const body = (await request.json()) as ReverseManualEventRequest;
				const idempotencyKey = request.headers.get("Idempotency-Key") ?? "";
				reverseRequest({ ...body, idempotency_key: idempotencyKey });
				return HttpResponse.json(
					{
						data: {
							account: ledger.account,
							event: responseEvent({
								...body,
								attachment_refs: [],
								gross_amount: "0",
								net_cash: "0",
								event_type: "reversal",
								idempotency_key: idempotencyKey,
								reverses_event_id: body.reverses_event_id,
							}),
							status: "created",
						},
					},
					{ status: 201 },
				);
			}),
		);

		render(<ManualAccountWorkspace accountId="manual-a" asOf="2026-08-31" />, { wrapper: createWrapper() });
		await screen.findByText("券商对账单期初余额");
		await user.click(screen.getByRole("button", { name: "冲正 event-001" }));
		expect(screen.getByRole("button", { name: "确认追加冲正" })).toBeDisabled();
		await user.type(screen.getByLabelText("冲正原因"), "期初金额录入错误");
		await user.click(screen.getByRole("button", { name: "确认追加冲正" }));

		await waitFor(() =>
			expect(reverseRequest).toHaveBeenCalledWith(
				expect.objectContaining({
					expected_ledger_hash: ledger.ledger_revision.ledger_hash,
					reverses_event_id: "event-001",
					note: "期初金额录入错误",
				}),
			),
		);
	});

	it("prefills a correction and posts a complete replacement event", async () => {
		const user = userEvent.setup();
		let correctionBody: unknown;
		server.use(
			http.get("/api/v1/portfolio/accounts/manual-a/ledger", () => HttpResponse.json({ data: ledger })),
			http.post("/api/v1/portfolio/accounts/manual-a/corrections", async ({ request }) => {
				const body = (await request.json()) as CorrectManualEventRequest;
				correctionBody = body;
				return HttpResponse.json(
					{
						data: {
							account: ledger.account,
							event: responseEvent({
								corrects_event_id: body.corrects_event_id,
								event_type: "correction",
								idempotency_key: request.headers.get("Idempotency-Key") ?? "",
								...receiptFields(body.replacement),
								replacement_event_type: body.replacement.event_type,
							}),
							status: "created",
						},
					},
					{ status: 201 },
				);
			}),
		);

		render(<ManualAccountWorkspace accountId="manual-a" asOf="2026-08-31" />, { wrapper: createWrapper() });
		await screen.findByText("券商对账单期初余额");
		await user.click(screen.getByRole("button", { name: "更正 event-001" }));
		expect(screen.getByText("更正 event-001")).toBeInTheDocument();
		await user.clear(screen.getByLabelText("总额"));
		await user.type(screen.getByLabelText("总额"), "120000");
		await user.click(screen.getByRole("button", { name: "追加更正事件" }));

		await waitFor(() =>
			expect(correctionBody).toMatchObject({
				corrects_event_id: "event-001",
				replacement: { event_type: "opening_cash", gross_amount: "120000", trade_date: "2026-08-01" },
			}),
		);
	});

	it("creates the account with a system-generated identity and records opening cash", async () => {
		const user = userEvent.setup();
		const selected = vi.fn();
		const createdBodies: unknown[] = [];
		server.use(
			http.get("/api/v1/portfolio/accounts", () =>
				HttpResponse.json({
					data: {
						accounts: [
							{
								account_id: "manual-existing",
								account_kind: "manual",
								account_name: "存量实际账户",
								currency: "CNY",
								opened_at: "2026-01-05T00:00:00+08:00",
							},
						],
					},
				}),
			),
			http.post("/api/v1/portfolio/accounts", async ({ request }) => {
				const body = (await request.json()) as { account_id: string };
				createdBodies.push(body);
				return HttpResponse.json(
					{ data: { account: receiptAccount(body.account_id), event: null, status: "created" } },
					{ status: 201 },
				);
			}),
			http.post(/\/api\/v1\/portfolio\/accounts\/[^/]+\/events$/, async ({ request }) => {
				const body = (await request.json()) as ManualEventRequest;
				const idempotencyKey = request.headers.get("Idempotency-Key") ?? "";
				createdBodies.push({ ...body, idempotency_key: idempotencyKey });
				const postedAccount = accountIdFromUrl(request.url);
				return HttpResponse.json(
					{
						data: {
							account: receiptAccount(postedAccount),
							event: responseEvent({
								account_id: postedAccount,
								...receiptFields(body),
								event_type: body.event_type,
								idempotency_key: idempotencyKey,
							}),
							status: "created",
						},
					},
					{ status: 201 },
				);
			}),
		);

		render(<ManualAccountWorkspace asOf="2026-08-31" onAccountSelected={selected} />, { wrapper: createWrapper() });
		// 正常路径既不让人手填内部 ID，也不把系统生成的 UUID 摆到表单上（票 769）。
		expect(screen.queryByLabelText("账户 ID")).not.toBeInTheDocument();
		expect(screen.queryByLabelText("系统身份（自动生成，无需填写）")).not.toBeInTheDocument();

		await user.type(screen.getByLabelText("账户名称"), "我的实盘记录");
		await user.clear(screen.getByLabelText("开户日期"));
		await user.type(screen.getByLabelText("开户日期"), "2026-08-01");
		await user.type(screen.getByLabelText("期初现金"), "100000");
		await user.click(screen.getByRole("button", { name: "创建 MANUAL 账户并入账" }));

		const generatedId = await waitFor(() => {
			expect(createdBodies).toHaveLength(2);
			return (createdBodies[0] as { account_id: string }).account_id;
		});
		expect(generatedId).toMatch(/^manual-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/u);
		expect(createdBodies[1]).toMatchObject({
			event_type: "opening_cash",
			gross_amount: "100000",
			idempotency_key: `${generatedId}:opening-cash:v1`,
		});
		await waitFor(() => expect(selected).toHaveBeenCalledWith(generatedId));
	});

	it("reuses the same identity and idempotency key when the opening write fails mid-way", async () => {
		const user = userEvent.setup();
		const selected = vi.fn();
		const accountPosts: string[] = [];
		const eventKeys: string[] = [];
		let openingAttempts = 0;
		server.use(
			http.get("/api/v1/portfolio/accounts", () => HttpResponse.json({ data: { accounts: [] } })),
			http.post("/api/v1/portfolio/accounts", async ({ request }) => {
				const body = (await request.json()) as { account_id: string };
				accountPosts.push(body.account_id);
				return HttpResponse.json(
					{
						data: {
							account: receiptAccount(body.account_id),
							event: null,
							status: accountPosts.length > 1 ? "replayed" : "created",
						},
					},
					{ status: 201 },
				);
			}),
			http.post(/\/api\/v1\/portfolio\/accounts\/[^/]+\/events$/, async ({ request }) => {
				const body = (await request.json()) as ManualEventRequest;
				const idempotencyKey = request.headers.get("Idempotency-Key") ?? "";
				eventKeys.push(idempotencyKey);
				openingAttempts += 1;
				if (openingAttempts === 1) {
					return HttpResponse.json({ error: "Internal Server Error", detail: "写入中途失败" }, { status: 500 });
				}
				const postedAccount = accountIdFromUrl(request.url);
				return HttpResponse.json(
					{
						data: {
							account: receiptAccount(postedAccount),
							event: responseEvent({
								account_id: postedAccount,
								...receiptFields(body),
								event_type: "opening_cash",
								idempotency_key: idempotencyKey,
							}),
							status: "created",
						},
					},
					{ status: 201 },
				);
			}),
		);

		render(<ManualAccountWorkspace asOf="2026-08-31" onAccountSelected={selected} />, { wrapper: createWrapper() });
		await user.type(screen.getByLabelText("账户名称"), "中途失败验收");
		await user.type(screen.getByLabelText("期初现金"), "100000");
		await user.click(screen.getByRole("button", { name: "创建 MANUAL 账户并入账" }));

		await waitFor(() => expect(screen.getByRole("status").textContent).toContain("写入中途失败"));

		// 同一表单重试：复用同一系统身份与幂等键，服务端精确重放，不重复建账。
		await user.click(screen.getByRole("button", { name: "创建 MANUAL 账户并入账" }));
		await waitFor(() => expect(selected).toHaveBeenCalledTimes(1));

		expect(accountPosts).toHaveLength(2);
		expect(new Set(accountPosts).size).toBe(1);
		expect(accountPosts[0]).toMatch(/^manual-/u);
		expect(eventKeys).toHaveLength(2);
		expect(new Set(eventKeys).size).toBe(1);
	});

	it("locks identity fields once the account has committed so an edited retry cannot diverge the identity", async () => {
		const user = userEvent.setup();
		let eventAttempts = 0;
		server.use(
			http.get("/api/v1/portfolio/accounts", () => HttpResponse.json({ data: { accounts: [] } })),
			http.post("/api/v1/portfolio/accounts", async ({ request }) => {
				const body = (await request.json()) as { account_id: string };
				return HttpResponse.json(
					{ data: { account: receiptAccount(body.account_id), event: null, status: "created" } },
					{ status: 201 },
				);
			}),
			http.post(/\/api\/v1\/portfolio\/accounts\/[^/]+\/events$/, async ({ request }) => {
				eventAttempts += 1;
				if (eventAttempts === 1) {
					return HttpResponse.json({ error: "Internal Server Error", detail: "写入中途失败" }, { status: 500 });
				}
				const postedAccount = accountIdFromUrl(request.url);
				const body = (await request.json()) as ManualEventRequest;
				const idempotencyKey = request.headers.get("Idempotency-Key") ?? "";
				return HttpResponse.json(
					{
						data: {
							account: receiptAccount(postedAccount),
							event: responseEvent({
								account_id: postedAccount,
								...receiptFields(body),
								event_type: body.event_type,
								idempotency_key: idempotencyKey,
							}),
							status: "created",
						},
					},
					{ status: 201 },
				);
			}),
		);

		render(<ManualAccountWorkspace asOf="2026-08-31" />, { wrapper: createWrapper() });
		await user.type(screen.getByLabelText("账户名称"), "身份锁定验收");
		await user.type(screen.getByLabelText("期初现金"), "100000");
		await user.click(screen.getByRole("button", { name: "创建 MANUAL 账户并入账" }));
		await waitFor(() => expect(screen.getByRole("status").textContent).toContain("写入中途失败"));

		// 账户身份已在服务端落账：名称/开户日期锁定，改名重试不可能撞不可变身份 409。
		expect(screen.getByLabelText("账户名称")).toBeDisabled();
		expect(screen.getByLabelText("开户日期")).toBeDisabled();
	});

	it("does not claim an opening-cash write when the opening cash is empty", async () => {
		const user = userEvent.setup();
		const eventPosts: unknown[] = [];
		server.use(
			http.get("/api/v1/portfolio/accounts", () => HttpResponse.json({ data: { accounts: [] } })),
			http.post("/api/v1/portfolio/accounts", async ({ request }) => {
				const body = (await request.json()) as { account_id: string };
				return HttpResponse.json(
					{ data: { account: receiptAccount(body.account_id), event: null, status: "created" } },
					{ status: 201 },
				);
			}),
			http.post(/\/api\/v1\/portfolio\/accounts\/[^/]+\/events$/, async ({ request }) => {
				eventPosts.push(await request.json());
				return HttpResponse.json({ error: "unexpected" }, { status: 500 });
			}),
		);

		render(<ManualAccountWorkspace asOf="2026-08-31" />, { wrapper: createWrapper() });
		await user.type(screen.getByLabelText("账户名称"), "零期初验收");
		await user.click(screen.getByRole("button", { name: "创建 MANUAL 账户并入账" }));

		await waitFor(() => expect(screen.getByRole("status").textContent).toBe("账户已创建"));
		expect(eventPosts).toHaveLength(0);
	});

	it("refetches the selector list after create so switching back finds the new account without a reload", async () => {
		const user = userEvent.setup();
		const selected = vi.fn();
		const createdNames: string[] = [];
		server.use(
			http.get("/api/v1/portfolio/accounts", () =>
				HttpResponse.json({
					data: {
						accounts: createdNames.map((name, index) => ({
							account_id: `manual-created-${index}`,
							account_kind: "manual",
							account_name: name,
							currency: "CNY",
							opened_at: "2026-08-01T00:00:00+08:00",
						})),
					},
				}),
			),
			http.post("/api/v1/portfolio/accounts", async ({ request }) => {
				const body = (await request.json()) as { account_id: string; name: string };
				createdNames.push(body.name);
				return HttpResponse.json(
					{ data: { account: receiptAccount(body.account_id), event: null, status: "created" } },
					{ status: 201 },
				);
			}),
		);

		const wrapper = createWrapper();
		const { rerender } = render(<ManualAccountWorkspace asOf="2026-08-31" onAccountSelected={selected} />, {
			wrapper,
		});
		await user.type(screen.getByLabelText("账户名称"), "切换找回验收");
		await user.click(screen.getByRole("button", { name: "创建 MANUAL 账户并入账" }));
		await waitFor(() => expect(selected).toHaveBeenCalledTimes(1));

		// 模拟「切换账户」回到选择器：不整页刷新，新账户必须立即可见。
		rerender(<ManualAccountWorkspace asOf="2026-08-31" onAccountSelected={selected} />);
		expect(await screen.findByText("切换找回验收")).toBeInTheDocument();
	});

	it("lists existing accounts in the entry selector and opens the chosen one", async () => {
		const user = userEvent.setup();
		const selected = vi.fn();
		server.use(
			http.get("/api/v1/portfolio/accounts", () =>
				HttpResponse.json({
					data: {
						accounts: [
							{
								account_id: "manual-stock",
								account_kind: "manual",
								account_name: "存量实际账户",
								currency: "CNY",
								opened_at: "2026-01-05T00:00:00+08:00",
							},
							{
								account_id: "manual-etf",
								account_kind: "manual",
								account_name: "ETF 实际账户",
								currency: "CNY",
								opened_at: "2026-02-01T00:00:00+08:00",
							},
						],
					},
				}),
			),
		);

		render(<ManualAccountWorkspace asOf="2026-08-31" onAccountSelected={selected} />, { wrapper: createWrapper() });

		expect(await screen.findByText("存量实际账户")).toBeInTheDocument();
		expect(screen.getByText("ETF 实际账户")).toBeInTheDocument();
		expect(screen.getByText(/manual-stock · 开户 2026-01-05 · CNY/u)).toBeInTheDocument();
		expect(screen.queryByText(/还没有 MANUAL 账户/u)).not.toBeInTheDocument();
		await user.click(screen.getByRole("button", { name: "打开 存量实际账户" }));
		expect(selected).toHaveBeenCalledWith("manual-stock");
	});

	it("shows an honest empty state and a recoverable error state in the selector", async () => {
		const user = userEvent.setup();
		server.use(
			http.get("/api/v1/portfolio/accounts", () =>
				HttpResponse.json({ error: "Internal Server Error", detail: "列表暂不可用" }, { status: 500 }),
			),
		);

		render(<ManualAccountWorkspace asOf="2026-08-31" />, { wrapper: createWrapper() });
		const alert = await screen.findByRole("alert");
		expect(alert.textContent).toContain("实盘目录暂不可用");
		expect(alert.textContent).not.toContain("列表暂不可用");
		expect(screen.getByRole("button", { name: "复制读取账户诊断" })).toBeInTheDocument();
		expect(screen.getByRole("button", { name: "重试读取实盘目录" })).toBeInTheDocument();

		server.use(http.get("/api/v1/portfolio/accounts", () => HttpResponse.json({ data: { accounts: [] } })));
		await user.click(screen.getByRole("button", { name: "重试读取实盘目录" }));
		expect(await screen.findByText("还没有 MANUAL 账户；可在下方创建第一个。")).toBeInTheDocument();
	});

	it("offers returning to the selector when the selected ledger fails to load", async () => {
		const user = userEvent.setup();
		const switchAccount = vi.fn();
		server.use(
			http.get("/api/v1/portfolio/accounts/manual-a/ledger", () =>
				HttpResponse.json({ error: "Not Found", detail: "account not found: manual-a" }, { status: 404 }),
			),
		);

		render(<ManualAccountWorkspace accountId="manual-a" asOf="2026-08-31" onSwitchAccount={switchAccount} />, {
			wrapper: createWrapper(),
		});

		const alert = await screen.findByRole("alert");
		expect(alert.textContent).toContain("MANUAL 账本加载失败");
		await user.click(screen.getByRole("button", { name: "返回选择账户" }));
		expect(switchAccount).toHaveBeenCalledTimes(1);
	});

	// 票 773：冲正幂等键绑定草稿（对话框+原因），不再按尝试现铸。
	it("binds the reversal idempotency key to the dialog draft: same retry replays, reason edits remint", async () => {
		const user = userEvent.setup();
		const postedKeys: string[] = [];
		let attempts = 0;
		server.use(
			http.get("/api/v1/portfolio/accounts/manual-a/ledger", () => HttpResponse.json({ data: ledger })),
			http.post("/api/v1/portfolio/accounts/manual-a/reversals", async ({ request }) => {
				const body = (await request.json()) as ReverseManualEventRequest;
				const idempotencyKey = request.headers.get("Idempotency-Key") ?? "";
				postedKeys.push(idempotencyKey);
				attempts += 1;
				if (attempts === 1) {
					return HttpResponse.json({ error: "Internal Server Error", detail: "写入中途失败" }, { status: 500 });
				}
				return HttpResponse.json(
					{
						data: {
							account: ledger.account,
							event: responseEvent({
								...body,
								attachment_refs: [],
								gross_amount: "0",
								net_cash: attempts === 2 ? "100000" : "0",
								event_type: "reversal",
								idempotency_key: idempotencyKey,
								reverses_event_id: body.reverses_event_id,
							}),
							status: "created",
						},
					},
					{ status: 201 },
				);
			}),
		);

		render(<ManualAccountWorkspace accountId="manual-a" asOf="2026-08-31" />, { wrapper: createWrapper() });
		await screen.findByText("券商对账单期初余额");
		await user.click(screen.getByRole("button", { name: "冲正 event-001" }));
		await user.type(screen.getByLabelText("冲正原因"), "金额记错");
		await user.click(screen.getByRole("button", { name: "确认追加冲正" }));
		await waitFor(() => expect(screen.getByRole("status").textContent).toContain("入账结果未知"));

		// 同一对话框不改原因重试：同键=服务端精确重放，不重复冲正（票 773）。
		await user.click(screen.getByRole("button", { name: "确认追加冲正" }));
		await waitFor(() => expect(screen.getByRole("status").textContent).toContain("冲正回执与原请求不符"));
		expect(screen.getByLabelText("冲正原因")).toHaveValue("金额记错");
		await user.click(screen.getByRole("button", { name: "确认追加冲正" }));
		await waitFor(() => expect(screen.getByRole("status").textContent).toContain("冲正事件已追加"));
		expect(postedKeys).toHaveLength(3);
		expect(new Set(postedKeys).size).toBe(1);

		// 新对话框=新草稿=新键（原因属于载荷，改原因亦换新键）。
		await user.click(screen.getByRole("button", { name: "冲正 event-001" }));
		await user.type(screen.getByLabelText("冲正原因"), "另一次冲正");
		await user.click(screen.getByRole("button", { name: "确认追加冲正" }));
		await waitFor(() => expect(postedKeys).toHaveLength(4));
		expect(postedKeys[3]).not.toBe(postedKeys[2]);
	});

	// 票 773：更正幂等键仍绑定草稿（对话框以目标事件重挂载），失败重试同键、重开换键。
	it("keeps the correction idempotency key draft-bound across the remounted correction composer", async () => {
		const user = userEvent.setup();
		const postedKeys: string[] = [];
		let attempts = 0;
		server.use(
			http.get("/api/v1/portfolio/accounts/manual-a/ledger", () => HttpResponse.json({ data: ledger })),
			http.post("/api/v1/portfolio/accounts/manual-a/corrections", async ({ request }) => {
				const body = (await request.json()) as CorrectManualEventRequest;
				const idempotencyKey = request.headers.get("Idempotency-Key") ?? "";
				postedKeys.push(idempotencyKey);
				attempts += 1;
				if (attempts === 1) {
					return HttpResponse.json({ error: "Internal Server Error", detail: "写入中途失败" }, { status: 500 });
				}
				return HttpResponse.json(
					{
						data: {
							account: ledger.account,
							event: responseEvent({
								corrects_event_id: "event-001",
								event_type: "correction",
								idempotency_key: idempotencyKey,
								...receiptFields(body.replacement),
								replacement_event_type: body.replacement.event_type,
							}),
							status: "created",
						},
					},
					{ status: 201 },
				);
			}),
		);

		render(<ManualAccountWorkspace accountId="manual-a" asOf="2026-08-31" />, { wrapper: createWrapper() });
		await screen.findByText("券商对账单期初余额");
		await user.click(screen.getByRole("button", { name: "更正 event-001" }));
		await user.clear(screen.getByLabelText("总额"));
		await user.type(screen.getByLabelText("总额"), "120000");
		await user.click(screen.getByRole("button", { name: "追加更正事件" }));
		await waitFor(() => expect(screen.getByRole("status").textContent).toContain("入账结果未知"));

		// 同一草稿重试：同键（票 770 语义在更正路径保持，票 773 复核）。
		await user.click(screen.getByRole("button", { name: "追加更正事件" }));
		await waitFor(() => expect(screen.getByRole("status").textContent).toContain("更正事件已追加"));
		expect(postedKeys).toHaveLength(2);
		expect(new Set(postedKeys).size).toBe(1);

		// 重开更正=新对话框（composer 以目标重挂载）=新键。
		await user.click(screen.getByRole("button", { name: "更正 event-001" }));
		await user.click(screen.getByRole("button", { name: "追加更正事件" }));
		await waitFor(() => expect(postedKeys).toHaveLength(3));
		expect(postedKeys[2]).not.toBe(postedKeys[1]);
	});

	// 票 773：更正提交前的载荷对比——原事件载荷 vs 替换草稿的逐字段差值，不宣称余额影响。
	it("previews correction payload deltas before submit", async () => {
		const user = userEvent.setup();
		server.use(
			http.get("/api/v1/portfolio/accounts/manual-a/ledger", () => HttpResponse.json({ data: ledger })),
			http.post("/api/v1/portfolio/accounts/manual-a/corrections", async ({ request }) => {
				const body = (await request.json()) as CorrectManualEventRequest;
				return HttpResponse.json(
					{
						data: {
							account: ledger.account,
							event: responseEvent({
								corrects_event_id: "event-001",
								event_type: "correction",
								idempotency_key: request.headers.get("Idempotency-Key") ?? "",
								...receiptFields(body.replacement),
								replacement_event_type: body.replacement.event_type,
							}),
							status: "created",
						},
					},
					{ status: 201 },
				);
			}),
		);

		render(<ManualAccountWorkspace accountId="manual-a" asOf="2026-08-31" />, { wrapper: createWrapper() });
		await screen.findByText("券商对账单期初余额");
		await user.click(screen.getByRole("button", { name: "更正 event-001" }));
		expect(screen.getByText("更正载荷对比（字段差值，非余额影响）")).toBeInTheDocument();
		// 未修改草稿：差值为零不显示差值后缀。
		expect(screen.getByText("100,000.00 → 100,000.00")).toBeInTheDocument();

		await user.clear(screen.getByLabelText("总额"));
		await user.type(screen.getByLabelText("总额"), "120000");
		expect(screen.getByText("100,000.00 → 120,000.00（+20,000.00）")).toBeInTheDocument();
		expect(
			screen.getByText("只呈现原事件载荷与替换草稿的字段差值；更正后的余额、成本与收益以提交后服务端账本重建为准。"),
		).toBeInTheDocument();
	});

	// 票 773：更正成功后的解释条——对比提交前与刷新后两次服务端读数。
	it("explains the rebuilt ledger after a correction with bucket deltas", async () => {
		const user = userEvent.setup();
		let committed = false;
		const correctedLedger: Ledger = {
			...ledger,
			events: [
				...ledger.events,
				responseEvent({
					corrects_event_id: "event-001",
					event_id: "event-correction-001",
					event_type: "correction",
					gross_amount: "120000.00",
					idempotency_key: "manual-correction:key",
					net_cash: "120000.00",
					note: "",
					replacement_event_type: "opening_cash",
				}),
			],
			ledger_revision: { event_count: 4, ledger_hash: "account-ledger:sha256:ledger-002" },
			cash_flow: {
				...ledger.cash_flow,
				opening_cash: "120000.00",
				derived_cash_total: "100885.00",
				snapshot_cash_total: "100885.00",
			},
			snapshot: {
				...ledger.snapshot,
				cash: { ...ledger.snapshot.cash, available: "100885.00", settled: "100885.00", total: "100885.00" },
				event_count: 4,
				ledger_hash: "account-ledger:sha256:ledger-002",
			},
		};
		server.use(
			http.get("/api/v1/portfolio/accounts/manual-a/ledger", () =>
				HttpResponse.json({ data: committed ? correctedLedger : ledger }),
			),
			http.post("/api/v1/portfolio/accounts/manual-a/corrections", async ({ request }) => {
				const body = (await request.json()) as CorrectManualEventRequest;
				committed = true;
				return HttpResponse.json(
					{
						data: {
							account: ledger.account,
							event: responseEvent({
								corrects_event_id: "event-001",
								event_type: "correction",
								idempotency_key: request.headers.get("Idempotency-Key") ?? "",
								...receiptFields(body.replacement),
								replacement_event_type: body.replacement.event_type,
							}),
							status: "created",
						},
					},
					{ status: 201 },
				);
			}),
		);

		render(<ManualAccountWorkspace accountId="manual-a" asOf="2026-08-31" />, { wrapper: createWrapper() });
		await screen.findByText("券商对账单期初余额");
		await user.click(screen.getByRole("button", { name: "更正 event-001" }));
		await user.clear(screen.getByLabelText("总额"));
		await user.type(screen.getByLabelText("总额"), "120000");
		await user.click(screen.getByRole("button", { name: "追加更正事件" }));

		await waitFor(() => expect(screen.getByRole("status").textContent).toContain("更正事件已追加"));
		const strip = screen.getByRole("region", { name: "本次更正影响" });
		expect(strip.querySelector("details")).not.toHaveAttribute("open");
		expect(strip.querySelector("details")).toHaveTextContent("event-001");
		expect(strip.querySelector("details")).not.toHaveTextContent("账面现金");
		await user.click(within(strip).getByText(/项差异与审计编号/));
		expect(strip.querySelector("details")).toHaveAttribute("open");
		expect(strip.textContent).toContain("event-001");
		expect(strip.textContent).toContain("账本事件 3 → 4");
		expect(strip.textContent).toContain("期初现金 100,000.00 → 120,000.00（+20,000.00）");
		expect(strip.textContent).toContain("账面现金 80,885.00 → 100,885.00");
		// 追溯链可见：更正事件指向原事件，原事件标注已更正。
		expect(screen.getByText("更正自 event-001")).toBeInTheDocument();
		expect(screen.getByText("已更正：按更正事件重建，原文保留可审计")).toBeInTheDocument();
	});

	// 票 773：冲正成功后的解释条——目标、修订前进、分解桶移除与账面现金回落。
	it("explains the rebuilt ledger after a reversal with bucket deltas", async () => {
		const user = userEvent.setup();
		let committed = false;
		const reversedLedger: Ledger = {
			...ledger,
			events: [
				...ledger.events,
				responseEvent({
					event_id: "event-reversal-001",
					event_type: "reversal",
					idempotency_key: "manual-reversal:key",
					net_cash: "0.00",
					note: "期初金额录入错误",
					reverses_event_id: "event-001",
				}),
			],
			ledger_revision: { event_count: 4, ledger_hash: "account-ledger:sha256:ledger-003" },
			cash_flow: {
				...ledger.cash_flow,
				opening_cash: "0.00",
				derived_cash_total: "-19115.00",
				snapshot_cash_total: "-19115.00",
			},
			snapshot: {
				...ledger.snapshot,
				cash: { ...ledger.snapshot.cash, available: "-19115.00", settled: "-19115.00", total: "-19115.00" },
				event_count: 4,
				ledger_hash: "account-ledger:sha256:ledger-003",
			},
		};
		server.use(
			http.get("/api/v1/portfolio/accounts/manual-a/ledger", () =>
				HttpResponse.json({ data: committed ? reversedLedger : ledger }),
			),
			http.post("/api/v1/portfolio/accounts/manual-a/reversals", async ({ request }) => {
				const body = (await request.json()) as ReverseManualEventRequest;
				committed = true;
				return HttpResponse.json(
					{
						data: {
							account: ledger.account,
							event: responseEvent({
								...body,
								attachment_refs: [],
								gross_amount: "0",
								net_cash: "0",
								event_type: "reversal",
								idempotency_key: request.headers.get("Idempotency-Key") ?? "",
								reverses_event_id: body.reverses_event_id,
							}),
							status: "created",
						},
					},
					{ status: 201 },
				);
			}),
		);

		render(<ManualAccountWorkspace accountId="manual-a" asOf="2026-08-31" />, { wrapper: createWrapper() });
		await screen.findByText("券商对账单期初余额");
		await user.click(screen.getByRole("button", { name: "冲正 event-001" }));
		await user.type(screen.getByLabelText("冲正原因"), "期初金额录入错误");
		await user.click(screen.getByRole("button", { name: "确认追加冲正" }));

		await waitFor(() => expect(screen.getByRole("status").textContent).toContain("冲正事件已追加"));
		const strip = screen.getByRole("region", { name: "本次冲正影响" });
		expect(strip.querySelector("details")).not.toHaveAttribute("open");
		expect(strip.querySelector("details")).toHaveTextContent("event-001");
		expect(strip.querySelector("details")).not.toHaveTextContent("账面现金");
		await user.click(within(strip).getByText(/项差异与审计编号/));
		expect(strip.querySelector("details")).toHaveAttribute("open");
		expect(strip.textContent).toContain("event-001");
		expect(strip.textContent).toContain("账本事件 3 → 4");
		expect(strip.textContent).toContain("期初现金 100,000.00 → 0.00（-100,000.00）");
		expect(strip.textContent).toContain("账面现金 80,885.00 → -19,115.00");
		// 追溯链可见：冲正事件指向原事件，原事件标注已冲正。
		expect(screen.getByText("冲正 event-001")).toBeInTheDocument();
		expect(screen.getByText("已冲正：不再参与重建，原文保留可审计")).toBeInTheDocument();
	});

	// 票 local-004：已更正未冲正的原事件开放「冲正」入口（服务端 kill chain），不再提供「更正」入口。
	it("offers a reverse-only entry for a corrected original", async () => {
		server.use(
			http.get("/api/v1/portfolio/accounts/manual-a/ledger", () => HttpResponse.json({ data: correctedLedger })),
		);

		render(<ManualAccountWorkspace accountId="manual-a" asOf="2026-08-31" />, { wrapper: createWrapper() });
		await screen.findByText("更正自 event-001");

		expect(screen.getByRole("button", { name: "冲正 event-001" })).toBeInTheDocument();
		expect(screen.queryByRole("button", { name: "更正 event-001" })).not.toBeInTheDocument();
		// 更正事件本身是控制事件：无任何控制入口。
		expect(screen.queryByRole("button", { name: "更正 event-correction-001" })).not.toBeInTheDocument();
		expect(screen.queryByRole("button", { name: "冲正 event-correction-001" })).not.toBeInTheDocument();
		// 状态标注提及可再冲正（不新增区块，一句话）。
		expect(screen.getByText("已更正：按更正事件重建，原文保留可审计")).toBeInTheDocument();
		expect(screen.getByText("可再冲正：冲正原事件将一并废止其更正，用于撤销错误更正")).toBeInTheDocument();
	});

	// 票 local-004 回归：已冲正的原事件（含更正后再冲正的 kill chain 终态）无任何控制入口。
	it("keeps a reversed original free of control entries even after a prior correction", async () => {
		server.use(
			http.get("/api/v1/portfolio/accounts/manual-a/ledger", () =>
				HttpResponse.json({ data: correctedThenReversedLedger }),
			),
		);

		render(<ManualAccountWorkspace accountId="manual-a" asOf="2026-08-31" />, { wrapper: createWrapper() });
		await screen.findByText("更正自 event-001");

		expect(screen.queryByRole("button", { name: "冲正 event-001" })).not.toBeInTheDocument();
		expect(screen.queryByRole("button", { name: "更正 event-001" })).not.toBeInTheDocument();
		// 已冲正标注优先于已更正：整条链死亡，原文保留可审计。
		expect(screen.getByText("已冲正：不再参与重建，原文保留可审计")).toBeInTheDocument();
		expect(screen.queryByText(/可再冲正/u)).not.toBeInTheDocument();
	});

	// 票 local-004：再冲正确认条守卫——更正链可视 +「本次影响」预览 + 理由必填回归。
	it("previews the correction chain and impact before re-reversing a corrected original", async () => {
		const user = userEvent.setup();
		server.use(
			http.get("/api/v1/portfolio/accounts/manual-a/ledger", () => HttpResponse.json({ data: correctedLedger })),
		);

		render(<ManualAccountWorkspace accountId="manual-a" asOf="2026-08-31" />, { wrapper: createWrapper() });
		await screen.findByText("更正自 event-001");
		await user.click(screen.getByRole("button", { name: "冲正 event-001" }));

		expect(screen.getByText("将一并废止的更正：更正 event-correction-001")).toBeInTheDocument();
		expect(screen.getByText("本次影响：冲正将使原事件与其更正一并退出重建，原文保留可审计。")).toBeInTheDocument();
		// 既有语义回归：理由为空时确认按钮禁用。
		expect(screen.getByRole("button", { name: "确认追加冲正" })).toBeDisabled();
	});

	// 票 local-004：提交再冲正走既有 reversal 端点与草稿幂等键，不新增第二条提交路径。
	it("submits the re-reversal through the same reversal endpoint with a draft-bound key", async () => {
		const user = userEvent.setup();
		const reverseRequest = vi.fn();
		server.use(
			previewFor(correctedLedger),
			http.get("/api/v1/portfolio/accounts/manual-a/ledger", () => HttpResponse.json({ data: correctedLedger })),
			http.post("/api/v1/portfolio/accounts/manual-a/reversals", async ({ request }) => {
				const body = (await request.json()) as ReverseManualEventRequest;
				const idempotencyKey = request.headers.get("Idempotency-Key") ?? "";
				reverseRequest({ ...body, idempotency_key: idempotencyKey });
				return HttpResponse.json(
					{
						data: {
							account: ledger.account,
							event: responseEvent({
								...body,
								attachment_refs: [],
								gross_amount: "0",
								net_cash: "0",
								event_type: "reversal",
								idempotency_key: idempotencyKey,
								reverses_event_id: body.reverses_event_id,
							}),
							status: "created",
						},
					},
					{ status: 201 },
				);
			}),
		);

		render(<ManualAccountWorkspace accountId="manual-a" asOf="2026-08-31" />, { wrapper: createWrapper() });
		await screen.findByText("更正自 event-001");
		await user.click(screen.getByRole("button", { name: "冲正 event-001" }));
		await user.type(screen.getByLabelText("冲正原因"), "撤销错误更正");
		await user.click(screen.getByRole("button", { name: "确认追加冲正" }));

		await waitFor(() =>
			expect(reverseRequest).toHaveBeenCalledWith(
				expect.objectContaining({
					idempotency_key: expect.stringMatching(
						/^manual-reversal:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/u,
					),
					note: "撤销错误更正",
					reverses_event_id: "event-001",
				}),
			),
		);
		await waitFor(() => expect(screen.getByRole("status").textContent).toContain("冲正事件已追加"));
	});

	// 票 local-004 审查轴回归：更正事件自身被直接冲正（仅 API 可达）后，
	// 原事件按原始载荷复活——不得残留「已更正/可再冲正」标注与死更正链守卫，
	// 且复活的原事件恢复完整更正+冲正入口（与服务端重放语义一致）。
	it("treats a correction's own reversal as killing the correction, not the original", async () => {
		const user = userEvent.setup();
		server.use(
			http.get("/api/v1/portfolio/accounts/manual-a/ledger", () =>
				HttpResponse.json({ data: correctionReversedLedger }),
			),
		);

		render(<ManualAccountWorkspace accountId="manual-a" asOf="2026-08-31" />, { wrapper: createWrapper() });
		await screen.findByText("更正自 event-001");

		expect(screen.queryByText("已更正：按更正事件重建，原文保留可审计")).not.toBeInTheDocument();
		expect(screen.queryByText(/可再冲正/u)).not.toBeInTheDocument();
		expect(screen.getByRole("button", { name: "更正 event-001" })).toBeInTheDocument();
		await user.click(screen.getByRole("button", { name: "冲正 event-001" }));
		expect(screen.queryByText(/将一并废止的更正/u)).not.toBeInTheDocument();
		expect(screen.queryByText(/本次影响：冲正将使原事件与其更正一并退出重建/u)).not.toBeInTheDocument();
		expect(screen.getByText("冲正 event-001")).toBeInTheDocument();
	});

	it("supports 1R fields, preset/custom PA tags, attachment upload, and reversals:preview before/after diff", async () => {
		const user = userEvent.setup();
		let postedEvent: ManualEventRequest | undefined;
		server.use(
			http.get("/api/v1/portfolio/accounts/manual-a/ledger", () => HttpResponse.json({ data: ledger })),
			http.post("/api/v1/portfolio/accounts/manual-a/events", async ({ request }) => {
				postedEvent = (await request.json()) as ManualEventRequest;
				return HttpResponse.json(
					{
						data: {
							account: ledger.account,
							event: responseEvent({
								...receiptFields(postedEvent),
								event_type: postedEvent.event_type,
								idempotency_key: request.headers.get("Idempotency-Key") ?? "",
							}),
							status: "created",
						},
					},
					{ status: 201 },
				);
			}),
		);

		render(<ManualAccountWorkspace accountId="manual-a" asOf="2026-08-31" instrumentOptions={TEST_INSTRUMENTS} />, {
			wrapper: createWrapper(),
		});
		await screen.findByText("流水与数据完整性");

		await user.selectOptions(screen.getByLabelText("事件类型"), "buy");
		await pickInstrument42(user);
		await user.type(screen.getByLabelText("数量"), "100");
		await user.type(screen.getByLabelText("价格"), "20");
		await user.click(screen.getByTestId("manual-composer-advanced-toggle"));
		await user.type(screen.getByLabelText("计划入场价（1R）"), "20");
		await user.type(screen.getByLabelText("结构止损价（1R）"), "18");
		await user.type(screen.getByLabelText("计划目标价（1R）"), "26");

		// Toggle preset tag & add custom tag
		await user.click(screen.getByRole("button", { name: /ICT_FVG/ }));
		await user.type(screen.getByLabelText("新增自定义标签"), "二次回踩");
		await user.click(screen.getByRole("button", { name: "+ 标签" }));

		// Upload local snapshot attachment & verify invalid extension rejection + removal
		const userNoAccept = userEvent.setup({ applyAccept: false });
		const badFile = new File(["x"], "bad.exe", { type: "application/octet-stream" });
		await userNoAccept.upload(screen.getByLabelText("上传本地盘面快照"), badFile);
		expect(await screen.findByRole("alert")).toHaveTextContent("仅支持");

		const file = new File([new Uint8Array([1, 2, 3, 4])], "setup.png", { type: "image/png" });
		await user.upload(screen.getByLabelText("上传本地盘面快照"), file);
		await screen.findByText("manual-att/20261015-abc123.png");

		await user.click(screen.getByRole("button", { name: "记入不可变流水" }));
		await waitFor(() =>
			expect(postedEvent).toMatchObject({
				instrument_id: 42,
				planned_entry: 20,
				planned_stop: 18,
				planned_target: 26,
				risk_1r: 200,
				tags: expect.arrayContaining(["ICT_FVG", "二次回踩"]),
				attachment_refs: ["manual-att/20261015-abc123.png"],
			}),
		);

		// Remove attachment & toggle off tag chip
		await user.click(screen.getByRole("button", { name: "移除附件 manual-att/20261015-abc123.png" }));
		expect(screen.queryByText("manual-att/20261015-abc123.png")).not.toBeInTheDocument();
		await user.click(screen.getByRole("button", { name: /ICT_FVG/ }));

		// Open reversal confirmation panel and verify reversals:preview before/after diff renders
		await user.click(screen.getByRole("button", { name: "冲正 event-001" }));
		await screen.findByTestId("manual-reversal-preview");
		expect(screen.getByTestId("manual-reversal-preview")).toHaveTextContent("80,885.00");
		expect(screen.getByTestId("manual-reversal-preview")).toHaveTextContent("100,000.00");
	});

	it("renames a manual account inline with cancel, error recovery, and advanced drawer fields", async () => {
		const user = userEvent.setup();
		let renameAttempt = 0;
		server.use(
			http.get("/api/v1/portfolio/accounts/manual-a/ledger", () => HttpResponse.json({ data: ledger })),
			http.patch("/api/v1/portfolio/accounts/manual-a", async ({ request }) => {
				renameAttempt += 1;
				if (renameAttempt === 1) {
					return HttpResponse.json({ detail: "重命名临时冲突" }, { status: 409 });
				}
				const body = (await request.json()) as { name: string };
				return HttpResponse.json({
					data: { ...ledger.account, name: body.name },
				});
			}),
		);

		render(<ManualAccountWorkspace accountId="manual-a" asOf="2026-08-31" instrumentOptions={TEST_INSTRUMENTS} />, {
			wrapper: createWrapper(),
		});
		await screen.findByText("流水与数据完整性");

		// Open rename from overflow menu -> cancel -> re-open -> fail -> retry succeed
		await user.click(screen.getByTestId("manual-account-actions-menu"));
		await user.click(await screen.findByTestId("manual-rename-account-btn"));
		await user.click(screen.getByRole("button", { name: "取消" }));
		await user.click(screen.getByTestId("manual-account-actions-menu"));
		await user.click(await screen.findByTestId("manual-rename-account-btn"));
		const renameInput = screen.getByTestId("manual-rename-account-input");
		await user.clear(renameInput);
		await user.type(renameInput, "华泰核心实盘");
		await user.click(screen.getByTestId("manual-rename-account-save"));
		expect(await screen.findByText(/重命名临时冲突/)).toBeInTheDocument();

		await user.click(screen.getByTestId("manual-rename-account-save"));
		expect(await screen.findByText(/账户名称已更新为「华泰核心实盘」/)).toBeInTheDocument();

		// Exercise cash-flow event fields + advanced drawer fields (settlement, gross, tax, ref, executedAt, 1R, custom tag removal)
		await user.selectOptions(screen.getByLabelText("事件类型"), "deposit");
		await user.type(screen.getByLabelText("总额"), "50000");
		await user.selectOptions(screen.getByLabelText("资金流时点"), "start_of_day");
		await user.type(screen.getByLabelText("税费"), "0");
		await user.click(screen.getByTestId("manual-composer-advanced-toggle"));
		await user.type(screen.getByLabelText("费用"), "5");

		await user.selectOptions(screen.getByLabelText("事件类型"), "buy");
		await user.type(screen.getByLabelText("结算日期"), "2026-09-01");
		await user.type(screen.getByLabelText("总额"), "10000");
		await user.type(screen.getByLabelText("税费"), "10");
		await user.type(screen.getByLabelText("外部凭证号"), "HT-2026-009");
		await user.type(screen.getByTestId("manual-event-executed-at"), "10:15:20");
		await user.type(screen.getByLabelText("初始风险 1R（元，可自动推算）"), "350");
		await user.type(screen.getByLabelText("新增自定义标签"), "突破回踩");
		await user.click(screen.getByRole("button", { name: "+ 标签" }));
		await user.click(screen.getByRole("button", { name: "突破回踩 ×" }));
		expect(screen.queryByRole("button", { name: "突破回踩 ×" })).not.toBeInTheDocument();
	});

	it("isolates composer drafts and resets default trade/settlement dates across historical <-> live QueryClock switches", async () => {
		const user = userEvent.setup();
		window.sessionStorage.clear();
		useManualDraftsStore.getState().resetAll();
		useQueryClockStore.getState().setLiveBoundary("2026-12-26", "POST_CLOSE");
		server.use(
			http.get("/api/v1/portfolio/accounts/:accountId/ledger", ({ request }) => {
				const url = new URL(request.url);
				const asOf = url.searchParams.get("as_of_date") ?? "2026-12-26";
				return HttpResponse.json({
					data: { ...ledger, snapshot: { ...ledger.snapshot, as_of: asOf } },
				});
			}),
		);

		const Wrapper = createWrapper();
		const { rerender } = render(
			<Wrapper>
				<ManualAccountWorkspace accountId="manual-a" asOf="2026-12-26" />
			</Wrapper>,
		);

		const qtyInput = await screen.findByLabelText("数量");
		const noteInput = screen.getByLabelText("备注");
		expect(screen.getByLabelText("交易日期")).toHaveValue("2026-12-26");
		await user.type(qtyInput, "500");
		await user.type(noteInput, "live-buy-draft");

		// Switch to historical 2026-06-05 -> locked, clean form, date = 2026-06-05
		useQueryClockStore.getState().enterHistorical("2026-06-05", "POST_CLOSE");
		rerender(
			<Wrapper>
				<ManualAccountWorkspace
					accountId="manual-a"
					asOf="2026-06-05"
					incomingPlanDraft={{
						side: "buy",
						instrumentId: 600519,
						tsCode: "600519.SH",
						name: "贵州茅台",
						quantity: 100,
						price: 1500,
					}}
				/>
			</Wrapper>,
		);
		expect(await screen.findByTestId("manual-composer-historical-lock")).toBeInTheDocument();
		expect(screen.getByLabelText("交易日期")).toHaveValue("2026-06-05");
		const persistedAfterHist = window.sessionStorage.getItem("ditto.scoped-draft.v1:manual-draft-buy") ?? "";
		expect(persistedAfterHist).toContain("2026-12-26");
		expect(persistedAfterHist).not.toContain("2026-06-05");

		// Switch back to live 2026-12-26 -> unlocked, live draft and date restored losslessly
		useQueryClockStore.getState().returnToLive();
		rerender(
			<Wrapper>
				<ManualAccountWorkspace accountId="manual-a" asOf="2026-12-26" />
			</Wrapper>,
		);
		expect(await screen.findByLabelText("数量")).toHaveValue("500");
		expect(screen.getByLabelText("备注")).toHaveValue("live-buy-draft");
		expect(screen.getByLabelText("交易日期")).toHaveValue("2026-12-26");
		expect(screen.queryByTestId("manual-composer-historical-lock")).not.toBeInTheDocument();
	});
});

describe("Manual preview and posting recovery", () => {
	beforeEach(() => {
		window.sessionStorage.clear();
		useManualDraftsStore.getState().resetAll();
		useQueryClockStore.getState().returnToLive();
	});
	const account = <ManualAccountWorkspace accountId="manual-a" asOf="2026-08-31" />;
	async function enterDeposit() {
		fireEvent.click(await screen.findByTestId("manual-draft-tab-deposit"));
		fireEvent.change(screen.getByLabelText("总额"), { target: { value: "800" } });
		fireEvent.click(screen.getByTestId("manual-event-submit-btn"));
	}
	function deposit(key: string) {
		return responseEvent({
			event_type: "deposit",
			note: "",
			attachment_refs: [],
			event_id: "evt-deposit",
			trade_date: "2026-08-31",
			settlement_date: "2026-08-31",
			gross_amount: "800.00",
			net_cash: "800.00",
			idempotency_key: key,
		});
	}
	it("never queues an offline mutation that would run after switching account", async () => {
		const writes: string[] = [];
		server.use(
			http.get("/api/v1/portfolio/accounts/:accountId/ledger", ({ params }) =>
				HttpResponse.json({ data: { ...ledger, account: receiptAccount(String(params["accountId"])) } }),
			),
			http.post("/api/v1/portfolio/accounts/:accountId/events", ({ params }) => {
				writes.push(String(params["accountId"]));
				return HttpResponse.error();
			}),
		);
		const view = render(account, { wrapper: createWrapper() });
		await screen.findByTestId("manual-draft-tab-deposit");
		onlineManager.setOnline(false);
		try {
			await enterDeposit();
			await screen.findByText(/回执待核对/);
			expect(writes).toEqual(["manual-a"]);
			view.rerender(<ManualAccountWorkspace accountId="manual-b" asOf="2026-08-31" />);
		} finally {
			act(() => onlineManager.setOnline(true));
		}
		await screen.findByTestId("manual-draft-tab-deposit");
		expect(writes).toEqual(["manual-a"]);
		expect(screen.queryByText(/回执待核对/)).toBeNull();
	});
	it("restores the original controls when a reversal is itself reversed", async () => {
		const restored = {
			...ledger,
			events: [
				...ledger.events,
				responseEvent({ event_id: "undo", event_type: "reversal", reverses_event_id: "event-001" }),
				responseEvent({ event_id: "restore", event_type: "reversal", reverses_event_id: "undo" }),
			],
		};
		server.use(http.get("/api/v1/portfolio/accounts/manual-a/ledger", () => HttpResponse.json({ data: restored })));
		render(account, { wrapper: createWrapper() });
		expect(await screen.findByRole("button", { name: "冲正 event-001" })).toBeVisible();
		expect(screen.getByRole("button", { name: "更正 event-001" })).toBeVisible();
	});
	it("can retry an identical malformed payload after losing the original validation response", async () => {
		const writes: ManualEventRequest[] = [];
		server.use(
			http.get("/api/v1/portfolio/accounts/manual-a/ledger", () => HttpResponse.json({ data: ledger })),
			http.post("/api/v1/portfolio/accounts/manual-a/events", async ({ request }) => {
				writes.push((await request.json()) as ManualEventRequest);
				if (writes.length === 1) return HttpResponse.error();
				return HttpResponse.json({ detail: "请修正金额" }, { status: 422 });
			}),
		);
		const page = render(account, { wrapper: createWrapper() });
		fireEvent.click(await screen.findByTestId("manual-draft-tab-deposit"));
		fireEvent.change(screen.getByLabelText("总额"), { target: { value: "800元" } });
		fireEvent.click(screen.getByTestId("manual-event-submit-btn"));
		await screen.findByText(/回执待核对/);
		page.unmount();
		useManualDraftsStore.getState().resetAll();
		render(account, { wrapper: createWrapper() });
		await screen.findByText(/回执待核对/);
		expect(screen.getByTestId("manual-event-submit-btn")).toBeEnabled();
		fireEvent.click(screen.getByTestId("manual-event-submit-btn"));
		await waitFor(() => expect(screen.queryByText(/回执待核对/)).toBeNull());
		expect(writes).toHaveLength(2);
		expect(writes[0]).toEqual(writes[1]);
		expect(screen.getByLabelText("总额")).toHaveValue("800元");
	});
	it.each(["plain", "incoming", "replace", "keep", "separate"])(
		"restores yesterday's intent without republishing confirmed money (%s)",
		async (mode) => {
			const writes: { key: string | null; body: string }[] = [];
			server.use(
				http.get("/api/v1/portfolio/accounts/manual-a/ledger", () => HttpResponse.json({ data: ledger })),
				http.post("/api/v1/portfolio/accounts/manual-a/events", async ({ request }) => {
					const key = request.headers.get("Idempotency-Key");
					writes.push({ key, body: await request.text() });
					return writes.length === 1
						? HttpResponse.error()
						: HttpResponse.json(
								{ data: { account: ledger.account, event: deposit(key ?? ""), status: "replayed" } },
								{ status: 201 },
							);
				}),
			);
			const view = render(account, { wrapper: createWrapper() });
			await enterDeposit();
			await screen.findByText(/回执待核对/);
			view.unmount();
			useManualDraftsStore.getState().resetAll();
			const incoming = mode === "incoming" || mode === "replace" || mode === "keep";
			const mountToday = () =>
				render(
					<ManualAccountWorkspace
						accountId="manual-a"
						asOf="2026-09-01"
						incomingPlanDraft={
							incoming
								? {
										side: "buy",
										instrumentId: 600519,
										tsCode: "600519.SH",
										name: "贵州茅台",
										quantity: 100,
										price: 1500,
									}
								: undefined
						}
					/>,
					{ wrapper: createWrapper() },
				);
			const today = mountToday();
			await screen.findByText(/回执待核对.*2026-08-31/);
			expect(screen.getByLabelText("交易日期")).toHaveValue("2026-09-01");
			expect(writes).toHaveLength(1);
			if (mode === "replace" || mode === "keep") {
				fireEvent.change(screen.getByLabelText("数量"), { target: { value: "20" } });
				today.unmount();
				useManualDraftsStore.getState().resetAll();
				mountToday();
				await screen.findByText(/回执待核对.*2026-08-31/);
				expect(screen.getByLabelText("数量")).toHaveValue("20");
			}
			fireEvent.click(screen.getByRole("button", { name: "恢复待核对输入" }));
			expect(screen.getByLabelText("交易日期")).toHaveValue("2026-08-31");
			fireEvent.change(screen.getByLabelText("备注"), { target: { value: "x" } });
			fireEvent.change(screen.getByLabelText("备注"), { target: { value: "" } });
			const switchBack = () => {
				fireEvent.click(screen.getByTestId("manual-draft-tab-withdraw"));
				fireEvent.click(screen.getByTestId("manual-draft-tab-deposit"));
			};
			switchBack();
			if (screen.queryByRole("button", { name: "恢复待核对输入" }))
				fireEvent.click(screen.getByRole("button", { name: "恢复待核对输入" }));
			expect(screen.getByLabelText("交易日期")).toHaveValue("2026-08-31");
			fireEvent.click(screen.getByTestId("manual-event-submit-btn"));
			await screen.findByText(/evt-deposit/);
			if (mode === "keep") {
				fireEvent.click(await screen.findByRole("button", { name: "保留原稿" }));
				fireEvent.click(screen.getByTestId("manual-draft-tab-buy"));
				expect(screen.getByLabelText("数量")).toHaveValue("20");
				return;
			}
			if (incoming) {
				if (mode === "replace") fireEvent.click(await screen.findByTestId("manual-draft-replace-btn"));
				await waitFor(() => expect(screen.getByLabelText("数量")).toHaveValue("100"));
				fireEvent.change(screen.getByLabelText("数量"), { target: { value: "200" } });
				fireEvent.click(screen.getByTestId("manual-draft-tab-deposit"));
				expect(screen.getByLabelText("总额")).not.toHaveValue("800");
				fireEvent.click(screen.getByTestId("manual-draft-tab-buy"));
				expect(screen.getByLabelText("数量")).toHaveValue("200");
			}
			if (mode === "separate") {
				fireEvent.click(screen.getByRole("button", { name: "另录同额" }));
				fireEvent.change(screen.getByLabelText("总额"), { target: { value: "810" } });
				switchBack();
				expect(screen.getByLabelText("总额")).toHaveValue("810");
				expect(writes).toHaveLength(2);
				return;
			}
			switchBack();
			expect(screen.getByLabelText("交易日期")).toHaveValue("2026-09-01");
			expect(screen.getByLabelText("总额")).not.toHaveValue("800");
			expect(writes).toHaveLength(2);
			expect(writes[1]).toEqual(writes[0]);
		},
	);
	it.each(["before", "after", "wrong receipt", "different amount"])(
		"retains a single deposit through %s delivery, tab change, account switch and reload",
		async (failure) => {
			const writes: { key: string; body: string }[] = [];
			const committed = new Set<string>();
			server.use(
				http.get("/api/v1/portfolio/accounts/:accountId/ledger", ({ params }) =>
					HttpResponse.json({ data: { ...ledger, account: receiptAccount(String(params["accountId"])) } }),
				),
				http.post("/api/v1/portfolio/accounts/:accountId/events", async ({ request }) => {
					const key = request.headers.get("Idempotency-Key") ?? "";
					writes.push({ key, body: await request.text() });
					if (writes.length === 1 && failure === "before") return HttpResponse.error();
					const status = committed.has(key) ? "replayed" : "created";
					committed.add(key);
					if (writes.length === 1 && failure === "after") return HttpResponse.error();
					return HttpResponse.json(
						{
							data: {
								account: ledger.account,
								event:
									failure === "different amount" && writes.length === 1
										? { ...deposit(key), gross_amount: "801.00" }
										: deposit(failure === "wrong receipt" && writes.length === 1 ? "mismatch" : key),
								status,
							},
						},
						{ status: 201 },
					);
				}),
			);
			const view = render(account, { wrapper: createWrapper() });
			await enterDeposit();
			await screen.findByText(/回执待核对/);
			await waitFor(() => expect(screen.getByTestId("manual-event-submit-btn")).toBeEnabled());
			fireEvent.click(screen.getByTestId("manual-draft-tab-withdraw"));
			fireEvent.click(screen.getByTestId("manual-draft-tab-deposit"));
			expect(screen.getByLabelText("总额")).toHaveValue("800");
			view.rerender(<ManualAccountWorkspace accountId="manual-b" asOf="2026-08-31" />);
			await screen.findByTestId("manual-draft-tab-deposit");
			expect(screen.queryByText(/回执待核对/)).toBeNull();
			view.unmount();
			useManualDraftsStore.getState().resetAll();
			act(() => useQueryClockStore.getState().enterHistorical("2026-08-31", "POST_CLOSE"));
			render(account, { wrapper: createWrapper() });
			await screen.findByTestId("manual-composer-historical-lock");
			expect(screen.queryByText(/回执待核对/)).toBeNull();
			act(() => useQueryClockStore.getState().returnToLive());
			await screen.findByText(/回执待核对/);
			expect(screen.getByLabelText("总额")).toHaveValue("800");
			expect(writes).toHaveLength(1);
			fireEvent.click(screen.getByTestId("manual-event-submit-btn"));
			await screen.findByText(/evt-deposit/);
			await waitFor(() => expect(screen.queryByText(/回执待核对/)).toBeNull());
			expect(writes).toHaveLength(2);
			expect(writes[0]?.key).toMatch(/^manual-event:/);
			expect(writes[0]).toEqual(writes[1]);
			expect(committed.size).toBe(1);
			fireEvent.change(screen.getByLabelText("备注"), { target: { value: "changed" } });
			fireEvent.change(screen.getByLabelText("备注"), { target: { value: " " } });
			fireEvent.change(screen.getByLabelText("总额"), { target: { value: "800.00" } });
			fireEvent.click(screen.getByTestId("manual-event-submit-btn"));
			await waitFor(() => expect(writes).toHaveLength(3));
			expect(writes[2]).toEqual(writes[1]);
			expect(committed.size).toBe(1);
			await waitFor(() => expect(screen.getByRole("button", { name: "另录同额" })).toBeEnabled());
			fireEvent.click(screen.getByRole("button", { name: "另录同额" }));
			fireEvent.click(screen.getByTestId("manual-event-submit-btn"));
			await waitFor(() => expect(committed.size).toBe(2));
		},
	);
	it("warns without session storage, blocks a second intent and allows reconciliation against the returned ledger", async ({
		onTestFinished,
	}) => {
		const measured = vi.spyOn(PageAction.prototype, "visible");
		onTestFinished(() => {
			measured.mockRestore();
		});
		function results() {
			return measured.mock.results.flatMap((r) =>
				r.type === "return" && r.value.operation === "posting" ? [r.value] : [],
			);
		}
		const blocked = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
			throw new Error("storage denied");
		});
		let key: string | undefined;
		let writes = 0;
		try {
			server.use(
				http.get("/api/v1/portfolio/accounts/manual-a/ledger", () =>
					HttpResponse.json({ data: key ? { ...ledger, events: [...ledger.events, deposit(key)] } : ledger }),
				),
				http.post("/api/v1/portfolio/accounts/manual-a/events", ({ request }) => {
					writes++;
					key = request.headers.get("Idempotency-Key") ?? "";
					return HttpResponse.error();
				}),
			);
			render(account, { wrapper: createWrapper() });
			await enterDeposit();
			await screen.findByText(/回执待核对/);
			expect(screen.getByTestId("manual-composer-storage-unprotected")).toBeVisible();
			fireEvent.change(screen.getByLabelText("总额"), { target: { value: "801" } });
			expect(screen.getByTestId("manual-event-submit-btn")).toBeDisabled();
			fireEvent.click(screen.getByRole("button", { name: "恢复待核对输入" }));
			expect(screen.getByLabelText("总额")).toHaveValue("800");
			fireEvent.click(screen.getByTestId("manual-event-submit-btn"));
			await screen.findByText(/事件已重放/);
			expect(writes).toBe(1);
			const [failed, verified] = results();
			expect(verified).toMatchObject({
				actionId: failed?.actionId,
				business: "replayed",
				page: "usable",
				attemptCount: 1,
				attempts: [{ status: null, requestId: null }],
			});
			fireEvent.change(screen.getByLabelText("备注"), { target: { value: " " } });
			fireEvent.change(screen.getByLabelText("总额"), { target: { value: "800.00" } });
			fireEvent.click(screen.getByTestId("manual-draft-tab-withdraw"));
			fireEvent.click(screen.getByTestId("manual-draft-tab-deposit"));
			expect(screen.getByLabelText("总额")).toHaveValue("801");
			expect(
				useManualDraftsStore.getState().getScopedDraft("manual-a", "deposit", "2026-08-31").draft?.grossAmount,
			).toBe("801");
		} finally {
			blocked.mockRestore();
		}
	});
	it("keeps the earlier phase when the POST_CLOSE ledger finishes last", async () => {
		let release: () => void = () => {};
		const late = new Promise<void>((resolve) => {
			release = resolve;
		});
		const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
		let after = false;
		server.use(
			http.get("/api/v1/portfolio/accounts/manual-a/ledger", async ({ request }) => {
				const post = new URL(request.url).searchParams.get("phase") === "POST_CLOSE";
				if (post) {
					after = true;
					await late;
				}
				return HttpResponse.json({
					data: {
						...ledger,
						account: { ...ledger.account, name: post ? "盘后版本" : "盘前版本" },
						snapshot: {
							...ledger.snapshot,
							cash: { ...ledger.snapshot.cash, available: post ? "1800.00" : "1000.00" },
						},
					},
				});
			}),
		);
		try {
			act(() => useQueryClockStore.getState().enterHistorical("2026-08-31", "POST_CLOSE"));
			render(<QueryClientProvider client={client}>{account}</QueryClientProvider>);
			await waitFor(() => expect(after).toBe(true));
			act(() => useQueryClockStore.getState().enterHistorical("2026-08-31", "PRE_OPEN"));
			await screen.findByText("盘前版本");
			release();
			await waitFor(() => expect(client.isFetching()).toBe(0));
			expect(screen.getByText("1,000.00")).toBeVisible();
			expect(screen.queryByText("盘后版本")).toBeNull();
		} finally {
			release();
			act(() => useQueryClockStore.getState().reset());
		}
	});
	it.each([
		["gross_amount", "总额"],
		["external_reference", "外部凭证号"],
	])("focuses rejected %s without sacrificing the deposit", async (field, label) => {
		let reads = 0;
		server.use(
			http.get("/api/v1/portfolio/accounts/manual-a/ledger", () => {
				reads++;
				return HttpResponse.json({ data: ledger });
			}),
			http.post("/api/v1/portfolio/accounts/manual-a/events", () =>
				HttpResponse.json(
					{
						detail: "请更正此项",
						errors: [{ pointer: `#/body/${field}`, code: "invalid", detail: "请核对该字段" }],
					},
					{ status: 422 },
				),
			),
		);
		render(account, { wrapper: createWrapper() });
		await enterDeposit();
		await waitFor(() => expect(screen.getByLabelText(label)).toHaveFocus());
		expect(screen.getByLabelText("总额")).toHaveValue("800");
		expect(reads).toBe(1);
		expect(screen.queryByText(/回执待核对/)).toBeNull();
	});

	it("checks the ledger once after a conflict without resending or showing it for another account", async () => {
		const actions: string[] = [];
		server.use(
			http.get("/api/v1/portfolio/accounts/:accountId/ledger", ({ params }) => {
				actions.push(`read ${params["accountId"]}`);
				return HttpResponse.json({ data: { ...ledger, account: receiptAccount(String(params["accountId"])) } });
			}),
			http.post("/api/v1/portfolio/accounts/manual-a/events", () => {
				actions.push("post");
				return HttpResponse.json({ detail: "版本冲突" }, { status: 409 });
			}),
		);
		const view = render(account, { wrapper: createWrapper() });
		await enterDeposit();
		await screen.findByText(/版本冲突/);
		await waitFor(() => expect(actions).toEqual(["read manual-a", "post", "read manual-a"]));
		expect(screen.getByLabelText("总额")).toHaveValue("800");
		view.rerender(<ManualAccountWorkspace accountId="manual-b" asOf="2026-08-31" />);
		await waitFor(() => expect(actions.at(-1)).toBe("read manual-b"));
		expect(screen.queryByText(/版本冲突/)).toBeNull();
	});

	it.each([true, false])("limits unknown deposit diagnostics to safe fields (clipboard access %s)", async (allowed) => {
		const user = userEvent.setup();
		if (!allowed) vi.spyOn(navigator.clipboard, "writeText").mockRejectedValueOnce(new Error("not allowed"));
		server.use(
			http.get("/api/v1/portfolio/accounts/manual-a/ledger", () => HttpResponse.json({ data: ledger })),
			http.post("/api/v1/portfolio/accounts/manual-a/events", () =>
				HttpResponse.json(
					{ detail: "private-backend-log" },
					{ status: 503, headers: { "X-Request-Id": "7dbf0930-1596-4da8-84b4-3109238b94f4" } },
				),
			),
		);
		render(account, { wrapper: createWrapper() });
		await enterDeposit();
		await screen.findByText(/回执待核对/);
		await user.click(screen.getByRole("button", { name: "复制账本登记诊断" }));
		await screen.findByText(allowed ? "已复制诊断" : "请手动复制诊断");
		const receipt = allowed
			? await navigator.clipboard.readText()
			: screen.getByLabelText<HTMLTextAreaElement>("账本登记诊断信息").value;
		expect(receipt).toContain("HTTP 503");
		expect(receipt).toContain("7dbf0930-1596-4da8-84b4-3109238b94f4");
		expect(receipt).not.toMatch(/private-backend-log|manual-event:|manual-a/);
		expect(screen.queryByText(/private-backend-log/)).toBeNull();
	});

	it("retains a rejected deposit and its input without claiming an uncertain write", async () => {
		server.use(
			http.get("/api/v1/portfolio/accounts/manual-a/ledger", () => HttpResponse.json({ data: ledger })),
			http.post("/api/v1/portfolio/accounts/manual-a/events", () =>
				HttpResponse.json({ detail: "金额超出限制" }, { status: 422 }),
			),
		);
		render(account, { wrapper: createWrapper() });
		await enterDeposit();
		await screen.findByText(/金额超出限制/);
		await waitFor(() => expect(screen.getByTestId("manual-event-submit-btn")).toBeEnabled());
		expect(screen.queryByText(/回执待核对/)).toBeNull();
		expect(useManualDraftsStore.getState().getScopedDraft("manual-a", "deposit", "2026-08-31").draft?.grossAmount).toBe(
			"800",
		);
	});
	it("retains the draft through a failed conflict read and only retries the read", async () => {
		let reads = 0;
		let posts = 0;
		server.use(
			http.get("/api/v1/portfolio/accounts/manual-a/ledger", () =>
				++reads === 2
					? HttpResponse.json({ detail: "冲突后的账本读取失败" }, { status: 503 })
					: HttpResponse.json({ data: ledger }),
			),
			http.post("/api/v1/portfolio/accounts/manual-a/events", () => {
				posts++;
				return HttpResponse.json({ detail: "版本已变更" }, { status: 409 });
			}),
		);
		render(account, { wrapper: createWrapper() });
		await enterDeposit();
		await screen.findByText(/冲突后的账本读取失败/);
		const input = screen.getByLabelText("总额");
		expect(input).toHaveValue("800");
		expect(screen.getByTestId("manual-event-submit-btn")).toBeDisabled();
		fireEvent.click(screen.getByRole("button", { name: "重试" }));
		await waitFor(() => expect(screen.getByTestId("manual-event-submit-btn")).toBeEnabled());
		expect(screen.getByLabelText("总额")).toBe(input);
		expect(input).toHaveValue("800");
		expect(reads).toBe(3);
		expect(posts).toBe(1);
	});

	it("keeps the successful receipt when a ledger refresh fails and retries only the read", async () => {
		let ledgerReads = 0;
		let writes = 0;
		server.use(
			http.get("/api/v1/portfolio/accounts/manual-a/ledger", () =>
				++ledgerReads === 2
					? HttpResponse.json({ detail: "账本暂不可读" }, { status: 503 })
					: HttpResponse.json({ data: ledger }),
			),
			http.post("/api/v1/portfolio/accounts/manual-a/events", ({ request }) => {
				writes++;
				return HttpResponse.json(
					{
						data: {
							account: ledger.account,
							event: deposit(request.headers.get("Idempotency-Key") ?? ""),
							status: "created",
						},
					},
					{ status: 201 },
				);
			}),
		);
		render(account, { wrapper: createWrapper() });
		await enterDeposit();
		await screen.findByText(/账本暂不可读/);
		expect(screen.getByText(/evt-deposit/)).toBeInTheDocument();
		fireEvent.click(screen.getByRole("button", { name: "重试" }));
		await screen.findByTestId("manual-draft-tab-deposit");
		expect(screen.getByText(/evt-deposit/)).toBeInTheDocument();
		expect(writes).toBe(1);
		expect(ledgerReads).toBe(3);
	});

	it("blocks a reversal on a failed preview and retries only the original read", async () => {
		let reads = 0;
		let writes = 0;
		server.use(
			http.get("/api/v1/portfolio/accounts/manual-a/ledger", () => HttpResponse.json({ data: ledger })),
			http.post("/api/v1/portfolio/accounts/manual-a/reversals/preview", () =>
				++reads === 1
					? new HttpResponse(null, { status: 503 })
					: HttpResponse.json({
							data: {
								account_id: "manual-a",
								reverses_event_id: "event-001",
								as_of: "2026-08-31",
								ledger_hash: ledger.ledger_revision.ledger_hash,
								can_reverse: true,
								reason: null,
								before_cash_available: "1000.00",
								after_cash_available: "200.00",
								cash_delta: "-800.00",
								position_deltas: [],
							},
						}),
			),
			http.post("/api/v1/portfolio/accounts/manual-a/reversals", () => {
				writes++;
				return new HttpResponse(null, { status: 409 });
			}),
		);
		render(<ManualAccountWorkspace accountId="manual-a" asOf="2026-08-31" />, { wrapper: createWrapper() });
		fireEvent.click(await screen.findByRole("button", { name: "冲正 event-001" }));
		fireEvent.change(screen.getByLabelText("冲正原因"), { target: { value: "重复登记" } });
		await waitFor(() => expect(reads).toBe(1));
		const submit = screen.getByRole("button", { name: "确认追加冲正" });
		expect(submit).toBeDisabled();
		fireEvent.click(submit);
		expect(writes).toBe(0);
		fireEvent.click(await screen.findByRole("button", { name: "重新预览冲正" }));
		await waitFor(() => expect(submit).toBeEnabled());
		expect(reads).toBe(2);
		expect(writes).toBe(0);
	});
});
