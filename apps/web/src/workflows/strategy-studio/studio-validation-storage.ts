import type { StudioValidationInputs } from "@/features/strategies";
import { isValidIsoCalendarDate } from "@/lib/iso-calendar-date";

export interface StudioTicket extends StudioValidationInputs {
	readonly strategyId: string;
	readonly key: string;
	readonly runId: string | null;
}

const slot = (id: string) => `ditto.studio.validation.v1.${id}`;

function record(input: unknown): input is Record<string, unknown> {
	return input !== null && typeof input === "object" && !Array.isArray(input);
}

function parse(raw: string, id: string): StudioTicket {
	const item: unknown = JSON.parse(raw);
	if (!record(item)) throw new Error("终验记录格式无效");
	const { strategyId, key, runId, phase } = item;
	// Early v1 records used the request body spelling. Never combine two
	// versions of a submission, even when one of their values is invalid.
	const legacy = "strategy_version" in item;
	const field = (current: string, prior: string) => {
		if ((legacy ? current : prior) in item) throw new Error("终验记录字段冲突");
		return item[legacy ? prior : current];
	};
	const strategyVersion = field("strategyVersion", "strategy_version");
	const expectedSpecHash = field("expectedSpecHash", "expected_spec_hash");
	const startDate = field("startDate", "start_date");
	const endDate = field("endDate", "end_date");
	const asOfDate = field("asOfDate", "as_of_date");
	const initialCash = field("initialCash", "initial_cash");
	if (
		strategyId !== id ||
		typeof key !== "string" ||
		!key.trim() ||
		!(runId === null || (typeof runId === "string" && /^[a-zA-Z0-9_-]+$/.test(runId))) ||
		typeof strategyVersion !== "number" ||
		!Number.isSafeInteger(strategyVersion) ||
		strategyVersion <= 0 ||
		typeof expectedSpecHash !== "string" ||
		!expectedSpecHash.trim() ||
		typeof startDate !== "string" ||
		!isValidIsoCalendarDate(startDate) ||
		typeof endDate !== "string" ||
		!isValidIsoCalendarDate(endDate) ||
		startDate > endDate ||
		typeof asOfDate !== "string" ||
		!isValidIsoCalendarDate(asOfDate) ||
		!(phase === "PRE_OPEN" || phase === "POST_CLOSE") ||
		typeof initialCash !== "number" ||
		!Number.isFinite(initialCash) ||
		initialCash <= 0
	)
		throw new Error("终验记录与策略不符");
	return {
		strategyId,
		key,
		runId,
		strategyVersion,
		expectedSpecHash,
		startDate,
		endDate,
		asOfDate,
		phase,
		initialCash,
	};
}

export function restoreStudioTicket(strategyId: string) {
	try {
		const raw = window.localStorage.getItem(slot(strategyId));
		return { ticket: raw === null ? null : parse(raw, strategyId), error: null };
	} catch {
		return { ticket: null, error: "无法读取上次终验记录。请先在回测目录核对任务，并检查本地存储。" };
	}
}

/** Compare the previous intent so a late receipt never replaces a newer run. */
export function saveStudioTicket(strategyId: string, previous: StudioTicket | null, next: StudioTicket | null) {
	const { ticket, error } = restoreStudioTicket(strategyId);
	if (error || ticket?.key !== previous?.key || ticket?.runId !== previous?.runId) return false;
	try {
		if (next) window.localStorage.setItem(slot(strategyId), JSON.stringify(next));
		else window.localStorage.removeItem(slot(strategyId));
		return true;
	} catch {
		return false;
	}
}
