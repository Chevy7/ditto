import { Link } from "@tanstack/react-router";
import { useMemo } from "react";
import { DittoIcon } from "@/components/ui/ditto-icon";
import type { ResearchStudyDraftResponse } from "@/entities/query-clock";
import { useNavigationTrailStore } from "@/features/navigation";
import {
	type BacktestRouteSearch,
	type FactorLabRouteSearch,
	parseBacktestRouteSearch,
	parseFactorLabRouteSearch,
	type RecentResearchSnapshot,
	readRecentResearchSnapshot,
} from "@/lib/recent-research";
import type { TodayStrategySignalItem, WatchlistAlertResponse } from "../api/today-summary";
import { formatAlertFlagLabel } from "../model/today-view-model";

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
	readonly watchlistAlerts?: readonly WatchlistAlertResponse[] | undefined;
	readonly activeStrategySignals?: readonly TodayStrategySignalItem[] | undefined;
	readonly dataAvailable?: boolean | undefined;
	readonly asOfDate?: string | null | undefined;
	readonly onFocusInstrument?: (instrumentId: number) => void;
	readonly onToggleQuickChart?: (
		target: {
			readonly instrumentId: number;
			readonly ticker: string;
			readonly name: string;
			readonly observeDate?: string | null;
		},
		el: HTMLElement | null,
	) => void;
}

/**
 * V15 `300px` Right Rail (`--surface-canvas`) structured into 3 hairline sections + bottom Wave status anchor:
 * 1. 风险提醒 (Risk & Signal alerts with direct `核对 →`)
 * 2. 待复查的研究 (Recent research snapshot + counterexample-month study jump)
 * 3. 近期持仓事件 / 活跃策略 (Watchlist triggers + calendar jump)
 * Bottom: Wave data-readiness bar (`运维`)
 */
export function TodayContinueRail({
	snapshot,
	studyDrafts,
	watchlistAlerts = [],
	activeStrategySignals = [],
	dataAvailable = true,
	asOfDate = null,
	onFocusInstrument,
	onToggleQuickChart,
}: TodayContinueRailProps) {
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
			aria-label="右侧上下文检视栏"
			data-testid="today-continue-rail"
			data-info-level="l2"
			data-info-unit="today-continue-research"
			className="flex h-full min-h-0 flex-col bg-(--surface-canvas) text-xs"
		>
			{/* Section 1: Risk Reminders */}
			<section className="space-y-2 border-b border-(--border-subtle) px-4 py-3.5">
				<div className="flex items-center justify-between gap-2">
					<h2 className="ditto-sec-title text-(--text-primary)">风险提醒</h2>
					<Link
						to="/portfolio/signals"
						className="inline-flex items-center gap-1 text-xs font-medium text-(--text-link) hover:underline"
					>
						<span>核对</span>
						<DittoIcon name="arrow-right" size={12} />
					</Link>
				</div>
				{activeStrategySignals.length > 0 ? (
					<ul className="space-y-2">
						{activeStrategySignals.slice(0, 2).map((sig) => (
							<li key={`${sig.strategy_id}-${sig.run_id}`} className="space-y-0.5">
								<Link
									to="/portfolio/signals"
									data-trail-selection-key={`today-signal-${sig.strategy_id}`}
									onClick={() =>
										pushTodayTrail(sig.strategy_id, `[data-trail-selection-key="today-signal-${sig.strategy_id}"]`)
									}
									className="inline-flex items-baseline gap-1.5 font-medium text-(--text-primary) hover:text-(--text-link)"
								>
									<span>{sig.strategy_name}</span>
									<span className="font-tabular text-(--text-tertiary)">· {sig.target_count} 项信号</span>
								</Link>
								<p className="text-(--text-secondary)">{sig.summary}</p>
							</li>
						))}
					</ul>
				) : (
					<p className="text-(--text-tertiary)">当前暂无活跃策略生成新信号。</p>
				)}
			</section>

			{/* Section 2: Pending Research Review */}
			<section className="space-y-2 border-b border-(--border-subtle) px-4 py-3.5">
				<div className="flex items-center justify-between gap-2">
					<h2 className="ditto-sec-title text-(--text-primary)">待复查的研究</h2>
					{featuredStudy && counterexampleMonth ? (
						<Link
							to="/research/factors"
							search={{ month: counterexampleMonth, studyId: featuredStudy.study_id }}
							data-testid="today-counterexample-jump-link"
							data-trail-selection-key={featuredStudy.study_id}
							onClick={() => pushTodayTrail(featuredStudy.study_id, '[data-testid="today-counterexample-jump-link"]')}
							className="inline-flex items-center gap-1 text-xs font-medium text-(--text-link) hover:underline"
						>
							<span>查看反证月份</span>
							<DittoIcon name="arrow-right" size={12} />
						</Link>
					) : (
						<Link to="/research/factors" className="text-xs text-(--text-link) hover:underline">
							因子实验室
						</Link>
					)}
				</div>

				{featuredStudy && counterexampleMonth && (
					<div data-testid="today-counterexample-research-card" className="space-y-1">
						<p className="font-medium text-(--text-primary)">
							{QUESTION_TYPE_LABELS[featuredStudy.question_type] ?? featuredStudy.question_type}
						</p>
						<p className="truncate font-data text-xs text-(--text-tertiary)">
							{featuredStudy.formula} · {counterexampleMonth}
						</p>
					</div>
				)}

				{resolved && continueTarget ? (
					<div className="space-y-1.5 pt-1">
						<p className="text-(--text-tertiary)">继续上次研究</p>
						<p className="truncate font-medium text-(--text-primary)">{resolved.title}</p>
						<p className="font-tabular text-xs text-(--text-tertiary)">
							{resolved.kind === "factor" ? "因子研究" : "回测对比"} · 区间 {resolved.dateRange}
							{resolved.pinnedDate ? ` · 钉住 ${resolved.pinnedDate}` : ""}
						</p>
						{continueTarget.to === "/research/backtests/$id" ? (
							<Link
								to="/research/backtests/$id"
								params={continueTarget.params}
								search={continueTarget.search}
								data-trail-selection-key="today-continue-cta"
								onClick={() => pushTodayTrail("today-continue-cta", '[data-trail-selection-key="today-continue-cta"]')}
								className="inline-flex items-center gap-1 font-medium text-(--text-link) hover:underline"
							>
								<span>一键续研</span>
								<DittoIcon name="arrow-right" size={12} />
							</Link>
						) : continueTarget.to === "/research/backtests" ? (
							<Link
								to="/research/backtests"
								search={continueTarget.search}
								data-trail-selection-key="today-continue-cta"
								onClick={() => pushTodayTrail("today-continue-cta", '[data-trail-selection-key="today-continue-cta"]')}
								className="inline-flex items-center gap-1 font-medium text-(--text-link) hover:underline"
							>
								<span>一键续研</span>
								<DittoIcon name="arrow-right" size={12} />
							</Link>
						) : continueTarget.to === "/research/factors" ? (
							<Link
								to="/research/factors"
								search={continueTarget.search}
								data-trail-selection-key="today-continue-cta"
								onClick={() => pushTodayTrail("today-continue-cta", '[data-trail-selection-key="today-continue-cta"]')}
								className="inline-flex items-center gap-1 font-medium text-(--text-link) hover:underline"
							>
								<span>一键续研</span>
								<DittoIcon name="arrow-right" size={12} />
							</Link>
						) : (
							<Link
								to="/markets"
								data-trail-selection-key="today-continue-cta"
								onClick={() => pushTodayTrail("today-continue-cta", '[data-trail-selection-key="today-continue-cta"]')}
								className="inline-flex items-center gap-1 font-medium text-(--text-link) hover:underline"
							>
								<span>一键续研</span>
								<DittoIcon name="arrow-right" size={12} />
							</Link>
						)}
					</div>
				) : (
					!featuredStudy && (
						<p className="text-(--text-tertiary)">暂无待复查研究草稿，可从左侧研究域开启因子或回测分析。</p>
					)
				)}
			</section>

			{/* Section 3: Recent Holding Events & Watchlist Alerts */}
			<section className="space-y-2 border-b border-(--border-subtle) px-4 py-3.5">
				<div className="flex items-center justify-between gap-2">
					<h2 className="ditto-sec-title text-(--text-primary)">近期持仓事件</h2>
					<Link
						to="/markets/calendar"
						className="inline-flex items-center gap-1 text-xs font-medium text-(--text-link) hover:underline"
					>
						<span>日历</span>
						<DittoIcon name="arrow-right" size={12} />
					</Link>
				</div>
				{watchlistAlerts.length > 0 ? (
					<div role="listbox" aria-label="近期持仓告警" className="space-y-1.5">
						{watchlistAlerts.slice(0, 5).map((alert) => (
							<div
								key={alert.instrument_id}
								role="option"
								aria-selected={false}
								data-testid={`today-alert-row-${alert.instrument_id}`}
								tabIndex={0}
								onClick={() => onFocusInstrument?.(alert.instrument_id)}
								onKeyDown={(event) => {
									if (event.key === " " || event.code === "Space") {
										event.preventDefault();
										onToggleQuickChart?.(
											{
												instrumentId: alert.instrument_id,
												ticker: alert.ticker,
												name: alert.name,
												observeDate: alert.trade_date ?? asOfDate ?? null,
											},
											event.currentTarget,
										);
									}
								}}
								className="flex items-start justify-between gap-2 rounded-(--radius-2) px-1 py-0.5 hover:bg-(--interaction-hover-subtle-bg) focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-(--brand-accent)"
							>
								<div className="min-w-0 space-y-0.5">
									<Link
										to="/instruments/$id"
										params={{ id: String(alert.instrument_id) }}
										search={{
											tab: "chart",
											...(alert.trade_date ? { observeDate: alert.trade_date } : {}),
										}}
										data-trail-selection-key={`today-instrument-${alert.instrument_id}`}
										onClick={() =>
											pushTodayTrail(
												String(alert.instrument_id),
												`[data-trail-selection-key="today-instrument-${alert.instrument_id}"]`,
											)
										}
										className="block truncate font-medium text-(--text-primary) hover:text-(--text-link)"
									>
										{alert.name}
									</Link>
									{(alert.alert_flags ?? []).length > 0 && (
										<div className="flex flex-wrap gap-1">
											{(alert.alert_flags ?? []).map((flag) => (
												<span
													key={flag}
													className="rounded-(--radius-2) bg-(--status-warn-bg) px-1 py-0.25 text-xs text-(--status-warn-fg)"
												>
													{formatAlertFlagLabel(flag)}
												</span>
											))}
										</div>
									)}
								</div>
								<span className="shrink-0 font-tabular text-(--text-tertiary)">
									{alert.trade_date?.slice(5) ?? "今日"}
								</span>
							</div>
						))}
					</div>
				) : (
					<p className="text-(--text-tertiary)">当前自选标的在此时点无越线或排雷告警。</p>
				)}
			</section>

			{/* Bottom-anchored Wave status bar */}
			<div className="mt-auto flex items-center justify-between gap-2 border-t border-(--border-subtle) px-4 py-2.5 text-xs">
				<span className="inline-flex items-center gap-1.5 text-(--text-secondary)">
					<span
						aria-hidden="true"
						className={`inline-block size-1.5 rounded-full ${dataAvailable ? "bg-(--status-ok-fg)" : "bg-(--status-warn-fg)"}`}
					/>
					<span className="font-tabular">
						{dataAvailable ? `数据湖就绪 · ${asOfDate ?? "实时"}` : "当日快照待补齐"}
					</span>
				</span>
				<Link to="/system" className="text-(--text-link) hover:underline">
					运维
				</Link>
			</div>
		</aside>
	);
}
