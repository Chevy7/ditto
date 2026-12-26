import { Link, useRouter } from "@tanstack/react-router";
import { useMemo } from "react";
import { DittoTable, type DittoTableColumn, RankCrossingLegend, RankCrossingPlot } from "@/components/data";
import { MiniSparkline } from "@/components/data-viz";
import { Button } from "@/components/ui/button";
import { formatPlanProgressShort, type SignalPlanDetailResponse } from "@/entities/account";
import { PrivateResearchNotesPanel } from "@/entities/query-clock";
import { useNavigationTrailStore } from "@/features/navigation";
import { useQueryClockStore } from "@/features/shell";
import { describeApiError } from "@/lib/api-error-text";
import type {
	ScreenerCandidateResponse,
	ScreenerChangeItemResponse,
	ScreenerChangeSourceResponse,
} from "../api/screener";
import type { ScreenerChangeFilter, ScreenerViewTab } from "../model/screener-view-types";

function sparklineTrend(values: readonly number[]): "up" | "down" | "neutral" {
	if (values.length < 2) return "neutral";
	const first = values[0] ?? 0;
	const last = values[values.length - 1] ?? 0;
	if (last > first) return "up";
	if (last < first) return "down";
	return "neutral";
}

export interface ScreenerResultsPaneProps {
	readonly restoredInstrument?: number | null;
	readonly activeTab: ScreenerViewTab;
	readonly changeFilter: ScreenerChangeFilter;
	readonly observationDate: string;
	readonly temporalContext?:
		| {
				readonly observation_date?: string | null;
				readonly earliest_executable_date?: string | null;
		  }
		| null
		| undefined;
	readonly activeTodayPlansCount: number;
	readonly statusInfo: { readonly label: string; readonly hint: string } | null;
	readonly fixedCrossingThresholds: { readonly k1: number; readonly k2: number; readonly maxRank: number };
	readonly feedback: { readonly kind: "ok" | "error"; readonly text: string } | null;
	readonly changesIsLoading: boolean;
	readonly changesIsError: boolean;
	readonly changesError: unknown;
	readonly filteredChangeItems: readonly ScreenerChangeItemResponse[];
	readonly runCandidates: readonly ScreenerCandidateResponse[];
	readonly focusedChange: ScreenerChangeItemResponse | null;
	readonly focusedCandidate: ScreenerCandidateResponse | null;
	readonly selectedInstrumentId: number | null;
	readonly plansByInstrumentId: ReadonlyMap<number, SignalPlanDetailResponse>;
	readonly isHistoricalReadOnly: boolean;
	readonly clockAsOfDate: string | null;
	readonly screenerId: string;
	readonly onSelectInstrument: (instrumentId: number) => void;
	readonly onToggleQuickChart: (instrumentId: number, rowEl: HTMLElement | null, forceOpen?: boolean) => void;
	readonly onOpenPlanModal: (item: ScreenerChangeItemResponse, source: ScreenerChangeSourceResponse) => void;
}

export function ScreenerResultsPane({
	activeTab,
	changeFilter,
	observationDate,
	temporalContext,
	activeTodayPlansCount,
	statusInfo,
	fixedCrossingThresholds,
	feedback,
	changesIsLoading,
	changesIsError,
	changesError,
	filteredChangeItems,
	runCandidates,
	focusedChange,
	focusedCandidate,
	plansByInstrumentId,
	isHistoricalReadOnly,
	clockAsOfDate,
	screenerId,
	restoredInstrument,
	onSelectInstrument,
	onToggleQuickChart,
	onOpenPlanModal,
}: ScreenerResultsPaneProps) {
	const router = useRouter({ warn: false });
	const isConfirmedPostClose = useQueryClockStore((s) =>
		s.mode === "historical" ? s.phase === "POST_CLOSE" : s.liveDate !== null && s.livePhase === "POST_CLOSE",
	);
	const isPostCloseOrHistorical = isConfirmedPostClose;

	const changeColumns = useMemo<readonly DittoTableColumn<ScreenerChangeItemResponse>[]>(
		() => [
			{
				id: "ticker",
				header: "标的",
				sticky: true,
				alwaysVisible: true,
				sortable: true,
				accessor: (row) => row.ticker,
				render: (row) => {
					const syncedPlan = plansByInstrumentId.get(row.instrument_id);
					return (
						<div className="flex flex-col gap-0.5">
							<span className="font-data font-medium text-(--color-foreground)">{row.ticker}</span>
							<span className="text-xs text-(--color-foreground-secondary)">{row.name}</span>
							{syncedPlan && (
								<span
									data-testid={`screener-today-plan-progress-${row.instrument_id}`}
									className="w-fit rounded-(--radius-2) border border-(--brand-accent)/40 bg-(--brand-accent-subtle) px-1.5 py-0.5 font-data text-xs text-(--brand-accent-stamp-fg)"
								>
									今日计划 · {formatPlanProgressShort(syncedPlan.progress)}
								</span>
							)}
						</div>
					);
				},
			},
			{
				id: "rank_crossing",
				header: "排名穿越 (K₁ / K₂)",
				alwaysVisible: true,
				render: (row) => {
					const src = row.sources.find((s) => s.prev_rank != null || s.rank != null) ?? row.sources[0];
					return (
						<RankCrossingPlot
							prevRank={src?.prev_rank ?? null}
							rank={src?.rank ?? null}
							k1={fixedCrossingThresholds.k1}
							k2={fixedCrossingThresholds.k2}
							maxRank={fixedCrossingThresholds.maxRank}
							instrumentName={`${row.ticker} ${row.name}`}
						/>
					);
				},
			},
			{
				id: "sources",
				header: "筛选变化（按标的聚合）",
				alwaysVisible: true,
				render: (row) => (
					<div className="flex flex-wrap items-center gap-1">
						{row.sources.map((src) => (
							<span
								key={`${src.screener_id}:${src.change_kind}`}
								className={`rounded-(--radius-sm) border px-1.5 py-0.5 text-xs ${
									src.change_kind === "added"
										? "border-(--market-up-fg)/40 bg-(--market-up-stamp-bg) text-(--market-up-fg)"
										: "border-(--market-down-fg)/40 bg-(--market-down-stamp-bg) text-(--market-down-fg)"
								}`}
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
						<span className="text-xs text-(--color-foreground-secondary)">—</span>
					),
			},
			{
				id: "close",
				header: "收盘价",
				numeric: true,
				sortable: true,
				accessor: (row) => row.close ?? -Infinity,
				render: (row) => (row.close !== null ? row.close.toFixed(2) : "—"),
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
					const thr = primary.threshold !== null ? ` / 阈值 ${primary.threshold.toFixed(2)}` : "";
					return `${hit}${thr}`;
				},
			},
			{
				id: "comparison",
				header: "比较基准日 / 看图",
				alwaysVisible: true,
				render: (row) => {
					const dates = [...new Set(row.sources.map((s) => s.comparison_date))];
					const chartHref = `/instruments/${row.instrument_id}?tab=chart&source=screener&observeDate=${encodeURIComponent(observationDate)}`;
					const pushScreenerTrail = (event: React.MouseEvent<HTMLAnchorElement>) => {
						if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
						const search = {
							tab: activeTab,
							filter: changeFilter,
							row: row.instrument_id,
							detail: event.currentTarget.closest("tr")?.getAttribute("data-expanded") === "true",
						};
						useNavigationTrailStore.getState().pushFrame({
							route: "/markets/screener",
							destination: `/instruments/${row.instrument_id}`,
							search,
							label: "选股器",
							selectionKey: String(row.instrument_id),
							focusSelector: `[data-table-id="screener-changes"] [data-row-key="${row.instrument_id}"]`,
						});
						if (router) {
							event.preventDefault();
							void router.navigate({ to: "/markets/screener", search, replace: true, resetScroll: false }).then(() =>
								router.navigate({
									to: "/instruments/$id",
									params: { id: String(row.instrument_id) },
									search: { tab: "chart", source: "screener", observeDate: observationDate },
								}),
							);
						}
					};
					return (
						<div className="flex flex-col items-start gap-1">
							<span className="font-data text-xs text-(--color-foreground-secondary)">较 {dates.join(" / ")}</span>
							{router ? (
								<Link
									to="/instruments/$id"
									params={{ id: String(row.instrument_id) }}
									search={{ tab: "chart", source: "screener", observeDate: observationDate }}
									data-testid={`screener-open-chart-${row.instrument_id}`}
									data-trail-selection-key={String(row.instrument_id)}
									onClick={pushScreenerTrail}
									className="text-xs text-(--text-link) underline underline-offset-2 hover:text-(--text-link-hover)"
								>
									看图（明日候选）→
								</Link>
							) : (
								<a
									href={chartHref}
									data-testid={`screener-open-chart-${row.instrument_id}`}
									data-trail-selection-key={String(row.instrument_id)}
									onClick={pushScreenerTrail}
									className="text-xs text-(--text-link) underline underline-offset-2 hover:text-(--text-link-hover)"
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
			activeTab,
			changeFilter,
			fixedCrossingThresholds.k1,
			fixedCrossingThresholds.k2,
			fixedCrossingThresholds.maxRank,
			observationDate,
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
				render: (row) => {
					const syncedPlan = plansByInstrumentId.get(row.instrument_id);
					return (
						<div className="flex flex-col gap-0.5">
							<span className="font-data font-medium text-(--color-foreground)">{row.ticker}</span>
							<span className="text-xs text-(--color-foreground-secondary)">{row.name}</span>
							{syncedPlan && (
								<span
									data-testid={`screener-run-plan-progress-${row.instrument_id}`}
									className="w-fit rounded-(--radius-2) border border-(--brand-accent)/40 bg-(--brand-accent-subtle) px-1.5 py-0.5 font-data text-xs text-(--brand-accent-stamp-fg)"
								>
									今日计划 · {formatPlanProgressShort(syncedPlan.progress)}
								</span>
							)}
						</div>
					);
				},
			},
			{
				id: "rank_crossing",
				header: "排名穿越 (K₁ / K₂)",
				alwaysVisible: true,
				render: (row) => (
					<RankCrossingPlot
						prevRank={row.prev_rank ?? null}
						rank={row.rank}
						k1={fixedCrossingThresholds.k1}
						k2={fixedCrossingThresholds.k2}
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
				header: "收盘价",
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
		[fixedCrossingThresholds.k1, fixedCrossingThresholds.k2, fixedCrossingThresholds.maxRank, plansByInstrumentId],
	);

	return (
		<div className="flex min-h-full flex-col bg-(--surface-panel-base)">
			<section
				aria-label="选股时点与计划状态条"
				data-testid="screener-dual-temporal-banner"
				className="flex h-6 shrink-0 flex-nowrap items-center justify-between gap-2 overflow-hidden whitespace-nowrap border-b border-(--border-subtle) bg-(--surface-canvas) px-3 text-xs leading-tight"
			>
				<div className="flex min-w-0 flex-nowrap items-center gap-1.5 overflow-hidden">
					<span className="truncate font-medium text-(--brand-accent-stamp-fg)">
						{isPostCloseOrHistorical
							? "观察候选 · 已收盘确认 · 最早下一交易日开盘"
							: "观察中 · 待今日收盘确认 · 最早明日开盘"}
					</span>
					<span className="shrink-0 font-tabular text-(--text-tertiary)">
						观察日 {temporalContext?.observation_date ?? observationDate}
						{temporalContext?.earliest_executable_date
							? ` · 最早可执行 ${temporalContext.earliest_executable_date}`
							: ""}
					</span>
					<span aria-hidden="true" className="shrink-0 text-(--border-default)">
						|
					</span>
					<span className="truncate text-(--text-secondary)">
						{isHistoricalReadOnly ? "当期计划 · 依据前一交易日收盘" : "今日计划 · 依据昨日收盘"}（活跃{" "}
						{activeTodayPlansCount} 笔）
					</span>
				</div>
				<div className="flex shrink-0 flex-nowrap items-center gap-3">
					{statusInfo && activeTab === "changes" && (
						<span data-testid="screener-change-status" className="font-medium text-(--text-primary)">
							{statusInfo.label}
						</span>
					)}
					{activeTab === "changes" && (
						<RankCrossingLegend k1={fixedCrossingThresholds.k1} k2={fixedCrossingThresholds.k2} />
					)}
				</div>
			</section>

			{feedback && (
				<div
					role={feedback.kind === "error" ? "alert" : "status"}
					data-testid="screener-feedback"
					className={`border-b px-4 py-1.5 text-xs ${
						feedback.kind === "error"
							? "border-(--risk-critical-fg)/40 bg-(--risk-critical-bg) text-(--risk-critical-fg)"
							: "border-(--border-subtle) bg-(--surface-canvas) text-(--text-primary)"
					}`}
				>
					{feedback.text}
				</div>
			)}

			{activeTab === "changes" ? (
				<section aria-label="每日新增退出变化清单" className="min-h-0 flex-1">
					{changesIsLoading ? (
						<div className="p-6 text-center text-xs text-(--text-secondary)">正在比对每日固定筛选变化…</div>
					) : changesIsError ? (
						<div role="alert" className="p-(--density-panel-padding) text-xs text-(--risk-critical-fg)">
							读取变化清单失败：{describeApiError(changesError)}
						</div>
					) : (
						<DittoTable
							tableId="screener-changes"
							initialExpandedKey={restoredInstrument ? String(restoredInstrument) : undefined}
							onEnterRow={(_, rowEl) =>
								rowEl?.querySelector<HTMLAnchorElement>('[data-testid^="screener-open-chart-"]')?.click()
							}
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
									className="space-y-2 bg-(--surface-canvas) p-(--density-panel-padding) text-xs"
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
						emptyMessage="点击右上角「运行筛选」即可按 Block 1+2 规则产出最新候选排名。"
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
