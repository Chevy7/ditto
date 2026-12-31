export type ManualBusinessEventType =
	| "opening_cash"
	| "opening_position"
	| "buy"
	| "sell"
	| "deposit"
	| "withdrawal"
	| "fee"
	| "tax"
	| "interest"
	| "dividend"
	| "transfer_in"
	| "transfer_out"
	| "split"
	| "merge"
	| "other_corporate_action";

export type ManualAccountEventType = ManualBusinessEventType | "reversal" | "correction";

export type ManualFlowPosition = "start_of_day" | "end_of_day" | "intraday";

export interface ManualEventRequest {
	expected_ledger_hash?: string;
	actor: string;
	attachment_refs: string[];
	event_type: ManualBusinessEventType;
	external_reference?: string | null;
	fees: number | string;
	gross_amount: number | string;
	idempotency_key: string;
	instrument_id?: number | null;
	net_cash?: number | string | null;
	note: string;
	price: number | string;
	quantity: number | string;
	settlement_date: string;
	tax: number | string;
	trade_date: string;
	flow_position?: ManualFlowPosition | null;
	planned_entry?: number | string | null;
	planned_stop?: number | string | null;
	planned_target?: number | string | null;
	risk_1r?: number | string | null;
	tags?: string[] | null;
	signal_id?: string | null;
	executed_at?: string | null;
}

export interface ReverseManualEventRequest {
	expected_ledger_hash: string;
	actor: string;
	idempotency_key: string;
	note: string;
	reverses_event_id: string;
	settlement_date: string;
	trade_date: string;
}

export interface ManualAccountEvent {
	readonly account_id: string;
	readonly account_kind: "manual";
	readonly actor: string;
	readonly attachment_refs: readonly string[];
	readonly corrects_event_id: string | null;
	readonly currency: "CNY";
	readonly event_hash: string;
	readonly event_id: string;
	readonly event_type: ManualAccountEventType;
	readonly executed_at?: string | null | undefined;
	readonly external_reference: string | null;
	readonly fees: string;
	readonly flow_position?: ManualFlowPosition | null | undefined;
	readonly gross_amount: string;
	readonly idempotency_key: string;
	readonly instrument_id: number | null;
	readonly net_cash: string;
	readonly note: string;
	readonly price: string;
	readonly quantity: string;
	readonly recorded_at: string;
	readonly replacement_event_type: ManualBusinessEventType | null;
	readonly reverses_event_id: string | null;
	readonly settlement_date: string;
	readonly source: "manual_entry" | "file_import";
	readonly tax: string;
	readonly trade_date: string;
	readonly planned_entry?: string | null | undefined;
	readonly planned_stop?: string | null | undefined;
	readonly planned_target?: string | null | undefined;
	readonly risk_1r?: string | null | undefined;
	readonly tags?: readonly string[] | undefined;
	readonly signal_id?: string | null | undefined;
}

// Keep the journal's exact ROUND_HALF_UP units. In particular, quantity × price
// has eight decimals before rounding to cents. No binary floating point or
// fallback to zero for damaged receipts.
function roundMagnitude(value: bigint, divisor: bigint) {
	return (value + divisor / 2n) / divisor;
}
function decimalParts(input: unknown) {
	if (typeof input !== "string" && typeof input !== "number") return null;
	const value = String(input).trim();
	if (value.length > 128) return null;
	const match = /^([+-]?)(\d*)(?:\.(\d*))?(?:e([+-]?\d+))?$/i.exec(value);
	if (!match || (!match[2] && !match[3])) return null;
	const fraction = match[3] ?? "";
	return {
		raw: BigInt((match[2] ?? "") + fraction),
		negative: match[1] === "-",
		exponent: Number(match[4] ?? 0) - fraction.length,
	};
}
export function positivePlanPrice(input: string | number) {
	if (typeof input === "string" && input.trim() !== input) return null;
	const parts = decimalParts(input);
	if (!parts || parts.negative || !parts.raw || Math.abs(parts.exponent) > 256) return null;
	return parts;
}
// A plan retains the original price. Only its journal posting rounds to four decimals.
export function samePlanPrice(received: string, requested: string | number) {
	if (typeof received !== "string") return false;
	const a = positivePlanPrice(received);
	const b = positivePlanPrice(requested);
	if (!a || !b) return false;
	const precision = Math.min(a.exponent, b.exponent);
	return a.raw * 10n ** BigInt(a.exponent - precision) === b.raw * 10n ** BigInt(b.exponent - precision);
}
function units(input: string | number, scale: number, source: "request" | "receipt" | "nonnegative" = "request") {
	if (source === "receipt" && (typeof input !== "string" || input.trim() !== input)) return null;
	const parts = decimalParts(input);
	if (!parts) return null;
	const { raw, negative, exponent } = parts;
	const shift = scale + exponent;
	if (Math.abs(shift) > 256) return null;
	// HTTP checks quantity, price and charges before ledger quantization.
	if (source === "nonnegative" && negative && raw !== 0n) return null;
	const factor = 10n ** BigInt(Math.abs(shift));
	// Requests are quantized by the ledger. A receipt is already quantized
	// and must describe the exact stored amount, without a second rounding.
	if (source === "receipt" && shift < 0 && raw % factor !== 0n) return null;
	const magnitude = shift >= 0 ? raw * factor : roundMagnitude(raw, factor);
	return negative ? -magnitude : magnitude;
}

// Stored ledger quantities and prices are both precise to four decimals.
export function matchesPositionValue(quantity: string, price: string, cents: bigint, accountCount: number) {
	const shares = units(quantity, 4, "receipt");
	const quote = units(price, 4, "receipt");
	if (shares === null || quote === null || shares < 0n || quote <= 0n || accountCount < 1) return false;
	// The ledger rounds each nonnegative value half up, then sums the cents.
	// Each account adds more than -0.5 and at most +0.5 cents of error.
	const error = cents * 1_000_000n - shares * quote;
	const bound = BigInt(accountCount) * 500_000n;
	return error > -bound && error <= bound;
}

function sameOptional(
	received: string | null | undefined,
	requested: number | string | null | undefined,
	scale: number,
) {
	if (requested == null || received == null) return requested == null && received == null;
	const expected = units(requested, scale);
	return expected !== null && expected === units(received, scale, "receipt");
}
/** Compare one form's canonical values without changing the stored wire payload. */
export function sameManualPosting(left: ManualEventRequest, right: ManualEventRequest) {
	// The exact wire request remains retryable even if validation will reject it.
	if (JSON.stringify(left) === JSON.stringify(right)) return true;
	const signature = (body: ManualEventRequest) => {
		const amounts = postingAmounts(body);
		if (!amounts) return null;
		return JSON.stringify({
			...body,
			price: String(amounts.price),
			quantity: String(amounts.quantity),
			gross_amount: String(amounts.gross),
			fees: String(amounts.fees),
			tax: String(amounts.tax),
		});
	};
	const prior = signature(left);
	return prior !== null && prior === signature(right);
}

type PostingPayload = Omit<ManualEventRequest, "event_type"> & { event_type: ManualBusinessEventType | "reversal" };
type PostingAmounts = Pick<
	PostingPayload,
	"event_type" | "price" | "quantity" | "gross_amount" | "net_cash" | "fees" | "tax"
>;
function postingAmounts(body: PostingAmounts) {
	const quantity = units(body.quantity, 4, "nonnegative"),
		price = units(body.price, 4, "nonnegative");
	const fees = units(body.fees, 2, "nonnegative"),
		tax = units(body.tax, 2, "nonnegative");
	let gross = units(body.gross_amount, 2, "nonnegative");
	if (quantity === null || price === null || gross === null || fees === null || tax === null) return null;
	if (gross === 0n && (body.event_type === "buy" || body.event_type === "sell") && quantity > 0n && price > 0n)
		gross = roundMagnitude(quantity * price, 1000000n);
	return { quantity, price, fees, tax, gross };
}

function postingCashCents(body: PostingAmounts, { gross, fees, tax }: NonNullable<ReturnType<typeof postingAmounts>>) {
	if (body.net_cash != null) return units(body.net_cash, 2);
	if (["opening_cash", "deposit", "interest", "dividend", "sell"].includes(body.event_type)) return gross - fees - tax;
	if (["withdrawal", "fee", "tax", "buy"].includes(body.event_type)) return -gross - fees - tax;
	return 0n;
}

export function ledgerCashCents(value: string) {
	return units(value, 2, "receipt");
}

/** Use the same journal quantization for a confirmed fill and its subsequent receipt. */
export function tradeCashChangeCents(trade: {
	readonly event_type: "buy" | "sell";
	readonly quantity: number;
	readonly price: string;
	readonly fees: string;
	readonly tax: string;
}) {
	if (!Number.isSafeInteger(trade.quantity) || trade.quantity <= 0 || !positivePlanPrice(trade.price)) return null;
	const body = { ...trade, gross_amount: 0, net_cash: null };
	const amounts = postingAmounts(body);
	return amounts && amounts.gross > 0n ? postingCashCents(body, amounts) : null;
}

export function matchesPostingAmounts(event: ManualAccountEvent, body: PostingAmounts) {
	const amounts = postingAmounts(body);
	if (!amounts) return false;
	const { quantity, price, fees, tax, gross } = amounts;
	const cash = postingCashCents(body, amounts);
	return (
		cash !== null &&
		cash === ledgerCashCents(event.net_cash) &&
		gross === units(event.gross_amount, 2, "receipt") &&
		quantity === units(event.quantity, 4, "receipt") &&
		price === units(event.price, 4, "receipt") &&
		fees === units(event.fees, 2, "receipt") &&
		tax === units(event.tax, 2, "receipt")
	);
}

/** Validate the account and outcome before any caller accepts a posting receipt. */
export function matchesPostingReceipt(
	accountId: string,
	receipt: {
		readonly account: { readonly account_id: string; readonly kind: string; readonly currency: string };
		readonly status: string;
	},
) {
	return (
		receipt.account?.account_id === accountId &&
		receipt.account.kind === "manual" &&
		receipt.account.currency === "CNY" &&
		(receipt.status === "created" || receipt.status === "replayed")
	);
}

export function isManualEventHash(hash: unknown): boolean {
	return typeof hash === "string" && /^account-event:sha256:[a-f0-9]{64}$/.test(hash);
}

export function matchesEvent(
	accountId: string,
	event: ManualAccountEvent | null | undefined,
	request: ManualEventRequest | ReverseManualEventRequest,
	corrects?: string,
) {
	const reversal = "reverses_event_id" in request ? request.reverses_event_id : null;
	const body: PostingPayload =
		"event_type" in request
			? request
			: {
					...request,
					event_type: "reversal",
					attachment_refs: [],
					price: 0,
					quantity: 0,
					gross_amount: 0,
					fees: 0,
					tax: 0,
				};
	if (
		!event ||
		event.account_id !== accountId ||
		event.account_kind !== "manual" ||
		event.currency !== "CNY" ||
		event.source !== "manual_entry" ||
		!event.event_id?.trim() ||
		!isManualEventHash(event.event_hash) ||
		event.idempotency_key !== body.idempotency_key ||
		event.event_type !== (corrects ? "correction" : body.event_type) ||
		event.corrects_event_id !== (corrects ?? null) ||
		event.replacement_event_type !== (corrects ? body.event_type : null) ||
		event.reverses_event_id !== reversal
	)
		return false;
	return (
		event.trade_date === body.trade_date &&
		event.settlement_date === body.settlement_date &&
		event.actor === body.actor &&
		event.note === body.note &&
		event.instrument_id === (body.instrument_id ?? null) &&
		event.external_reference === (body.external_reference ?? null) &&
		(event.signal_id ?? null) === (body.signal_id?.trim() ?? null) &&
		(event.executed_at ?? null) === (body.executed_at?.trim() ?? null) &&
		(event.flow_position ?? null) === (body.flow_position ?? null) &&
		JSON.stringify(event.attachment_refs) === JSON.stringify(body.attachment_refs) &&
		JSON.stringify(event.tags ?? []) === JSON.stringify([...new Set(body.tags?.map((t) => t.trim()))]) &&
		matchesPostingAmounts(event, body) &&
		sameOptional(event.planned_entry, body.planned_entry, 4) &&
		sameOptional(event.planned_stop, body.planned_stop, 4) &&
		sameOptional(event.planned_target, body.planned_target, 4) &&
		sameOptional(event.risk_1r, body.risk_1r, 2)
	);
}
