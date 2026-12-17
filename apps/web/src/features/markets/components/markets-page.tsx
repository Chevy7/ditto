import type { ReactNode } from "react";
import { useCallback, useRef, useState } from "react";
import { ContextBar, ContextBarItem, ContextBarSep } from "@/components/indicator/context-bar";
import { Button } from "@/components/ui/button";
import { Panel, PanelBody, PanelHeader } from "@/features/shell";
import type { MarketContext } from "../api/market-evidence";
import type {
	MarketCatalogInstrument,
	MarketCatalogQuery,
	MarketCatalogSummaryQuery,
	MarketContextQuery,
	MarketObservationDatesQuery,
} from "./market-view-contracts";
import { observationDatesLabel } from "./market-view-contracts";
import { MarketsETFView } from "./markets-etf-view";
import { MarketsIndustryView, type MarketsQuickChartTarget } from "./markets-industry-view";
import { MarketsMacroView } from "./markets-macro-view";

export type MarketsViewMode = "macro" | "industry" | "etf";

export interface MarketsQuickChartSlotProps {
	readonly children: ReactNode;
	readonly open: boolean;
	readonly target: MarketsQuickChartTarget | null;
	readonly onClose: () => void;
	readonly returnFocusEl?: HTMLElement | null;
}

const VIEW_TABS: ReadonlyArray<{ readonly id: MarketsViewMode; readonly label: string; readonly subtitle: string }> = [
	{ id: "macro", label: "宏观四象限", subtitle: "ERP · 中美利差 · 流动性 · 拥挤度" },
	{ id: "industry", label: "申万行业热力图", subtitle: "成交额 / 流通市值双模 · 成分下钻" },
	{ id: "etf", label: "ETF 轮动矩阵", subtitle: "六大类动量 · 斜率 R² · 净申赎 · QDII 滞后" },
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

function regimeLabel(label?: MarketContext["regime_label"]): string {
	if (label === "risk_on") return "风险偏好";
	if (label === "risk_off") return "风险规避";
	if (label === "balanced") return "均衡";
	return "暂无结论";
}

function contextSummary(context?: MarketContext): string {
	if (!context) return "正在解析 exact source snapshots。";
	if (context.status === "blocked") {
		return `缺少 ${context.missing_inputs.length} 项核心输入，系统不会输出伪完整市场结论。`;
	}
	if (context.status === "degraded") {
		return "结论可用但存在缺失、冲突或不确定项；下游决策应降低置信度。";
	}
	return "结论由版本化公式计算，并保留 driver、影响链与 immutable evidence。";
}

export function MarketsPage({
	catalogQuery,
	summaryQuery,
	contextQuery,
	observationQuery,
	etfCandidates,
	view = "macro",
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
		<div className="flex min-h-full flex-col">
			<h1 className="px-(--density-gutter) pt-2 text-sm font-semibold text-(--color-foreground)">市场总览</h1>
			{/* Top Context Bar: Observation Anchor, Coverage, Regime, and Status */}
			<ContextBar>
				<ContextBarItem
					label="市场上下文"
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
				<ContextBarItem label="市场状态" value={regimeLabel(context?.regime_label)} />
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
						<ContextBarItem label="交易所" value={exchangeCounts.map(([ex, cnt]) => `${ex} ${cnt}`).join(" · ")} />
					</>
				)}
			</ContextBar>

			{/* Same-page 3-View Switcher Bar */}
			<div
				role="tablist"
				aria-label="市场总览视角"
				data-testid="markets-v2-view-tabs"
				className="flex flex-wrap items-center gap-1 border-b border-(--color-border-subtle) bg-(--color-surface-strip) px-(--density-gutter) py-2"
			>
				{VIEW_TABS.map((tab) => {
					const selected = activeView === tab.id;
					return (
						<button
							key={tab.id}
							type="button"
							role="tab"
							aria-selected={selected}
							data-testid={`markets-view-tab-${tab.id}`}
							onClick={() => handleSelectView(tab.id)}
							className={
								selected
									? "rounded-(--radius-sm) border border-(--brand-accent) bg-(--color-surface-1) px-3 py-1.5 text-left text-xs font-medium text-(--color-foreground)"
									: "rounded-(--radius-sm) border border-transparent px-3 py-1.5 text-left text-xs text-(--color-foreground-secondary) hover:bg-(--color-interaction-hover-subtle-bg) hover:text-(--color-foreground)"
							}
						>
							<span>{tab.label}</span>
							<span className="ml-2 hidden text-(--color-foreground-tertiary) xl:inline">{tab.subtitle}</span>
						</button>
					);
				})}
			</div>

			{/* Primary Markets v2 Active View */}
			<div className="flex flex-col gap-(--section-gap) p-(--density-panel-padding)">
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

				{/* Lower Band: Fail-Closed MarketContext PIT Boundary + ETF Research Allocation Workbench */}
				<div className="space-y-(--section-gap) border-t border-(--color-border-subtle) pt-4">
					<div
						data-info-level="l2"
						data-info-unit="market-boundary"
						className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) px-4 py-2.5 text-xs"
					>
						<div className="flex flex-wrap items-center justify-between gap-2">
							<span className="font-medium text-(--color-foreground)">市场覆盖</span>
							<span className="text-(--color-foreground-tertiary)">
								{contextQuery.isError ? "市场上下文加载失败，当前用途不可用。" : contextSummary(context)}
								{context ? ` · ${context.feature_version} · 快照 ${context.source_snapshot_ids.length}` : ""}
							</span>
						</div>
					</div>

					{contextQuery.isError && (
						<Panel data-info-level="l1" data-info-unit="market-context-error">
							<PanelHeader title="市场上下文加载失败" />
							<PanelBody className="flex flex-wrap items-center justify-between gap-3 p-3">
								<p role="alert" className="text-xs text-(--color-system-down)">
									无法解析 exact source snapshots；没有回退到 latest 数据。
								</p>
								<Button variant="outline" size="xs" onClick={() => void contextQuery.refetch()}>
									重试市场上下文
								</Button>
							</PanelBody>
						</Panel>
					)}

					{etfCandidates}
				</div>
			</div>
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
