import { useMemo, useState } from "react";
import { type DraftScopeKey, readScopedSessionDraft, writeScopedSessionDraft } from "@/lib/scoped-session-draft";
import { isTradeCharge } from "../model/pending-plan-receipt";

type BookingDraft = { fees: string; tax: string; executedAt: string | null };

function readBookingDraft(scope: DraftScopeKey) {
	const { draft, storageUnprotected, staleOriginNotice } = readScopedSessionDraft<unknown>(scope);
	if (storageUnprotected || staleOriginNotice) {
		return {
			fees: "",
			tax: "",
			executedAt: staleOriginNotice ? null : "",
			storageUnprotected,
			notice: staleOriginNotice
				? "计划版本或业务时点已变，请重新核对本笔时刻和费税。"
				: "未能读取本笔时刻和费税，请重新输入。",
		};
	}
	if (!draft) return { fees: "0.00", tax: "0.00", executedAt: null, storageUnprotected, notice: null };
	const value = draft.payload;
	if (
		value &&
		typeof value === "object" &&
		"fees" in value &&
		"tax" in value &&
		"executedAt" in value &&
		(value.executedAt === null || typeof value.executedAt === "string") &&
		typeof value.fees === "string" &&
		typeof value.tax === "string"
	) {
		return { fees: value.fees, tax: value.tax, executedAt: value.executedAt, storageUnprotected, notice: null };
	}
	return { fees: "", tax: "", executedAt: "", storageUnprotected, notice: "本笔时刻和费税草稿无效，请重新输入。" };
}

/** Time and charges belong to a specific confirmed leg, never to the sizing estimate or next leg. */
export function usePendingBookingDraft(draftScope: DraftScopeKey, origin: string) {
	const scope = useMemo(
		() => ({
			...draftScope,
			task: `signal-plan-booking:${JSON.stringify([draftScope.accountId, draftScope.objectId])}`,
		}),
		[draftScope],
	);
	const saved = useMemo(() => readBookingDraft(scope), [scope]);
	const [edit, setEdit] = useState<(BookingDraft & { scope: DraftScopeKey; storageUnprotected: boolean }) | null>(null);
	const current = edit?.scope === scope ? edit : null;
	const { fees, tax, executedAt, storageUnprotected } = current ?? saved;
	const update = (field: keyof BookingDraft, value: string) => {
		const next = { fees, tax, executedAt, [field]: value };
		const result = writeScopedSessionDraft(scope, next, origin);
		setEdit({ ...next, scope, storageUnprotected: result.storageUnprotected });
	};
	return {
		fees,
		tax,
		executedAt,
		valid: isTradeCharge(fees) && isTradeCharge(tax),
		update,
		storageUnprotected,
		scope,
		notice: current ? null : saved.notice,
	};
}
