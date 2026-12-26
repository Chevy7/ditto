import { readScopedSessionDraft, writeScopedSessionDraft } from "@/lib/scoped-session-draft";
import type { SignalReceipt } from "./signal-receipt";
import type { OrderProposal } from "./signals-view-model";

export interface ReviewLine {
	readonly signalId: string;
	readonly instrumentId: number;
	readonly planId: string | null;
	readonly version: number | null;
	readonly proposal: OrderProposal | null;
	readonly excluded: boolean;
}

function isProposal(value: unknown): value is OrderProposal {
	return (
		typeof value === "object" &&
		value !== null &&
		"planId" in value &&
		typeof value.planId === "string" &&
		value.planId.trim().length > 0 &&
		"version" in value &&
		typeof value.version === "number" &&
		Number.isSafeInteger(value.version) &&
		value.version > 0 &&
		"shares" in value &&
		typeof value.shares === "number" &&
		Number.isSafeInteger(value.shares) &&
		value.shares > 0 &&
		"stop" in value &&
		(value.stop === null ||
			(typeof value.stop === "string" && /^\d+(\.\d{1,3})?$/.test(value.stop) && Number(value.stop) > 0))
	);
}
function isLine(value: unknown): value is ReviewLine {
	if (!value || typeof value !== "object") return false;
	return (
		"signalId" in value &&
		typeof value.signalId === "string" &&
		value.signalId.trim().length > 0 &&
		"instrumentId" in value &&
		typeof value.instrumentId === "number" &&
		Number.isSafeInteger(value.instrumentId) &&
		value.instrumentId > 0 &&
		"excluded" in value &&
		typeof value.excluded === "boolean" &&
		"planId" in value &&
		"version" in value &&
		((value.planId === null && value.version === null) ||
			(typeof value.planId === "string" &&
				typeof value.version === "number" &&
				Number.isSafeInteger(value.version) &&
				value.version > 0)) &&
		"proposal" in value &&
		(value.proposal === null ||
			(isProposal(value.proposal) &&
				value.proposal.planId === value.planId &&
				value.proposal.version === value.version))
	);
}
function scope(r: SignalReceipt) {
	return {
		task: "signal-basket",
		accountId: r.accountId,
		objectId: JSON.stringify([r.signalDate, r.reviewKey, r.selectedIds ?? []]),
		clockKey: JSON.stringify([r.date, r.phase, !!r.historical]),
		version: r.generation,
	};
}

export function isFeePercent(value: string): boolean {
	const trimmed = value.trim();
	return /^\d{1,3}(?:\.\d{1,4})?$/.test(trimmed) && Number(trimmed) <= 100;
}

export const DEFAULT_FEE_PERCENT = "0.03";
export function readBasketReview(receipt: SignalReceipt | undefined) {
	if (!receipt?.reviewKey) return { lines: [], feePercent: DEFAULT_FEE_PERCENT };
	const { draft } = readScopedSessionDraft<unknown>(scope(receipt));
	const data = draft?.payload;
	if (
		!data ||
		typeof data !== "object" ||
		!("lines" in data) ||
		!("feePercent" in data) ||
		typeof data.feePercent !== "string" ||
		!isFeePercent(data.feePercent)
	)
		return null;
	const rows = data.lines;
	if (!Array.isArray(rows) || !rows.every(isLine)) return null;
	const byId = new Map(rows.map((row) => [row.signalId, row]));
	if (byId.size !== rows.length || receipt.selectedIds?.some((id) => !byId.has(id))) return null;
	return { lines: rows, feePercent: data.feePercent };
}

export function saveBasketReview(
	receipt: SignalReceipt,
	lines: readonly ReviewLine[],
	feePercent = DEFAULT_FEE_PERCENT,
) {
	if (!receipt.reviewKey) return true;
	return writeScopedSessionDraft(scope(receipt), { lines, feePercent }, "信号试算").ok;
}
