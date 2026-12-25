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

interface ManualDraftsStoreState {
	readonly draftsByAccount: Readonly<Record<string, Partial<Record<ManualDraftDirection, ManualEventDraftSnapshot>>>>;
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

export const useManualDraftsStore = create<ManualDraftsStoreState>((set, get) => ({
	draftsByAccount: {},
	storageUnprotected: false,
	setDraft: (accountId, dir, draft, clockKey) => {
		const res = writeScopedSessionDraft(
			buildManualScope(accountId, dir, clockKey ?? draft.tradeDate),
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
		}));
	},
	getScopedDraft: (accountId, dir, clockKey) => {
		const mem = get().draftsByAccount[accountId]?.[dir];
		const read = readScopedSessionDraft<ManualEventDraftSnapshot>(buildManualScope(accountId, dir, clockKey));
		if (read.draft) {
			return { draft: read.draft.payload, staleOriginNotice: null, storageUnprotected: read.storageUnprotected };
		}
		if (read.staleOriginNotice) {
			return { draft: null, staleOriginNotice: read.staleOriginNotice, storageUnprotected: read.storageUnprotected };
		}
		if (mem && (!clockKey || mem.tradeDate === clockKey)) {
			return { draft: mem, staleOriginNotice: null, storageUnprotected: read.storageUnprotected };
		}
		return { draft: null, staleOriginNotice: null, storageUnprotected: read.storageUnprotected };
	},
	clearDraft: (accountId, dir, clockKey) => {
		const existingDraft = get().draftsByAccount[accountId]?.[dir];
		clearScopedSessionDraftIfMatching(buildManualScope(accountId, dir, clockKey ?? existingDraft?.tradeDate));
		set((state) => {
			const existing = state.draftsByAccount[accountId];
			if (!existing || !(dir in existing)) return state;
			const nextAccountDrafts: Partial<Record<ManualDraftDirection, ManualEventDraftSnapshot>> = { ...existing };
			delete nextAccountDrafts[dir];
			return {
				draftsByAccount: {
					...state.draftsByAccount,
					[accountId]: nextAccountDrafts,
				},
			};
		});
	},
	resetAll: () => set({ draftsByAccount: {}, storageUnprotected: false }),
}));
