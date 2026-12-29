import type { ConcentrationAblationResponse } from "@/entities/query-clock";

function signed(value: number, digits: number) {
	return `${value > 0 ? "+" : value < 0 ? "−" : ""}${Math.abs(value).toFixed(digits)}`;
}

export function StudyPressureSummary({ ablation }: { readonly ablation: ConcentrationAblationResponse["ablation"] }) {
	const terminal = ablation.curve_points.at(-1);
	const ratio = ablation.concentration_share_ratio;
	return (
		<div
			data-testid="factor-ablation-summary"
			className="space-y-1 rounded-(--radius-2) border border-(--status-warn-fg)/40 bg-(--status-warn-bg) p-2 font-data text-xs tabular-nums text-(--text-primary)"
		>
			<p>收益置零 · {ablation.ablated_months.join("、") || "—"} · 验证范围不变</p>
			<p>
				Q5 收益率 · 全样本 {(ablation.full_total_return_rate * 100).toFixed(2)}% → 压力{" "}
				{(ablation.ablated_total_return_rate * 100).toFixed(2)}%
			</p>
			{terminal && (
				<p>
					Q5 期末净值 {terminal.full_q5_nav.toFixed(3)} → 压力 {terminal.ablated_q5_nav.toFixed(3)}
				</p>
			)}
			<p className="font-semibold text-(--status-warn-fg)">
				压力变化 {signed(-ablation.return_reduction_pp, 2)} pp（压力减原值，单位为百分点）
			</p>
			<p>原收益 − 压力收益 = {signed(ablation.return_reduction_pp, 2)} pp</p>
			{ratio === null ? (
				<p>集中度不可计算，原收益为零或接近零。</p>
			) : (
				<p>
					集中度 {signed(ratio * 100, 1)}% · 用未舍入的收益差除以原收益。
					{ablation.full_total_return_rate < 0 && "原收益为负，比例与收益差反号。"}
				</p>
			)}
		</div>
	);
}
