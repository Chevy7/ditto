/**
 * Scoped sessionStorage draft persistence isolated by (task, accountId, objectId, clockKey, version).
 *
 * Guarantees:
 * - Never replays a draft saved for a different account, clock date/phase, object, or version.
 * - Exposes `storageUnprotected` explicitly when sessionStorage throws (never silent swallow).
 * - Clears only the exact matching version on submit or explicit reset.
 */

export interface DraftScopeKey {
	readonly task: string;
	readonly accountId?: string | null | undefined;
	readonly objectId?: string | null | undefined;
	readonly clockKey?: string | null | undefined;
	readonly version?: string | number | null | undefined;
}

export interface StoredDraftEnvelope<T> {
	readonly scopeSignature: string;
	readonly originLabel: string;
	readonly savedAt: string;
	readonly payload: T;
}

export interface DraftReadResult<T> {
	readonly draft: StoredDraftEnvelope<T> | null;
	readonly staleOriginNotice: string | null;
	readonly storageUnprotected: boolean;
}

const STORAGE_PREFIX = "ditto.scoped-draft.v1:";

export function buildDraftTaskSlot(task: string): string {
	return `${STORAGE_PREFIX}${task}`;
}

export function buildDraftScopeSignature(scope: DraftScopeKey): string {
	return [
		scope.task,
		scope.accountId ?? "none",
		scope.objectId ?? "none",
		scope.clockKey ?? "live",
		scope.version === null || scope.version === undefined ? "v0" : String(scope.version),
	].join("|");
}

function getStorage(): Storage | null {
	if (typeof window === "undefined") return null;
	try {
		return window.sessionStorage;
	} catch {
		return null;
	}
}

export function readScopedSessionDraft<T>(scope: DraftScopeKey): DraftReadResult<T> {
	const storage = getStorage();
	if (!storage) {
		return { draft: null, staleOriginNotice: null, storageUnprotected: true };
	}
	try {
		const raw = storage.getItem(buildDraftTaskSlot(scope.task));
		if (raw === null) {
			return { draft: null, staleOriginNotice: null, storageUnprotected: false };
		}
		const parsed = JSON.parse(raw) as Partial<StoredDraftEnvelope<T>>;
		if (!parsed || typeof parsed.scopeSignature !== "string" || parsed.payload === undefined) {
			return { draft: null, staleOriginNotice: null, storageUnprotected: true };
		}
		const expected = buildDraftScopeSignature(scope);
		if (parsed.scopeSignature !== expected) {
			return {
				draft: null,
				staleOriginNotice: `检测到来自 ${parsed.originLabel ?? parsed.scopeSignature} 的旧未提交草稿，已隔离保护且未自动套用至当前对象`,
				storageUnprotected: false,
			};
		}
		return {
			draft: parsed as StoredDraftEnvelope<T>,
			staleOriginNotice: null,
			storageUnprotected: false,
		};
	} catch {
		return { draft: null, staleOriginNotice: null, storageUnprotected: true };
	}
}

export function writeScopedSessionDraft<T>(
	scope: DraftScopeKey,
	payload: T,
	originLabel: string,
): { readonly ok: boolean; readonly storageUnprotected: boolean } {
	const storage = getStorage();
	if (!storage) {
		return { ok: false, storageUnprotected: true };
	}
	const envelope: StoredDraftEnvelope<T> = {
		scopeSignature: buildDraftScopeSignature(scope),
		originLabel,
		savedAt: new Date().toISOString(),
		payload,
	};
	try {
		storage.setItem(buildDraftTaskSlot(scope.task), JSON.stringify(envelope));
		return { ok: true, storageUnprotected: false };
	} catch {
		return { ok: false, storageUnprotected: true };
	}
}

export function clearScopedSessionDraftIfMatching(scope: DraftScopeKey): boolean {
	const storage = getStorage();
	if (!storage) return false;
	const key = buildDraftTaskSlot(scope.task);
	try {
		const raw = storage.getItem(key);
		if (!raw) return false;
		const parsed = JSON.parse(raw) as Partial<StoredDraftEnvelope<unknown>>;
		if (parsed?.scopeSignature === buildDraftScopeSignature(scope)) {
			storage.removeItem(key);
			return true;
		}
		return false;
	} catch {
		return false;
	}
}
