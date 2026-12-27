import { create } from "zustand";
import type { InstrumentAutocompleteOption } from "@/components/data";
import {
	clearScopedSessionDraftIfMatching,
	readScopedSessionDraft,
	writeScopedSessionDraft,
} from "@/lib/scoped-session-draft";
import type { ManualBusinessEventType } from "../../api/manual-accounts";

export type ManualDraftDirection = "buy" | "sell" | "deposit" | "withdraw";

export interface ManualEventDraftSnapshot {
	readonly eventType: ManualBusinessEventType;
	readonly tradeDate: string;
	readonly executedAt: string;
	readonly settlementDate: string;
	readonly instrument: InstrumentAutocompleteOption | null;
	readonly quantity: string;
	readonly price: string;
	readonly grossAmount: string;
	readonly fees: string;
	readonly tax: string;
	readonly note: string;
	readonly attachmentRefs: readonly string[];
	readonly externalReference: string;
	readonly flowPosition: string;
	readonly plannedEntry: string;
	readonly plannedStop: string;
	readonly plannedTarget: string;
	readonly risk1r: string;
	readonly tags: readonly string[];
}

export interface IncomingManualPlanDraft {
	readonly side: "buy" | "sell";
	readonly instrumentId: number;
	readonly tsCode: string;
	readonly name: string;
	readonly price?: number | undefined;
	readonly stop?: number | undefined;
	readonly target?: number | undefined;
	readonly quantity?: number | undefined;
	readonly note?: string | undefined;
}

export const MANUAL_DRAFT_TABS: readonly {
	readonly id: ManualDraftDirection;
	readonly label: string;
	readonly eventType: ManualBusinessEventType;
}[] = [
	{ id: "buy", label: "买入", eventType: "buy" },
	{ id: "sell", label: "卖出", eventType: "sell" },
	{ id: "deposit", label: "转入", eventType: "deposit" },
	{ id: "withdraw", label: "转出", eventType: "withdrawal" },
];

export function toManualDraftDirection(eventType: ManualBusinessEventType): ManualDraftDirection | null {
	if (eventType === "buy") return "buy";
	if (eventType === "sell") return "sell";
	if (eventType === "deposit") return "deposit";
	if (eventType === "withdrawal") return "withdraw";
	return null;
}

export function fromManualDraftDirection(dir: ManualDraftDirection): ManualBusinessEventType {
	if (dir === "withdraw") return "withdrawal";
	return dir;
}

export function isManualDraftPopulated(draft: ManualEventDraftSnapshot | undefined | null): boolean {
	if (!draft) return false;
	return Boolean(
		draft.instrument !== null ||
			draft.quantity.trim() ||
			draft.price.trim() ||
			draft.grossAmount.trim() ||
			draft.fees.trim() ||
			draft.tax.trim() ||
			draft.note.trim() ||
			draft.externalReference.trim() ||
			draft.plannedEntry.trim() ||
			draft.plannedStop.trim() ||
			draft.plannedTarget.trim() ||
			draft.risk1r.trim() ||
			draft.executedAt.trim() ||
			draft.tags.length > 0 ||
			draft.attachmentRefs.length > 0,
	);
}

// Only one unsettled, explicitly submitted intent per live account and day.
// Its wire payload is compared before reuse. It is never sent from storage.
export interface ManualPosting {
	readonly key: string;
	readonly form: ManualEventDraftSnapshot;
	readonly payload: string;
}

function postingScope(accountId: string, clockKey: string) {
	return { task: `manual-posting-${encodeURIComponent(accountId)}-${clockKey}`, accountId, clockKey, version: 1 };
}

interface ManualDraftsStoreState {
	readonly pending: Readonly<Record<string, ManualPosting | null>>;
	peekPosting: (
		accountId: string,
		clockKey: string,
	) => { readonly posting: ManualPosting | null; readonly storageUnprotected: boolean };
	startPosting: (accountId: string, clockKey: string, intent: ManualPosting) => boolean;
	endPosting: (accountId: string, clockKey: string, key: string) => void;
	readonly draftsByAccount: Readonly<Record<string, Partial<Record<ManualDraftDirection, ManualEventDraftSnapshot>>>>;
	readonly draftsByScope: Readonly<Record<string, Partial<Record<ManualDraftDirection, ManualEventDraftSnapshot>>>>;
	readonly storageUnprotected: boolean;
	setDraft: (accountId: string, dir: ManualDraftDirection, draft: ManualEventDraftSnapshot, clockKey?: string) => void;
	getScopedDraft: (
		accountId: string,
		dir: ManualDraftDirection,
		clockKey?: string,
	) => {
		readonly draft: ManualEventDraftSnapshot | null;
		readonly staleOriginNotice: string | null;
		readonly storageUnprotected: boolean;
	};
	getScopedAccountDrafts: (
		accountId: string,
		clockKey?: string,
	) => Partial<Record<ManualDraftDirection, ManualEventDraftSnapshot>>;
	clearDraft: (accountId: string, dir: ManualDraftDirection, clockKey?: string) => void;
	resetAll: () => void;
}

function buildManualScope(accountId: string, dir: ManualDraftDirection, clockKey?: string) {
	return {
		task: `manual-draft-${dir}`,
		accountId,
		objectId: dir,
		clockKey: clockKey ?? "default",
		version: 1,
	};
}

export function buildManualClockBucketKey(accountId: string, clockKey?: string): string {
	return `${accountId}::${clockKey ?? "default"}`;
}

export const useManualDraftsStore = create<ManualDraftsStoreState>((set, get) => ({
	draftsByAccount: {},
	draftsByScope: {},
	storageUnprotected: false,
	pending: {},
	peekPosting: (accountId, clockKey) => {
		const scope = postingScope(accountId, clockKey);
		const cached = get().pending[scope.task];
		if (cached !== undefined) return { posting: cached, storageUnprotected: get().storageUnprotected };
		const read = readScopedSessionDraft<ManualPosting>(scope);
		return { posting: read.draft?.payload ?? null, storageUnprotected: read.storageUnprotected };
	},
	startPosting: (accountId, clockKey, intent) => {
		const existing = get().peekPosting(accountId, clockKey).posting;
		if (existing && (existing.key !== intent.key || existing.payload !== intent.payload)) return false;
		const scope = postingScope(accountId, clockKey);
		const result = writeScopedSessionDraft(scope, intent, accountId);
		set((state) => ({
			pending: { ...state.pending, [scope.task]: intent },
			storageUnprotected: result.storageUnprotected,
		}));
		return true;
	},
	endPosting: (accountId, clockKey, key) => {
		if (get().peekPosting(accountId, clockKey).posting?.key !== key) return;
		const scope = postingScope(accountId, clockKey);
		clearScopedSessionDraftIfMatching(scope);
		set((state) => ({ pending: { ...state.pending, [scope.task]: null } }));
	},
	setDraft: (accountId, dir, draft, clockKey) => {
		const effectiveClockKey = clockKey ?? draft.tradeDate;
		const bucketKey = buildManualClockBucketKey(accountId, effectiveClockKey);
		const res = writeScopedSessionDraft(
			buildManualScope(accountId, dir, effectiveClockKey),
			draft,
			`${accountId} · ${dir} (${draft.tradeDate})`,
		);
		set((state) => ({
			storageUnprotected: res.storageUnprotected,
			draftsByAccount: {
				...state.draftsByAccount,
				[accountId]: {
					...state.draftsByAccount[accountId],
					[dir]: draft,
				},
			},
			draftsByScope: {
				...state.draftsByScope,
				[bucketKey]: {
					...state.draftsByScope[bucketKey],
					[dir]: draft,
				},
			},
		}));
	},
	getScopedAccountDrafts: (accountId, clockKey) => {
		const bucketKey = buildManualClockBucketKey(accountId, clockKey);
		return get().draftsByScope[bucketKey] ?? {};
	},
	getScopedDraft: (accountId, dir, clockKey) => {
		const bucketKey = buildManualClockBucketKey(accountId, clockKey);
		const mem = get().draftsByScope[bucketKey]?.[dir];
		if (mem) {
			return { draft: mem, staleOriginNotice: null, storageUnprotected: false };
		}
		const read = readScopedSessionDraft<ManualEventDraftSnapshot>(buildManualScope(accountId, dir, clockKey));
		if (read.draft) {
			return { draft: read.draft.payload, staleOriginNotice: null, storageUnprotected: read.storageUnprotected };
		}
		if (read.staleOriginNotice) {
			return { draft: null, staleOriginNotice: read.staleOriginNotice, storageUnprotected: read.storageUnprotected };
		}
		return { draft: null, staleOriginNotice: null, storageUnprotected: read.storageUnprotected };
	},
	clearDraft: (accountId, dir, clockKey) => {
		const effectiveClockKey = clockKey ?? get().draftsByAccount[accountId]?.[dir]?.tradeDate ?? undefined;
		clearScopedSessionDraftIfMatching(buildManualScope(accountId, dir, effectiveClockKey));
		set((state) => {
			const bucketKey = buildManualClockBucketKey(accountId, effectiveClockKey);
			const existingScope = state.draftsByScope[bucketKey];
			const existingAccount = state.draftsByAccount[accountId];
			const nextByScope =
				existingScope && dir in existingScope
					? (() => {
							const copy: Partial<Record<ManualDraftDirection, ManualEventDraftSnapshot>> = { ...existingScope };
							delete copy[dir];
							return { ...state.draftsByScope, [bucketKey]: copy };
						})()
					: state.draftsByScope;
			const shouldClearAccount =
				existingAccount &&
				dir in existingAccount &&
				(!effectiveClockKey || existingAccount[dir]?.tradeDate === effectiveClockKey);
			const nextByAccount = shouldClearAccount
				? (() => {
						const copy: Partial<Record<ManualDraftDirection, ManualEventDraftSnapshot>> = { ...existingAccount };
						delete copy[dir];
						return { ...state.draftsByAccount, [accountId]: copy };
					})()
				: state.draftsByAccount;
			if (nextByScope === state.draftsByScope && nextByAccount === state.draftsByAccount) {
				return state;
			}
			return {
				draftsByAccount: nextByAccount,
				draftsByScope: nextByScope,
			};
		});
	},
	resetAll: () => set({ pending: {}, draftsByAccount: {}, draftsByScope: {}, storageUnprotected: false }),
}));
