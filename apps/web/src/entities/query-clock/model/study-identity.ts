import { sessionDateTime } from "@/lib/iso-calendar-date";
import type { ResearchStudyDraftResponse, StudyValidationScopeLiteral } from "../api/research-workspace";
import { toDisplayRegime } from "./study-regime";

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
		case "crash_breadth":
			return `${toDisplayRegime(draft.scope_evaluation?.target_regime ?? draft.regime_highlight)}月过滤后，IC 是否改善？`;
		case "concentration":
			return "收益是否依赖少数月份？";
		case "holding_inversion":
			return "持有期分组是否倒挂？";
		case "custom":
			return "自定义研究";
	}
}

export function studyContext(draft: ResearchStudyDraftResponse, month = draft.active_month) {
	const pool = universes.get(draft.universe_scope) ?? `范围待解析 · ${draft.universe_scope}`;
	const origin = draft.origin_snapshot;
	const period = origin?.["holding_period"];
	const strategy = origin?.["strategy_id"];
	const version = origin?.["strategy_version"];
	return [
		pool,
		month ? `观察 ${month}` : "观察月未选",
		typeof period === "number" && Number.isSafeInteger(period) && period > 0 && period <= 244
			? `持有 ${period} 日`
			: "持有期待核",
		typeof strategy === "string" &&
		strategy.trim() &&
		typeof version === "number" &&
		Number.isSafeInteger(version) &&
		version > 0
			? `原策略 ${strategy} v${version}${origin?.["strategy_unsaved"] === true ? "（含未保存编辑）" : ""}`
			: "未绑定策略版本",
		`保存 ${sessionDateTime(draft.updated_at) ?? "时间待核"}`,
	].join(" · ");
}

/** Never infer a single-month effect from an unpaired or excluded observation. */
export function soleStudyPair(scope: ResearchStudyDraftResponse["scope_evaluation"]) {
	if (scope?.paired_post_filter_month_count !== 1) return null;
	const paired = scope.rows.filter((row) => row.included && row.raw_ic != null && row.post_filter_ic != null);
	return paired.length === 1 ? paired[0] : null;
}
