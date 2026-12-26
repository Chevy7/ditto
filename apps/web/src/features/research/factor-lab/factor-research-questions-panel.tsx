import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useMemo } from "react";
import { HoldingDecayZeroBars } from "@/components/data";
import { Button } from "@/components/ui/button";
import {
	type ConcentrationAblationResponse,
	createStudyDraft,
	REGIME_RULE_V1_DISPLAY_OPTIONS,
	researchWorkspaceKeys,
	type StudyValidationScopeLiteral,
	UNDETERMINED_REGIME_LABEL,
} from "@/entities/query-clock";
import { describeApiError } from "@/lib/api-error-text";
import { EVALUATION_COST_BPS, type FactorEvaluateResult } from "../api/factor-lab";
import { evaluateMonthlyPressure } from "../queries/factor-lab-queries";
import { buildMonthlyIcObservations } from "./factor-monthly-ic-slider";

export interface FactorResearchQuestionsPanelProps {
	readonly result: FactorEvaluateResult;
	readonly monthEnds: ReadonlyMap<string, string>;
	readonly presetKey: string;
	readonly assetClass?: "stock" | "etf" | undefined;
	readonly universeScope: string;
	readonly startDate: string;
	readonly endDate: string;
	readonly costBps?: number | null | undefined;
	readonly validationTarget: string;
	readonly onValidationTargetChange: (label: string) => void;
	readonly regimeHighlight: string | null;
	readonly onRegimeHighlightChange: (regime: string | null) => void;
	readonly observationMonth: string | null;
	readonly hoverMonth?: string | null;
	readonly pinnedMonth?: string | null;
	readonly excludedMonths: readonly string[];
	readonly toggleExclusion: (month: string) => void;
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
	monthEnds,
	presetKey,
	assetClass = "stock",
	universeScope,
	startDate,
	endDate,
	costBps = EVALUATION_COST_BPS,
	validationTarget,
	onValidationTargetChange,
	regimeHighlight,
	onRegimeHighlightChange,
	observationMonth,
	hoverMonth,
	pinnedMonth,
	excludedMonths,
	toggleExclusion,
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

	const regimeOptions = REGIME_RULE_V1_DISPLAY_OPTIONS;

	const observations = useMemo(() => buildMonthlyIcObservations(result.monthlyIc, regimeOptions), [result.monthlyIc]);

	const targetMonths = observations.filter((o) => o.regime === validationTarget);
	const selected = observations.find((o) => o.ym === observationMonth) ?? observations.at(-1);
	const current = hoverMonth ? (observations.find((o) => o.ym === hoverMonth) ?? selected) : selected;
	const points = observations.flatMap((o) =>
		o.q5Return == null || !Number.isFinite(o.q5Return)
			? []
			: [
					{
						month: o.ym,
						q5_return: o.q5Return,
						q4_return: o.q4Return,
						rank_ic: o.meanIc,
						regime: o.regime,
						benchmark_return: o.benchmarkReturn,
					},
				],
	);
	const missing = observations.filter((o) => o.q5Return == null || !Number.isFinite(o.q5Return));
	const withoutDates = observations.filter((o) => !monthEnds.has(o.ym));
	const withoutIC = [...monthEnds.keys()].filter((month) => !observations.some((o) => o.ym === month));
	const reason = missing.length
		? `缺少 ${missing.map((o) => o.ym).join("、")} 的 Q5 收益，无法剔除`
		: withoutDates.length
			? `缺少 ${withoutDates.map((o) => o.ym).join("、")} 的净值日期，无法绘制压力曲线`
			: withoutIC.length && observations.length
				? `缺少 ${withoutIC.join("、")} 的月度 IC，无法核对完整收益月份`
				: points.length < 2 || points.length > 240
					? "剔除需要 2 至 240 个有效月份"
					: null;

	const scopeDenominators = useMemo(() => {
		const totalMonths = observations.length;
		const undeterminedMonths = observations.filter((o) => o.regime === UNDETERMINED_REGIME_LABEL).length;
		const eligible = observations.filter((o) => o.regime === validationTarget);
		const included = eligible.filter((o) => !excludedMonths.includes(o.ym));
		const failedTargetCount = included.filter((o) => o.meanIc < 0).length;
		return {
			totalMonths,
			undeterminedMonths,
			targetCount: eligible.length,
			includedTargetCount: included.length,
			failedTargetCount,
			fullCount: totalMonths - excludedMonths.length,
		};
	}, [observations, validationTarget, excludedMonths]);

	const ablationMutation = useMutation({
		mutationFn: async () => {
			if (reason) throw new Error(reason);
			return evaluateMonthlyPressure({
				monthly_points: points,
				asset_class: assetClass,
				top_k: 2,
				min_inversion_gap: 0,
			});
		},
	});

	const saveDraftMutation = useMutation({
		mutationFn: () =>
			createStudyDraft({
				preset_key: presetKey || "custom-factor",
				formula: result.expression,
				universe_scope: universeScope,
				start_date: startDate,
				end_date: endDate,
				cost_bps: costBps ?? 0,
				question_type: ablationActive ? "concentration" : "crash_breadth",
				regime_highlight: regimeHighlight,
				validation_scope: validationScope,
				ablated_months: ablationActive && ablationResult ? [...ablationResult.ablation.ablated_months] : [],
				// Bookmarks are bounded. The server indexes every observation in the original snapshot.
				observation_months: selected ? [selected.ym] : [],
				active_month: pinnedMonth ?? selected?.ym ?? null,
				origin_snapshot: {
					target_regime: validationTarget,
					pinned_month: pinnedMonth,
					validation_excluded_months: excludedMonths,
					holding_period: result.holdingPeriod,
					asset_class: assetClass,
					direction_sign: 1,
					meanRankIc: result.meanRankIc,
					icIr: result.icIr,
					latestDate: result.latestDate,
					rule_version: observations.find((o) => o.ruleVersion)?.ruleVersion ?? null,
					cost_basis: costBps != null ? "evaluation" : "unspecified",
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
		onSuccess: () => {
			void queryClient.invalidateQueries({ queryKey: researchWorkspaceKeys.all });
		},
	});

	const savedDraftReceipt = saveDraftMutation.data;
	// Build Q4/Q5 inversion zoom inset bars strictly from monthly observations or ablation (never copy full-sample annualReturn)
	const q4Q5Inset = useMemo(() => {
		const activeObs = current;
		if (activeObs?.q4Return != null && activeObs?.q5Return != null) {
			return {
				month: activeObs.ym,
				q4Pct: Number((activeObs.q4Return * 100).toFixed(2)),
				q5Pct: Number((activeObs.q5Return * 100).toFixed(2)),
				gapPp: (activeObs.q4Return - activeObs.q5Return) * 100,
			};
		}
		return null;
	}, [current]);

	const handleToggleAblation = () => {
		if (ablationActive) {
			onAblationChange(false, ablationResult);
			return;
		}
		if (ablationResult) {
			onAblationChange(true, ablationResult);
			return;
		}
		// Per-call observers are detached when this evaluation is superseded.
		ablationMutation.mutate(undefined, { onSuccess: (data) => onAblationChange(true, data) });
	};

	return (
		<section
			aria-label="三轴独立控制与 3 条核心研究问题"
			data-testid="factor-research-questions"
			className="space-y-2 rounded-(--radius-4) border border-(--border-default) bg-(--surface-panel-base) p-2.5 text-xs"
		>
			<div className="flex flex-wrap items-baseline justify-between gap-1">
				<h3 className="text-sm font-semibold">{validationTarget}时，因子有几个月失效？</h3>
				<strong className="tabular-nums">
					{targetMonths.length ? `${scopeDenominators.failedTargetCount} 个月` : "—"}
				</strong>
			</div>
			<div className="flex flex-wrap items-center justify-between gap-2 border-b border-(--border-subtle) pb-2">
				<div className="flex flex-wrap items-center gap-3">
					{/* Axis 1: Regime Highlight Band */}
					<fieldset aria-label="轴一：环境高亮色带" className="inline-flex flex-wrap items-center gap-1 border-0 p-0">
						<span className="font-medium text-(--text-secondary)">环境色带：</span>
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
						<label>
							验证环境{" "}
							<select
								aria-label="验证环境"
								className="bg-(--surface-panel-base) text-(--text-primary)"
								value={validationTarget}
								onChange={(event) => onValidationTargetChange(event.currentTarget.value)}
							>
								{regimeOptions.map((label) => (
									<option key={label}>{label}</option>
								))}
							</select>
						</label>
						{VALIDATION_SCOPES.map((scope) => {
							const ratioSuffix =
								scope.id === "all_target_regime"
									? ` (${scopeDenominators.includedTargetCount}/${scopeDenominators.targetCount})`
									: scope.id === "failed_only"
										? ` (${scopeDenominators.failedTargetCount}/${scopeDenominators.targetCount})`
										: ` (${scopeDenominators.fullCount}/${scopeDenominators.totalMonths})`;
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
									{scopeDenominators.totalMonths === 0 || (scopeDenominators.targetCount === 0 && scope.id !== "full")
										? " —"
										: ratioSuffix}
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

				<div className="flex min-w-0 flex-wrap items-center gap-2">
					<span className="min-w-0 basis-full break-words font-data text-xs text-(--text-secondary)">
						{!current
							? "暂无有效月份"
							: hoverMonth === current.ym
								? "悬停"
								: observationMonth === current.ym
									? "观察月"
									: "末月预览"}{" "}
						<strong className="text-(--text-primary)">{current?.ym ?? "—"}</strong>
						{pinnedMonth && <span> · 已固定 {pinnedMonth}</span>}
						{current && ` · IC ${formatSigned(current.meanIc)} · ${current.regime} · ${current.regimeReason ?? ""}`}
						{current && (
							<span>
								{" "}
								·{" "}
								{excludedMonths.includes(current.ym)
									? "手动排除"
									: validationScope === "inversion_pair"
										? "倒挂范围请按已保存月表核对"
										: validationScope === "full" ||
												(current.regime === validationTarget &&
													(validationScope === "all_target_regime" || current.meanIc < 0))
											? "纳入"
											: "未纳入"}{" "}
								· {current.q4Return == null || current.q5Return == null ? "缺分组对照" : "Q4 / Q5 可比"} · 过滤后 IC
								待对照
								{ablationActive && ablationResult?.ablation.ablated_months.includes(current.ym)
									? " · 压力收益置零"
									: ""}
							</span>
						)}
					</span>
					{current && (
						<Button type="button" size="xs" variant="outline" onClick={() => toggleExclusion(current.ym)}>
							{excludedMonths.includes(current.ym) ? "恢复" : "排除"} {current.ym} 验证
						</Button>
					)}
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

			{/* 3 Inline Research Questions Rows */}
			<div className="divide-y divide-(--border-subtle)">
				{/* Q1: Crash Failure Month Localization & Study Draft Save */}
				<article data-testid="factor-question-crash" className="flex flex-col gap-1.5 py-2">
					<div className="space-y-1.5">
						<p className="text-(--text-secondary)">
							环境覆盖 {observations.length ? `${targetMonths.length}/${observations.length}` : "—"}
							{targetMonths.length === 0
								? scopeDenominators.undeterminedMonths
									? " · 有未判定月份"
									: " · 未出现目标环境"
								: null}
						</p>
						<div className="flex flex-wrap gap-1.5">
							{targetMonths.map((item) => {
								const isActive = current?.ym === item.ym;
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
								disabled={saveDraftMutation.isPending || !current}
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
						{saveDraftMutation.isError && (
							<p role="alert">研究草稿未保存。{describeApiError(saveDraftMutation.error)} 请核对并重试。</p>
						)}
						{savedDraftReceipt && (
							<p
								role="status"
								data-testid="factor-study-draft-receipt"
								className="rounded-(--radius-2) border border-(--brand-accent)/40 bg-(--brand-accent-subtle) px-2 py-1 font-data text-xs text-(--text-primary)"
							>
								已保存研究草稿 · 观察月 {savedDraftReceipt.active_month ?? "—"}
								<span className="sr-only">编号 {savedDraftReceipt.study_id}</span>
							</p>
						)}
					</div>
				</article>

				{/* Q2: Q4/Q5 Inversion Zoom Inset + Difference Bracket (HoldingDecayZeroBars) */}
				<article data-testid="factor-q4q5-inversion-inset" className="flex flex-col gap-1.5 py-2">
					{q4Q5Inset ? (
						<HoldingDecayZeroBars
							title={q4Q5Inset.gapPp > 0 ? "Q4 / Q5 倒挂" : "Q4 / Q5 同月收益"}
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
								label: `Q4 − Q5 = ${q4Q5Inset.gapPp >= 0 ? "+" : "−"}${Math.abs(q4Q5Inset.gapPp).toFixed(q4Q5Inset.gapPp !== 0 && Math.abs(q4Q5Inset.gapPp) < 0.01 ? 5 : 2)} pp`,
							}}
							testId="factor-q4q5-zero-bars"
						/>
					) : (
						<div className="space-y-1">
							<h4 className="font-semibold text-(--text-primary)">Q4 / Q5 同月收益</h4>
							<p className="text-(--text-tertiary)">当前月缺少 Q4 或 Q5 收益，无法判断倒挂。</p>
						</div>
					)}
				</article>

				{(reason || ablationMutation.isError) && (
					<p role="alert">{reason ?? describeApiError(ablationMutation.error)}</p>
				)}
				{/* Q3: Top-2 Concentration Ablation Toggle */}
				<article data-testid="factor-question-concentration" className="flex flex-col gap-1.5 py-2">
					<div className="space-y-1.5">
						<h4 className="font-semibold text-(--text-primary)">收益是否依赖表现最好的两个月？</h4>
						<p className="text-(--text-secondary)">将 Q5 收益最高的两个月置零，比较两条净值曲线。</p>
						{ablationActive && ablationResult ? (
							<div
								data-testid="factor-ablation-summary"
								className="space-y-1 rounded-(--radius-2) border border-(--status-warn-fg)/40 bg-(--status-warn-bg) p-2 font-data text-xs tabular-nums text-(--text-primary)"
							>
								<div>收益置零 · {ablationResult.ablation.ablated_months.join("、") || "—"}</div>
								<div>
									全样本 {(ablationResult.ablation.full_total_return_rate * 100).toFixed(2)}% → 压力{" "}
									{(ablationResult.ablation.ablated_total_return_rate * 100).toFixed(2)}%
								</div>
								<div className="font-semibold text-(--status-warn-fg)">
									压力变化 {formatSigned(-ablationResult.ablation.return_reduction_pp, 2)} pp
									{ablationResult.ablation.concentration_share_ratio !== null
										? `（集中度占比 ${(ablationResult.ablation.concentration_share_ratio * 100).toFixed(1)}%）`
										: ""}
								</div>
							</div>
						) : (
							<p className="text-(--text-tertiary)">按当前评估的 Q5 月收益试算，验证范围保持不变。</p>
						)}
					</div>
					<div>
						<Button
							type="button"
							size="xs"
							variant={ablationActive ? "default" : "outline"}
							data-testid="factor-top2-ablation-toggle"
							disabled={ablationMutation.isPending || Boolean(reason)}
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
