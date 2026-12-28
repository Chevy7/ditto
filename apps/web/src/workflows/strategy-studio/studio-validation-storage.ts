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
	const {
		strategyId,
		key,
		runId,
		strategy_version,
		expected_spec_hash,
		start_date,
		end_date,
		as_of_date,
		phase,
		initial_cash,
	} = item;
	if (
		strategyId !== id ||
		typeof key !== "string" ||
		!key.trim() ||
		!(runId === null || (typeof runId === "string" && /^[a-zA-Z0-9_-]+$/.test(runId))) ||
		typeof strategy_version !== "number" ||
		!Number.isSafeInteger(strategy_version) ||
		strategy_version <= 0 ||
		typeof expected_spec_hash !== "string" ||
		!expected_spec_hash.trim() ||
		typeof start_date !== "string" ||
		!isValidIsoCalendarDate(start_date) ||
		typeof end_date !== "string" ||
		!isValidIsoCalendarDate(end_date) ||
		start_date > end_date ||
		typeof as_of_date !== "string" ||
		!isValidIsoCalendarDate(as_of_date) ||
		!(phase === "PRE_OPEN" || phase === "POST_CLOSE") ||
		typeof initial_cash !== "number" ||
		!Number.isFinite(initial_cash) ||
		initial_cash <= 0
	)
		throw new Error("终验记录与策略不符");
	return {
		strategyId,
		key,
		runId,
		strategy_version,
		expected_spec_hash,
		start_date,
		end_date,
		as_of_date,
		phase,
		initial_cash,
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
