import { useEffect, useState } from "react";
import { type ResearchStudyDraftResponse, studyContext, studyQuestion } from "@/entities/query-clock";
import { isValidIsoCalendarDate } from "@/lib/iso-calendar-date";
import type { FactorMaskConfig, FactorPreprocessConfig, MacroRegimeDimensionParam } from "../api/factor-lab";

export type StudyProcessing = {
	readonly mask: FactorMaskConfig;
	readonly preprocess: FactorPreprocessConfig;
	readonly regime_dimension: MacroRegimeDimensionParam;
	readonly member_digest: string | null;
};

function record(value: unknown): value is Record<string, unknown> {
	return value !== null && typeof value === "object" && !Array.isArray(value);
}

function validMask(value: unknown): value is FactorMaskConfig {
	if (!record(value)) return false;
	const days = value["minListingDays"];
	const adv = value["minAdv20d"];
	const boards = value["allowedBoards"];
	return (
		typeof days === "number" &&
		Number.isInteger(days) &&
		days >= 0 &&
		days <= 5000 &&
		typeof adv === "number" &&
		Number.isFinite(adv) &&
		adv >= 0 &&
		Array.isArray(boards) &&
		boards.length > 0 &&
		boards.every((board) => typeof board === "string" && board.trim()) &&
		typeof value["excludeOneWordLimit"] === "boolean" &&
		typeof value["excludeRecentEarningsLoss30d"] === "boolean" &&
		typeof value["excludeRecentHolderReduce30d"] === "boolean" &&
		typeof value["excludeRecentUnlock30d"] === "boolean" &&
		typeof value["excludeSt"] === "boolean" &&
		typeof value["excludeSuspended"] === "boolean"
	);
}

function validPreprocess(value: unknown): value is FactorPreprocessConfig {
	if (!record(value)) return false;
	const mode = value["neutralizationMode"];
	const mad = value["madMultiplier"];
	return (
		(mode === "none" || mode === "industry_size" || mode === "cne6_lite") &&
		typeof mad === "number" &&
		mad > 0 &&
		mad <= 20 &&
		typeof value["fillIndustryMedian"] === "boolean" &&
		typeof value["neutralizeIndustrySize"] === "boolean" &&
		typeof value["standardize"] === "boolean" &&
		typeof value["winsorizeMad"] === "boolean"
	);
}

export function originalStudyLabel(draft: ResearchStudyDraftResponse) {
	const pin = draft.origin_snapshot["pinned_month"];
	const pressure = draft.ablated_months.length ? `置零 ${draft.ablated_months.join("、")}` : "未启用";
	return `保存时 · ${studyQuestion(draft)} · ${studyContext(draft)} · ${draft.start_date} 至 ${draft.end_date} · 原固定 ${typeof pin === "string" ? pin : "未固定"} · 原压力${pressure}`;
}

export function studyInputs(draft: ResearchStudyDraftResponse) {
	const origin = draft.origin_snapshot;
	const dimension = origin["regime_dimension"];
	const rawPeriod = origin["holding_period"];
	const holdingPeriod =
		typeof rawPeriod === "number" && Number.isInteger(rawPeriod) && rawPeriod >= 1 && rawPeriod <= 244
			? rawPeriod
			: null;
	const mask = origin["mask"];
	const preprocess = origin["preprocess"];
	const processing =
		validMask(mask) &&
		validPreprocess(preprocess) &&
		(dimension === "erp" || dimension === "net_liquidity" || dimension === "breadth" || dimension === "volatility")
			? ({ mask, preprocess, dimension } as const)
			: null;
	const market =
		origin["member_digest"] != null
			? null
			: draft.universe_scope === "all_stock"
				? "stock"
				: draft.universe_scope === "all_etf"
					? "etf"
					: null;
	const asset = origin["asset_class"] ?? market;
	const issue = !holdingPeriod
		? "缺少有效的原持有期"
		: !isValidIsoCalendarDate(draft.start_date) ||
				!isValidIsoCalendarDate(draft.end_date) ||
				draft.start_date > draft.end_date
			? "原样本区间待核"
			: !draft.universe_scope.trim() || (asset !== "stock" && asset !== "etf") || (market && asset !== market)
				? "原资产范围待核"
				: !processing
					? "原掩码、预处理或环境维度未完整记录"
					: null;
	return { holdingPeriod, processing, issue, market, memberDigest: origin["member_digest"] } as const;
}

/** The snapshot holds a bounded fingerprint, never a second copy of every security. */
export function useMemberDigest(members: string) {
	const [result, setResult] = useState<{ members: string; digest: string | null } | null>(null);
	useEffect(() => {
		if (!members) return;
		let active = true;
		const compute = async () => {
			const bytes = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(members));
			return Array.from(new Uint8Array(bytes), (byte) => byte.toString(16).padStart(2, "0")).join("");
		};
		void compute().then(
			(digest) => {
				if (active) setResult({ members, digest });
			},
			() => {
				if (active) setResult({ members, digest: null });
			},
		);
		return () => {
			active = false;
		};
	}, [members]);
	return !members ? null : result?.members === members ? result.digest : undefined;
}
