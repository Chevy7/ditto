import { useEffect, useMemo, useRef, useState } from "react";
import {
	ChartCockpit,
	type CockpitMarker,
	type CockpitOverlay,
	type CockpitPriceZone,
	type CockpitSeriesSpec,
	type CockpitSubPane,
	type CollisionPriceLabelSpec,
	type OffsetBracketSpec,
	type ReferenceLineSpec,
	type VolumeProfileSpec,
} from "@/components/chart";
import { type BarPeriod, type CockpitBar, formatExportTime } from "@/components/chart/cockpit/chart-data";
import type { EtfNavResponse } from "../api/indicator-overlays";
import type { BarAdjustment, InstrumentChart } from "../api/instrument-workspace";
import { MINUTE_PRICE_NOTE } from "../model/chart-quote";
import type { chartVisit } from "../stores/chart-session";
import { InstrumentChartMultiLayout } from "./instrument-chart-multi-layout";
import type { ChartBenchmarkKey, ChartLayoutMode } from "./instrument-chart-toolbar";

export interface InstrumentChartCanvasProps {
	readonly id: string;
	readonly visit: ReturnType<typeof chartVisit> | null;
	readonly displayName: string;
	readonly isEtf: boolean;
	readonly period: BarPeriod;
	readonly dailyQueryPeriod: "daily" | "weekly" | "monthly";
	readonly effectiveAdjustment: BarAdjustment;
	readonly intradayAdj: "qfq" | "none";
	readonly usingIntraday: boolean;
	readonly layoutMode: ChartLayoutMode;
	readonly benchmark: ChartBenchmarkKey;
	readonly benchmarkLabel: string | null;
	readonly benchmarkStatusNote: string | null;
	readonly onClearBenchmark: () => void;
	readonly comparisonSeriesList: readonly CockpitSeriesSpec[];
	readonly multiSync: { readonly syncTime: boolean; readonly syncSymbol: boolean; readonly syncRange: boolean };
	readonly onToggleMultiSync: (dim: "time" | "symbol" | "range") => void;
	readonly multiPinnedTime: number | null;
	readonly onPinTimeChange: (time: number | null) => void;
	readonly limitBand: { readonly prevClose: number; readonly limitRatio: number } | null;
	readonly trialEntryLabel: string;
	readonly activeTrialEntry: number | null;
	readonly activeTrialStop: number | null;
	readonly onTrialLevelChange: (kind: "entry" | "stop", price: number) => void;
	readonly visibleBars: readonly CockpitBar[];
	readonly visibleOverlays: readonly CockpitOverlay[];
	readonly visibleSubPanes: readonly CockpitSubPane[];
	readonly visibleMarkers: readonly CockpitMarker[];
	readonly visiblePriceZones: readonly CockpitPriceZone[];
	readonly visibleVolumeProfile: VolumeProfileSpec | null;
	readonly mergedReferenceLines: readonly ReferenceLineSpec[];
	readonly mergedPriceLabels: readonly CollisionPriceLabelSpec[];
	readonly dualObjectBracket: OffsetBracketSpec | null;
	readonly drillTime: number | null;
	readonly drillAsOf: { readonly time: number; readonly label: string } | null;
	readonly queryData: InstrumentChart | undefined;
	readonly intradayBars: readonly CockpitBar[] | undefined;
	readonly intradayOverlays: readonly CockpitOverlay[] | undefined;
	readonly intradaySource?: string | undefined;
	readonly minuteLabel: string;
	readonly intradayFetchedAt?: string | null | undefined;
	readonly intradayIsLoading: boolean;
	readonly minuteUnavailable: boolean;
	readonly chartAsOf: string | null;
	readonly navEnabled: boolean;
	readonly navCoverage: EtfNavResponse["data_coverage"] | null;
	readonly overlayShown: boolean;
	readonly pricePrecision?: { readonly precision: number; readonly minMove: number } | undefined;
}

export function InstrumentChartCanvas({
	id,
	visit,
	displayName,
	isEtf,
	period,
	dailyQueryPeriod,
	effectiveAdjustment,
	intradayAdj,
	usingIntraday,
	layoutMode,
	benchmark,
	benchmarkLabel,
	benchmarkStatusNote,
	onClearBenchmark,
	comparisonSeriesList,
	multiSync,
	onToggleMultiSync,
	multiPinnedTime,
	onPinTimeChange,
	limitBand,
	trialEntryLabel,
	activeTrialEntry,
	activeTrialStop,
	onTrialLevelChange,
	visibleBars,
	visibleOverlays,
	visibleSubPanes,
	visibleMarkers,
	visiblePriceZones,
	visibleVolumeProfile,
	mergedReferenceLines,
	mergedPriceLabels,
	dualObjectBracket,
	drillTime,
	drillAsOf,
	queryData,
	intradayBars,
	intradayOverlays,
	intradaySource,
	minuteLabel,
	intradayFetchedAt,
	intradayIsLoading,
	minuteUnavailable,
	chartAsOf,
	navEnabled,
	navCoverage,
	overlayShown,
	pricePrecision,
}: InstrumentChartCanvasProps) {
	const missingSessions = queryData?.missing_sessions ?? [];
	const containerRef = useRef<HTMLDivElement>(null);
	const [elasticHeight, setElasticHeight] = useState<number>(560);

	useEffect(() => {
		const el = containerRef.current;
		if (!el || typeof window === "undefined") return;
		const measure = () => {
			const rect = el.getBoundingClientRect();
			if (rect.width === 0 && rect.height === 0) return;
			// In single mode the readout can wrap and keyboard help expands below the plot.
			const plot = layoutMode === "single" && el.querySelector("[data-chart-interaction-contract]");
			const chrome = plot ? rect.height - plot.getBoundingClientRect().height : 58;
			const available = Math.floor(window.innerHeight - 28 - 8 - rect.top - chrome);
			if (Number.isFinite(available)) {
				setElasticHeight(Math.max(280, Math.min(720, available)));
			}
		};
		measure();
		const ro = typeof ResizeObserver !== "undefined" ? new ResizeObserver(measure) : null;
		ro?.observe(el);
		if (el.parentElement) ro?.observe(el.parentElement);
		window.addEventListener("resize", measure);
		return () => {
			ro?.disconnect();
			window.removeEventListener("resize", measure);
		};
	}, [layoutMode]);

	const resolvedHeight = layoutMode === "1+2" ? Math.min(elasticHeight, 440) : elasticHeight;

	// Moving a trial handle updates the primitives only. Recreating the series in
	// the middle of a drag would reset the price scale before the next paint.
	const primarySeries = useMemo<readonly CockpitSeriesSpec[]>(
		() => [{ id: "ohlc", kind: "candle", color: "var(--chart-series-neutral)", bars: visibleBars }],
		[visibleBars],
	);
	const cutoff = queryData?.as_of;
	const primaryAsOf = useMemo(
		() =>
			usingIntraday
				? null
				: (drillAsOf ?? (cutoff ? { time: Date.parse(cutoff) / 1000, label: `行情决策 ${cutoff}` } : null)),
		[usingIntraday, drillAsOf, cutoff],
	);

	// Replay exports stop at the last visible bar. The end of a forming bar
	// is still in the future, so its price only represents the fetched snapshot.
	const lastMinute = (usingIntraday ? visibleBars : intradayBars)?.at(-1);
	const minuteSource = `${intradaySource ?? "分钟线"} · ${minuteLabel} · ${lastMinute?.isComplete ? "已完柱" : "未完柱"}（日内缓存，非盘后定稿）· ${MINUTE_PRICE_NOTE}`;
	const minuteAsOf = lastMinute?.isComplete ? formatExportTime(lastMinute.time) : (intradayFetchedAt ?? null);

	const primaryChartNode = (
		<ChartCockpit
			key={visit?.identity}
			initialView={visit?.initialView}
			onViewClose={visit?.onViewClose}
			chartId={`instrument-candles-${id}`}
			rangeId={`instrument-${id}`}
			ariaLabel={`${displayName} ${usingIntraday ? period : dailyQueryPeriod === "daily" ? "日" : dailyQueryPeriod === "weekly" ? "周" : "月"}K 线（${(usingIntraday ? intradayAdj : effectiveAdjustment) === "none" ? "原始价" : effectiveAdjustment === "qfq" ? "前复权" : "后复权"}），含成交量`}
			series={primarySeries}
			overlays={visibleOverlays}
			comparisonSeries={comparisonSeriesList}
			comparisonActive={benchmark !== "none" && comparisonSeriesList.length > 0}
			onComparisonActiveChange={(active) => {
				if (!active) onClearBenchmark();
			}}
			{...(layoutMode === "1+2" && multiSync.syncTime ? { pinnedTime: multiPinnedTime, onPinTimeChange } : {})}
			drawingPersistenceKey={`ditto.chart-drawings.v1.${id}`}
			decisionMargin
			limitBand={limitBand}
			trialLevels={
				activeTrialEntry !== null || activeTrialStop !== null
					? {
							entry: activeTrialEntry,
							entryLabel: trialEntryLabel,
							stop: activeTrialStop,
							tickSize: pricePrecision?.minMove ?? (isEtf ? 0.001 : 0.01),
							onTrialLevelChange,
						}
					: null
			}
			subPanes={visibleSubPanes}
			markers={visibleMarkers}
			priceZones={visiblePriceZones}
			referenceLines={mergedReferenceLines}
			volumeProfile={visibleVolumeProfile}
			priceLabels={mergedPriceLabels}
			offsetBracket={dualObjectBracket}
			timeVisible={usingIntraday}
			pricePrecision={pricePrecision}
			initialFocusTime={usingIntraday ? null : drillTime}
			asOf={primaryAsOf}
			asOfIsDecisionClock
			showVolumePane
			height={resolvedHeight}
			identity={{
				dataSourceName: usingIntraday
					? minuteSource
					: `K线 ${queryData?.sources.join(", ") ?? ""}${queryData?.data_version_id ? `；版本 ${queryData.data_version_id}` : ""}${overlayShown ? "；叠加线不入 CSV 导出" : ""}${!chartAsOf && isEtf && navEnabled ? `；ETF 净值 ${navCoverage ? `${navCoverage.status}(库内至 ${navCoverage.measured_end ?? "?"})` : "覆盖未知"}` : ""}`,
				asOfIso: usingIntraday ? minuteAsOf : (queryData?.as_of ?? null),
				snapshotId: usingIntraday ? null : (queryData?.source_snapshot_ids.join(",") ?? null),
				calendarSnapshotIds: usingIntraday ? null : (queryData?.calendar_snapshot_ids.join(",") ?? null),
				missingSessions: usingIntraday ? [] : missingSessions,
				knowledgeCutoff: usingIntraday ? null : (queryData?.knowledge_cutoff ?? null),
				publicationCutoff: usingIntraday ? null : (queryData?.publication_cutoff ?? null),
				adjustment: usingIntraday ? intradayAdj : effectiveAdjustment,
				period: usingIntraday ? period : dailyQueryPeriod,
			}}
			exportName={`instrument-${id}-${usingIntraday ? period : dailyQueryPeriod}`}
		/>
	);

	if (layoutMode !== "1+2") {
		return (
			<div ref={containerRef} className="px-2 py-0">
				{primaryChartNode}
			</div>
		);
	}

	const auxiliaryPeriod = period === "daily" || period === "weekly" || period === "monthly" ? "15m" : period;
	return (
		<div ref={containerRef}>
			<InstrumentChartMultiLayout
				primaryLabel={`${displayName} · ${dailyQueryPeriod === "daily" ? "日线" : dailyQueryPeriod === "weekly" ? "周线" : "月线"}结构与计划位`}
				intradayLabel={`${displayName} · ${auxiliaryPeriod} 日内 VWAP`}
				benchmarkLabel={
					benchmarkLabel
						? `相对走势对照 · ${benchmarkLabel}${multiSync.syncSymbol ? "（同步标的）" : ""}`
						: "相对走势对照 · 未选择基准或自选"
				}
				syncState={multiSync}
				onToggleSync={onToggleMultiSync}
				primaryChart={primaryChartNode}
				intradayChart={
					intradayBars?.length ? (
						<ChartCockpit
							chartId={`instrument-multi-intraday-${id}`}
							rangeId={multiSync.syncRange ? `instrument-${id}` : `instrument-${id}-intraday`}
							ariaLabel={`${displayName} ${auxiliaryPeriod} 日内分时`}
							series={[
								{
									id: "intraday",
									kind: "candle",
									color: "var(--chart-series-neutral)",
									bars: intradayBars,
								},
							]}
							overlays={intradayOverlays ?? []}
							timeVisible
							pricePrecision={pricePrecision}
							height={220}
							identity={{
								dataSourceName: minuteSource,
								asOfIso: minuteAsOf,
								period: auxiliaryPeriod,
								adjustment: intradayAdj,
							}}
							exportName={`instrument-${id}-${auxiliaryPeriod}`}
						/>
					) : (
						<div
							data-testid="instrument-multi-intraday-unavailable"
							className="flex h-[220px] items-center justify-center rounded-(--radius-3) border border-dashed border-(--border-subtle) bg-(--surface-canvas) px-4 text-center text-xs text-(--text-secondary)"
						>
							{intradayIsLoading
								? `正在加载 ${auxiliaryPeriod} 日内分时与 VWAP…`
								: minuteUnavailable
									? "分钟源不可用，请重试"
									: `暂无 ${auxiliaryPeriod} 分钟数据`}
						</div>
					)
				}
				benchmarkChart={
					comparisonSeriesList.length > 0 ? (
						<ChartCockpit
							chartId={`instrument-multi-bench-${id}`}
							rangeId={multiSync.syncRange ? `instrument-${id}` : `instrument-${id}-bench`}
							ariaLabel={`${displayName} 与 ${benchmarkLabel ?? "基准"} 对比`}
							series={[
								{
									id: "ohlc-line",
									kind: "line",
									label: displayName,
									color: "var(--chart-run-1)",
									bars: visibleBars,
								},
							]}
							comparisonSeries={comparisonSeriesList}
							comparisonActive
							pricePrecision={pricePrecision}
							{...(multiSync.syncTime ? { pinnedTime: multiPinnedTime, onPinTimeChange } : {})}
							height={220}
							identity={{ dataSourceName: `相对走势 · ${benchmarkLabel ?? "对比"}`, period: "daily" }}
							exportName={`instrument-${id}-bench`}
						/>
					) : (
						<div
							data-testid="instrument-multi-bench-empty"
							className="flex h-[220px] items-center justify-center rounded-(--radius-3) border border-dashed border-(--border-subtle) bg-(--surface-canvas) px-4 text-center text-xs text-(--text-secondary)"
						>
							{benchmarkStatusNote ?? "请在顶部工具栏选择宽基指数或自选标的开启相对走势对照"}
						</div>
					)
				}
			/>
		</div>
	);
}
