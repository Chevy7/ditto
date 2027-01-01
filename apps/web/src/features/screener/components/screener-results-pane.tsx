import { Link, useRouter } from "@tanstack/react-router";
import { type ReactNode, useMemo } from "react";
import { DittoTable, type DittoTableColumn, RankCrossingPlot } from "@/components/data";
import { MiniSparkline } from "@/components/data-viz";
import { Button } from "@/components/ui/button";
import { formatPlanProgressShort, type SignalPlanDetailResponse } from "@/entities/account";
import { PrivateResearchNotesPanel } from "@/entities/query-clock";
import type { QueryClockPhase } from "@/features/shell";
import { describeApiError } from "@/lib/api-error-text";
import type {
	ScreenerCandidateResponse,
	ScreenerChangeItemResponse,
	ScreenerChangeSourceResponse,
} from "../api/screener";
import type { ScreenerViewTab } from "../model/screener-view-types";
import { comparisonPriceDate } from "../model/screener-view-types";

function sparklineTrend(values: readonly number[]): "up" | "down" | "neutral" {
	if (values.length < 2) return "neutral";
	const first = values[0] ?? 0;
	const last = values[values.length - 1] ?? 0;
	if (last > first) return "up";
	if (last < first) return "down";
	return "neutral";
}

function InstrumentCell({
	row,
	plans,
	historical,
	mode,
}: {
	readonly row: ScreenerChangeItemResponse | ScreenerCandidateResponse;
	readonly plans: readonly SignalPlanDetailResponse[] | undefined;
	readonly historical: boolean;
	readonly mode: ScreenerViewTab;
}) {
	const single = plans?.length === 1 ? plans[0] : undefined;
	return (
		<div className="flex flex-col gap-0.5">
			<span className="shrink-0 whitespace-nowrap font-data font-medium text-(--color-foreground)">{row.ticker}</span>
			<span className="max-w-40 whitespace-normal break-all text-sm text-(--color-foreground-secondary)">
				{row.name}
			</span>
			{plans && (
				<span
					data-testid={
						single ? `screener-${mode === "changes" ? "today" : "run"}-plan-progress-${row.instrument_id}` : undefined
					}
					className="max-w-44 whitespace-normal rounded-(--radius-2) border border-(--brand-accent)/40 bg-(--brand-accent-subtle) px-1.5 py-0.5 font-data text-sm text-(--brand-accent-stamp-fg)"
				>
					{single
						? historical
							? `原计划 ${single.planned_shares} 股`
							: `已有计划 · ${formatPlanProgressShort(single.progress)}`
						: `${plans.length} 笔计划 · 逐笔核对`}
				</span>
			)}
		</div>
	);
}

export interface ScreenerResultsPaneProps {
	readonly priceLabel: string;
	readonly restoredInstrument?: number | null;
	readonly activeTab: ScreenerViewTab;
	readonly observationDate: string;
	readonly observationPhase: QueryClockPhase | null;
	readonly hasObservation: boolean;
	readonly temporalContext?:
		| {
				readonly observation_date?: string | null;
				readonly earliest_executable_date?: string | null;
		  }
		| null
		| undefined;
	readonly planSummary: ReactNode;
	readonly statusInfo: { readonly label: string; readonly hint: string } | null;
	readonly fixedCrossingThresholds: { readonly k1: number; readonly k2: number; readonly maxRank: number };
	readonly feedback: { readonly kind: "ok" | "error"; readonly text: string } | null;
	readonly changesIsLoading: boolean;
	readonly changesIsError: boolean;
	readonly changesError: unknown;
	readonly changesStatus?: string | null | undefined;
	readonly watchedIsError?: boolean | undefined;
	readonly watchedError?: unknown;
	readonly onRetryWatched?: (() => void) | undefined;
	readonly onRunOnceWithoutWatch?: (() => void) | undefined;
	readonly onAddDailyWatch?: (() => void) | undefined;
	readonly watchPending?: boolean | undefined;
	readonly filteredChangeItems: readonly ScreenerChangeItemResponse[];
	readonly runPending: boolean;
	readonly runCandidates: readonly ScreenerCandidateResponse[];
	readonly focusedChange: ScreenerChangeItemResponse | null;
	readonly focusedCandidate: ScreenerCandidateResponse | null;
	readonly selectedInstrumentId: number | null;
	readonly plansByInstrumentId: ReadonlyMap<number, readonly SignalPlanDetailResponse[]>;
	readonly isHistoricalReadOnly: boolean;
	readonly clockAsOfDate: string | null;
	readonly screenerId: string;
	readonly onOpenChart: (instrumentId: number, expanded: boolean) => void;
	readonly onSelectInstrument: (instrumentId: number) => void;
	readonly onToggleQuickChart: (instrumentId: number, rowEl: HTMLElement | null, forceOpen?: boolean) => void;
	readonly onOpenPlanModal: (item: ScreenerChangeItemResponse, source: ScreenerChangeSourceResponse) => void;
}

export function ScreenerResultsPane({
	priceLabel,
	activeTab,
	observationDate,
	temporalContext,
	observationPhase,
	hasObservation,
	planSummary,
	statusInfo,
	fixedCrossingThresholds,
	feedback,
	changesIsLoading,
	changesIsError,
	changesError,
	changesStatus,
	watchedIsError = false,
	watchedError,
	onRetryWatched,
	onRunOnceWithoutWatch,
	onAddDailyWatch,
	watchPending = false,
	filteredChangeItems,
	runPending,
	runCandidates,
	focusedChange,
	focusedCandidate,
	plansByInstrumentId,
	isHistoricalReadOnly,
	clockAsOfDate,
	screenerId,
	restoredInstrument,
	onOpenChart,
	onSelectInstrument,
	onToggleQuickChart,
	onOpenPlanModal,
}: ScreenerResultsPaneProps) {
	const router = useRouter({ warn: false });
	const confirmation =
		observationPhase === "PRE_OPEN"
			? activeTab === "run"
				? "盘前观察 · 待收盘确认"
				: "观察中 · 待今日收盘确认"
			: hasObservation
				? "观察候选 · 已收盘确认"
				: "观察候选 · 暂无收盘确认";

	const changeColumns = useMemo<readonly DittoTableColumn<ScreenerChangeItemResponse>[]>(
		() => [
			{
				id: "ticker",
				header: "标的",
				sticky: true,
				alwaysVisible: true,
				sortable: true,
				accessor: (row) => row.ticker,
				render: (row) => (
					<InstrumentCell
						historical={isHistoricalReadOnly}
						row={row}
						plans={plansByInstrumentId.get(row.instrument_id)}
						mode="changes"
					/>
				),
			},
			{
				id: "rank_crossing",
				header: "排名与进出依据",
				alwaysVisible: true,
				render: (row) => {
					const src = row.sources[0];
					return (
						<RankCrossingPlot
							prevRank={src?.prev_rank ?? null}
							rank={src?.rank ?? null}
							k1={src?.entry_rank_threshold ?? fixedCrossingThresholds.k1}
							previousOutside={src?.change_kind === "added" && src.prev_rank == null}
							k2={src?.exit_rank_threshold ?? fixedCrossingThresholds.k2}
							maxRank={fixedCrossingThresholds.maxRank}
							instrumentName={`${row.ticker} ${row.name}`}
						/>
					);
				},
			},
			{
				id: "sources",
				header: "筛选变化",
				alwaysVisible: true,
				render: (row) => (
					<div className="flex flex-wrap max-w-32 whitespace-normal items-center gap-1">
						{row.sources.map((src) => (
							<span
								key={`${src.screener_id}:${src.change_kind}`}
								className={`rounded-(--radius-sm) border px-1.5 py-0.5 text-sm border-(--border-default) bg-(--surface-canvas) text-(--text-primary)`}
							>
								{src.screener_name} · {src.change_kind === "added" ? "新增" : "退出"}
							</span>
						))}
					</div>
				),
			},
			{
				id: "sparkline",
				header: "近10日走势",
				alwaysVisible: true,
				render: (row) =>
					row.sparkline_10d.length >= 2 ? (
						<MiniSparkline
							data={row.sparkline_10d}
							width={64}
							height={18}
							trend={sparklineTrend(row.sparkline_10d)}
							ariaLabel={`${row.name} 近10日收盘走势`}
						/>
					) : (
						<span className="text-sm text-(--color-foreground-secondary)">—</span>
					),
			},
			{
				id: "close",
				header: priceLabel,
				numeric: true,
				sortable: true,
				accessor: (row) => row.close ?? -Infinity,
				render: (row) => {
					const price = row.close?.toFixed(2) ?? "—";
					const previous = comparisonPriceDate(row);
					return (
						<span className="inline-flex w-20 flex-col items-end tabular-nums">
							{price}
							{previous && <span className="text-sm text-(--text-secondary) whitespace-normal">对照日 {previous}</span>}
						</span>
					);
				},
			},
			{
				id: "hit_value",
				header: "命中值 / 阈值",
				alwaysVisible: true,
				numeric: true,
				render: (row) => {
					const primary = row.sources[0];
					if (!primary) return "—";
					const hit = primary.hit_value !== null ? primary.hit_value.toFixed(3) : (primary.score?.toFixed(3) ?? "—");
					const thr = primary.threshold !== null ? ` / ${primary.threshold.toFixed(2)}` : " / —";
					return `${hit}${thr}`;
				},
			},
			{
				id: "comparison",
				header: "基准日 / 看图",
				alwaysVisible: true,
				render: (row) => {
					const dates = [...new Set(row.sources.map((s) => s.comparison_date))];
					const chartHref = `/instruments/${row.instrument_id}?tab=chart&source=screener&observeDate=${encodeURIComponent(observationDate)}`;
					const pushScreenerTrail = (event: React.MouseEvent<HTMLAnchorElement>) => {
						if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
						if (router) event.preventDefault();
						onOpenChart(row.instrument_id, event.currentTarget.closest("tr")?.dataset["expanded"] === "true");
					};
					return (
						<div className="flex flex-col items-start gap-1">
							<span className="font-data text-sm text-(--color-foreground-secondary)">较 {dates.join(" / ")}</span>
							{router ? (
								<Link
									to="/instruments/$id"
									params={{ id: String(row.instrument_id) }}
									search={{ tab: "chart", source: "screener", observeDate: observationDate }}
									data-testid={`screener-open-chart-${row.instrument_id}`}
									data-trail-selection-key={String(row.instrument_id)}
									onClick={pushScreenerTrail}
									className="text-sm text-(--text-link) underline underline-offset-2 hover:text-(--text-link-hover)"
								>
									看图（明日候选）→
								</Link>
							) : (
								<a
									href={chartHref}
									data-testid={`screener-open-chart-${row.instrument_id}`}
									data-trail-selection-key={String(row.instrument_id)}
									onClick={pushScreenerTrail}
									className="text-sm text-(--text-link) underline underline-offset-2 hover:text-(--text-link-hover)"
								>
									看图（明日候选）→
								</a>
							)}
						</div>
					);
				},
			},
		],
		[
			onOpenChart,
			fixedCrossingThresholds.k1,
			fixedCrossingThresholds.k2,
			fixedCrossingThresholds.maxRank,
			observationDate,
			priceLabel,
			isHistoricalReadOnly,
			plansByInstrumentId,
			router,
		],
	);

	const runColumns = useMemo<readonly DittoTableColumn<ScreenerCandidateResponse>[]>(
		() => [
			{
				id: "rank",
				header: "排名",
				sticky: true,
				alwaysVisible: true,
				numeric: true,
				sortable: true,
				accessor: (row) => row.rank,
				render: (row) => `#${row.rank}`,
			},
			{
				id: "ticker",
				header: "标的",
				alwaysVisible: true,
				sortable: true,
				accessor: (row) => row.ticker,
				render: (row) => (
					<InstrumentCell
						historical={isHistoricalReadOnly}
						row={row}
						plans={plansByInstrumentId.get(row.instrument_id)}
						mode="run"
					/>
				),
			},
			{
				id: "rank_crossing",
				header: "排名与进出依据",
				alwaysVisible: true,
				render: (row) => (
					<RankCrossingPlot
						prevRank={row.prev_rank ?? null}
						rank={row.rank}
						k1={row.entry_rank_threshold ?? fixedCrossingThresholds.k1}
						k2={row.exit_rank_threshold ?? fixedCrossingThresholds.k2}
						maxRank={fixedCrossingThresholds.maxRank}
						instrumentName={`${row.ticker} ${row.name}`}
						stayDays={row.stay_days}
					/>
				),
			},
			{
				id: "sparkline",
				header: "近10日走势",
				alwaysVisible: true,
				render: (row) =>
					row.sparkline_10d.length >= 2 ? (
						<MiniSparkline
							data={row.sparkline_10d}
							width={64}
							height={18}
							trend={sparklineTrend(row.sparkline_10d)}
							ariaLabel={`${row.name} 近10日收盘走势`}
						/>
					) : (
						"—"
					),
			},
			{
				id: "score",
				header: "综合得分",
				alwaysVisible: true,
				numeric: true,
				sortable: true,
				accessor: (row) => row.score,
				render: (row) => row.score.toFixed(4),
			},
			{
				id: "close",
				header: priceLabel,
				numeric: true,
				sortable: true,
				accessor: (row) => row.close ?? -Infinity,
				render: (row) => (row.close !== null ? row.close.toFixed(2) : "—"),
			},
			{
				id: "hit",
				header: "命中值 / 阈值",
				alwaysVisible: true,
				numeric: true,
				render: (row) =>
					`${row.hit_value !== null ? row.hit_value.toFixed(3) : row.score.toFixed(3)}${row.threshold !== null ? ` / ${row.threshold.toFixed(2)}` : ""}`,
			},
		],
		[
			priceLabel,
			fixedCrossingThresholds.k1,
			fixedCrossingThresholds.k2,
			fixedCrossingThresholds.maxRank,
			isHistoricalReadOnly,
			plansByInstrumentId,
		],
	);

	return (
		<div className="flex min-h-full flex-col bg-(--surface-panel-base)">
			<section
				aria-label="选股时点与计划状态条"
				data-testid="screener-dual-temporal-banner"
				className="flex min-h-6 shrink-0 flex-wrap items-center justify-between gap-x-1 gap-y-1 py-0.5 border-b border-(--border-subtle) bg-(--surface-canvas) px-3 text-sm leading-tight"
			>
				<div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
					<span className="font-medium text-(--brand-accent-stamp-fg)">
						{confirmation}
						{!temporalContext?.earliest_executable_date && " · 最早执行日待核"}
					</span>
					<span className="order-first font-tabular font-semibold text-(--text-primary)">
						观察日 {temporalContext?.observation_date ?? observationDate}
						{temporalContext?.earliest_executable_date
							? ` · 最早可执行 ${temporalContext.earliest_executable_date} 开盘`
							: ""}
					</span>
					<span aria-hidden="true" className="shrink-0 text-(--border-default)">
						|
					</span>
					<span className="text-(--text-secondary)">{planSummary}</span>
				</div>
				<div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1">
					{statusInfo && activeTab === "changes" && (
						<span data-testid="screener-change-status" className="font-medium text-(--text-primary)">
							{statusInfo.label}
						</span>
					)}
				</div>
			</section>

			{feedback && (
				<div
					role={feedback.kind === "error" ? "alert" : "status"}
					data-testid="screener-feedback"
					className={`border-b px-4 py-1.5 text-sm ${
						feedback.kind === "error"
							? "border-(--risk-critical-fg)/40 bg-(--risk-critical-bg) text-(--risk-critical-fg)"
							: "border-(--border-subtle) bg-(--surface-canvas) text-(--text-primary)"
					}`}
				>
					{feedback.text}
				</div>
			)}

			{watchedIsError && (
				<div
					role="alert"
					data-testid="screener-watched-error"
					className="flex flex-wrap items-center justify-between gap-2 border-b border-(--status-danger-fg)/40 bg-(--status-danger-bg) px-4 py-1.5 text-sm text-(--status-danger-fg)"
				>
					<span>跟踪规则读取失败，无法确认规则数量（不视为 0 条）：{describeApiError(watchedError)}</span>
					{onRetryWatched && (
						<Button type="button" size="xs" variant="outline" onClick={onRetryWatched}>
							重试读取规则
						</Button>
					)}
				</div>
			)}

			{activeTab === "changes" ? (
				<section aria-label="每日新增退出变化清单" className="min-h-0 flex-1">
					{changesIsLoading ? (
						<div className="p-6 text-center text-sm text-(--text-secondary)">正在比对每日固定筛选变化…</div>
					) : changesIsError ? (
						<div role="alert" className="p-(--density-panel-padding) text-sm text-(--risk-critical-fg)">
							读取变化清单失败：{describeApiError(changesError)}
						</div>
					) : changesStatus === "no_watched_rules" && filteredChangeItems.length === 0 ? (
						<div
							data-testid="screener-no-watched-rules"
							className="flex flex-col items-start gap-3 p-6 text-sm text-(--text-secondary)"
						>
							<div className="space-y-1">
								<h2 className="text-base font-semibold text-(--text-primary)">尚未配置每日跟踪规则（0 条）</h2>
								<p>
									当前不是“等待收盘数据”，而是还没有加入每日跟踪的筛选条件。你可以先运行一次即时筛选（不会增加跟踪规则），或将当前规则加入每日收盘自动跟踪。
								</p>
							</div>
							<div className="flex flex-wrap items-center gap-2">
								{onRunOnceWithoutWatch && (
									<Button
										type="button"
										size="sm"
										variant="default"
										disabled={runPending}
										data-testid="screener-run-once-btn"
										onClick={onRunOnceWithoutWatch}
									>
										{runPending ? "运行中…" : "运行一次（不增加跟踪）"}
									</Button>
								)}
								{onAddDailyWatch && (
									<Button
										type="button"
										size="sm"
										variant="outline"
										disabled={isHistoricalReadOnly || watchPending}
										data-testid="screener-add-watch-empty-btn"
										onClick={onAddDailyWatch}
									>
										{watchPending ? "保存中…" : "加入每日跟踪"}
									</Button>
								)}
							</div>
						</div>
					) : (
						<DittoTable
							tableId="screener-changes"
							initialExpandedKey={restoredInstrument ? String(restoredInstrument) : undefined}
							onEnterRow={(row) => onOpenChart(row.instrument_id, true)}
							caption="选股器每日新增与退出变化清单"
							tableAriaLabel="选股器每日新增与退出变化清单"
							rows={filteredChangeItems}
							columns={changeColumns}
							getRowKey={(row) => String(row.instrument_id)}
							showPresetBar={false}
							enableGlobalKeys
							activeRowKey={focusedChange ? String(focusedChange.instrument_id) : null}
							onActiveRowChange={(row) => onSelectInstrument(row.instrument_id)}
							onToggleQuickChart={(row, rowElement) => onToggleQuickChart(row.instrument_id, rowElement)}
							emptyMessage={statusInfo ? `${statusInfo.label}：${statusInfo.hint}` : "暂无筛选变化记录。"}
							renderExpandedRow={(row) => (
								<div
									data-testid={`screener-expanded-${row.instrument_id}`}
									className="space-y-2 bg-(--surface-canvas) p-(--density-panel-padding) text-sm"
								>
									<div className="flex flex-wrap items-center justify-between gap-2">
										<span className="font-semibold text-(--text-primary)">
											{row.ticker} {row.name} · 多筛选器命中明细
										</span>
										<button
											type="button"
											onClick={() =>
												onToggleQuickChart(row.instrument_id, document.activeElement as HTMLElement | null, true)
											}
											className="text-(--text-link) underline underline-offset-2 focus-visible:outline-2 focus-visible:outline-(--border-focus)"
										>
											打开右侧联动 K 线（Space）
										</button>
									</div>
									<div className="divide-y divide-(--border-subtle) border-y border-(--border-subtle) bg-(--surface-panel-base)">
										{row.sources.map((src) => (
											<div
												key={`${src.screener_id}:${src.change_kind}`}
												className="flex flex-wrap items-center justify-between gap-2 px-3 py-2"
											>
												<div className="flex flex-wrap items-center gap-2">
													<span className="font-medium text-(--text-primary)">{src.screener_name}</span>
													<span className="font-tabular text-(--text-secondary)">
														{src.change_kind === "added" ? "新增" : "退出"} · {src.current_date} 较{" "}
														{src.comparison_date}
													</span>
													<span className="font-tabular text-(--text-secondary)">
														{src.metric_label || "score"}:{" "}
														{src.hit_value !== null ? src.hit_value.toFixed(3) : (src.score?.toFixed(3) ?? "—")}
														{src.threshold !== null ? `（阈值 ${src.threshold.toFixed(2)}）` : ""}
													</span>
												</div>
												<Button
													size="xs"
													variant="secondary"
													disabled={isHistoricalReadOnly}
													title={isHistoricalReadOnly ? "历史快照只读模式下不可记入次日计划" : undefined}
													data-testid={`screener-plan-btn-${row.instrument_id}-${src.screener_id}`}
													onClick={() => onOpenPlanModal(row, src)}
												>
													记入次日计划
												</Button>
											</div>
										))}
									</div>
								</div>
							)}
						/>
					)}
				</section>
			) : (
				<section aria-label="即时运行候选列表" className="min-h-0 flex-1">
					<DittoTable
						tableId="screener-candidates"
						onEnterRow={(row) => onOpenChart(row.instrument_id, false)}
						caption="选股器即时筛选结果"
						tableAriaLabel="选股器即时筛选结果"
						rows={runCandidates}
						columns={runColumns}
						getRowKey={(row) => String(row.instrument_id)}
						showPresetBar
						enableGlobalKeys
						activeRowKey={focusedCandidate ? String(focusedCandidate.instrument_id) : null}
						onActiveRowChange={(row) => onSelectInstrument(row.instrument_id)}
						onToggleQuickChart={(row, rowElement) => onToggleQuickChart(row.instrument_id, rowElement, true)}
						emptyMessage={
							runPending
								? "正在筛选，等待本次结果…"
								: hasObservation
									? "本次筛选已完成，当前条件下没有匹配标的。"
									: "核对观察日和条件后，点击「运行筛选」查看候选排名。"
						}
					/>
				</section>
			)}

			{isHistoricalReadOnly && (
				<div className="border-t border-(--border-subtle) p-(--density-panel-padding)">
					<PrivateResearchNotesPanel
						snapshotAsOfDate={clockAsOfDate ?? observationDate}
						subjectType="screener"
						subjectId={screenerId.trim() || "all"}
						isHistoricalMode={isHistoricalReadOnly}
						title="选股私人研究手记（绑定快照日）"
					/>
				</div>
			)}
		</div>
	);
}
