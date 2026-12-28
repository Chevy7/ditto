import type { ReactNode } from "react";
import { useCallback, useRef, useState } from "react";
import { ContextBar, ContextBarItem, ContextBarSep } from "@/components/indicator/context-bar";
import { Button } from "@/components/ui/button";
import { SegmentedControl } from "@/components/ui/segmented-control";
import type { MarketContext } from "../api/market-evidence";
import { assessedRegime, regimeLabel } from "../model/market-observations";
import type {
	MarketCatalogInstrument,
	MarketCatalogQuery,
	MarketCatalogSummaryQuery,
	MarketContextQuery,
	MarketObservationDatesQuery,
	MarketsViewMode,
} from "./market-view-contracts";
import { observationDatesLabel } from "./market-view-contracts";
import { MarketsETFView } from "./markets-etf-view";
import { MarketsIndustryView, type MarketsQuickChartTarget } from "./markets-industry-view";
import { MarketsMacroView } from "./markets-macro-view";
import { MarketsOverviewView } from "./markets-overview-view";

export type { MarketsViewMode };

export interface MarketsQuickChartSlotProps {
	readonly children: ReactNode;
	readonly open: boolean;
	readonly target: MarketsQuickChartTarget | null;
	readonly onClose: () => void;
	readonly returnFocusEl?: HTMLElement | null;
}

const VIEW_OPTIONS: ReadonlyArray<{ readonly value: MarketsViewMode; readonly label: string }> = [
	{ value: "overview", label: "全景总览" },
	{ value: "macro", label: "宏观四象限" },
	{ value: "industry", label: "申万热力图" },
	{ value: "etf", label: "ETF 轮动" },
];

function countBy(items: readonly MarketCatalogInstrument[], field: "exchange") {
	const counts = new Map<string, number>();
	for (const item of items) counts.set(item[field], (counts.get(item[field]) ?? 0) + 1);
	return [...counts.entries()].sort(([left], [right]) => left.localeCompare(right));
}

function statusLabel(status?: MarketContext["status"]): string {
	if (status === "ready") return "就绪";
	if (status === "degraded") return "降级";
	if (status === "blocked") return "已阻断";
	return "加载中";
}

function contextSummary(context?: MarketContext): string {
	if (!context) return "正在核对市场模型的输入。";
	if (context.status === "blocked") {
		if (context.missing_inputs.includes("source_snapshots")) return "当前观察窗口内没有可用的市场快照，暂停判断。";
		return `缺少 ${context.missing_inputs.length} 项核心输入，暂不能判断跨资产环境。`;
	}
	if (context.status === "degraded") {
		return "部分输入缺失或有冲突，请核对可用数据。";
	}
	if (!assessedRegime(context)) return "市场模型的输入或来源不完整，暂不判断。";
	return "市场模型已核对输入，可查看计算依据。";
}

export function MarketsPage({
	catalogQuery,
	summaryQuery,
	contextQuery,
	observationQuery,
	etfCandidates,
	view = "overview",
	onViewChange,
	historicalClockLabel = null,
	renderQuickChartSplit,
}: {
	readonly catalogQuery: MarketCatalogQuery;
	readonly summaryQuery?: MarketCatalogSummaryQuery;
	readonly contextQuery: MarketContextQuery;
	readonly observationQuery: MarketObservationDatesQuery;
	readonly etfCandidates?: ReactNode;
	readonly view?: MarketsViewMode;
	readonly onViewChange?: (next: MarketsViewMode) => void;
	readonly historicalClockLabel?: string | null;
	readonly renderQuickChartSplit?: (props: MarketsQuickChartSlotProps) => ReactNode;
}) {
	const [localView, setLocalView] = useState<MarketsViewMode>(view);
	const activeView = onViewChange ? view : localView;
	const handleSelectView = (next: MarketsViewMode) => {
		setLocalView(next);
		onViewChange?.(next);
	};

	const [quickChartOpen, setQuickChartOpen] = useState(false);
	const [quickChartTarget, setQuickChartTarget] = useState<MarketsQuickChartTarget | null>(null);
	const returnFocusRef = useRef<HTMLElement | null>(null);

	const handleToggleQuickChart = useCallback(
		(target: MarketsQuickChartTarget, el: HTMLElement | null) => {
			returnFocusRef.current = el;
			if (quickChartOpen && quickChartTarget?.instrumentId === target.instrumentId) {
				setQuickChartOpen(false);
				return;
			}
			setQuickChartTarget(target);
			setQuickChartOpen(true);
		},
		[quickChartOpen, quickChartTarget],
	);

	const handleActiveInstrumentChange = useCallback(
		(target: MarketsQuickChartTarget) => {
			if (quickChartOpen) {
				setQuickChartTarget(target);
			}
		},
		[quickChartOpen],
	);

	const items = catalogQuery.data?.items ?? [];
	const exchangeCounts: Array<[string, number]> = summaryQuery?.data
		? Object.entries(summaryQuery.data.exchangeCounts).sort(([left], [right]) => left.localeCompare(right))
		: countBy(items, "exchange");
	const totalInstruments = summaryQuery?.data?.total ?? catalogQuery.data?.total;
	const context = contextQuery.isError ? undefined : contextQuery.data;

	const workspaceContent = (
		<div data-testid="markets-page" className="flex min-h-full flex-col bg-(--surface-panel-base)">
			{/* Compact V15 top header + lightweight view SegmentedControl */}
			<header className="flex flex-wrap items-center justify-between gap-2 border-b border-(--border-subtle) bg-(--surface-panel-base) px-4 py-2">
				<div className="flex flex-wrap items-center gap-3">
					<h1 className="ditto-page-title font-semibold text-(--text-primary)">市场全景</h1>
					<div data-testid="markets-view-tabs">
						<SegmentedControl
							ariaLabel="市场总览视角"
							value={activeView}
							onValueChange={handleSelectView}
							options={VIEW_OPTIONS.map((opt) => ({
								...opt,
								testId: `markets-view-tab-${opt.value}`,
							}))}
						/>
					</div>
				</div>
				<ContextBar className="border-0 bg-transparent p-0">
					<ContextBarItem
						label="数据状态"
						value={contextQuery.isError ? "加载失败" : statusLabel(context?.status)}
						color="muted"
						className={
							context?.status === "ready"
								? "[&>span:last-child]:text-(--color-system-healthy)"
								: context?.status === "blocked"
									? "[&>span:last-child]:text-(--color-system-down)"
									: context?.status === "degraded"
										? "[&>span:last-child]:text-(--color-risk-warning)"
										: undefined
						}
					/>
					<ContextBarSep />
					<ContextBarItem
						data-info-level="l1"
						data-info-unit="market-observation-anchor"
						label={historicalClockLabel ? "历史观测时点" : "最新行情日"}
						value={
							historicalClockLabel ??
							observationDatesLabel(observationQuery.data, observationQuery.isError, observationQuery.isLoading)
						}
					/>
					<ContextBarSep />
					<ContextBarItem
						label="跨资产环境"
						value={context?.status === "blocked" ? "暂不判断" : regimeLabel(assessedRegime(context))}
					/>
					<ContextBarSep />
					<ContextBarItem
						label="标的覆盖"
						value={
							summaryQuery?.isError && catalogQuery.isError
								? "加载失败"
								: totalInstruments !== undefined
									? `${totalInstruments} 个标的`
									: "加载中"
						}
					/>
					{exchangeCounts.length > 0 && (
						<>
							<ContextBarSep />
							<details data-testid="markets-exchange-coverage-capsule" className="relative">
								<summary className="cursor-pointer list-none rounded-(--radius-2) border border-(--border-subtle) bg-(--surface-canvas) px-2 py-0.5 text-xs text-(--text-secondary) hover:text-(--text-primary)">
									覆盖 {exchangeCounts.length} 个市场
								</summary>
								<div className="absolute right-0 top-full z-30 mt-1 max-h-60 w-72 overflow-auto rounded-(--radius-3) border border-(--border-default) bg-(--surface-panel-base) p-2.5 shadow-md">
									<div className="flex flex-wrap gap-1.5 font-data text-xs text-(--text-secondary)">
										{exchangeCounts.map(([ex, cnt]) => (
											<span
												key={ex}
												className="rounded-(--radius-2) border border-(--border-subtle) px-1.5 py-0.5 tabular-nums"
											>
												{ex} {cnt}
											</span>
										))}
									</div>
								</div>
							</details>
						</>
					)}
				</ContextBar>
			</header>

			{contextQuery.isError && (
				<div
					role="alert"
					data-info-level="l1"
					data-info-unit="market-context-error"
					className="flex flex-wrap items-center justify-between gap-3 border-b border-(--border-subtle) bg-(--status-danger-bg) px-4 py-2 text-xs text-(--status-danger-fg)"
				>
					<div className="flex flex-wrap items-center gap-2">
						<strong className="font-semibold">市场上下文加载失败</strong>
						<span>无法解析 exact source snapshots，没有回退到 latest 数据。</span>
					</div>
					<Button variant="outline" size="xs" onClick={() => void contextQuery.refetch()}>
						重试市场上下文
					</Button>
				</div>
			)}

			{/* Active Perspective */}
			{activeView === "overview" ? (
				<MarketsOverviewView
					context={context}
					onSelectView={handleSelectView}
					onToggleQuickChart={handleToggleQuickChart}
				/>
			) : (
				<div className="flex flex-col gap-(--density-gutter) p-(--density-panel-padding)">
					{activeView === "macro" && <MarketsMacroView />}
					{activeView === "industry" && (
						<MarketsIndustryView
							onToggleQuickChart={handleToggleQuickChart}
							onActiveInstrumentChange={handleActiveInstrumentChange}
						/>
					)}
					{activeView === "etf" && (
						<MarketsETFView
							onToggleQuickChart={handleToggleQuickChart}
							onActiveInstrumentChange={handleActiveInstrumentChange}
						/>
					)}
					{activeView === "etf" && etfCandidates}
				</div>
			)}

			{/* Flat hairline footer boundary */}
			<footer
				data-info-level="l2"
				data-info-unit="market-boundary"
				className="mt-auto flex flex-wrap items-center justify-between gap-2 border-t border-(--border-subtle) bg-(--surface-canvas) px-4 py-2 text-sm"
			>
				<span className="font-medium text-(--text-secondary)">市场覆盖</span>
				<span className="text-(--text-tertiary)">
					{contextQuery.isError ? "市场上下文加载失败，当前用途不可用。" : contextSummary(context)}
					{context?.feature_version ? ` · ${context.feature_version} · 快照 ${context.source_snapshot_ids.length}` : ""}
				</span>
			</footer>
		</div>
	);

	if (renderQuickChartSplit) {
		return (
			<>
				{renderQuickChartSplit({
					children: workspaceContent,
					open: quickChartOpen,
					target: quickChartTarget,
					onClose: () => setQuickChartOpen(false),
					returnFocusEl: returnFocusRef.current,
				})}
			</>
		);
	}

	return workspaceContent;
}
