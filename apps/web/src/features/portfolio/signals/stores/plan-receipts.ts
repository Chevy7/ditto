import { create } from "zustand";
import { positivePlanPrice } from "@/entities/account";
import { isValidIsoCalendarDate } from "@/lib/iso-calendar-date";
import {
	type FillReceipt,
	isTradeCharge,
	type LedgerReceipt,
	type PendingPlanReceipt,
} from "../model/pending-plan-receipt";

const slot = "ditto.signal-plan.receipts.v1";
type Receipts = ReadonlyMap<string, PendingPlanReceipt>;
interface State {
	readonly pending: Receipts;
	readonly storage: "ok" | "unread" | "unavailable" | "invalid";
}

function positiveInt(n: unknown): n is number {
	return typeof n === "number" && Number.isSafeInteger(n) && n > 0;
}

function isReceipt(value: unknown): value is LedgerReceipt | FillReceipt {
	if (
		!value ||
		typeof value !== "object" ||
		!("kind" in value) ||
		!("planId" in value) ||
		typeof value.planId !== "string" ||
		!value.planId.trim() ||
		!("version" in value) ||
		!positiveInt(value.version)
	)
		return false;
	if (value.kind === "ledger") {
		if (
			!("key" in value) ||
			typeof value.key !== "string" ||
			!value.key.trim() ||
			("eventId" in value && (typeof value.eventId !== "string" || !value.eventId.trim())) ||
			!("targetLegId" in value)
		)
			return false;
		if (value.targetLegId !== null) return typeof value.targetLegId === "string" && !!value.targetLegId.trim();
		if (
			!("legSequence" in value) ||
			!positiveInt(value.legSequence) ||
			!("fees" in value) ||
			!isTradeCharge(value.fees) ||
			!("tax" in value) ||
			!isTradeCharge(value.tax) ||
			!("price" in value) ||
			typeof value.price !== "string"
		)
			return false;
	} else if (
		(value.kind !== "create" && value.kind !== "confirm") ||
		!("draftVersion" in value) ||
		!(value.draftVersion === 0 || positiveInt(value.draftVersion)) ||
		!("price" in value) ||
		typeof value.price !== "number"
	)
		return false;
	return (
		positivePlanPrice(value.price) !== null &&
		"shares" in value &&
		positiveInt(value.shares) &&
		"executedAt" in value &&
		typeof value.executedAt === "string" &&
		/^(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d$/.test(value.executedAt)
	);
}

function readReceipts(): State {
	const invalid: State = { pending: new Map(), storage: "invalid" };
	let raw: string | null;
	try {
		raw = sessionStorage.getItem(slot);
	} catch {
		return { pending: new Map(), storage: "unread" };
	}
	const pending = new Map<string, PendingPlanReceipt>();
	if (raw === null) return { pending, storage: "ok" };
	try {
		const entries: unknown = JSON.parse(raw);
		if (!Array.isArray(entries)) return invalid;
		for (const entry of entries) {
			if (!Array.isArray(entry) || entry.length !== 2) return invalid;
			const [key, value] = entry;
			if (typeof key !== "string" || pending.has(key) || !isReceipt(value)) return invalid;
			const parts: unknown = JSON.parse(key);
			if (
				!Array.isArray(parts) ||
				parts.length !== 3 ||
				parts.some((x) => typeof x !== "string" || !x.trim()) ||
				!isValidIsoCalendarDate(parts[1]) ||
				JSON.stringify(parts) !== key
			)
				return invalid;
			pending.set(key, value);
		}
		return { pending, storage: "ok" };
	} catch {
		return invalid;
	}
}

// Keep callbacks live across route changes. On refresh only the original intent survives,
// never an in-flight flag, a replay instruction or a claim that a fill was accepted.
export const usePlanReceipts = create<State>(readReceipts);

export function retryPlanReceipts() {
	usePlanReceipts.setState((state) => (state.storage === "unread" ? readReceipts() : state));
}

export function updatePlanReceipt(key: string, value: PendingPlanReceipt | null) {
	usePlanReceipts.setState((state) => {
		// Never replace an unread slot with an empty in-memory view. A failed write,
		// in contrast, leaves memory authoritative for this tab.
		const source = state.storage === "unread" ? readReceipts() : state;
		if (source.storage === "invalid" || source.storage === "unread") return source;
		if (state.storage === "unread" && source.pending.has(key)) return source;
		const pending = new Map(source.pending);
		if (value) pending.set(key, value);
		else pending.delete(key);
		try {
			if (pending.size) {
				const saved = Array.from(pending, ([id, row]) => [id, row.kind === "submitting" ? row.intent : row]);
				sessionStorage.setItem(slot, JSON.stringify(saved));
			} else {
				sessionStorage.removeItem(slot);
			}
			return { pending, storage: "ok" };
		} catch {
			return { pending, storage: "unavailable" };
		}
	});
}
