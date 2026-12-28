import type { VerifiedRerun } from "../types";

export interface RecoveryIntent {
	readonly key: string;
	readonly rerun: VerifiedRerun | null;
	readonly child: string | null;
}

export function isRerunFingerprint(value: unknown): value is string {
	return typeof value === "string" && /^[0-9a-f]{64}$/.test(value);
}

export function isChildRun(value: unknown, parent: string): value is string {
	return (
		typeof value === "string" &&
		!!value &&
		value === value.trim() &&
		value !== parent &&
		value !== "." &&
		value !== ".." &&
		!/[/\\]/.test(value)
	);
}

export function readRecovery(storageKey: string, parent: string, completed: boolean): RecoveryIntent | null {
	const raw = sessionStorage.getItem(storageKey);
	if (!raw) return null;
	const params = new URLSearchParams(raw);
	const key = params.get("key");
	const child = params.get("runId");
	if (!key?.trim() || (child !== null && !isChildRun(child, parent))) throw new Error("无法识别复算回执。");
	if (!completed) return { key, child, rerun: null };
	const mode = params.get("mode");
	const generation = Number(params.get("generation"));
	const fingerprint = params.get("fingerprint");
	if (
		(mode !== "modified_rerun" && mode !== "reproduce") ||
		!Number.isSafeInteger(generation) ||
		generation <= 0 ||
		!isRerunFingerprint(fingerprint)
	)
		throw new Error("无法识别已提交的复算条件。");
	return { key, child, rerun: { mode, generation, fingerprint } };
}

export function saveRecovery(storageKey: string, intent: RecoveryIntent) {
	const saved = new URLSearchParams({ key: intent.key });
	if (intent.child) saved.set("runId", intent.child);
	if (intent.rerun) {
		saved.set("mode", intent.rerun.mode);
		saved.set("generation", String(intent.rerun.generation));
		saved.set("fingerprint", intent.rerun.fingerprint);
	}
	sessionStorage.setItem(storageKey, saved.toString());
}
