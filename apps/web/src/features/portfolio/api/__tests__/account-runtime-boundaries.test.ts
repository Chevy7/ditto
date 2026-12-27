import { afterEach, describe, expect, it, vi } from "vitest";
import { capturedRequest, requestPath } from "@/test/request";
import {
	correctManualAccountEvent,
	createManualAccount,
	fetchManualAccountLedger,
	fetchManualAccounts,
	importManualCsv,
	type ManualEventRequest,
	previewManualReversal,
	previewManualStatementImport,
	type ReverseManualEventRequest,
	recordManualAccountEvent,
	reverseManualAccountEvent,
	uploadManualAttachment,
} from "../manual-accounts";
import {
	configurePaperAutoFollow,
	createPaperAccount,
	createPaperSession,
	fetchPaperAccountLedger,
	fetchPaperAccounts,
	fetchPaperAutoFollow,
	fetchPaperSession,
	fetchPaperSessions,
	fetchPaperSignalSuggestions,
	type OperatePaperOrderRequest,
	operatePaperOrder,
	pausePaperSession,
	reconcilePaperSession,
	recoverPaperSession,
	runPaperAutoFollow,
} from "../paper-accounts";

afterEach(() => {
	vi.unstubAllGlobals();
});

function respondWith(data: unknown, status = 200) {
	return vi.fn<typeof fetch>(async () =>
		Promise.resolve(
			new Response(JSON.stringify({ data }), {
				status,
				headers: { "Content-Type": "application/json" },
			}),
		),
	);
}

function failWith(detail: string, status = 409): typeof fetch {
	return vi.fn<typeof fetch>(async () =>
		Promise.resolve(
			new Response(JSON.stringify({ error: "Error", detail }), {
				status,
				headers: { "Content-Type": "application/json" },
			}),
		),
	);
}

const manualEventBody: ManualEventRequest = {
	actor: "local-user",
	attachment_refs: [],
	event_type: "buy",
	fees: "5",
	gross_amount: "1000",
	idempotency_key: "manual-event-1",
	instrument_id: 510300,
	note: "buy",
	price: "10",
	quantity: "100",
	settlement_date: "2026-09-05",
	tax: "0",
	trade_date: "2026-09-04",
};

const reverseManualEventBody: ReverseManualEventRequest = {
	expected_ledger_hash: "revision-1",
	actor: "local-user",
	idempotency_key: "manual-reversal-1",
	note: "reverse",
	reverses_event_id: "event-0",
	settlement_date: "2026-09-05",
	trade_date: "2026-09-04",
};

const posted = {
	...manualEventBody,
	account_id: "manual-a",
	account_kind: "manual",
	event_id: "event",
	event_hash: `account-event:sha256:${"a".repeat(64)}`,
	currency: "CNY",
	source: "manual_entry",
	net_cash: "-1005.00",
	external_reference: null,
	flow_position: null,
	corrects_event_id: null,
	reverses_event_id: null,
	replacement_event_type: null,
};
const reversed = {
	...posted,
	...reverseManualEventBody,
	event_type: "reversal",
	instrument_id: null,
	net_cash: "0",
	gross_amount: "0",
	price: "0",
	quantity: "0",
	fees: "0",
};
const postedReceipt = {
	account: { account_id: "manual-a", kind: "manual", currency: "CNY" },
	status: "created",
	event: posted,
};
describe("manual account typed API boundary", () => {
	it.each([
		{ event_hash: "hash" },
		{ event_hash: `account-event:sha256:${"0".repeat(63)}` },
		{ event_hash: `account-event:sha256:${"g".repeat(64)}` },
		{ instrument_id: 999 },
		{ quantity: "101" },
		{ price: "11" },
		{ fees: "6" },
		{ tax: "2" },
		{ trade_date: "2026-09-05" },
		{ flow_position: "intraday" },
		{ net_cash: "-900" },
		{ gross_amount: "NaN" },
		{ gross_amount: 1000 },
		{ gross_amount: "999.999" },
		{ price: "10.00001" },
		{ net_cash: "-1005.004" },
		{ actor: "another" },
		{ signal_id: "other" },
		{ note: "sell" },
		{ tags: ["extra"] },
		{ attachment_refs: ["other"] },
	])("keeps an intent open when a matching key has different data %j", async (change) => {
		vi.stubGlobal("fetch", respondWith({ ...postedReceipt, event: { ...posted, ...change } }, 201));
		await expect(recordManualAccountEvent("manual-a", manualEventBody)).rejects.toThrow(/回执/);
	});
	it.each([
		{ account_id: "manual-a" },
		{ ...postedReceipt.account, kind: "paper" },
		{ ...postedReceipt.account, currency: "USD" },
	])("rejects a write envelope for the wrong account kind or currency %j", async (account) => {
		vi.stubGlobal("fetch", respondWith({ ...postedReceipt, account }, 201));
		await expect(recordManualAccountEvent("manual-a", manualEventBody)).rejects.toThrow(/回执/);
	});
	it("rejects mismatched correction payloads and non-boolean preview permissions", async () => {
		vi.stubGlobal(
			"fetch",
			respondWith(
				{
					...postedReceipt,
					event: {
						...posted,
						event_type: "correction",
						corrects_event_id: "target",
						replacement_event_type: "buy",
						quantity: "99",
					},
				},
				201,
			),
		);
		await expect(
			correctManualAccountEvent("manual-a", {
				expected_ledger_hash: "rev",
				corrects_event_id: "target",
				replacement: manualEventBody,
			}),
		).rejects.toThrow(/回执/);
	});
	it.each([
		{ trade_date: "2026-09-03" },
		{ settlement_date: "2026-10-04" },
		{ note: "other" },
		{ actor: "other" },
		{ net_cash: "1" },
		{ gross_amount: "1000" },
		{ fees: "2" },
		{ reverses_event_id: "other" },
		{ instrument_id: 1 },
		{ event_type: "deposit" },
	])("keeps the reversal draft when the receipt disagrees %j", async (patch) => {
		vi.stubGlobal("fetch", respondWith({ ...postedReceipt, event: { ...reversed, ...patch } }, 201));
		await expect(reverseManualAccountEvent("manual-a", reverseManualEventBody)).rejects.toThrow(/回执/);
	});
	it("rejects imprecise optional return values even when they round to the requested amount", async () => {
		vi.stubGlobal("fetch", respondWith({ ...postedReceipt, event: { ...posted, planned_entry: "1.00001" } }, 201));
		await expect(recordManualAccountEvent("manual-a", { ...manualEventBody, planned_entry: 1 })).rejects.toThrow(
			/回执/,
		);
	});
	it("rejects non-boolean preview permissions", async () => {
		vi.stubGlobal("fetch", respondWith({ can_reverse: "false", can_commit: "false" }));
		await expect(previewManualReversal("manual-a", "target", "2026-01-01")).rejects.toThrow(/预览/);
		await expect(previewManualStatementImport("manual-a", { csv_text: "abc" })).rejects.toThrow(/预览/);
	});
	it.each([
		[".5", "0.50"],
		["+800", "800.00"],
		["8e2", "800.00"],
		["800.005", "800.01"],
	])("accepts the ledger rounding of %s", async (gross, rounded) => {
		const request = {
			...manualEventBody,
			event_type: "deposit" as const,
			instrument_id: null,
			quantity: "0",
			price: "0",
			fees: "0",
			gross_amount: gross,
		};
		vi.stubGlobal(
			"fetch",
			respondWith(
				{ ...postedReceipt, event: { ...posted, ...request, gross_amount: rounded, net_cash: rounded } },
				201,
			),
		);
		expect((await recordManualAccountEvent("manual-a", request)).event?.event_id).toBe("event");
	});
	it("routes create, catalog, ledger, events, corrections, reversals, preview, csv import, and attachments", async () => {
		const createFetch = respondWith(
			{ account: { account_id: "manual-a", kind: "manual", currency: "CNY" }, event: null, status: "created" },
			201,
		);
		vi.stubGlobal("fetch", createFetch);
		await createManualAccount({
			account_id: "manual-a",
			name: "Main",
			opened_at: "2026-09-04T00:00:00Z",
			currency: "CNY",
		});
		expect(requestPath(capturedRequest(createFetch.mock.calls))).toBe("/api/v1/portfolio/accounts");

		const listFetch = respondWith({ accounts: [{ account_id: "manual-a", kind: "manual", name: "Main" }] });
		vi.stubGlobal("fetch", listFetch);
		expect(await fetchManualAccounts()).toHaveLength(1);
		expect(requestPath(capturedRequest(listFetch.mock.calls))).toBe("/api/v1/portfolio/accounts");

		const ledgerFetch = respondWith({
			account: { account_id: "manual-a", kind: "manual", currency: "CNY" },
			events: [],
		});
		vi.stubGlobal("fetch", ledgerFetch);
		await fetchManualAccountLedger("manual-a", "2026-09-04");
		expect(requestPath(capturedRequest(ledgerFetch.mock.calls))).toBe(
			"/api/v1/portfolio/accounts/manual-a/ledger?as_of_date=2026-09-04",
		);

		const recordedThroughFetch = respondWith({
			account: { account_id: "manual-a", kind: "manual", currency: "CNY" },
			events: [],
		});
		vi.stubGlobal("fetch", recordedThroughFetch);
		await fetchManualAccountLedger("manual-a", "2026-09-04", "2026-09-04T15:00:00+08:00");
		expect(requestPath(capturedRequest(recordedThroughFetch.mock.calls))).toBe(
			"/api/v1/portfolio/accounts/manual-a/ledger?as_of_date=2026-09-04&recorded_through=2026-09-04T15%3A00%3A00%2B08%3A00",
		);

		const evtFetch = respondWith(postedReceipt, 201);
		vi.stubGlobal("fetch", evtFetch);
		await recordManualAccountEvent("manual-a", manualEventBody);
		expect(requestPath(capturedRequest(evtFetch.mock.calls))).toBe("/api/v1/portfolio/accounts/manual-a/events");

		const corrFetch = respondWith(
			{
				...postedReceipt,
				event: { ...posted, event_type: "correction", corrects_event_id: "event-0", replacement_event_type: "buy" },
			},
			201,
		);
		vi.stubGlobal("fetch", corrFetch);
		await correctManualAccountEvent("manual-a", {
			expected_ledger_hash: "revision-1",
			corrects_event_id: "event-0",
			replacement: manualEventBody,
		});
		expect(requestPath(capturedRequest(corrFetch.mock.calls))).toBe("/api/v1/portfolio/accounts/manual-a/corrections");

		const revFetch = respondWith({ ...postedReceipt, event: reversed }, 201);
		vi.stubGlobal("fetch", revFetch);
		await reverseManualAccountEvent("manual-a", reverseManualEventBody);
		expect(requestPath(capturedRequest(revFetch.mock.calls))).toBe("/api/v1/portfolio/accounts/manual-a/reversals");

		const previewFetch = respondWith({
			reverses_event_id: "event-0",
			can_reverse: true,
			blocking_reason: null,
			cash_before: "80885.00",
			cash_after: "100000.00",
			cash_delta: "19115.00",
			position_deltas: [],
		});
		vi.stubGlobal("fetch", previewFetch);
		const preview = await previewManualReversal("manual-a", "event-0", "2026-09-04");
		expect(preview.can_reverse).toBe(true);
		expect(requestPath(capturedRequest(previewFetch.mock.calls))).toBe(
			"/api/v1/portfolio/accounts/manual-a/reversals/preview",
		);

		const csvFetch = respondWith({ imported_count: 2, skipped_count: 0, errors: [], event_ids: ["e1", "e2"] }, 201);
		vi.stubGlobal("fetch", csvFetch);
		await importManualCsv("manual-a", { csv_text: "trade_date,event_type\n2026-09-04,deposit" });
		await importManualCsv("manual-a", {
			csv_text: "trade_date,event_type\n2026-09-04,deposit",
			actor: "ops",
			batch_id: "batch-1",
		});
		expect(requestPath(capturedRequest(csvFetch.mock.calls))).toBe("/api/v1/portfolio/accounts/manual-a/import-csv");

		const attFetch = respondWith(
			{
				attachment_ref: "manual-att:abc",
				filename: "chart.png",
				mime_type: "image/png",
				size_bytes: 128,
				sha256: "a".repeat(64),
			},
			201,
		);
		vi.stubGlobal("fetch", attFetch);
		await uploadManualAttachment("manual-a", { filename: "chart.png", content_base64: "AAAA" });
		await uploadManualAttachment("manual-a", {
			filename: "chart.png",
			content_base64: "AAAA",
			existing_refs: ["manual-att:prev"],
		});
		expect(requestPath(capturedRequest(attFetch.mock.calls))).toBe("/api/v1/portfolio/accounts/manual-a/attachments");
	});

	it("fails closed on HTTP errors from manual ledger endpoints", async () => {
		vi.stubGlobal("fetch", failWith("ledger conflict", 409));
		await expect(recordManualAccountEvent("manual-a", manualEventBody)).rejects.toThrow();
	});
});

describe("paper account typed API boundary", () => {
	it("routes paper account, session, order, auto-follow, reconcile, and recover endpoints", async () => {
		const createFetch = respondWith(
			{ account: { account_id: "paper-a", kind: "manual", currency: "CNY" }, status: "created" },
			201,
		);
		vi.stubGlobal("fetch", createFetch);
		await createPaperAccount({
			account_id: "paper-a",
			name: "Paper",
			opened_at: "2026-09-04T00:00:00Z",
			currency: "CNY",
			initial_cash: "100000",
			idempotency_key: "paper-create-1",
			trade_date: "2026-09-04",
		});
		expect(requestPath(capturedRequest(createFetch.mock.calls))).toBe("/api/v1/portfolio/paper/accounts");

		const accountsFetch = respondWith({ accounts: [] });
		vi.stubGlobal("fetch", accountsFetch);
		expect(await fetchPaperAccounts()).toEqual([]);

		const sessionsFetch = respondWith({ sessions: [] });
		vi.stubGlobal("fetch", sessionsFetch);
		expect(await fetchPaperSessions("paper-a")).toEqual([]);

		const ledgerFetch = respondWith({
			account: { account_id: "paper-a", kind: "manual", currency: "CNY" },
			events: [],
		});
		vi.stubGlobal("fetch", ledgerFetch);
		await fetchPaperAccountLedger("paper-a", "2026-09-04");
		await fetchPaperAccountLedger("paper-a", "2026-09-04", "2026-09-04T15:00:00Z");
		expect(requestPath(capturedRequest(ledgerFetch.mock.calls, 1))).toContain("recorded_through=");

		const autoGetFetch = respondWith({
			account_id: "paper-a",
			auto_follow: true,
			strategy_id: "strat-1",
			price_mode: "next_open",
			slippage_bps: 5,
		});
		vi.stubGlobal("fetch", autoGetFetch);
		expect((await fetchPaperAutoFollow("paper-a")).auto_follow).toBe(true);
		expect(requestPath(capturedRequest(autoGetFetch.mock.calls))).toBe(
			"/api/v1/portfolio/paper/accounts/paper-a/auto-follow",
		);

		const autoPutFetch = respondWith({
			account_id: "paper-a",
			auto_follow: true,
			strategy_id: "strat-1",
			price_mode: "next_vwap",
			slippage_bps: 3,
		});
		vi.stubGlobal("fetch", autoPutFetch);
		await configurePaperAutoFollow("paper-a", {
			auto_follow: true,
			strategy_id: "strat-1",
			price_mode: "next_vwap",
			slippage_bps: 3,
		});
		expect(requestPath(capturedRequest(autoPutFetch.mock.calls))).toBe(
			"/api/v1/portfolio/paper/accounts/paper-a/auto-follow",
		);

		const autoRunFetch = respondWith({
			account_id: "paper-a",
			session_id: "paper-s-1",
			strategy_id: "strat-1",
			trade_date: "2026-09-04",
			price_mode: "next_open",
			filled_count: 2,
			deferred_count: 0,
			rejected_count: 0,
			skipped_reason: null,
		});
		vi.stubGlobal("fetch", autoRunFetch);
		expect((await runPaperAutoFollow("paper-a", "2026-09-04")).filled_count).toBe(2);
		expect(requestPath(capturedRequest(autoRunFetch.mock.calls))).toBe(
			"/api/v1/portfolio/paper/accounts/paper-a/auto-follow/run",
		);

		const sessCreateFetch = respondWith(
			{ action: "start", session: { session_id: "paper-s-1" }, status: "created" },
			201,
		);
		vi.stubGlobal("fetch", sessCreateFetch);
		await createPaperSession({
			account_id: "paper-a",
			idempotency_key: "sess-1",
			session_id: "paper-s-1",
			start_immediately: true,
			strategy_id: "strat-1",
			trade_date: "2026-09-04",
		});
		await createPaperSession({
			account_id: "paper-a",
			start_immediately: false,
			trade_date: "2026-09-04",
		});

		const sessGetFetch = respondWith({ session: { session_id: "paper-s-1" }, orders: [], executions: [] });
		vi.stubGlobal("fetch", sessGetFetch);
		await fetchPaperSession("paper-s-1");

		const suggFetch = respondWith({ suggestions: [] });
		vi.stubGlobal("fetch", suggFetch);
		await fetchPaperSignalSuggestions("paper-s-1", "2026-09-04");

		const orderFetch = respondWith({ status: "created", order_status: "filled", reality_status: "filled" }, 201);
		vi.stubGlobal("fetch", orderFetch);
		const opBody: OperatePaperOrderRequest = {
			assumption: { assumption_id: "a1", reference_price_field: "open", slippage_bps: 5, version: 1 },
			decision_at: "2026-09-04T09:00:00Z",
			execution_at: "2026-09-04T09:30:00Z",
			idempotency_key: "op-1",
			instrument_id: 510300,
			market: {
				amount: 1_000_000,
				close: 4.1,
				dataset_id: "etf_daily",
				high: 4.15,
				is_suspended: false,
				low: 4.05,
				observed_at: "2026-09-04T09:30:00Z",
				open: 4.08,
				prev_close: 4.06,
				publication_cutoff: "2026-09-04T09:30:00Z",
				source: "tushare",
				source_snapshot_id: "snap-1",
				volume: 250_000,
			},
			order_id: "ord-1",
			order_type: "market",
			quantity: 100,
			rules: {
				asset_class: "etf",
				board_segment: "main",
				commission_rate: 0.0003,
				currency: "CNY",
				exchange: "SSE",
				lifecycle_state: "listed",
				lot_size: 100,
				min_commission: 5,
				min_order_quantity: 100,
				multiplier: 1,
				price_limit_rate: 0.1,
				settlement_cycle: 1,
				stamp_duty_rate: 0,
				tick_size: 0.001,
				transfer_fee_rate: 0,
			},
			settlement_date: "2026-09-05",
			side: "buy",
			trade_date: "2026-09-04",
		};
		await operatePaperOrder("paper-s-1", opBody);
		const { publication_cutoff: _droppedCutoff, ...marketWithoutCutoff } = opBody.market;
		await operatePaperOrder("paper-s-1", {
			...opBody,
			idempotency_key: "op-2",
			market: { ...marketWithoutCutoff, as_of_date: "2026-09-03", phase: "PRE_OPEN" },
		});
		await operatePaperOrder("paper-s-1", {
			...opBody,
			idempotency_key: "op-3",
			market: marketWithoutCutoff,
		});
		const pauseFetch = respondWith({ action: "pause", session: { session_id: "paper-s-1" }, status: "created" }, 200);
		vi.stubGlobal("fetch", pauseFetch);
		await pausePaperSession("paper-s-1", { idempotency_key: "pause-1", reason: "done" });
		const opFetch = respondWith({ status: "created" }, 200);
		vi.stubGlobal("fetch", opFetch);
		await reconcilePaperSession("paper-s-1", { idempotency_key: "rec-1" });
		await recoverPaperSession("paper-s-1", { idempotency_key: "recov-1" });
		expect(orderFetch).toHaveBeenCalledTimes(3);
		expect(pauseFetch).toHaveBeenCalledTimes(1);
		expect(opFetch).toHaveBeenCalledTimes(2);
	});

	it("fails closed when paper session command or execution receipt carries unknown status enums", async () => {
		vi.stubGlobal(
			"fetch",
			respondWith({ action: "bogus_action", session: { session_id: "paper-s-1" }, status: "created" }, 200),
		);
		await expect(pausePaperSession("paper-s-1", { idempotency_key: "pause-bad", reason: "x" })).rejects.toThrow(
			/Unexpected paper session command action/,
		);

		vi.stubGlobal(
			"fetch",
			respondWith(
				{
					session: { session_id: "paper-s-1" },
					latest_reconciliation: null,
					executions: [{ status: "created", order_status: "unknown_order_state", reality_status: "filled" }],
				},
				200,
			),
		);
		await expect(fetchPaperSession("paper-s-1")).rejects.toThrow(/Unexpected paper order status/);

		vi.stubGlobal(
			"fetch",
			respondWith(
				{
					session: { session_id: "paper-s-1" },
					latest_reconciliation: null,
					executions: [{ status: "created", order_status: "filled", reality_status: "unknown_reality" }],
				},
				200,
			),
		);
		await expect(fetchPaperSession("paper-s-1")).rejects.toThrow(/Unexpected paper reality status/);
	});
});
