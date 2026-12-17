import { useParams } from "@tanstack/react-router";
import { type ReactNode, useEffect, useState } from "react";
import { deleteWatchlistItem, upsertWatchlistItem } from "@/api/watchlist-items";
import { PageActionBar } from "@/components/domain/page-action-overlay";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { ObjectHubLayout } from "@/features/shell";
import { attachGlobalShortcuts } from "@/lib/keyboard-registry";
import { addToLocalWatchlist, toggleLocalWatchlist } from "@/lib/local-watchlist";
import { useInstrumentDetail } from "../hooks/use-instrument-workspace";
import type { InstrumentDrillContext } from "../types";
import { InstrumentCapitalView } from "./instrument-capital-view";
import { InstrumentChartView } from "./instrument-chart-view";
import { InstrumentFundamentalsView } from "./instrument-fundamentals-view";
import { InstrumentMetaStrip } from "./instrument-meta-strip";
import { type InstrumentOverlayId, InstrumentPageOverlays, instrumentActions } from "./instrument-page-overlays";

export type InstrumentHubTab = "chart" | "fundamentals" | "capital" | "technical";

export type InstrumentChartEntrySource = "screener" | "signals" | "watchlist" | "calendar";

export interface InstrumentHubSearch {
	readonly tab?: InstrumentHubTab | "overview";
	readonly drill?: InstrumentDrillContext | undefined;
	/** 观察日锚点（自选/筛选带入）：合法 YYYY-MM-DD 时图表截至日期锚定该日。 */
	readonly observeDate?: string | undefined;
	/** 进入来源（Screener 默认「明日候选」，Signals 默认「今日已有计划」）。 */
	readonly source?: InstrumentChartEntrySource | undefined;
}

export interface InstrumentTechnicalSlotProps {
	readonly id: string;
	readonly observeDate?: string | undefined;
	readonly onSnapshotIdentity?: (snapshotId: string | null) => void;
}

function normalizeTab(raw: InstrumentHubSearch["tab"]): InstrumentHubTab {
	if (raw === "fundamentals" || raw === "capital" || raw === "technical") return raw;
	// Merge legacy "overview" directly into "chart" so naked K-line chart occupies primary visual first.
	return "chart";
}

export function InstrumentHubPage({
	renderTechnical,
	search = {},
	onTabChange,
}: {
	readonly renderTechnical?: (props: InstrumentTechnicalSlotProps) => ReactNode;
	readonly search?: InstrumentHubSearch;
	readonly onTabChange?: (nextTab: InstrumentHubTab) => void;
}) {
	const { id } = useParams({ strict: false }) as { id: string };
	const instrumentId = id ?? "";
	const detailQuery = useInstrumentDetail(instrumentId);
	const instrumentLabel = detailQuery.data
		? `${detailQuery.data.ticker}${detailQuery.data.exchange === "SSE" ? ".SH" : detailQuery.data.exchange === "SZSE" ? ".SZ" : detailQuery.data.exchange === "BSE" ? ".BJ" : ""} ${detailQuery.data.name}`
		: `标的 #${instrumentId}`;
	const [localTab, setLocalTab] = useState<InstrumentHubTab>(() => normalizeTab(search.tab));
	const [activeOverlay, setActiveOverlay] = useState<InstrumentOverlayId | null>(null);
	const [feedback, setFeedback] = useState<string | null>(null);
	const [technicalSnapshotId, setTechnicalSnapshotId] = useState<string | null>(null);

	// Bidirectional sync when search.tab changes via URL navigation or back/forward.
	const resolvedSearchTab = normalizeTab(search.tab);
	useEffect(() => {
		setLocalTab(resolvedSearchTab);
	}, [resolvedSearchTab]);

	const activeTab: InstrumentHubTab = onTabChange ? resolvedSearchTab : localTab;

	const handleTabChange = (nextValue: string) => {
		const nextTab = normalizeTab(nextValue as InstrumentHubSearch["tab"]);
		setLocalTab(nextTab);
		onTabChange?.(nextTab);
	};

	function addWatchlist(): void {
		const numericId = Number(instrumentId);
		if (!Number.isInteger(numericId) || numericId <= 0) {
			setFeedback("标的 identity 无效，未写入本机自选");
		} else {
			addToLocalWatchlist(numericId);
			void upsertWatchlistItem(numericId, {}).catch(() => null);
			setFeedback(`${instrumentLabel} 已加入自选股`);
		}
		setActiveOverlay(null);
	}

	useEffect(() => {
		const numericId = Number(instrumentId);
		if (!Number.isInteger(numericId) || numericId <= 0) return;
		return attachGlobalShortcuts({
			onListKey: (key) => {
				if (key !== "w") return;
				const added = toggleLocalWatchlist(numericId);
				if (added) {
					void upsertWatchlistItem(numericId, {}).catch(() => null);
				} else {
					void deleteWatchlistItem(numericId).catch(() => null);
				}
				setFeedback(added ? `${instrumentLabel} 已加入自选股` : `${instrumentLabel} 已移出自选股`);
			},
		});
	}, [instrumentId, instrumentLabel]);

	return (
		<>
			<Tabs value={activeTab} onValueChange={handleTabChange} className="h-full">
				<ObjectHubLayout
					meta={
						<div data-info-level="l1" data-info-unit="instrument-meta">
							<InstrumentMetaStrip id={instrumentId} observeDate={search.observeDate} />
						</div>
					}
					tabs={
						<div
							className="hairline-band flex h-9 items-center px-3"
							data-info-level="l1"
							data-info-unit="instrument-tabs"
						>
							<TabsList>
								<TabsTrigger value="chart">行情</TabsTrigger>
								<TabsTrigger value="fundamentals">财务与事件</TabsTrigger>
								<TabsTrigger value="capital">资金</TabsTrigger>
								<TabsTrigger value="technical">技术证据</TabsTrigger>
							</TabsList>
						</div>
					}
					main={
						<>
							<TabsContent value="chart" className="m-0 h-full min-h-0 overflow-y-auto">
								<div data-info-level="l1" data-info-unit="instrument-chart">
									<InstrumentChartView
										id={instrumentId}
										drill={search.drill}
										observeDate={search.observeDate}
										source={search.source}
									/>
								</div>
							</TabsContent>
							<TabsContent value="fundamentals" className="m-0 h-full min-h-0 overflow-y-auto">
								<div data-info-level="l1" data-info-unit="instrument-fundamentals">
									<InstrumentFundamentalsView id={instrumentId} observeDate={search.observeDate} />
								</div>
							</TabsContent>
							<TabsContent value="capital">
								<div data-info-level="l1" data-info-unit="instrument-capital">
									<InstrumentCapitalView id={instrumentId} />
								</div>
							</TabsContent>
							<TabsContent value="technical" className="h-full min-h-0 overflow-hidden">
								<div data-info-level="l1" data-info-unit="instrument-technical" className="h-full">
									{renderTechnical ? (
										renderTechnical({
											id: instrumentId,
											observeDate: search.observeDate,
											onSnapshotIdentity: setTechnicalSnapshotId,
										})
									) : (
										<p className="p-6 text-sm text-(--color-foreground-tertiary)">
											技术证据需要由 app workflow 注入精确观察日与 Data Layer v2 evidence。
										</p>
									)}
								</div>
							</TabsContent>
						</>
					}
					bottom={
						<div className="flex h-9 items-center gap-3 overflow-hidden border-t border-(--color-border-subtle) bg-(--color-surface-0) px-3">
							<span className="min-w-0 flex-1 truncate text-xs text-(--color-foreground-tertiary)">
								{feedback ?? "Data Layer v2 · QueryClock 严格截断 · 按 W 快速加入/移出自选"}
							</span>
							<PageActionBar ariaLabel="标的页面操作" actions={instrumentActions} onOpen={setActiveOverlay} />
						</div>
					}
				/>
			</Tabs>
			<InstrumentPageOverlays
				active={activeOverlay}
				instrumentId={instrumentId}
				observeDate={search.observeDate}
				onAddWatchlist={addWatchlist}
				onClose={() => setActiveOverlay(null)}
				technicalSnapshotId={technicalSnapshotId}
			/>
		</>
	);
}
