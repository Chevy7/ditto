import { readScopedSessionDraft, writeScopedSessionDraft } from "@/lib/scoped-session-draft";
import type { SignalReceipt } from "./signal-receipt";
import type { OrderProposal, SignalPlanParams } from "./signals-view-model";

export interface ReviewLine {
	readonly signalId: string;
	readonly instrumentId: number;
	readonly planId: string | null;
	readonly version: number | null;
	readonly proposal: OrderProposal | null;
	readonly excluded: boolean;
	readonly localPlan?: SignalPlanParams;
}

interface Sizing {
	readonly riskPct: string;
	readonly capitalOverride: string | null;
}
export interface BasketReview {
	readonly lines: readonly ReviewLine[];
	readonly feePercent: string;
	readonly sizing?: Sizing;
}

function positive(value: unknown): value is string {
	return typeof value === "string" && Number.isFinite(Number(value)) && Number(value) > 0;
}
function isSizing(value: unknown): value is Sizing {
	return (
		!!value &&
		typeof value === "object" &&
		"riskPct" in value &&
		positive(value.riskPct) &&
		Number(value.riskPct) <= 20 &&
		"capitalOverride" in value &&
		(value.capitalOverride === null || positive(value.capitalOverride))
	);
}
function isLocalPlan(value: unknown): value is SignalPlanParams {
	return (
		!!value &&
		typeof value === "object" &&
		"entry" in value &&
		positive(value.entry) &&
		"stop" in value &&
		positive(value.stop) &&
		"target" in value &&
		(value.target === "" || positive(value.target))
	);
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
		((value.planId === null && value.version === null && "localPlan" in value && isLocalPlan(value.localPlan)) ||
			(!("localPlan" in value) &&
				typeof value.planId === "string" &&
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
export function readBasketReview(receipt: SignalReceipt | undefined): BasketReview | null {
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
	const sizing = "sizing" in data ? data.sizing : undefined;
	// Old unplanned lines did not record the sizing inputs. Never reprice them on return.
	if (sizing !== undefined && !isSizing(sizing)) return null;
	if (!sizing && rows.some((row) => row.planId === null)) return null;
	return { lines: rows, feePercent: data.feePercent, ...(sizing ? { sizing } : {}) };
}

export function saveBasketReview(
	receipt: SignalReceipt,
	lines: readonly ReviewLine[],
	feePercent = DEFAULT_FEE_PERCENT,
	sizing?: Sizing,
) {
	if (!receipt.reviewKey) return true;
	return writeScopedSessionDraft(scope(receipt), { lines, feePercent, sizing }, "信号试算").ok;
}
