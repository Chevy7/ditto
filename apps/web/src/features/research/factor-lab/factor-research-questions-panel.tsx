import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { HoldingDecayZeroBars } from "@/components/data";
import { Button } from "@/components/ui/button";
import {
	type ConcentrationAblationResponse,
	computeFactorConcentrationAblation,
	createStudyDraft,
	type ResearchStudyDraftResponse,
	researchWorkspaceKeys,
	type StudyValidationScopeLiteral,
} from "@/entities/query-clock";
import type { FactorEvaluateResult } from "../api/factor-lab";
import { buildMonthlyIcObservations } from "./factor-monthly-ic-slider";

export interface FactorResearchQuestionsPanelProps {
	readonly result: FactorEvaluateResult;
	readonly presetKey: string;
	readonly assetClass?: "stock" | "etf" | undefined;
	readonly universeScope: string;
	readonly startDate: string;
	readonly endDate: string;
	readonly costBps?: number | null | undefined;
	readonly regimeHighlight: string | null;
	readonly onRegimeHighlightChange: (regime: string | null) => void;
	readonly observationMonth: string | null;
	readonly onObservationMonthChange: (ym: string) => void;
	readonly validationScope: StudyValidationScopeLiteral;
	readonly onValidationScopeChange: (scope: StudyValidationScopeLiteral) => void;
	readonly ablationActive: boolean;
	readonly ablationResult: ConcentrationAblationResponse | null;
	readonly onAblationChange: (active: boolean, data: ConcentrationAblationResponse | null) => void;
	readonly onOpenFalsifiedArchive: () => void;
	readonly onNavigateToStrategyLibrary?: (() => void) | undefined;
}

const VALIDATION_SCOPES: readonly {
	readonly id: StudyValidationScopeLiteral;
	readonly label: string;
}[] = [
	{ id: "all_target_regime", label: "全部目标环境月" },
	{ id: "failed_only", label: "仅验证失效月" },
	{ id: "full", label: "全样本对照" },
];

function formatSigned(value: number, digits = 3): string {
	const sign = value > 0 ? "+" : value < 0 ? "−" : "";
	return `${sign}${Math.abs(value).toFixed(digits)}`;
}

/**
 * Stage N3C Factor Lab 3-Axis Decoupling Controls & 3 Inline Research Questions (US 18 & US 19):
 * - Axis 1: Regime highlight band (independent)
 * - Axis 2: Observation month cursor (independent)
 * - Axis 3: Validation scope 3/3 vs 2/3 vs full (independent)
 * - Q1: Crash failure month localization + SQLite study draft persistence
 * - Q2: Q4/Q5 inversion zoom inset + difference bracket using shared HoldingDecayZeroBars
 * - Q3: Top-2 concentration ablation toggle overlaying stressed Q5 curve + pp reduction
 */
export function FactorResearchQuestionsPanel({
	result,
	presetKey,
	assetClass = "stock",
	universeScope,
	startDate,
	endDate,
	costBps,
	regimeHighlight,
	onRegimeHighlightChange,
	observationMonth,
	onObservationMonthChange,
	validationScope,
	onValidationScopeChange,
	ablationActive,
	ablationResult,
	onAblationChange,
	onOpenFalsifiedArchive,
	onNavigateToStrategyLibrary,
}: FactorResearchQuestionsPanelProps) {
	const queryClient = useQueryClient();
	const [savedDraftReceipt, setSavedDraftReceipt] = useState<ResearchStudyDraftResponse | null>(null);

	const regimeOptions = useMemo(() => {
		const unique = new Set<string>(result.regimeIc.map((r) => r.regime));
		if (unique.size === 0) unique.add("急跌");
		return [...unique];
	}, [result.regimeIc]);

	const observations = useMemo(
		() => buildMonthlyIcObservations(result.monthlyIc, regimeOptions),
		[regimeOptions, result.monthlyIc],
	);

	const crashMonths = useMemo(() => {
		return observations.filter((o) => o.regime.includes("急跌") || o.regime.toLowerCase() === "crash");
	}, [observations]);

	const scopeDenominators = useMemo(() => {
		const totalMonths = observations.length;
		const undeterminedMonths = observations.filter((o) => o.regime === "未判定").length;
		const targetLabel = regimeHighlight ?? "急跌";
		const targetMonths = observations.filter((o) => o.regime === targetLabel);
		const failedTargetCount = targetMonths.filter((o) => o.meanIc < 0).length;
		return {
			totalMonths,
			undeterminedMonths,
			targetCount: targetMonths.length,
			failedTargetCount,
			determinedCount: totalMonths - undeterminedMonths,
		};
	}, [observations, regimeHighlight]);

	const ablationMutation = useMutation({
		mutationFn: () =>
			computeFactorConcentrationAblation({
				expression: result.expression,
				start_date: startDate,
				end_date: endDate,
				asset_class: assetClass === "etf" ? "etf" : "stock",
				top_k: 2,
				min_inversion_gap: 0,
			}),
		onSuccess: (data) => {
			onAblationChange(true, data);
		},
	});

	const saveDraftMutation = useMutation({
		mutationFn: () =>
			createStudyDraft({
				preset_key: presetKey || "custom-factor",
				formula: result.expression,
				universe_scope: universeScope || "csi800",
				start_date: startDate,
				end_date: endDate,
				cost_bps: costBps ?? 0,
				question_type: ablationActive ? "concentration" : "crash_breadth",
				regime_highlight: regimeHighlight,
				validation_scope: validationScope,
				ablated_months: ablationActive && ablationResult ? [...ablationResult.ablation.ablated_months] : [],
				observation_months: crashMonths.map((m) => m.ym),
				active_month: observationMonth ?? crashMonths.at(-1)?.ym ?? null,
				origin_snapshot: {
					meanRankIc: result.meanRankIc,
					icIr: result.icIr,
					latestDate: result.latestDate,
					rule_version: observations.find((o) => o.ruleVersion)?.ruleVersion ?? null,
					cost_basis: costBps != null ? "user_specified" : "unspecified",
					monthly_observations: observations.map((obs) => ({
						month: obs.ym,
						raw_ic: obs.meanIc,
						regime: obs.regime,
						regime_reason: obs.regimeReason,
						trading_days: obs.days,
						benchmark_return: obs.benchmarkReturn,
						benchmark_max_drawdown: obs.benchmarkMaxDrawdown,
						q4_return: obs.q4Return,
						q5_return: obs.q5Return,
						post_filter_ic: null,
					})),
				},
			}),
		onSuccess: (created) => {
			setSavedDraftReceipt(created);
			void queryClient.invalidateQueries({ queryKey: researchWorkspaceKeys.all });
		},
	});

	// Build Q4/Q5 inversion zoom inset bars strictly from monthly observations or ablation (never copy full-sample annualReturn)
	const q4Q5Inset = useMemo(() => {
		const detected = ablationResult?.q4_q5_inversions[0];
		if (detected) {
			return {
				month: detected.month,
				q4Pct: detected.q4_return_rate * 100,
				q5Pct: detected.q5_return_rate * 100,
				gapPp: detected.inversion_gap_pp,
			};
		}
		const activeObs =
			(observationMonth ? observations.find((o) => o.ym === observationMonth) : observations.at(-1)) ?? null;
		if (activeObs?.q4Return != null && activeObs?.q5Return != null) {
			return {
				month: activeObs.ym,
				q4Pct: Number((activeObs.q4Return * 100).toFixed(2)),
				q5Pct: Number((activeObs.q5Return * 100).toFixed(2)),
				gapPp: Number(((activeObs.q4Return - activeObs.q5Return) * 100).toFixed(2)),
			};
		}
		return null;
	}, [ablationResult?.q4_q5_inversions, observationMonth, observations]);

	const handleToggleAblation = () => {
		if (ablationActive) {
			onAblationChange(false, ablationResult);
			return;
		}
		if (ablationResult) {
			onAblationChange(true, ablationResult);
			return;
		}
		ablationMutation.mutate();
	};

	return (
		<section
			aria-label="三轴独立控制与 3 条核心研究问题"
			data-testid="factor-research-questions"
			className="space-y-3 rounded-(--radius-4) border border-(--border-default) bg-(--surface-panel-base) p-3 text-xs"
		>
			{/* 3-Axis Strict Decoupling Control Bar */}
			<div className="flex flex-wrap items-center justify-between gap-2 border-b border-(--border-subtle) pb-2.5">
				<div className="flex flex-wrap items-center gap-3">
					{/* Axis 1: Regime Highlight Band */}
					<fieldset aria-label="轴一：环境高亮色带" className="inline-flex flex-wrap items-center gap-1 border-0 p-0">
						<span className="font-medium text-(--text-secondary)">① 环境色带：</span>
						<button
							type="button"
							aria-pressed={regimeHighlight === null}
							data-testid="factor-axis-regime-none"
							onClick={() => onRegimeHighlightChange(null)}
							className={`rounded-(--radius-2) border px-2 py-0.5 text-xs ${
								regimeHighlight === null
									? "border-(--brand-accent) bg-(--brand-accent-subtle) font-medium text-(--brand-accent)"
									: "border-(--border-subtle) text-(--text-secondary)"
							}`}
						>
							无高亮
						</button>
						{regimeOptions.map((regime) => (
							<button
								key={regime}
								type="button"
								aria-pressed={regimeHighlight === regime}
								data-testid={`factor-axis-regime-${regime}`}
								onClick={() => onRegimeHighlightChange(regimeHighlight === regime ? null : regime)}
								className={`rounded-(--radius-2) border px-2 py-0.5 text-xs ${
									regimeHighlight === regime
										? "border-(--status-warn-fg) bg-(--status-warn-bg) font-medium text-(--status-warn-fg)"
										: "border-(--border-subtle) text-(--text-secondary)"
								}`}
							>
								{regime}
							</button>
						))}
					</fieldset>

					{/* Axis 3: Validation Scope */}
					<fieldset aria-label="轴三：验证纳入范围" className="inline-flex flex-wrap items-center gap-1 border-0 p-0">
						<span className="font-medium text-(--text-secondary)">③ 验证范围：</span>
						{VALIDATION_SCOPES.map((scope) => {
							const ratioSuffix =
								scope.id === "all_target_regime"
									? ` (${scopeDenominators.targetCount}/${scopeDenominators.totalMonths})`
									: scope.id === "failed_only"
										? ` (${scopeDenominators.failedTargetCount}/${scopeDenominators.targetCount})`
										: ` (${scopeDenominators.determinedCount}/${scopeDenominators.totalMonths})`;
							return (
								<button
									key={scope.id}
									type="button"
									aria-pressed={validationScope === scope.id}
									data-testid={`factor-axis-scope-${scope.id}`}
									onClick={() => onValidationScopeChange(scope.id)}
									className={`rounded-(--radius-2) border px-2 py-0.5 text-xs ${
										validationScope === scope.id
											? "border-(--brand-accent) bg-(--brand-accent-subtle) font-medium text-(--brand-accent)"
											: "border-(--border-subtle) text-(--text-secondary)"
									}`}
								>
									{scope.label}
									{ratioSuffix}
								</button>
							);
						})}
						{scopeDenominators.undeterminedMonths > 0 && (
							<span
								data-testid="factor-undetermined-months-badge"
								className="rounded-(--radius-2) border border-dashed border-(--border-default) px-1.5 py-0.5 font-data text-xs text-(--text-tertiary)"
							>
								待判 {scopeDenominators.undeterminedMonths} 月
							</span>
						)}
					</fieldset>
				</div>

				<div className="flex shrink-0 items-center gap-2">
					<span className="font-data text-xs text-(--text-secondary)">
						② 观察月：<strong className="text-(--text-primary)">{observationMonth ?? "—"}</strong>
					</span>
					<Button
						type="button"
						size="xs"
						variant="outline"
						data-testid="factor-falsified-archive-trigger"
						onClick={onOpenFalsifiedArchive}
					>
						已证伪假设档案库
					</Button>
				</div>
			</div>

			{/* 3 Inline Research Questions Grid */}
			<div className="grid grid-cols-1 gap-3 xl:grid-cols-3">
				{/* Q1: Crash Failure Month Localization & Study Draft Save */}
				<article
					data-testid="factor-question-crash"
					className="flex flex-col justify-between gap-2 rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-canvas) p-2.5"
				>
					<div className="space-y-2">
						<h4 className="font-semibold text-(--text-primary)">问题 ① · 急跌失效月专项定位</h4>
						<p className="text-(--text-secondary)">
							点击定位特定月份观察游标（绝不重置环境色带与验证范围），并可一键落库为策略研究草稿。
						</p>
						<div className="flex flex-wrap gap-1.5">
							{crashMonths.map((item) => {
								const isActive = observationMonth === item.ym;
								return (
									<button
										key={item.ym}
										type="button"
										aria-pressed={isActive}
										data-testid={`factor-crash-month-${item.ym}`}
										onClick={() => onObservationMonthChange(item.ym)}
										className={`rounded-(--radius-2) border px-2 py-1 font-data text-xs tabular-nums ${
											isActive
												? "border-(--border-focus) bg-(--brand-accent-subtle) font-semibold text-(--text-primary)"
												: "border-(--border-subtle) bg-(--surface-panel-base) text-(--text-secondary)"
										}`}
									>
										{item.ym} · {formatSigned(item.meanIc, 3)}
									</button>
								);
							})}
						</div>
					</div>

					<div className="space-y-1.5 pt-1">
						<div className="flex flex-wrap items-center gap-2">
							<Button
								type="button"
								size="xs"
								data-testid="factor-save-study-draft"
								disabled={saveDraftMutation.isPending}
								onClick={() => saveDraftMutation.mutate()}
							>
								{saveDraftMutation.isPending ? "保存研究草稿…" : "保存为研究草稿"}
							</Button>
							{onNavigateToStrategyLibrary && (
								<Button type="button" size="xs" variant="outline" onClick={onNavigateToStrategyLibrary}>
									前往策略库查看
								</Button>
							)}
						</div>
						{savedDraftReceipt && (
							<p
								role="status"
								data-testid="factor-study-draft-receipt"
								className="rounded-(--radius-2) border border-(--brand-accent)/40 bg-(--brand-accent-subtle) px-2 py-1 font-data text-xs text-(--text-primary)"
							>
								已入库研究草稿 {savedDraftReceipt.study_id}（观察月 {savedDraftReceipt.active_month ?? "—"}）
							</p>
						)}
					</div>
				</article>

				{/* Q2: Q4/Q5 Inversion Zoom Inset + Difference Bracket (HoldingDecayZeroBars) */}
				<article
					data-testid="factor-q4q5-inversion-inset"
					className="flex flex-col justify-between gap-2 rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-canvas) p-2.5"
				>
					{q4Q5Inset ? (
						<HoldingDecayZeroBars
							title="问题 ② · Q4 / Q5 倒挂局部放大"
							subtitle={`窗口 ${q4Q5Inset.month}`}
							items={[
								{
									key: "Q4",
									label: "Q4",
									value: q4Q5Inset.q4Pct,
									formattedValue: `${q4Q5Inset.q4Pct >= 0 ? "+" : "−"}${Math.abs(q4Q5Inset.q4Pct).toFixed(2)}%`,
									emphasis: "accent",
								},
								{
									key: "Q5",
									label: "Q5",
									value: q4Q5Inset.q5Pct,
									formattedValue: `${q4Q5Inset.q5Pct >= 0 ? "+" : "−"}${Math.abs(q4Q5Inset.q5Pct).toFixed(2)}%`,
									emphasis: q4Q5Inset.gapPp > 0 ? "warn" : "default",
								},
							]}
							differenceBracket={{
								fromKey: "Q4",
								toKey: "Q5",
								label: `Q4 − Q5 = ${q4Q5Inset.gapPp >= 0 ? "+" : "−"}${Math.abs(q4Q5Inset.gapPp).toFixed(2)} pp`,
							}}
							testId="factor-q4q5-zero-bars"
						/>
					) : (
						<div className="space-y-1">
							<h4 className="font-semibold text-(--text-primary)">问题 ② · Q4 / Q5 倒挂局部放大</h4>
							<p className="text-(--text-tertiary)">
								当前观察月缺少独立的月度 Q4 / Q5 分组收益读数，暂不作倒挂判定（绝不将全期年化收益复制到单月）。
							</p>
						</div>
					)}
				</article>

				{/* Q3: Top-2 Concentration Ablation Toggle */}
				<article
					data-testid="factor-question-concentration"
					className="flex flex-col justify-between gap-2 rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-canvas) p-2.5"
				>
					<div className="space-y-2">
						<h4 className="font-semibold text-(--text-primary)">问题 ③ · 收益集中度 Top-2 消融</h4>
						<p className="text-(--text-secondary)">
							一键检验多头超额是否过度依赖少数极端月份；开启后在分位图叠加压力 Q5 曲线并量化缩水百分点。
						</p>
						{ablationActive && ablationResult ? (
							<div
								data-testid="factor-ablation-summary"
								className="space-y-1 rounded-(--radius-2) border border-(--status-warn-fg)/40 bg-(--status-warn-bg) p-2 font-data text-xs tabular-nums text-(--text-primary)"
							>
								<div>已剔除最佳 2 月：{ablationResult.ablation.ablated_months.join("、") || "—"}</div>
								<div>
									全样本 {(ablationResult.ablation.full_total_return_rate * 100).toFixed(2)}% → 压力{" "}
									{(ablationResult.ablation.ablated_total_return_rate * 100).toFixed(2)}%
								</div>
								<div className="font-semibold text-(--status-warn-fg)">
									收益缩水 −{Math.abs(ablationResult.ablation.return_reduction_pp).toFixed(2)} pp
									{ablationResult.ablation.concentration_share_ratio !== null
										? `（集中度占比 ${(ablationResult.ablation.concentration_share_ratio * 100).toFixed(1)}%）`
										: ""}
								</div>
							</div>
						) : (
							<p className="text-(--text-tertiary)">当前为全样本 Q5 视图；点击下方按钮执行 Top-2 月度剔除压力测试。</p>
						)}
					</div>
					<div>
						<Button
							type="button"
							size="xs"
							variant={ablationActive ? "default" : "outline"}
							data-testid="factor-top2-ablation-toggle"
							disabled={ablationMutation.isPending}
							onClick={handleToggleAblation}
						>
							{ablationMutation.isPending ? "计算消融中…" : ablationActive ? "恢复全样本" : "剔除表现最好的两个月"}
						</Button>
					</div>
				</article>
			</div>
		</section>
	);
}
