import { Link } from "@tanstack/react-router";
import { useMemo } from "react";
import type { ResearchStudyDraftResponse } from "@/api/research-workspace";
import { MacroMiniChart } from "@/components/data/macro-mini-chart";
import { useNavigationTrailStore } from "@/features/navigation";
import {
	type BacktestRouteSearch,
	type FactorLabRouteSearch,
	parseBacktestRouteSearch,
	parseFactorLabRouteSearch,
	type RecentResearchSnapshot,
	readRecentResearchSnapshot,
} from "@/lib/recent-research";

const SAFE_DECODED_RUN_ID = /^[A-Za-z0-9._:-]+$/;

type SafeContinueRoute =
	| { readonly to: "/research/backtests"; readonly search: BacktestRouteSearch }
	| {
			readonly to: "/research/backtests/$id";
			readonly params: { readonly id: string };
			readonly search: BacktestRouteSearch;
	  }
	| { readonly to: "/research/factors"; readonly search: FactorLabRouteSearch }
	| { readonly to: "/markets" };

function extractSearchRecord(href: string): Record<string, unknown> {
	try {
		const url = new URL(href, "http://ditto.local");
		return Object.fromEntries(url.searchParams.entries());
	} catch {
		return {};
	}
}

export function resolveSafeContinueRoute(href: string): SafeContinueRoute {
	const raw = href.trim();
	const pathname = (raw.split("?")[0] ?? "").trim();
	const rawSearch = extractSearchRecord(raw);
	const backtestMatch = /^\/research\/backtests\/([^/]+)$/.exec(pathname);
	if (backtestMatch?.[1]) {
		try {
			const decodedId = decodeURIComponent(backtestMatch[1]);
			if (SAFE_DECODED_RUN_ID.test(decodedId)) {
				return {
					to: "/research/backtests/$id",
					params: { id: decodedId },
					search: parseBacktestRouteSearch(rawSearch),
				};
			}
		} catch {
			// Invalid percent-encoding falls back safely to /research/backtests.
		}
	}
	if (pathname === "/research/factors") {
		return { to: "/research/factors", search: parseFactorLabRouteSearch(rawSearch) };
	}
	if (pathname === "/markets") return { to: "/markets" };
	return { to: "/research/backtests", search: parseBacktestRouteSearch(rawSearch) };
}

const QUESTION_TYPE_LABELS: Readonly<Record<string, string>> = {
	crash_breadth: "急跌广度反例验证",
	regime_shift: "风格切换反例验证",
	concentration_ablation: "头部集中度剔除验证",
};

export interface TodayContinueRailProps {
	readonly snapshot?: RecentResearchSnapshot | null;
	readonly studyDrafts?: readonly ResearchStudyDraftResponse[] | undefined;
}

export function TodayContinueRail({ snapshot, studyDrafts }: TodayContinueRailProps) {
	const resolved = useMemo(() => snapshot ?? readRecentResearchSnapshot(), [snapshot]);
	const continueTarget = useMemo(() => (resolved ? resolveSafeContinueRoute(resolved.href) : null), [resolved]);
	const featuredStudy = useMemo(
		() =>
			(studyDrafts ?? []).find((draft) => Boolean(draft.active_month || draft.observation_months.length > 0)) ??
			studyDrafts?.[0] ??
			null,
		[studyDrafts],
	);
	const counterexampleMonth = featuredStudy?.active_month ?? featuredStudy?.observation_months.at(-1) ?? null;

	const pushTodayTrail = (selectionKey: string, focusSelector: string) => {
		useNavigationTrailStore.getState().pushFrame({
			route: "/",
			label: "今日驾驶舱",
			selectionKey,
			focusSelector,
		});
	};

	return (
		<aside
			aria-label="继续上次研究"
			data-testid="today-continue-rail"
			data-info-level="l2"
			data-info-unit="today-continue-research"
			className="flex flex-col border-b border-(--color-border-subtle) bg-(--color-surface-strip) px-4 py-3 min-[900px]:border-b-0 min-[900px]:border-l min-[900px]:bg-(--color-surface-0)"
		>
			{/* Compact single-row strip on narrow screens (<900px), full column on desktop (>=900px) */}
			<div className="flex flex-wrap items-center justify-between gap-2 min-[900px]:flex-col min-[900px]:items-stretch min-[900px]:gap-3">
				<div className="flex items-center justify-between gap-2">
					<h2 className="text-xs font-semibold text-(--color-foreground)">继续上次研究</h2>
					{resolved && (
						<span className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) px-1.5 py-0.5 text-xs text-(--color-foreground-secondary)">
							{resolved.kind === "factor" ? "因子" : "回测对比"}
						</span>
					)}
				</div>

				{resolved && continueTarget ? (
					<>
						<div className="min-w-0 space-y-1">
							<p className="truncate text-sm font-medium text-(--color-foreground)">{resolved.title}</p>
							<p className="font-data text-xs text-(--color-foreground-secondary)">
								区间 {resolved.dateRange}
								{resolved.pinnedDate ? ` · 钉住 ${resolved.pinnedDate}` : ""}
							</p>
						</div>

						{resolved.dates.length > 0 && (
							<div className="hidden min-[900px]:block">
								<MacroMiniChart
									title={resolved.title}
									ariaLabel={`${resolved.title} 迷你双曲线预览`}
									dates={resolved.dates}
									height={132}
									series={[
										{
											id: "variant",
											label: resolved.variantLabel,
											values: resolved.variantValues,
											color: "var(--chart-run-1)",
											lineStyle: "solid",
										},
										{
											id: "baseline",
											label: resolved.baselineLabel,
											values: resolved.baselineValues,
											color: "var(--chart-series-neutral)",
											lineStyle: "dashed",
										},
									]}
								/>
							</div>
						)}

						{continueTarget.to === "/research/backtests/$id" ? (
							<Link
								to="/research/backtests/$id"
								params={continueTarget.params}
								search={continueTarget.search}
								data-trail-selection-key="today-continue-cta"
								onClick={() => pushTodayTrail("today-continue-cta", '[data-trail-selection-key="today-continue-cta"]')}
								className="inline-flex h-8 items-center justify-center rounded-(--radius-sm) bg-(--action-primary-bg) px-3 text-xs font-medium text-(--action-primary-fg) transition-colors hover:bg-(--action-primary-hover)"
							>
								一键续研 →
							</Link>
						) : continueTarget.to === "/research/backtests" ? (
							<Link
								to="/research/backtests"
								search={continueTarget.search}
								data-trail-selection-key="today-continue-cta"
								onClick={() => pushTodayTrail("today-continue-cta", '[data-trail-selection-key="today-continue-cta"]')}
								className="inline-flex h-8 items-center justify-center rounded-(--radius-sm) bg-(--action-primary-bg) px-3 text-xs font-medium text-(--action-primary-fg) transition-colors hover:bg-(--action-primary-hover)"
							>
								一键续研 →
							</Link>
						) : continueTarget.to === "/research/factors" ? (
							<Link
								to="/research/factors"
								search={continueTarget.search}
								data-trail-selection-key="today-continue-cta"
								onClick={() => pushTodayTrail("today-continue-cta", '[data-trail-selection-key="today-continue-cta"]')}
								className="inline-flex h-8 items-center justify-center rounded-(--radius-sm) bg-(--action-primary-bg) px-3 text-xs font-medium text-(--action-primary-fg) transition-colors hover:bg-(--action-primary-hover)"
							>
								一键续研 →
							</Link>
						) : (
							<Link
								to="/markets"
								data-trail-selection-key="today-continue-cta"
								onClick={() => pushTodayTrail("today-continue-cta", '[data-trail-selection-key="today-continue-cta"]')}
								className="inline-flex h-8 items-center justify-center rounded-(--radius-sm) bg-(--action-primary-bg) px-3 text-xs font-medium text-(--action-primary-fg) transition-colors hover:bg-(--action-primary-hover)"
							>
								一键续研 →
							</Link>
						)}
					</>
				) : (
					<div className="flex flex-wrap items-center gap-3 min-[900px]:flex-col min-[900px]:items-stretch">
						<p className="text-xs text-(--color-foreground-secondary)">
							暂无最近因子或回测对比记录，可从下方快速入口进入研究工作面。
						</p>
						<div className="flex flex-wrap gap-2 min-[900px]:flex-col">
							<Link
								to="/research/factors"
								className="inline-flex h-8 items-center justify-between rounded-(--radius-sm) border border-(--color-border) bg-(--color-surface-1) px-3 text-xs font-medium text-(--color-foreground) hover:bg-(--color-interaction-hover-subtle-bg)"
							>
								<span>因子实验室</span>
								<span className="font-data text-(--color-foreground-secondary)">G F</span>
							</Link>
							<Link
								to="/research/backtests"
								className="inline-flex h-8 items-center justify-between rounded-(--radius-sm) border border-(--color-border) bg-(--color-surface-1) px-3 text-xs font-medium text-(--color-foreground) hover:bg-(--color-interaction-hover-subtle-bg)"
							>
								<span>回测与对比台</span>
								<span className="font-data text-(--color-foreground-secondary)">G B</span>
							</Link>
							<Link
								to="/markets"
								className="inline-flex h-8 items-center justify-between rounded-(--radius-sm) border border-(--color-border) bg-(--color-surface-1) px-3 text-xs font-medium text-(--color-foreground) hover:bg-(--color-interaction-hover-subtle-bg)"
							>
								<span>市场全景三视角</span>
								<span className="font-data text-(--color-foreground-secondary)">G M</span>
							</Link>
						</div>
					</div>
				)}

				{/* Spec A8: Counterexample-Month Research Question Jump Card (SQLite research_study_drafts) */}
				{featuredStudy && counterexampleMonth && (
					<div
						data-testid="today-counterexample-research-card"
						className="space-y-2 border-t border-(--color-border-subtle) pt-3"
					>
						<div className="flex items-center justify-between gap-2">
							<span className="text-xs font-semibold text-(--color-foreground)">研究问题 · 反例月直达</span>
							<span className="rounded-(--radius-sm) border border-(--brand-accent)/40 bg-(--brand-accent-subtle) px-1.5 py-0.5 font-data text-xs text-(--brand-accent-stamp-fg)">
								{counterexampleMonth}
							</span>
						</div>
						<p className="text-xs text-(--color-foreground-secondary)">
							{QUESTION_TYPE_LABELS[featuredStudy.question_type] ?? featuredStudy.question_type}
							{featuredStudy.regime_highlight ? ` · 市场状态「${featuredStudy.regime_highlight}」` : ""}
						</p>
						<p className="truncate font-data text-xs text-(--color-foreground-tertiary)">{featuredStudy.formula}</p>
						<Link
							to="/research/factors"
							search={{ month: counterexampleMonth, studyId: featuredStudy.study_id }}
							data-testid="today-counterexample-jump-link"
							data-trail-selection-key={featuredStudy.study_id}
							onClick={() => pushTodayTrail(featuredStudy.study_id, '[data-testid="today-counterexample-jump-link"]')}
							className="inline-flex h-8 w-full items-center justify-center rounded-(--radius-sm) border border-(--brand-accent) bg-(--brand-accent-subtle) px-3 text-xs font-medium text-(--brand-accent-stamp-fg) transition-colors hover:bg-(--interaction-selected-bg)"
						>
							直达反例月 {counterexampleMonth} →
						</Link>
					</div>
				)}
			</div>
		</aside>
	);
}
