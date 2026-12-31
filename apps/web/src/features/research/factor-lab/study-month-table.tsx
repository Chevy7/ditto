import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import type { ResearchStudyDraftResponse } from "@/entities/query-clock";
import {
	soleStudyPair,
	studyContext,
	studyPinLabel,
	studyQuestion,
	studyTopic,
	toDisplayRegime,
} from "@/entities/query-clock";
import { describeApiError } from "@/lib/api-error-text";
import { factorLabQueries } from "../queries/factor-lab-queries";
import { originalStudyLabel } from "./study-evaluation";
import { StudyPressureSummary } from "./study-pressure-summary";

function signed(value: number | null) {
	return value === null ? "—" : `${value > 0 ? "+" : ""}${value.toFixed(3)}`;
}

/** Read the stored observations directly, even if the current universe no longer exists. */
export function StudyMonthTable({
	draft,
	month,
	onMonth,
}: {
	readonly draft: ResearchStudyDraftResponse;
	readonly month: string | null;
	readonly onMonth: (month: string) => void;
}) {
	const scope = draft.scope_evaluation;
	const pressure = useQuery(factorLabQueries.savedPressure(draft));
	const active = useRef<HTMLButtonElement>(null);
	const rows = scope?.rows ?? [];
	const paired = soleStudyPair(scope);
	const pairRow = useRef<HTMLTableRowElement>(null);
	const missing = rows.filter((row) => row.included && (row.raw_ic == null || row.post_filter_ic == null));
	const current = rows.findIndex((row) => row.month === month);
	useEffect(() => {
		if (month && current >= 0) active.current?.focus();
	}, [month, current]);
	if (draft.requires_reevaluation || !scope)
		return (
			<p role="status" className="px-4 py-2">
				原研究的验证条件待核，保留草稿。重新评估将生成独立结果。
				<span className="block text-xs">{originalStudyLabel(draft)}</span>
			</p>
		);
	return (
		<section aria-label="保存的研究月表" className="border-b border-(--border-subtle) px-4 py-2 text-xs">
			<h2 className="text-sm font-semibold">
				{studyTopic(draft.preset_key)} · {studyQuestion(draft)}
				<span className="block font-normal text-(--text-secondary)">
					保存时 · {studyContext(draft)} · {draft.start_date} 至 {draft.end_date}
				</span>
			</h2>
			<p>
				{scope.validation_scope === "full"
					? "全样本"
					: scope.validation_scope === "inversion_pair"
						? "Q4 / Q5 倒挂"
						: `${toDisplayRegime(scope.target_regime)} · ${scope.validation_scope === "failed_only" ? "仅失效月" : "全部目标月"}`}{" "}
				· 环境覆盖 {scope.coverage_ratio_label} · 专项纳入 {scope.scope_ratio_label} · 配对 {scope.paired_ratio_label} ·
				{paired ? (
					<>
						仅一个月，无法判断整体改善 ·{" "}
						<button type="button" className="text-(--text-link) underline" onClick={() => pairRow.current?.focus()}>
							定位配对月 {paired.month}
						</button>{" "}
						{signed(paired.raw_ic)} → {signed(paired.post_filter_ic)} ·{" "}
					</>
				) : null}
				{scope.mean_ic_delta == null ? "配对变化未知，无法判断改善" : `配对变化 ${signed(scope.mean_ic_delta)}`}
				{missing.length > 0 && <> · 缺同月对照 {missing.map((row) => row.month).join("、")}</>}
			</p>
			<p className="flex flex-wrap items-center gap-x-2 gap-y-1">
				{draft.active_month && (
					<span
						data-testid="study-saved-month-badge"
						className="rounded-(--radius-2) border border-(--brand-accent) bg-(--brand-accent-subtle) px-1.5 py-0.5 font-data text-xs font-medium text-(--brand-accent)"
					>
						保存时 {draft.active_month}
					</span>
				)}
				<span
					data-testid="study-preview-month-badge"
					className="rounded-(--radius-2) border border-(--border-subtle) bg-(--surface-canvas) px-1.5 py-0.5 font-data text-xs text-(--text-secondary)"
				>
					{month && month !== draft.active_month ? `预览 ${month}` : `当前观察 ${month ?? "—"}`}
				</span>
				<span>
					{studyPinLabel(draft.origin_snapshot)} · 高亮 {draft.regime_highlight ?? "无"}
				</span>
			</p>
			{current < 0 && <p role="status">{rows.length === 0 ? "暂无有效月份" : "原表没有所选月份"}</p>}
			{draft.ablated_months.length > 0 && !pressure.data && (
				<p role="status">
					{pressure.isFetching
						? "正在复核保存的压力曲线"
						: pressure.error
							? describeApiError(pressure.error)
							: "缺少保存时的 Q5 月点或资产类别，无法复算压力曲线"}
				</p>
			)}
			{pressure.data && (
				<details>
					<summary className="cursor-pointer">查看保存时的压力试算 · 置零 {draft.ablated_months.join("、")}</summary>
					<StudyPressureSummary ablation={pressure.data.ablation} />
				</details>
			)}
			<div className="max-h-56 overflow-auto">
				<table className="w-full text-left tabular-nums">
					<thead className="sticky top-0 bg-(--surface-panel-base)">
						<tr>
							{["观察月", "环境", "原始 IC", "过滤后 IC", "验证范围", "压力试验", "全样本 / 压力净值"].map((label) => (
								<th className="py-1" key={label}>
									{label}
								</th>
							))}
						</tr>
					</thead>
					<tbody>
						{rows.map((row, index) => (
							<tr
								key={row.month}
								ref={row === paired ? pairRow : undefined}
								tabIndex={row === paired ? -1 : undefined}
								data-testid={`saved-observation-${row.month}`}
								aria-selected={index === current}
								className={index === current ? "scroll-mt-8 bg-(--interaction-selected-bg)" : "scroll-mt-8"}
							>
								<td>
									<button
										className="py-1 font-data text-(--brand-accent)"
										type="button"
										ref={index === current ? active : undefined}
										tabIndex={index === Math.max(0, current) ? 0 : -1}
										onClick={() => onMonth(row.month)}
										onKeyDown={(event) => {
											const next =
												event.key === "Home"
													? 0
													: event.key === "End"
														? rows.length - 1
														: event.key === "ArrowRight" || event.key === "ArrowDown"
															? index + 1
															: event.key === "ArrowLeft" || event.key === "ArrowUp"
																? index - 1
																: null;
											if (next === null) return;
											event.preventDefault();
											const target = rows[next];
											if (target) onMonth(target.month);
										}}
									>
										{row.month}
									</button>
								</td>
								<td>
									{toDisplayRegime(row.regime)} {row.regime_reason}
								</td>
								<td>{signed(row.raw_ic)}</td>
								<td>{row.post_filter_ic == null ? "待对照" : signed(row.post_filter_ic)}</td>
								<td>{row.included ? "已纳入" : (row.exclusion_reason ?? "未纳入")}</td>
								<td>{draft.ablated_months.includes(row.month) ? "收益置零" : "保留"}</td>
								<td>
									{pressure.data?.ablation.curve_points[index]
										? [
												pressure.data.ablation.curve_points[index].full_q5_nav,
												pressure.data.ablation.curve_points[index].ablated_q5_nav,
											]
												.map((x) => x.toFixed(8))
												.join(" / ")
										: "—"}
								</td>
							</tr>
						))}
					</tbody>
				</table>
			</div>
		</section>
	);
}
