import { isValidIsoCalendarDate } from "@/lib/iso-calendar-date";
import type { QueryClockPhase } from "./query-clock-store";

export type DecisionContextAnomalyKind =
	| "invalid_date"
	| "missing_phase"
	| "duplicate_param_conflict"
	| "invalid_return_to";

export interface DecisionContextAnomaly {
	readonly kind: DecisionContextAnomalyKind;
	readonly field: string;
	readonly rawValue: string;
	readonly message: string;
}

export interface ParsedDecisionContext {
	readonly accountId?: string | undefined;
	readonly planId?: string | undefined;
	readonly planVersion?: number | undefined;
	readonly asOfDate?: string | undefined;
	readonly observeDate?: string | undefined;
	readonly lakeGenerationId?: number | undefined;
	readonly basisCloseDate?: string | undefined;
	readonly earliestExecutableDate?: string | undefined;
	readonly phase?: QueryClockPhase | undefined;
	readonly source?: string | undefined;
	readonly returnTo?: string | undefined;
	readonly anomalies: readonly DecisionContextAnomaly[];
}

const ALLOWED_RETURN_PREFIXES = [
	"/",
	"/markets",
	"/screener",
	"/portfolio",
	"/instruments",
	"/research",
	"/system",
] as const;

/** Validate an intra-site relative return path; reject external/protocol-relative URLs. */
export function sanitizeIntraSiteReturnTo(raw: unknown): {
	readonly value: string | undefined;
	readonly anomaly: DecisionContextAnomaly | null;
} {
	if (raw === undefined || raw === null || raw === "") {
		return { value: undefined, anomaly: null };
	}
	if (Array.isArray(raw)) {
		return {
			value: undefined,
			anomaly: {
				kind: "duplicate_param_conflict",
				field: "returnTo",
				rawValue: raw.join(","),
				message: "返回路径参数重复冲突，已拒绝自动回跳",
			},
		};
	}
	if (typeof raw !== "string") {
		return {
			value: undefined,
			anomaly: {
				kind: "invalid_return_to",
				field: "returnTo",
				rawValue: String(raw),
				message: "返回路径格式无效，仅允许站内路径",
			},
		};
	}
	const trimmed = raw.trim();
	if (
		!trimmed.startsWith("/") ||
		trimmed.startsWith("//") ||
		trimmed.includes("://") ||
		/^[a-z]+:/i.test(trimmed) ||
		trimmed.includes("\\")
	) {
		return {
			value: undefined,
			anomaly: {
				kind: "invalid_return_to",
				field: "returnTo",
				rawValue: trimmed,
				message: `已拦截外部或非法返回路径：${trimmed}`,
			},
		};
	}
	const pathname = trimmed.split("?")[0]?.split("#")[0] ?? "/";
	const allowed =
		pathname === "/" ||
		ALLOWED_RETURN_PREFIXES.some(
			(prefix) => prefix !== "/" && (pathname === prefix || pathname.startsWith(`${prefix}/`)),
		);
	if (!allowed) {
		return {
			value: undefined,
			anomaly: {
				kind: "invalid_return_to",
				field: "returnTo",
				rawValue: trimmed,
				message: `未知站内返回路径：${pathname}`,
			},
		};
	}
	return { value: trimmed, anomaly: null };
}

function readSingleString(
	search: Readonly<Record<string, unknown>>,
	key: string,
	anomalies: DecisionContextAnomaly[],
): string | undefined {
	const raw = search[key];
	if (raw === undefined || raw === null || raw === "") return undefined;
	if (Array.isArray(raw)) {
		const unique = [...new Set(raw.map((v) => String(v).trim()).filter(Boolean))];
		if (unique.length > 1) {
			anomalies.push({
				kind: "duplicate_param_conflict",
				field: key,
				rawValue: unique.join(","),
				message: `参数 ${key} 存在重复冲突，请重新选择目标对象`,
			});
			return undefined;
		}
		return unique[0];
	}
	if (typeof raw === "number" && (key === "plan_version" || key === "lake_generation_id")) return String(raw);
	if (typeof raw !== "string") return undefined;
	const trimmed = raw.trim();
	return trimmed.length > 0 ? trimmed : undefined;
}

function readDateField(
	search: Readonly<Record<string, unknown>>,
	key: string,
	anomalies: DecisionContextAnomaly[],
): string | undefined {
	const raw = readSingleString(search, key, anomalies);
	if (!raw) return undefined;
	if (!isValidIsoCalendarDate(raw)) {
		anomalies.push({
			kind: "invalid_date",
			field: key,
			rawValue: raw,
			message: `日期参数 ${key}=${raw} 非法，已阻断回退到当天行情`,
		});
		return undefined;
	}
	return raw;
}

/**
 * Parse and validate cross-route DecisionContext URL search parameters without
 * silently discarding invalid dates, missing phases, duplicate conflicts, or
 * unsafe external returnTo targets.
 */
export function parseDecisionContextSearch(search: Readonly<Record<string, unknown>>): ParsedDecisionContext {
	const anomalies: DecisionContextAnomaly[] = [];
	const accountId = readSingleString(search, "account_id", anomalies);
	const planId = readSingleString(search, "plan_id", anomalies);
	const planVersionRaw = readSingleString(search, "plan_version", anomalies);
	let planVersion: number | undefined;
	if (planVersionRaw !== undefined) {
		const parsed = Number(planVersionRaw);
		if (Number.isSafeInteger(parsed) && parsed > 0) {
			planVersion = parsed;
		} else {
			anomalies.push({
				kind: "duplicate_param_conflict",
				field: "plan_version",
				rawValue: planVersionRaw,
				message: `计划版本号 plan_version=${planVersionRaw} 非法，须为正整数`,
			});
		}
	}
	const rawGeneration = readSingleString(search, "lake_generation_id", anomalies);
	const lakeGenerationId =
		rawGeneration != null && /^(0|[1-9][0-9]*)$/.test(rawGeneration) && Number.isSafeInteger(Number(rawGeneration))
			? Number(rawGeneration)
			: undefined;
	if (rawGeneration !== undefined && lakeGenerationId === undefined) {
		anomalies.push({
			kind: "duplicate_param_conflict",
			field: "lake_generation_id",
			rawValue: rawGeneration,
			message: "行情代际无效，请从信号页重新进入",
		});
	}
	const asOfDate = readDateField(search, "as_of_date", anomalies);
	const observeDate = readDateField(search, "observeDate", anomalies);
	const basisCloseDate = readDateField(search, "basis_close_date", anomalies);
	const earliestExecutableDate = readDateField(search, "earliest_executable_date", anomalies);
	if (asOfDate && observeDate && asOfDate !== observeDate) {
		anomalies.push({
			kind: "duplicate_param_conflict",
			field: "as_of_date",
			rawValue: `${asOfDate}!=${observeDate}`,
			message: `决策日期冲突（as_of_date=${asOfDate} 与 observeDate=${observeDate}），请重新定位`,
		});
	}
	const phaseRaw = readSingleString(search, "phase", anomalies);
	let phase: QueryClockPhase | undefined;
	if (phaseRaw === "PRE_OPEN" || phaseRaw === "POST_CLOSE") {
		phase = phaseRaw;
	} else if (phaseRaw !== undefined) {
		anomalies.push({
			kind: "missing_phase",
			field: "phase",
			rawValue: phaseRaw,
			message: `未知时相参数 phase=${phaseRaw}，应为 PRE_OPEN 或 POST_CLOSE`,
		});
	} else if (asOfDate) {
		anomalies.push({
			kind: "missing_phase",
			field: "phase",
			rawValue: "",
			message: "已指定决策日期但缺少时相 phase（PRE_OPEN 或 POST_CLOSE）",
		});
	}
	const source = readSingleString(search, "source", anomalies);
	const ret = sanitizeIntraSiteReturnTo(search["returnTo"]);
	if (ret.anomaly) {
		anomalies.push(ret.anomaly);
	}
	return {
		...(accountId !== undefined ? { accountId } : {}),
		...(planId !== undefined ? { planId } : {}),
		...(planVersion !== undefined ? { planVersion } : {}),
		...(asOfDate !== undefined ? { asOfDate } : {}),
		...(observeDate !== undefined ? { observeDate } : {}),
		...(lakeGenerationId !== undefined ? { lakeGenerationId } : {}),
		...(basisCloseDate !== undefined ? { basisCloseDate } : {}),
		...(earliestExecutableDate !== undefined ? { earliestExecutableDate } : {}),
		...(phase !== undefined ? { phase } : {}),
		...(source !== undefined ? { source } : {}),
		...(ret.value !== undefined ? { returnTo: ret.value } : {}),
		anomalies,
	};
}
