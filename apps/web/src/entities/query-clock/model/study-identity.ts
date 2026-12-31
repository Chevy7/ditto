import { sessionDateTime } from "@/lib/iso-calendar-date";
import type { ResearchStudyDraftResponse, StudyValidationScopeLiteral } from "../api/research-workspace";
import { toDisplayRegime, UNDETERMINED_REGIME_LABEL } from "./study-regime";

export const STUDY_SCOPE_LABELS: Readonly<Record<StudyValidationScopeLiteral, string>> = {
	all_target_regime: "全部目标环境月",
	failed_only: "仅验证失效月",
	inversion_pair: "Q4 / Q5 倒挂对照",
	full: "全样本对照",
};

const topics = new Map([
	["small-cap-quality-rev", "小市值质量反转"],
	["custom-factor", "自定义因子"],
	["strategy-study", "策略研究"],
	["etf-slope-r2", "ETF 斜率与趋势动量"],
	["etf-flow-accel", "ETF 份额流加速度"],
]);
const universes = new Map([
	["csi800", "中证 800"],
	["all_stock", "全部 A 股"],
	["all_etf", "全部 ETF"],
]);

export function studyTopic(key: string) {
	return topics.get(key) ?? (/[\u3400-\u9fff]/u.test(key) ? key : `课题待解析 · ${key}`);
}

export function studyQuestion(draft: ResearchStudyDraftResponse) {
	switch (draft.question_type) {
		case "crash_breadth": {
			if (draft.validation_scope === "full") return "全样本过滤后，IC 是否改善？";
			if (draft.validation_scope === "inversion_pair") return "Q4 与 Q5 倒挂时，过滤是否有效？";
			const target = draft.scope_evaluation?.target_regime ?? draft.origin_snapshot?.["target_regime"];
			const regime = toDisplayRegime(typeof target === "string" ? target : null);
			if (regime !== UNDETERMINED_REGIME_LABEL) return `${regime}月过滤后，IC 是否改善？`;
			const highlight = draft.regime_highlight ? ` · 高亮${toDisplayRegime(draft.regime_highlight)}` : "";
			return `过滤后，IC 是否改善？ · 目标环境待核${highlight}`;
		}
		case "concentration":
			return "收益是否依赖少数月份？";
		case "holding_inversion":
			return "持有期分组是否倒挂？";
		case "custom":
			return "自定义研究";
	}
}

export function studyStrategy(draft: ResearchStudyDraftResponse) {
	const origin = draft.origin_snapshot;
	const id = origin?.["strategy_id"];
	const version = origin?.["strategy_version"];
	if (id == null && version == null && origin?.["strategy_spec_hash"] == null && origin?.["strategy_unsaved"] == null)
		return { kind: "unbound", label: "未绑定策略版本" } as const;
	if (
		typeof id !== "string" ||
		!id.trim() ||
		typeof version !== "number" ||
		!Number.isSafeInteger(version) ||
		version <= 0
	)
		return { kind: "incomplete", label: "原策略版本待核" } as const;
	return {
		kind: "bound",
		id,
		version,
		label: `原策略 ${id} v${version}${origin["strategy_unsaved"] === true ? "（含未保存编辑）" : ""}`,
	} as const;
}

export function studyPinLabel(origin: ResearchStudyDraftResponse["origin_snapshot"] | undefined) {
	const pin = origin?.["pinned_month"];
	if (pin === null) return "未固定对照月";
	if (pin === undefined) return "固定月未记录";
	return typeof pin === "string" && /^\d{4}-(0[1-9]|1[0-2])$/.test(pin) ? `原固定 ${pin}` : "固定月待核";
}

export function studyContext(draft: ResearchStudyDraftResponse, month = draft.active_month) {
	const pool = universes.get(draft.universe_scope) ?? `范围待解析 · ${draft.universe_scope}`;
	const period = draft.origin_snapshot?.["holding_period"];
	return [
		pool,
		month ? `观察 ${month}` : "观察月未选",
		typeof period === "number" && Number.isSafeInteger(period) && period > 0 && period <= 244
			? `持有 ${period} 日`
			: "持有期待核",
		studyStrategy(draft).label,
		`保存 ${sessionDateTime(draft.updated_at) ?? "时间待核"}`,
	].join(" · ");
}

/** Never infer a single-month effect from an unpaired or excluded observation. */
export function soleStudyPair(scope: ResearchStudyDraftResponse["scope_evaluation"]) {
	if (scope?.paired_post_filter_month_count !== 1) return null;
	const paired = scope.rows.filter((row) => row.included && row.raw_ic != null && row.post_filter_ic != null);
	return paired.length === 1 ? paired[0] : null;
}
