import {
	type ComponentRef,
	type KeyboardEvent,
	lazy,
	type RefObject,
	Suspense,
	useEffect,
	useRef,
	useState,
} from "react";
import {
	BrinsonAttributionChart,
	DittoTable,
	type DittoTableColumn,
	type ExecutionAlphaLegId,
	type ExecutionAlphaStepId,
	ExecutionAlphaWaterfall,
	MonthlyPnlCalendarHeatmap,
	ZeroAxisContributionBar,
} from "@/components/data";
import { WorkspaceSplitLayout } from "@/components/layout";
import { Button } from "@/components/ui/button";
import { DittoIcon } from "@/components/ui/ditto-icon";
import { attachGlobalShortcuts } from "@/lib/keyboard-registry";
import { publishStatusHint } from "@/lib/status-hint-bus";
import type {
	CalendarDayCellResponse,
	LiveBacktestDriftResponse,
	PlanDeviationItemResponse,
	ReviewCockpitResponse,
	TradeReplayMetricsResponse,
} from "../../api/review-cockpit";
import type { ReviewInstrumentLabel } from "../hooks/use-review-cockpit";
import { reviewBenchmark } from "../model/review-benchmark";
import { fmtReviewSignedMoney, MISSING_COMPARATOR_LABELS } from "../model/review-view-model";

const VETO_REASON_LABELS: Readonly<Record<string, string>> = {
	PA_Resistance_Rejection: "PA 关键阻力位受阻",
	THESIS_INVALIDATED: "交易逻辑失效",
	RISK_LIMIT_BREACH: "触发风控上限",
	LIQUIDITY_CONCERN: "流动性不足",
};

function formatVetoReasonCode(code: string | null | undefined): string {
	if (!code) return "未记录";
	const label = VETO_REASON_LABELS[code];
	return label ? `${label} (${code})` : code;
}

const STEP_FALLBACK_LABELS: Readonly<Record<ExecutionAlphaStepId, string>> = {
	model: "Model 理论基准",
	friction: "成交滑点与费用",
	paper: "Paper 规则模拟",
	timing: "择时价差",
	veto: "主动否决",
	override_exit: "主观覆盖与止盈止损",
	unexplained_residual: "未解释残差",
	manual: "Manual 实盘结果",
};

const LazyStyleAttributionPanel = lazy(() =>
	import("./review-style-attribution-panel").then((module) => ({ default: module.ReviewStyleAttributionPanel })),
);

const LazyLiveBacktestDriftPanel = lazy(() =>
	import("./review-live-backtest-drift-panel").then((module) => ({ default: module.ReviewLiveBacktestDriftPanel })),
);

export interface ReviewAttributionTabProps {
	readonly cockpit: ReviewCockpitResponse;
	readonly accountRef: RefObject<HTMLSelectElement | null>;
	readonly trackRef: RefObject<HTMLDivElement | null>;
	readonly replayOpen: boolean;
	readonly isComparable: boolean;
	readonly vetoCoverageText: string | undefined;
	readonly selectedLegId: ExecutionAlphaLegId | null;
	readonly onSelectLeg: (leg: ExecutionAlphaLegId | null) => void;
	readonly activeWaterfallStepId: ExecutionAlphaStepId;
	readonly onSelectStep: (step: ExecutionAlphaStepId) => void;
	readonly activeWaterfallLeg: {
		readonly label: string;
		readonly delta_return: number;
		readonly detail_note?: string | null;
		readonly linked_trade_ids: readonly string[];
		readonly linked_veto_ids?: readonly string[];
	} | null;
	readonly evidenceRailTrades: readonly TradeReplayMetricsResponse[];
	readonly activeTradeId: string | null;
	readonly onActiveTradeChange: (tradeId: string | null) => void;
	readonly onOpenTradeReplay: (tradeId: string, triggerEl: HTMLElement | null) => void;
	readonly driftPaperAccountId: string;
	readonly paperAccountsError: boolean;
	readonly paperAccountsSuccess: boolean;
	readonly onRetryPaperAccounts: () => void;
	readonly strategyCatalogReady: boolean;
	readonly driftStrategyId: string | undefined;
	readonly driftBoundStrategyId: string | undefined;
	readonly driftBoundStrategyName: string | undefined;
	readonly liveBacktestDrift: LiveBacktestDriftResponse | undefined;
	readonly onRetryDrift: (() => void) | undefined;
	readonly calendarYm: { readonly year: number; readonly month: number };
	readonly onChangeCalendarYm: (ym: { readonly year: number; readonly month: number }) => void;
	readonly calendarDays: readonly CalendarDayCellResponse[] | undefined;
	readonly calendarThrough: string | null;
	readonly onRetryCalendar: (() => void) | undefined;
	readonly selectedCalendarDate: string | null;
	readonly onSelectCalendarDate: (d: string | null) => void;
	readonly selectedDayCell: CalendarDayCellResponse | null;
	readonly selectedDayTrades: readonly TradeReplayMetricsResponse[];
	readonly planDeviations: readonly PlanDeviationItemResponse[];
	readonly expandedPlanId: string | null;
	readonly onToggleExpandedPlan: (planId: string) => void;
	readonly instrumentLabelMap: ReadonlyMap<number, ReviewInstrumentLabel>;
	readonly filteredTrades: readonly TradeReplayMetricsResponse[] | undefined;
	readonly tradeColumns: readonly DittoTableColumn<TradeReplayMetricsResponse>[];
	readonly onOpenBlindReplay: (() => void) | undefined;
}

/**
 * Tab 1 (`三账户归因`): V15 58/42 `WorkspaceSplitLayout`.
 * Left 58%: 8-step closed Execution Alpha Waterfall, Brinson, CNE6-Lite 6-Style, Live-vs-Backtest Drift, Monthly Calendar.
 * Right 42% (`--surface-canvas`): Waterfall Evidence Rail with `ZeroAxisContributionBar`, Top-10 Contributors,
 * Deviation-first Plans, Per-trade replay table, and Blind Replay CTA.
 */
export function ReviewAttributionTab({
	cockpit,
	accountRef,
	trackRef,
	replayOpen,
	isComparable,
	vetoCoverageText,
	selectedLegId,
	onSelectLeg,
	activeWaterfallStepId,
	onSelectStep,
	activeWaterfallLeg,
	evidenceRailTrades,
	activeTradeId,
	onActiveTradeChange,
	onOpenTradeReplay,
	driftPaperAccountId,
	paperAccountsError,
	paperAccountsSuccess,
	onRetryPaperAccounts,
	strategyCatalogReady,
	driftStrategyId,
	driftBoundStrategyId,
	driftBoundStrategyName,
	liveBacktestDrift,
	onRetryDrift,
	calendarYm,
	onChangeCalendarYm,
	calendarDays,
	calendarThrough,
	onRetryCalendar,
	selectedCalendarDate,
	onSelectCalendarDate,
	selectedDayCell,
	selectedDayTrades,
	planDeviations,
	expandedPlanId,
	onToggleExpandedPlan,
	instrumentLabelMap,
	filteredTrades,
	tradeColumns,
	onOpenBlindReplay,
}: ReviewAttributionTabProps) {
	const [expandedVeto, setExpandedVeto] = useState<string | null>(null);
	const rightRef = useRef<HTMLDivElement>(null);
	const evidenceRef = useRef<HTMLElement>(null);
	const tradeTableRef = useRef<ComponentRef<typeof DittoTable>>(null);
	const firstCase = () => evidenceRef.current?.querySelector<HTMLElement>("[data-linked-case]");
	// Let overlays and the replay drawer unwind before returning from a case or trade.
	useEffect(() => {
		if (replayOpen) return;
		return attachGlobalShortcuts({
			onEscape: () => {
				const source = document.activeElement?.closest('[data-linked-case], tr[aria-keyshortcuts~="Enter"]');
				const target = trackRef.current ?? accountRef.current;
				if (!source || !rightRef.current?.contains(source) || !target) return false;
				setExpandedVeto(null);
				target.focus();
				return true;
			},
		});
	}, [accountRef, trackRef, replayOpen]);
	const navigateCase = (event: KeyboardEvent<HTMLElement>) => {
		if (
			event.defaultPrevented ||
			event.nativeEvent.isComposing ||
			event.nativeEvent.keyCode === 229 ||
			event.ctrlKey ||
			event.altKey ||
			event.metaKey ||
			event.shiftKey
		) {
			if (event.key === "Tab" && event.shiftKey && event.currentTarget === firstCase() && trackRef.current) {
				event.preventDefault();
				trackRef.current.focus();
			}
			return;
		}
		const caseButtons = Array.from(evidenceRef.current?.querySelectorAll<HTMLElement>("[data-linked-case]") ?? []);
		const currentIdx = caseButtons.indexOf(event.currentTarget);
		if (event.key === "ArrowDown" && currentIdx >= 0) {
			event.preventDefault();
			const nextCase = caseButtons[currentIdx + 1];
			if (nextCase) {
				nextCase.focus();
				return;
			}
			const tradeId = event.currentTarget.getAttribute("data-linked-case");
			if (tradeId && !tradeTableRef.current?.focusRow(tradeId)) {
				publishStatusHint("当前逐笔表中未找到这笔成交，请核对筛选条件");
			}
			return;
		}
		if (event.key === "ArrowUp" && currentIdx >= 0) {
			event.preventDefault();
			const prevCase = caseButtons[currentIdx - 1];
			if (prevCase) {
				prevCase.focus();
			} else {
				trackRef.current?.focus();
			}
			return;
		}
	};
	const vetoRecords = new Map((cockpit.veto_records ?? []).map((row) => [row.veto_id, row]));
	const linkedVetoIds = activeWaterfallLeg?.linked_veto_ids ?? [];
	const caseActions = [linkedVetoIds.length > 0 && "展开否决依据", evidenceRailTrades.length > 0 && "回放成交 K 线"]
		.filter(Boolean)
		.join(" · ");
	const deltaPoints = activeWaterfallLeg ? activeWaterfallLeg.delta_return * 100 : null;
	const wfStageSummary = (() => {
		const wf = cockpit.alpha_waterfall;
		if (!wf || deltaPoints === null || Math.abs(deltaPoints) > 0.005) return null;
		const items = [
			["摩擦", wf.delta_friction],
			["择时", wf.delta_timing],
			["否决", wf.delta_veto],
			["覆盖/离场", wf.delta_override_exit],
			["残差", wf.delta_unexplained_residual],
		] as const;
		const nonZero = items.filter(([, val]) => Math.abs(val * 100) > 0.005);
		if (nonZero.length === 0) return null;
		return nonZero
			.map(([label, val]) => {
				const pp = val * 100;
				const sign = pp > 0 ? "+" : "−";
				return `${label} ${sign}${Math.abs(pp).toFixed(2)} pp`;
			})
			.join(" · ");
	})();
	const maxContribAbs = Math.max(1, ...cockpit.top_contributors.map((item) => Math.abs(item.pnl_amount)));
	const maxEvidenceAbs = Math.max(1, ...evidenceRailTrades.map((item) => Math.abs(item.net_pnl ?? 0)));

	const { chart, summary: benchmarkSummary } = reviewBenchmark(cockpit.brinson);
	const brinsonBlock = chart ? (
		<BrinsonAttributionChart {...chart} />
	) : (
		<p className="text-sm text-(--text-secondary)">基准 Brinson · {benchmarkSummary}</p>
	);

	const leftPane = (
		<div className="flex min-h-full flex-col divide-y divide-(--border-subtle) bg-(--surface-panel-base)">
			{/* 8-Step Closed Execution Alpha Waterfall (or honest non-comparable notice without duplicate dropdowns) */}
			<div className="px-4 py-3">
				{isComparable && cockpit.alpha_waterfall ? (
					<ExecutionAlphaWaterfall
						trackRef={trackRef}
						enterEvidence={() => {
							const target = firstCase();
							if (!target) return false;
							target.focus();
							return true;
						}}
						modelReturn={cockpit.alpha_waterfall.model_return}
						paperReturn={cockpit.alpha_waterfall.paper_return}
						manualReturn={cockpit.alpha_waterfall.manual_return}
						identityError={cockpit.alpha_waterfall.identity_error}
						modelBasis={cockpit.comparability.model_basis}
						vetoCounterfactualRule={cockpit.comparability.veto_counterfactual_rule}
						vetoCoverageText={vetoCoverageText}
						selectedLegId={selectedLegId}
						onSelectLeg={onSelectLeg}
						activeStepId={activeWaterfallStepId}
						onSelectStep={onSelectStep}
						steps={(cockpit.alpha_waterfall.steps ?? []).map((step) => ({
							stepIndex: step.step_index,
							stepId: step.step_id,
							stepKind: step.step_kind,
							label: step.label,
							startValue: step.start_value,
							endValue: step.end_value,
							deltaReturn: step.delta_return,
							linkedTradeIds: step.linked_trade_ids,
							linkedVetoIds: step.linked_veto_ids,
							detailNote:
								step.step_id === "veto" && step.linked_veto_ids.length
									? "展开右侧个案核对价格与费滑"
									: step.detail_note,
						}))}
						legs={cockpit.alpha_waterfall.legs.map((leg) => ({
							legId: leg.leg_id,
							label: leg.label,
							deltaReturn: leg.delta_return,
							linkedTradeIds: leg.linked_trade_ids,
							linkedVetoIds: leg.linked_veto_ids,
							detailNote:
								leg.leg_id === "veto" && leg.linked_veto_ids.length ? "展开右侧个案核对价格与费滑" : leg.detail_note,
						}))}
					/>
				) : (
					<section
						data-testid="execution-alpha-waterfall-incomparable"
						className="space-y-2 border-l-2 border-(--status-warn-fg) pl-3 text-sm"
					>
						<h2 className="text-sm font-semibold text-(--text-primary)">暂不展示三轨执行 Alpha 瀑布</h2>
						{(cockpit.comparability?.missing_comparators ?? []).length > 0 && (
							<div className="flex flex-wrap gap-1.5">
								{[
									...new Set(
										cockpit.comparability.missing_comparators.map(
											(item) => MISSING_COMPARATOR_LABELS[item] ?? "当前区间的对照数据不完整",
										),
									),
								].map((label) => (
									<span
										key={label}
										className="rounded-(--radius-2) bg-(--risk-medium-bg) px-1.5 py-0.5 text-(--risk-medium-fg)"
									>
										{label}
									</span>
								))}
							</div>
						)}
					</section>
				)}
			</div>

			{/* Show Brinson directly on first screen when 3-track waterfall is incomparable */}
			{!isComparable && <div className="px-4 py-3">{brinsonBlock}</div>}

			{/* Secondary Attribution & Calendar Diagnostics (collapsed by default for <= 1.30 scroll ratio & direct Tab->Evidence) */}
			<details data-testid="review-secondary-diagnostics" className="border-t border-(--border-subtle) px-4 py-2">
				<summary className="cursor-pointer list-none text-sm font-medium text-(--text-secondary) select-none hover:text-(--text-primary)">
					{isComparable
						? `展开基准 Brinson（${benchmarkSummary}）· 风格归因 · 实盘漂移 · 月度盈亏日历`
						: "展开风格归因 · 实盘漂移 · 月度盈亏日历"}
				</summary>
				<div className="divide-y divide-(--border-subtle) pt-2">
					{/* Brinson Attribution (collapsed here only when 3-track waterfall occupies top slot) */}
					{isComparable && <div className="py-3">{brinsonBlock}</div>}

					{/* CNE6-Lite 6-Style Attribution */}
					{cockpit.style_attribution && (
						<div className="p-4">
							<Suspense
								fallback={<div className="p-3 text-xs text-(--text-tertiary)">正在加载 CNE6-Lite 六大风格归因…</div>}
							>
								<LazyStyleAttributionPanel styleAttribution={cockpit.style_attribution} />
							</Suspense>
						</div>
					)}

					{/* Live/Paper vs Backtest Daily Drift */}
					{driftPaperAccountId && (
						<div className="p-4">
							{paperAccountsError && (
								<div role="alert" className="flex flex-wrap items-center gap-2 text-xs text-(--risk-critical-fg)">
									<span>Paper 账户列表读取失败，无法对账 Paper 与同窗回测的逐日漂移。</span>
									<Button size="xs" variant="outline" onClick={onRetryPaperAccounts}>
										重试
									</Button>
								</div>
							)}
							{paperAccountsSuccess && strategyCatalogReady && !driftStrategyId && (
								<p role="status" data-testid="review-drift-needs-strategy" className="text-xs text-(--text-secondary)">
									{driftBoundStrategyId
										? `该 Paper 账户绑定的策略「${driftBoundStrategyName ?? driftBoundStrategyId}」已不在策略目录中，`
										: "该 Paper 账户没有绑定可用的对照策略，"}
									在「三轨对照」中选择对照策略后，才会对账 Paper 与同窗回测的逐日漂移。
								</p>
							)}
							{driftStrategyId && !liveBacktestDrift && onRetryDrift && (
								<div role="alert" className="flex items-center gap-2 text-xs">
									未能核实当前 Paper 账户、策略与区间的逐日漂移。
									<Button size="xs" variant="outline" onClick={onRetryDrift}>
										重试漂移对账
									</Button>
								</div>
							)}
							{liveBacktestDrift && (
								<Suspense
									fallback={<div className="p-3 text-xs text-(--text-tertiary)">正在加载实盘与回测逐日漂移对账…</div>}
								>
									<LazyLiveBacktestDriftPanel drift={liveBacktestDrift} />
								</Suspense>
							)}
						</div>
					)}

					{/* Monthly PnL Calendar Heatmap */}
					<div className="space-y-2 p-4">
						{calendarDays ? (
							<MonthlyPnlCalendarHeatmap
								through={calendarThrough}
								year={calendarYm.year}
								month={calendarYm.month}
								days={calendarDays.map((d) => ({
									tradeDate: d.trade_date,
									realizedPnl: d.realized_pnl,
									totalPnl: d.total_pnl,
									fillCount: d.fill_count,
									structureTagCount: d.structure_tag_count,
									disciplineViolationCount: d.discipline_violation_count,
									planCount: d.plan_count,
									hasReviewNote: d.has_review_note,
									tags: d.tags,
								}))}
								selectedDate={selectedCalendarDate}
								onSelectDate={onSelectCalendarDate}
								onChangeMonth={(year, month) => onChangeCalendarYm({ year, month })}
							/>
						) : onRetryCalendar ? (
							<div role="alert" className="flex items-center gap-2 text-xs">
								未能核实当前账户的月度盈亏日历。
								<Button size="xs" variant="outline" onClick={onRetryCalendar}>
									重试盈亏日历
								</Button>
							</div>
						) : (
							<p role="status">正在读取月度盈亏日历…</p>
						)}
						{calendarDays && selectedCalendarDate && (
							<div
								data-testid="review-calendar-day-detail"
								className="space-y-1 border-t border-(--border-subtle) pt-2 text-sm"
							>
								<p className="font-semibold text-(--text-primary)">{selectedCalendarDate} 当日明细</p>
								{selectedDayCell ? (
									<p className="font-tabular text-(--text-secondary)">
										当日损益 {fmtReviewSignedMoney(selectedDayCell.total_pnl)} 元 · 成交 {selectedDayCell.fill_count} 笔
										· 计划 {selectedDayCell.plan_count} 条 · 标签 {selectedDayCell.tags.join("、") || "无"}
									</p>
								) : (
									<p className="text-(--text-tertiary)">该自然日无成交或复盘笔记。</p>
								)}
								{selectedDayTrades.length > 0 && (
									<div className="flex flex-wrap gap-1.5 pt-1">
										{selectedDayTrades.map((t) => (
											<button
												key={t.trade_id}
												type="button"
												onClick={(e) => onOpenTradeReplay(t.trade_id, e.currentTarget)}
												className="rounded-(--radius-2) border border-(--border-subtle) bg-(--surface-canvas) px-2 py-0.5 text-xs text-(--text-link) hover:underline"
											>
												回放 {t.ticker} ({fmtReviewSignedMoney(t.net_pnl)})
											</button>
										))}
									</div>
								)}
							</div>
						)}
					</div>
				</div>
			</details>
		</div>
	);

	const rightPane = (
		<div
			ref={rightRef}
			className="flex min-h-full flex-col divide-y divide-(--border-subtle) bg-(--surface-canvas)"
			onFocusCapture={({ target }) => {
				if (target.hasAttribute("data-linked-case")) {
					const caseId = target.getAttribute("data-linked-case");
					if (caseId) onActiveTradeChange(caseId);
					publishStatusHint(`${caseActions}${caseId ? " · ↑↓ 切换个案 / 定位逐笔表" : ""} · 个案中 Esc 返回当前步骤`);
				} else {
					const rowEl = target.closest<HTMLElement>("tr[data-row-key]");
					if (rowEl && rightRef.current?.contains(rowEl)) {
						const rowKey = rowEl.getAttribute("data-row-key");
						if (rowKey) onActiveTradeChange(rowKey);
						publishStatusHint(`↑↓ 切换成交 · Enter 回放 · Esc ${isComparable ? "回图" : "回到账户选择"}`);
					}
				}
			}}
			onBlurCapture={() => publishStatusHint(null)}
		>
			{/* Waterfall Evidence Rail */}
			<aside
				ref={evidenceRef}
				aria-label="瀑布归因个案证据栏"
				data-testid="review-waterfall-evidence-rail"
				className="space-y-1.5 px-4 py-2 text-sm"
			>
				<div className="flex items-baseline justify-between gap-2">
					<h2 className="ditto-sec-title text-(--text-primary)">
						归因证据 ·{" "}
						{activeWaterfallLeg
							? activeWaterfallLeg.label
							: activeWaterfallStepId && activeWaterfallStepId in STEP_FALLBACK_LABELS
								? STEP_FALLBACK_LABELS[activeWaterfallStepId as ExecutionAlphaStepId]
								: "选中步骤"}
					</h2>
					{deltaPoints !== null && (
						<span className="font-tabular text-(--text-primary)">
							{linkedVetoIds.length > 0 && "反事实 · "}
							{deltaPoints > 0 ? "+" : ""}
							{deltaPoints.toFixed(2)} 个百分点
						</span>
					)}
				</div>
				{wfStageSummary && (
					<p data-testid="waterfall-stage-deltas" className="font-tabular text-xs text-(--text-secondary)">
						净差 0.00 pp · 阶段分项：{wfStageSummary}
					</p>
				)}
				{activeWaterfallLeg?.detail_note && linkedVetoIds.length === 0 && (
					<p className="text-(--text-secondary)">{activeWaterfallLeg.detail_note}</p>
				)}
				{linkedVetoIds.length > 0 && (
					<ul data-testid="waterfall-evidence-vetoes" className="divide-y divide-(--border-subtle)">
						{linkedVetoIds.map((id) => {
							const row = vetoRecords.get(id);
							return (
								<li key={id}>
									<button
										type="button"
										aria-expanded={expandedVeto === id}
										onClick={() => setExpandedVeto(expandedVeto === id ? null : id)}
										data-linked-case=""
										onKeyDown={navigateCase}
										className="w-full text-left cursor-pointer py-2 focus-visible:outline-2 focus-visible:outline-(--border-focus)"
									>
										{row ? (
											<>
												{row.instrument_name} · {row.signal_date} · {row.note.trim() || "未记录理由"}
											</>
										) : (
											"缺少对应的否决记录"
										)}
									</button>
									{expandedVeto === id && (
										<p className="mt-2 pb-2 text-xs text-(--text-secondary)">
											否决 {id} · 标的 {row?.ticker || row?.instrument_id || "待核"}
											{row && (
												<>
													{" "}
													· 信号 {row.signal_id} · 原因 {formatVetoReasonCode(row.veto_reason_code)}
												</>
											)}
										</p>
									)}
								</li>
							);
						})}
					</ul>
				)}
				{expandedVeto && linkedVetoIds.includes(expandedVeto) && activeWaterfallLeg?.detail_note && (
					<section aria-label="逐笔否决测算" className="space-y-1 text-sm text-(--text-secondary)">
						<h3 className="font-medium text-(--text-primary)">本步全部否决测算 · 按信号核对</h3>
						<p className="whitespace-pre-line wrap-anywhere font-tabular">{activeWaterfallLeg.detail_note}</p>
					</section>
				)}
				{activeWaterfallLeg && activeWaterfallLeg.linked_trade_ids.length > evidenceRailTrades.length && (
					<p role="status">
						关联成交明细不全，已匹配 {evidenceRailTrades.length} / {activeWaterfallLeg.linked_trade_ids.length}
						，请核对原始流水。
					</p>
				)}
				{evidenceRailTrades.length === 0 ? (
					!activeWaterfallLeg || activeWaterfallLeg.linked_trade_ids.length > 0 || linkedVetoIds.length > 0 ? null : (
						<p className="text-(--text-tertiary)">该归因步骤暂无关联个案成交。</p>
					)
				) : (
					<ul className="divide-y divide-(--border-subtle) border-y border-(--border-subtle)">
						{evidenceRailTrades.map((tr) => {
							const isCaseActive = activeTradeId === tr.trade_id;
							return (
								<li key={tr.trade_id}>
									<button
										type="button"
										data-linked-case={tr.trade_id}
										data-active={isCaseActive ? "true" : undefined}
										aria-keyshortcuts="ArrowUp ArrowDown"
										onKeyDown={navigateCase}
										data-testid={`waterfall-evidence-case-${tr.trade_id}`}
										onClick={(event) => {
											onActiveTradeChange(tr.trade_id);
											onOpenTradeReplay(tr.trade_id, event.currentTarget);
										}}
										className={`flex w-full items-center justify-between gap-2 px-1 py-1 text-left hover:bg-(--interaction-hover-subtle-bg) focus-visible:outline-2 focus-visible:outline-(--border-focus) ${
											isCaseActive ? "bg-(--interaction-selected-bg)" : ""
										}`}
									>
										<span className="min-w-0 font-data font-medium text-(--text-primary)">
											<span className="inline-flex items-baseline gap-1.5">
												<span>{tr.name}</span>
												<span className="text-xs text-(--text-tertiary)">{tr.ticker}</span>
											</span>
											<span className="block font-tabular text-xs text-(--text-secondary)">
												{tr.quantity} 股 · 买价 ¥{tr.entry_price} ·{" "}
												{tr.is_closed
													? tr.exit_price !== null && tr.exit_price > 0
														? `卖价 ¥${tr.exit_price}`
														: "卖价待核"
													: "持仓未平"}
											</span>
										</span>
										<span className="inline-flex shrink-0 items-center gap-2">
											{tr.net_pnl !== null ? (
												<ZeroAxisContributionBar
													value={tr.net_pnl}
													maxAbs={maxEvidenceAbs}
													label={fmtReviewSignedMoney(tr.net_pnl)}
												/>
											) : (
												<span className="font-tabular text-xs text-(--status-warn-fg)">待核</span>
											)}
											<span className="text-(--text-link)">回放</span>
										</span>
									</button>
								</li>
							);
						})}
					</ul>
				)}
				<div className="flex flex-wrap items-center justify-end gap-2 text-(--text-tertiary)">
					{caseActions && (
						<span className="mr-auto text-xs text-(--text-secondary)">
							Tab 个案{evidenceRailTrades.length > 0 && " · ↓ 逐笔定位"} · Esc 回图
						</span>
					)}
					<button
						type="button"
						disabled={!onOpenBlindReplay}
						onClick={onOpenBlindReplay}
						className="inline-flex items-center gap-1 font-medium text-(--text-link) hover:underline"
					>
						<span>独立样本盲测</span>
						<DittoIcon name="arrow-right" size={11} />
					</button>
				</div>
			</aside>

			{/* Per-trade MAE/MFE & 1R Table */}
			<section aria-label="周期逐笔交易复盘表" className="space-y-1.5 px-4 py-2 text-sm">
				<div className="flex flex-wrap items-center justify-between gap-2">
					<h2 className="ditto-sec-title text-(--text-primary)">
						逐笔交易复盘（{filteredTrades ? `${filteredTrades.length} 笔` : "待核"}）
					</h2>
					{selectedLegId && (
						<button
							type="button"
							onClick={() => onSelectLeg(null)}
							className="rounded-(--radius-2) border border-(--brand-accent) px-2 py-0.5 text-xs text-(--text-primary)"
						>
							当前按「{STEP_FALLBACK_LABELS[selectedLegId]}」筛选 · 清除
						</button>
					)}
				</div>
				<DittoTable
					ref={tradeTableRef}
					tableId="review-trades-table"
					className="[--density-cell-padding-x:4px]"
					caption="周期逐笔交易复盘表"
					tableAriaLabel="周期逐笔交易复盘表"
					rows={filteredTrades ?? []}
					columns={tradeColumns}
					getRowKey={(t) => t.trade_id}
					activeRowKey={activeTradeId}
					onActiveRowChange={(trade) => onActiveTradeChange(trade.trade_id)}
					onEnterRow={(trade, row) => {
						onActiveTradeChange(trade.trade_id);
						onOpenTradeReplay(trade.trade_id, row);
					}}
					getRowAttributes={() => ({ "aria-keyshortcuts": "Enter Escape" })}
					getRowClassName={() =>
						"focus-visible:-outline-offset-2! [&:focus-visible>td:first-child]:outline-2 [&:focus-visible>td:first-child]:-outline-offset-2 [&:focus-visible>td:first-child]:outline-(--border-focus)"
					}
					showPresetBar={false}
					emptyMessage={filteredTrades ? "当前筛选条件下暂无已闭环或持仓交易明细。" : "当前账户成交明细尚未核实。"}
				/>
			</section>
			{/* Top-10 Contributors */}
			<section aria-label="Top-10 盈亏贡献榜" className="space-y-2 px-4 py-3.5 text-sm">
				<h2 className="ditto-sec-title text-(--text-primary)">Top-10 盈亏贡献榜</h2>
				{cockpit.top_contributors.length === 0 ? (
					<p className="py-2 text-(--text-tertiary)">当前期间暂无个股贡献样本。</p>
				) : (
					<div className="space-y-1.5">
						{cockpit.top_contributors.slice(0, 10).map((item) => (
							<div key={item.instrument_id} className="flex items-center justify-between gap-2">
								<span className="min-w-0 truncate text-(--text-primary)">
									<span className="font-data">{item.ticker}</span> {item.name}
								</span>
								<ZeroAxisContributionBar
									value={item.pnl_amount}
									maxAbs={maxContribAbs}
									label={fmtReviewSignedMoney(item.pnl_amount)}
								/>
							</div>
						))}
					</div>
				)}
			</section>

			{/* Deviation-first Next-Day Plan Comparison */}
			<section
				aria-label="偏差优先计划与理由对照"
				data-testid="review-plan-deviations"
				className="space-y-2 px-4 py-3.5 text-sm"
			>
				<h2 className="ditto-sec-title text-(--text-primary)">次日计划对照（最近 200 份内）</h2>
				{planDeviations.length === 0 ? (
					<p className="py-2 text-(--text-tertiary)">
						本期未查到该账户从「选股」记入的次日计划。信号成交登记请到「次日信号」核对。
					</p>
				) : (
					<div className="divide-y divide-(--border-subtle) border-y border-(--border-subtle)">
						<p className="py-1 text-(--text-secondary)">
							计划日后，本期同账户同标的的买卖仅供核对，区间线索无法证明计划已执行。
						</p>
						{planDeviations.map((item) => {
							const isExpanded = expandedPlanId === item.plan_id;
							const statusLabel =
								item.status === "confirmed_deviation"
									? "区间有违纪标签"
									: item.status === "waiting_as_planned"
										? "区间有成交"
										: "计划日后未见成交";
							const resolved = instrumentLabelMap.get(item.instrument_id);
							const displayName = item.instrument_name?.trim() || resolved?.name || null;
							const displayCode = item.ticker?.trim() || resolved?.tsCode || null;
							return (
								<article
									key={`${item.plan_id}:${item.instrument_id}`}
									data-testid={`review-plan-${item.plan_id}`}
									data-plan-status={item.status}
									data-expanded={isExpanded ? "true" : "false"}
								>
									<button
										type="button"
										aria-expanded={isExpanded}
										onClick={() => onToggleExpandedPlan(item.plan_id)}
										className="flex w-full items-center justify-between gap-2 py-1 text-left hover:bg-(--interaction-hover-subtle-bg)"
									>
										<span className="text-(--text-primary)" title={`内部标的编号 ${item.instrument_id}`}>
											{displayName || displayCode ? (
												<>
													{displayName && <span className="font-medium">{displayName}</span>}{" "}
													{displayCode && <span className="font-data text-(--text-tertiary)">{displayCode}</span>}
												</>
											) : (
												<span className="font-medium">标的 {item.instrument_id}</span>
											)}
											<span className="ml-2 font-tabular text-(--text-tertiary)">计划日 {item.observation_date}</span>
										</span>
										<span
											className={`rounded-(--radius-2) px-1.5 py-0.5 text-xs ${
												item.status === "confirmed_deviation"
													? "bg-(--interaction-selected-bg) font-medium text-(--text-primary)"
													: "text-(--text-secondary)"
											}`}
										>
											{statusLabel}
										</span>
									</button>
									{isExpanded && (
										<div className="space-y-1 border-t border-(--border-subtle)/60 py-2 pl-2 text-(--text-secondary)">
											<p className="text-(--text-primary)">
												<strong>原计划与本人理由：</strong>
												{item.plan_text}
											</p>
											<p>
												<strong>核对说明：</strong>
												{item.status_note}
											</p>
											{item.matched_event_ids.length > 0 && (
												<p className="font-data text-(--text-tertiary)">
													待核账本分录：{item.matched_event_ids.join("、")}
												</p>
											)}
										</div>
									)}
								</article>
							);
						})}
					</div>
				)}
			</section>
		</div>
	);

	return (
		<WorkspaceSplitLayout
			splitColumns="minmax(0, 58fr) minmax(0, 42fr)"
			left={leftPane}
			right={rightPane}
			leftHint="←/→ 步进 8 步归因瀑布 · 点击日期查看当日明细"
		/>
	);
}
