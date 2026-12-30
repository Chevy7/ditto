import { queryOptions } from "@tanstack/react-query";
import {
	type ConcentrationAblationRequest,
	computeFactorConcentrationAblation,
	getStudyDraft,
	type ResearchStudyDraftResponse,
	researchWorkspaceKeys,
	researchWorkspaceQueries,
} from "@/entities/query-clock";
import { fetchFactorCatalog } from "../api/factor-catalog";
import {
	type AssetClassParam,
	fetchCustomFactors,
	fetchExternalSignals,
	fetchFactorPresets,
	fetchFactorSchemaDictionary,
} from "../api/factor-lab";

export const factorLabKeys = {
	all: ["research", "factor-lab"] as const,
	dictionary: () => [...factorLabKeys.all, "schema-dictionary"] as const,
	presets: () => [...factorLabKeys.all, "presets"] as const,
	customFactors: (assetClass?: AssetClassParam) =>
		[...factorLabKeys.all, "custom-factors", assetClass ?? "all"] as const,
	externalSignals: () => [...factorLabKeys.all, "external-signals"] as const,
};

export async function evaluateMonthlyPressure(request: ConcentrationAblationRequest, signal?: AbortSignal) {
	const points = request.monthly_points;
	if (!points?.length) throw new Error("缺少评估的月收益");
	const response = await (signal
		? computeFactorConcentrationAblation(request, signal)
		: computeFactorConcentrationAblation(request));
	const curve = response.ablation.curve_points;
	if (
		curve.length !== points.length ||
		points.some((point, i) => {
			const row = curve[i];
			return !row || row.month !== point.month || Math.abs(row.q5_return_rate - point.q5_return) > 1e-8;
		})
	)
		throw new Error("返回月份或 Q5 收益与当前评估不一致，请重试");
	const removed = request.explicit_ablated_months;
	if (
		removed &&
		(removed.length !== response.ablation.ablated_months.length ||
			removed.some((month) => !response.ablation.ablated_months.includes(month)))
	)
		throw new Error("无法还原原草稿的压力月份");
	return response;
}
export const factorLabQueries = {
	savedPressure: (draft: ResearchStudyDraftResponse) => {
		const rows = draft.scope_evaluation?.rows ?? [];
		const points = rows.flatMap((row) =>
			row.q5_return == null ? [] : [{ month: row.month, q5_return: row.q5_return }],
		);
		const asset = draft.origin_snapshot["asset_class"];
		const request: ConcentrationAblationRequest | null =
			!draft.requires_reevaluation &&
			(asset === "stock" || asset === "etf") &&
			points.length > 0 &&
			points.length === rows.length &&
			draft.ablated_months.length > 0
				? {
						asset_class: asset,
						monthly_points: points,
						explicit_ablated_months: draft.ablated_months,
						top_k: draft.ablated_months.length,
						min_inversion_gap: 0,
					}
				: null;
		return queryOptions({
			queryKey: [...factorLabKeys.all, "saved-pressure", draft.study_id, request],
			queryFn: ({ signal }) => {
				if (!request) throw new Error("草稿缺少月点或资产类别");
				return evaluateMonthlyPressure(request, signal);
			},
			enabled: request !== null,
			staleTime: Infinity,
		});
	},
	studyDraft: (studyId: string) =>
		queryOptions({
			queryKey: researchWorkspaceKeys.studyDraft(studyId),
			queryFn: ({ signal }) => getStudyDraft(studyId, signal),
			staleTime: 0,
			enabled: Boolean(studyId),
		}),
	falsifiedHypotheses: (enabled: boolean) => researchWorkspaceQueries.falsifiedHypotheses({ enabled }),
	catalog: () =>
		queryOptions({
			queryKey: ["research", "factor-catalog"] as const,
			queryFn: fetchFactorCatalog,
		}),
	dictionary: () =>
		queryOptions({
			queryKey: factorLabKeys.dictionary(),
			queryFn: fetchFactorSchemaDictionary,
			staleTime: 10 * 60_000,
		}),
	presets: () =>
		queryOptions({
			queryKey: factorLabKeys.presets(),
			queryFn: fetchFactorPresets,
			staleTime: 10 * 60_000,
		}),
	customFactors: (assetClass?: AssetClassParam) =>
		queryOptions({
			queryKey: factorLabKeys.customFactors(assetClass),
			queryFn: ({ signal }) => fetchCustomFactors(assetClass, signal),
		}),
	externalSignals: () =>
		queryOptions({
			queryKey: factorLabKeys.externalSignals(),
			queryFn: ({ signal }) => fetchExternalSignals(signal),
		}),
};
