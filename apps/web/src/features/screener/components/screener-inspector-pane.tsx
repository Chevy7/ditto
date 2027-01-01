import { Link, useRouter } from "@tanstack/react-router";
import { useState } from "react";
import { RankCrossingLegend, RankTrajectoryCell } from "@/components/data";
import { Button } from "@/components/ui/button";
import { DittoIcon } from "@/components/ui/ditto-icon";
import { IdentityText } from "@/components/ui/identity-text";
import { formatPlanProgressShort, type SignalPlanDetailResponse } from "@/entities/account";
import type {
	ScreenerCandidateResponse,
	ScreenerChangeItemResponse,
	ScreenerChangeSourceResponse,
} from "../api/screener";
import { comparisonPriceDate, type ScreenerManualAccountOption } from "../model/screener-view-types";

export interface ScreenerInspectorPaneProps {
	readonly visit?: string | undefined;
	readonly priceLabel: string;
	readonly mode: "changes" | "run";
	readonly focusedChange: ScreenerChangeItemResponse | null;
	readonly focusedCandidate: ScreenerCandidateResponse | null;
	readonly plans: readonly SignalPlanDetailResponse[] | undefined;
	readonly manualAccounts: readonly ScreenerManualAccountOption[];
	readonly k1: number;
	readonly k2: number;
	readonly maxRank: number;
	readonly observationDate: string;
	readonly observationPhase?: "PRE_OPEN" | "POST_CLOSE" | null | undefined;
	readonly earliestExecutableDate?: string | null | undefined;
	readonly isHistoricalReadOnly: boolean;
	readonly onOpenPlanModal: (row: ScreenerChangeItemResponse, src: ScreenerChangeSourceResponse) => void;
	readonly onOpenQuickChart: () => void;
	readonly onOpenChart: (id: number, expanded: boolean) => void;
}

function PlanDates({ plan }: { readonly plan: SignalPlanDetailResponse }) {
	return (
		<p className="font-tabular text-(--text-secondary)">
			依据 {plan.basis_close_date} 收盘 · 最早执行 {plan.earliest_executable_date}
		</p>
	);
}

function PlanInspection({
	plans,
	manualAccounts,
	isHistoricalReadOnly,
}: Pick<ScreenerInspectorPaneProps, "plans" | "manualAccounts" | "isHistoricalReadOnly">) {
	const router = useRouter({ warn: false });
	const [expanded, setExpanded] = useState(false);
	const first = plans?.[0];
	if (!plans || !first) return null;
	const accountNames = new Map(manualAccounts.map((a) => [a.accountId, a.accountName]));
	const sharedDates = plans.every(
		(plan) =>
			plan.basis_close_date === first.basis_close_date &&
			plan.earliest_executable_date === first.earliest_executable_date,
	);
	return (
		<section className="space-y-1 px-4 py-2 text-sm">
			<Button type="button" size="sm" variant="outline" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
				{expanded ? "收起" : "核对"} {plans.length} 笔计划
			</Button>
			{!expanded && !isHistoricalReadOnly && plans.length === 1 && (
				<p className="text-(--brand-accent-stamp-fg)">{formatPlanProgressShort(first.progress)}</p>
			)}
			{!expanded && (sharedDates ? <PlanDates plan={first} /> : <p>各笔依据日或执行日不同</p>)}
			{expanded && (
				<>
					<p className="text-xs text-(--text-tertiary)">已有计划按原依据日独立核对，与本次选股候选观察互不覆盖。</p>
					<ul aria-label="已有计划" className="divide-y divide-(--border-subtle)">
						{plans.map((plan) => {
							const signalHref = `/portfolio/signals?account_id=${encodeURIComponent(plan.account_id)}&signal_date=${encodeURIComponent(plan.signal_date)}&plan_id=${encodeURIComponent(plan.plan_id)}&plan_version=${encodeURIComponent(String(plan.plan_version))}`;
							return (
								<li key={plan.plan_id} className="space-y-0.5 break-all py-2 font-tabular">
									<p>
										账户 {accountNames.get(plan.account_id)} <IdentityText value={plan.account_id} /> ·{" "}
										{plan.side === "buy" ? "买入" : "卖出"} {plan.planned_shares} 股
									</p>
									<PlanDates plan={plan} />
									{!isHistoricalReadOnly && (
										<p className="text-(--brand-accent-stamp-fg)">{formatPlanProgressShort(plan.progress)}</p>
									)}
									<div className="flex flex-wrap items-center justify-between gap-2 text-(--text-secondary)">
										<span>
											计划 <IdentityText value={plan.plan_id} /> · v{plan.plan_version}
										</span>
										{router ? (
											<Link
												to="/portfolio/signals"
												search={{
													account_id: plan.account_id,
													signal_date: plan.signal_date,
													plan_id: plan.plan_id,
													plan_version: plan.plan_version,
												}}
												className="shrink-0 whitespace-nowrap text-xs font-medium text-(--text-link) hover:underline"
											>
												去核对计划 →
											</Link>
										) : (
											<a
												href={signalHref}
												className="shrink-0 whitespace-nowrap text-xs font-medium text-(--text-link) hover:underline"
											>
												去核对计划 →
											</a>
										)}
									</div>
								</li>
							);
						})}
					</ul>
				</>
			)}
		</section>
	);
}

/**
 * V15 `340px` Focused Instrument Inspector (`--surface-canvas`) for `/markets/screener`:
 * - Displays focused symbol/name, verdict & rank delta, `RankTrajectoryCell`, decisive rules,
 *   `保存观察` primary CTA & `打开图表 (Enter)` link.
 */
export function ScreenerInspectorPane({
	visit,
	priceLabel,
	mode,
	focusedChange,
	focusedCandidate,
	plans,
	manualAccounts,
	k1,
	k2,
	maxRank,
	observationDate,
	observationPhase,
	earliestExecutableDate,
	isHistoricalReadOnly,
	onOpenPlanModal,
	onOpenQuickChart,
	onOpenChart,
}: ScreenerInspectorPaneProps) {
	const settled = observationPhase === "POST_CLOSE";
	const openChart = (event: React.MouseEvent<HTMLAnchorElement>) => {
		if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
		const focused = mode === "run" ? focusedCandidate : focusedChange;
		if (!focused) return;
		event.preventDefault();
		onOpenChart(focused.instrument_id, false);
	};
	if (mode === "changes" && focusedChange) {
		const primarySrc = focusedChange.sources[0] ?? null;
		const rankDelta =
			primarySrc?.prev_rank != null && primarySrc?.rank != null ? primarySrc.prev_rank - primarySrc.rank : null;
		const isAdded = primarySrc?.change_kind === "added";
		const comparisonDate = comparisonPriceDate(focusedChange);
		const chartHref = `/instruments/${focusedChange.instrument_id}?tab=chart&source=screener&observeDate=${encodeURIComponent(observationDate)}`;

		return (
			<aside
				aria-label="聚焦标的检视"
				data-testid="screener-inspector-pane"
				className="flex h-full min-h-0 flex-col bg-(--surface-canvas) text-xs"
			>
				<div className="min-h-0 flex-1 overflow-y-auto divide-y divide-(--border-subtle)">
					<div className="space-y-2 px-4 py-3.5">
						<p data-testid="screener-inspector-temporal-line" className="font-data text-xs text-(--text-secondary)">
							观察日 {observationDate} · {settled ? "已收盘确认" : "待收盘截止"} · 最早执行{" "}
							{earliestExecutableDate ?? "待核"}
						</p>
						<div className="flex items-start justify-between gap-2">
							<div>
								<h2 className="text-base font-semibold text-(--text-primary)">{focusedChange.name}</h2>
								<p className="whitespace-nowrap font-data text-xs text-(--text-tertiary)">
									{focusedChange.ticker} · {settled ? "已收盘确认" : "待收盘"}
								</p>
							</div>
							<div className="text-right">
								<div className="font-tabular text-base font-semibold text-(--text-primary)">
									{comparisonDate ? `对照日 ${comparisonDate}` : priceLabel}{" "}
									{focusedChange.close != null ? `¥${focusedChange.close.toFixed(2)}` : "—"}
								</div>
								<span
									className={`inline-block whitespace-nowrap rounded-(--radius-2) px-1.5 py-0.5 text-xs font-medium bg-(--surface-canvas) text-(--text-primary)`}
								>
									{!primarySrc ? "暂无可比来源" : isAdded ? "新增" : "退出"}
									{rankDelta !== null
										? ` · 第 ${primarySrc?.prev_rank} → ${primarySrc?.rank} 名 · K1 ${k1} / K2 ${k2}`
										: " · 无可比名次"}
								</span>
							</div>
						</div>

						{primarySrc && (
							<div className="space-y-1.5 pt-1">
								<RankCrossingLegend k1={k1} k2={k2} />
								{primarySrc.rank != null && (
									<RankTrajectoryCell
										previousRank={primarySrc.prev_rank ?? null}
										currentRank={primarySrc.rank ?? maxRank}
										buyLineK1={k1}
										exitLineK2={k2}
										maxRank={maxRank}
									/>
								)}
								<div className="grid grid-cols-3 gap-2 border-t border-(--border-subtle)/60 pt-2 font-tabular">
									<div>
										<div className="font-sans text-(--text-tertiary)">上次排名</div>
										<div className="font-semibold text-(--text-primary)">
											{primarySrc.prev_rank != null ? `#${primarySrc.prev_rank}` : "—"}
										</div>
									</div>
									<div>
										<div className="font-sans text-(--text-tertiary)">买入线 K1</div>
										<div className="font-semibold text-(--text-primary)">Top {k1}</div>
									</div>
									<div>
										<div className="font-sans text-(--text-tertiary)">本次排名</div>
										<div className="font-semibold text-(--text-primary)">
											{primarySrc.rank != null ? `#${primarySrc.rank}` : "跌出"}
										</div>
									</div>
								</div>
							</div>
						)}
					</div>

					{/* Decisive conditions */}
					<div className="space-y-2 px-4 py-3.5">
						<h3 className="ditto-sec-title text-(--text-primary)">决定性条件与命中明细</h3>
						<ul className="divide-y divide-(--border-subtle) border-y border-(--border-subtle)">
							{focusedChange.sources.map((src) => (
								<li
									key={`${src.screener_id}:${src.change_kind}`}
									className="flex items-center justify-between gap-2 py-2"
								>
									<div className="min-w-0">
										<div className="truncate font-medium text-(--text-primary)">{src.screener_name}</div>
										<div className="font-tabular text-(--text-tertiary)">
											{src.metric_label || "score"}:{" "}
											{src.hit_value !== null ? src.hit_value.toFixed(3) : (src.score?.toFixed(3) ?? "—")}
											{src.threshold !== null ? ` / 阈值 ${src.threshold.toFixed(2)}` : ""}
										</div>
									</div>
									<span className="shrink-0 font-tabular text-(--text-secondary)">
										{src.change_kind === "added" ? "新增" : "退出"}
									</span>
								</li>
							))}
						</ul>
					</div>
					<PlanInspection
						isHistoricalReadOnly={isHistoricalReadOnly}
						key={focusedChange.instrument_id}
						plans={plans}
						manualAccounts={manualAccounts}
					/>
				</div>

				{/* Primary Actions */}
				<div className="shrink-0 flex flex-col gap-2 border-t border-(--border-subtle) px-4 py-3.5">
					{primarySrc && (
						<Button
							type="button"
							size="sm"
							variant="default"
							disabled={isHistoricalReadOnly}
							data-testid="screener-inspector-save-plan"
							onClick={() => onOpenPlanModal(focusedChange, primarySrc)}
						>
							保存观察 / 记入次日计划
						</Button>
					)}
					<div className="flex items-center justify-between gap-2">
						<Button type="button" size="xs" variant="outline" onClick={onOpenQuickChart} className="flex-1">
							右侧快览 (Space)
						</Button>
						<a
							href={chartHref}
							onClick={openChart}
							className="inline-flex h-7 flex-1 items-center justify-center gap-1 rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-panel-base) px-2 text-xs font-medium text-(--text-link) hover:bg-(--interaction-hover-subtle-bg)"
						>
							<span>打开图表</span>
							<DittoIcon name="arrow-right" size={11} />
						</a>
					</div>
				</div>
			</aside>
		);
	}

	if (mode === "run" && focusedCandidate) {
		const chartHref = `/instruments/${focusedCandidate.instrument_id}?tab=chart&source=screener&observeDate=${encodeURIComponent(observationDate)}${visit ? `&visit=${encodeURIComponent(visit)}` : ""}`;
		return (
			<aside
				aria-label="聚焦标的检视"
				data-testid="screener-inspector-pane"
				className="flex h-full min-h-0 flex-col bg-(--surface-canvas) text-xs"
			>
				<div className="min-h-0 flex-1 overflow-y-auto divide-y divide-(--border-subtle)">
					<div className="space-y-2 px-4 py-3.5">
						<p data-testid="screener-inspector-temporal-line" className="font-data text-xs text-(--text-secondary)">
							观察日 {observationDate} · {settled ? "已收盘确认" : "待收盘截止"} · 最早执行{" "}
							{earliestExecutableDate ?? "待核"}
						</p>
						<div className="flex items-start justify-between gap-2">
							<div>
								<h2 className="text-base font-semibold text-(--text-primary)">{focusedCandidate.name}</h2>
								<p className="whitespace-nowrap font-data text-xs text-(--text-tertiary)">
									{focusedCandidate.ticker} · {settled ? "已收盘确认" : "待收盘"}
								</p>
							</div>
							<div className="text-right font-tabular">
								<div className="text-base font-semibold text-(--text-primary)">
									{priceLabel} {focusedCandidate.close != null ? `¥${focusedCandidate.close.toFixed(2)}` : "—"}
								</div>
								<div className="text-(--text-secondary)">排名 #{focusedCandidate.rank}</div>
							</div>
						</div>
						<div className="grid grid-cols-2 gap-2 border-t border-(--border-subtle)/60 pt-2 font-tabular">
							<div>
								<div className="font-sans text-(--text-tertiary)">综合得分</div>
								<div className="font-semibold text-(--text-primary)">{focusedCandidate.score.toFixed(3)}</div>
							</div>
							<div>
								<div className="font-sans text-(--text-tertiary)">连续在榜</div>
								<div className="font-semibold text-(--text-primary)">{focusedCandidate.stay_days ?? 1} 日</div>
							</div>
						</div>
					</div>
					<PlanInspection
						isHistoricalReadOnly={isHistoricalReadOnly}
						key={focusedCandidate.instrument_id}
						plans={plans}
						manualAccounts={manualAccounts}
					/>
				</div>
				<div className="shrink-0 flex items-center justify-between gap-2 border-t border-(--border-subtle) px-4 py-3.5">
					<Button type="button" size="xs" variant="outline" onClick={onOpenQuickChart} className="flex-1">
						右侧快览 (Space)
					</Button>
					<a
						href={chartHref}
						onClick={openChart}
						className="inline-flex h-7 flex-1 items-center justify-center gap-1 rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-panel-base) px-2 text-xs font-medium text-(--text-link) hover:bg-(--interaction-hover-subtle-bg)"
					>
						<span>打开图表</span>
						<DittoIcon name="arrow-right" size={11} />
					</a>
				</div>
			</aside>
		);
	}

	return (
		<aside
			aria-label="聚焦标的检视"
			data-testid="screener-inspector-pane"
			className="flex h-full min-h-0 flex-col items-center justify-center bg-(--surface-canvas) p-6 text-center text-xs text-(--text-tertiary)"
		>
			<p>使用 J / K 或点击左侧候选行检视排名穿越轨迹与决定性条件。</p>
		</aside>
	);
}
