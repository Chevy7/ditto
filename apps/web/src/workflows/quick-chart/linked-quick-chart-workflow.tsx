import { useQuery } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import type { ReactNode } from "react";
import { lazy, Suspense, useMemo, useState } from "react";
import type {
	BarPeriod,
	CockpitMarker,
	CockpitPriceZone,
	CollisionPriceLabelSpec,
	OffsetBracketSpec,
	ReferenceLineSpec,
} from "@/components/chart";
import { LoadingSkeleton } from "@/components/data/skeleton/loading-skeleton";
import { LinkedQuickChartSplit, type QuickChartLayoutMode, type QuickChartSyncGroup } from "@/components/shell";
import { Button } from "@/components/ui/button";
import { useSignalPlansProgress } from "@/entities/account";
import {
	chartMinuteClock,
	INTRADAY_LABEL_PRIORITY,
	INTRADAY_PERIOD_OPTIONS,
	type IntradayOverlayLiteral,
	instrumentEntityQueries,
	isIntradayBarPeriod,
	mapIntradayBarsToCockpit,
	mapVolumeProfileToSpec,
	resolvePricePrecision,
	useInstrumentSearchOptions,
} from "@/entities/instrument";
import { toCockpitBars, tradeDateToUnix, useInstrumentChart, useInstrumentDetail } from "@/features/instruments";
import { useNavigationTrailStore } from "@/features/navigation";
import { useQueryClockStore } from "@/features/shell";
import { describeApiError } from "@/lib/api-error-text";
import { formatLevelPrice } from "@/lib/format-market";
import { dateYearsBefore, isValidIsoCalendarDate } from "@/lib/iso-calendar-date";
import { LinkedQuickChartPaneCard } from "./linked-quick-chart-pane-card";

const LazyChartCockpit = lazy(() => import("@/components/chart").then((module) => ({ default: module.ChartCockpit })));

export interface LinkedQuickChartTarget {
	readonly instrumentId: number;
	readonly ticker: string;
	readonly name: string;
	readonly observeDate?: string | null;
	readonly onExpand?: () => void;
	readonly snapshot?: { readonly date: string; readonly phase: "PRE_OPEN" | "POST_CLOSE" };
	readonly startDate?: string | null;
	readonly markers?: readonly CockpitMarker[];
	readonly priceZones?: readonly CockpitPriceZone[];
	readonly initialFocusTime?: number | null;
	readonly planPrice?: number | null;
	readonly stopPrice?: number | null;
	readonly offsetBracket?: OffsetBracketSpec | null;
	readonly extraPanels?: ReactNode;
}

export interface LinkedQuickChartWorkflowProps {
	readonly children: ReactNode;
	readonly open: boolean;
	readonly target: LinkedQuickChartTarget | null;
	readonly onClose: () => void;
	readonly returnFocusEl?: HTMLElement | null;
}

function defaultShanghaiToday(): string {
	const now = new Date(Date.now() + 8 * 60 * 60 * 1000);
	return now.toISOString().slice(0, 10);
}

export function LinkedQuickChartWorkflow({
	children,
	open,
	target,
	onClose,
	returnFocusEl,
}: LinkedQuickChartWorkflowProps) {
	const navigate = useNavigate();
	const clockMode = useQueryClockStore((state) => (target?.snapshot ? ("historical" as const) : state.mode));
	const clockAsOfDate = useQueryClockStore((state) => target?.snapshot?.date ?? state.asOfDate);
	const clockPhase = useQueryClockStore((state) => target?.snapshot?.phase ?? state.phase);
	const [period, setPeriod] = useState<BarPeriod>("daily");
	const [layoutMode, setLayoutMode] = useState<QuickChartLayoutMode>("single");
	const [syncGroup, setSyncGroup] = useState<QuickChartSyncGroup>("A");
	const [showVwap, setShowVwap] = useState(true);
	const [showRefLines, setShowRefLines] = useState(true);
	const [showVpoc, setShowVpoc] = useState(false);

	const symbolSearch = useInstrumentSearchOptions([], open && layoutMode !== "single");
	const primaryRangeId =
		syncGroup === "none" ? `quick-chart-range-${target?.instrumentId ?? "none"}` : `quick-grid-group-${syncGroup}`;

	const effectiveEndDate = useMemo(() => {
		if (clockMode === "historical" && clockAsOfDate && isValidIsoCalendarDate(clockAsOfDate)) {
			return target?.observeDate && isValidIsoCalendarDate(target.observeDate) && target.observeDate < clockAsOfDate
				? target.observeDate
				: clockAsOfDate;
		}
		if (target?.observeDate && isValidIsoCalendarDate(target.observeDate)) {
			return target.observeDate;
		}
		return defaultShanghaiToday();
	}, [clockMode, clockAsOfDate, target?.observeDate]);

	const startDate = useMemo(() => {
		if (target?.startDate && isValidIsoCalendarDate(target.startDate) && target.startDate <= effectiveEndDate) {
			return target.startDate;
		}
		return dateYearsBefore(effectiveEndDate, 1);
	}, [effectiveEndDate, target?.startDate]);
	const instrumentId = open && target ? String(target.instrumentId) : "";
	const intradaySelected = isIntradayBarPeriod(period);

	const chartQuery = useInstrumentChart(
		instrumentId,
		{
			adjustment: "none",
			...(target?.snapshot ? { asOfDate: target.snapshot.date, phase: target.snapshot.phase } : {}),
			startDate,
			endDate: effectiveEndDate,
			period: intradaySelected ? "daily" : period,
		},
		{ keepPrevious: false },
	);

	const liveDate = useQueryClockStore((state) => state.liveDate);
	const livePhase = useQueryClockStore((state) => state.livePhase);
	const planDate = liveDate && target?.observeDate && target.observeDate < liveDate ? target.observeDate : liveDate;
	const syncedPlans = useSignalPlansProgress({
		valuation: planDate
			? { asOfDate: planDate, historical: false, phase: planDate === liveDate ? livePhase : "POST_CLOSE" }
			: undefined,
		instrumentId: target?.instrumentId,
		enabled: Boolean(open && planDate && target && !target.onExpand && clockMode === "live"),
	});
	const syncedPlan =
		target && !target.onExpand && clockMode === "live"
			? syncedPlans.byInstrumentId.get(target.instrumentId)
			: undefined;

	const activeOverlays = useMemo<readonly IntradayOverlayLiteral[]>(() => {
		const list: IntradayOverlayLiteral[] = [];
		if (showRefLines) list.push("reference_lines");
		if (showVwap) list.push("vwap");
		return list;
	}, [showRefLines, showVwap]);

	const minuteClock = chartMinuteClock(
		{ mode: clockMode, asOfDate: clockAsOfDate, phase: clockPhase },
		effectiveEndDate,
	);
	const intradayQuery = useQuery(
		instrumentEntityQueries.intradayBars({
			keyInstrumentId: target?.instrumentId ?? 0,
			period: intradaySelected ? period : "15m",
			adjustment: "none",
			...minuteClock,
			lookbackDays: 5,
			overlays: activeOverlays,
			refresh: clockMode === "live",
			enabled: Boolean(open && target && intradaySelected),
			keepPrevious: false,
		}),
	);

	const intradayFallbackActive =
		intradaySelected && (intradayQuery.isError || Boolean(intradayQuery.data?.fallback_to_daily));
	const usingIntraday = intradaySelected && !intradayFallbackActive && (intradayQuery.data?.bars?.length ?? 0) > 0;

	const vpTradeDate = intradayQuery.data?.bars?.at(-1)?.trade_date ?? effectiveEndDate;
	const vpQuery = useQuery(
		instrumentEntityQueries.volumeProfile({
			keyInstrumentId: target?.instrumentId ?? 0,
			tradeDate: vpTradeDate,
			asOfDate: clockMode === "historical" ? minuteClock.asOfDate : null,
			phase: minuteClock.phase,
			numBins: 32,
			enabled: Boolean(open && target && usingIntraday && showVpoc && vpTradeDate),
		}),
	);

	const quoteIdentity = useInstrumentDetail(open && target ? String(target.instrumentId) : "");
	const pricePrecision = useMemo(
		() =>
			resolvePricePrecision({
				assetClass: quoteIdentity.data?.asset_class,
				priceIncrement: quoteIdentity.data?.price_increment,
			}),
		[quoteIdentity.data?.asset_class, quoteIdentity.data?.price_increment],
	);

	const dailyBars = useMemo(() => (chartQuery.data ? toCockpitBars(chartQuery.data.bars) : []), [chartQuery.data]);
	const mappedIntraday = useMemo(
		() =>
			usingIntraday
				? mapIntradayBarsToCockpit(
						intradayQuery.data,
						{
							showReferenceLines: showRefLines,
							showVwap,
							showStructure: false,
						},
						pricePrecision,
					)
				: null,
		[intradayQuery.data, pricePrecision, showRefLines, showVwap, usingIntraday],
	);
	const volumeProfile = useMemo(
		() => (usingIntraday && showVpoc ? mapVolumeProfileToSpec(vpQuery.data) : null),
		[showVpoc, usingIntraday, vpQuery.data],
	);

	const activeBars = mappedIntraday ? mappedIntraday.bars : dailyBars;
	const latestClose = useMemo(() => {
		for (let i = activeBars.length - 1; i >= 0; i -= 1) {
			const c = activeBars[i]?.close;
			if (c !== null && c !== undefined && Number.isFinite(c) && c > 0) return c;
		}
		return null;
	}, [activeBars]);
	const resolvedPlanPrice = useMemo(() => {
		if (target?.planPrice != null && Number.isFinite(target.planPrice) && target.planPrice > 0) {
			return target.planPrice;
		}
		if (syncedPlan?.plan_price != null) {
			const n = Number(syncedPlan.plan_price);
			if (Number.isFinite(n) && n > 0) return n;
		}
		return null;
	}, [syncedPlan?.plan_price, target?.planPrice]);
	const resolvedStopPrice = useMemo(() => {
		if (target?.stopPrice != null && Number.isFinite(target.stopPrice) && target.stopPrice > 0) {
			return target.stopPrice;
		}
		if (syncedPlan?.stop_price != null) {
			const n = Number(syncedPlan.stop_price);
			if (Number.isFinite(n) && n > 0) return n;
		}
		return null;
	}, [syncedPlan?.stop_price, target?.stopPrice]);
	const quickReferenceLines = useMemo<readonly ReferenceLineSpec[]>(() => {
		const list: ReferenceLineSpec[] = [...(mappedIntraday?.referenceLines ?? [])];
		if (resolvedPlanPrice !== null) {
			list.push({
				id: "quick-plan-entry",
				label: "计划入场",
				price: resolvedPlanPrice,
				color: "var(--brand-accent)",
				lineStyle: "solid",
			});
		}
		if (resolvedStopPrice !== null) {
			list.push({
				id: "quick-plan-stop",
				label: "结构止损",
				price: resolvedStopPrice,
				color: "var(--market-down-fg)",
				lineStyle: "dashed",
			});
		}
		return list;
	}, [mappedIntraday?.referenceLines, resolvedPlanPrice, resolvedStopPrice]);
	const quickPriceLabels = useMemo<readonly CollisionPriceLabelSpec[]>(() => {
		const list: CollisionPriceLabelSpec[] = [...(mappedIntraday?.priceLabels ?? [])];
		if (resolvedStopPrice !== null) {
			list.push({
				id: "quick-lbl-stop",
				label: "止损",
				price: resolvedStopPrice,
				valueText: formatLevelPrice(resolvedStopPrice, pricePrecision.precision),
				color: "var(--market-down-fg)",
				priority: INTRADAY_LABEL_PRIORITY.stop,
			});
		}
		if (resolvedPlanPrice !== null) {
			list.push({
				id: "quick-lbl-plan",
				label: "计划",
				price: resolvedPlanPrice,
				valueText: formatLevelPrice(resolvedPlanPrice, pricePrecision.precision),
				color: "var(--brand-accent)",
				priority: INTRADAY_LABEL_PRIORITY.plan,
				solid: true,
			});
		}
		return list;
	}, [mappedIntraday?.priceLabels, pricePrecision.precision, resolvedPlanPrice, resolvedStopPrice]);
	const quickOffsetBracket = useMemo<OffsetBracketSpec | null>(() => {
		if (target?.offsetBracket !== undefined) return target.offsetBracket;
		if (resolvedPlanPrice === null || latestClose === null || Math.abs(latestClose - resolvedPlanPrice) <= 1e-6) {
			return null;
		}
		const diffPct = ((latestClose - resolvedPlanPrice) / resolvedPlanPrice) * 100;
		const sign = diffPct > 0 ? "+" : diffPct < 0 ? "−" : "";
		return {
			planPrice: resolvedPlanPrice,
			measurePrice: latestClose,
			label: `偏离 ${sign}${Math.abs(diffPct).toFixed(2)}%`,
			color: "var(--status-warn-fg)",
			planColor: "var(--brand-accent)",
			kind: "live",
		};
	}, [latestClose, resolvedPlanPrice, target?.offsetBracket]);
	const asOfTime = useMemo(
		() => (clockMode === "historical" && clockAsOfDate ? tradeDateToUnix(clockAsOfDate) : null),
		[clockMode, clockAsOfDate],
	);

	const subtitle = target
		? [
				target.ticker,
				clockMode === "historical" && clockAsOfDate
					? `历史 ${clockAsOfDate} ${clockPhase}`
					: target.observeDate
						? `观察日 ${target.observeDate}`
						: `截至 ${effectiveEndDate}`,
			].join(" · ")
		: undefined;

	return (
		<LinkedQuickChartSplit
			open={open && target !== null}
			onClose={onClose}
			title={target ? `${target.ticker} ${target.name}` : "联动 K 线快查"}
			{...(subtitle ? { subtitle } : {})}
			returnFocusEl={returnFocusEl ?? null}
			layoutMode={layoutMode}
			onLayoutModeChange={setLayoutMode}
			syncGroup={syncGroup}
			onSyncGroupChange={setSyncGroup}
			onExpandFullScreen={
				target
					? () => {
							onClose();
							if (target.onExpand) {
								target.onExpand();
								return;
							}
							const currentRoute = typeof window !== "undefined" ? window.location.pathname : "/";
							useNavigationTrailStore.getState().pushFrame({
								route: currentRoute,
								label: target.name || target.ticker,
								selectionKey: target.ticker,
							});
							void navigate({
								to: "/instruments/$id",
								params: { id: String(target.instrumentId) },
								search: {
									tab: "chart",
									...(target.observeDate && isValidIsoCalendarDate(target.observeDate)
										? { observeDate: target.observeDate }
										: {}),
								},
							});
						}
					: undefined
			}
			chartContent={
				<div className="space-y-2.5">
					{/* 5-tier period switcher + intraday overlays */}
					<div className="flex flex-wrap items-center justify-between gap-2">
						<fieldset
							aria-label="联动图表周期"
							className="inline-flex overflow-hidden rounded-(--radius-3) border border-(--border-strong) p-0"
						>
							{INTRADAY_PERIOD_OPTIONS.map((opt) => (
								<button
									key={opt.value}
									type="button"
									aria-pressed={period === opt.value}
									data-testid={`quick-chart-period-${opt.value}`}
									onClick={() => setPeriod(opt.value)}
									className={`min-h-6 min-w-6 px-2 py-1 text-xs transition-colors ${
										period === opt.value
											? "bg-(--interaction-selected-bg) font-medium text-(--text-primary)"
											: "bg-(--surface-panel-base) text-(--text-secondary) hover:bg-(--interaction-hover-subtle-bg)"
									}`}
								>
									{opt.label}
								</button>
							))}
						</fieldset>
						{intradaySelected && (
							<div className="flex flex-wrap items-center gap-2 text-xs text-(--text-secondary)">
								<label className="inline-flex items-center gap-1">
									<input type="checkbox" checked={showVwap} onChange={(e) => setShowVwap(e.currentTarget.checked)} />
									VWAP
								</label>
								<label className="inline-flex items-center gap-1">
									<input
										type="checkbox"
										checked={showRefLines}
										onChange={(e) => setShowRefLines(e.currentTarget.checked)}
									/>
									参考线
								</label>
								<label className="inline-flex items-center gap-1">
									<input type="checkbox" checked={showVpoc} onChange={(e) => setShowVpoc(e.currentTarget.checked)} />
									VPOC
								</label>
							</div>
						)}
					</div>

					{intradayFallbackActive && (
						<div
							role="status"
							data-testid="quick-chart-intraday-fallback"
							className="flex flex-wrap items-center justify-between gap-2 rounded-(--radius-3) border border-(--feedback-banner-warning-border) bg-(--status-warn-bg) px-2.5 py-1.5 text-xs text-(--status-warn-fg)"
						>
							<span>分钟源暂不可用，已回退日线（保留 {period}）</span>
							<Button
								type="button"
								size="xs"
								variant="outline"
								data-testid="quick-chart-intraday-retry"
								onClick={() => void intradayQuery.refetch()}
							>
								恢复分钟源
							</Button>
						</div>
					)}

					{!quoteIdentity.data ? (
						quoteIdentity.isError ? (
							<div role="status" className="p-3 text-sm">
								证券精度待核{" "}
								<Button type="button" variant="outline" size="xs" onClick={() => void quoteIdentity.refetch()}>
									重试证券信息
								</Button>
							</div>
						) : (
							<LoadingSkeleton variant="chart" />
						)
					) : (!usingIntraday && chartQuery.isLoading && activeBars.length === 0) ||
						(intradaySelected && intradayQuery.isLoading && dailyBars.length === 0) ? (
						<div data-testid="quick-chart-loading" className="space-y-2 py-2">
							<LoadingSkeleton variant="chart" />
							<p className="text-center text-xs text-(--color-foreground-secondary)">正在加载 K 线行情…</p>
						</div>
					) : !usingIntraday && chartQuery.isError ? (
						<div
							data-testid="quick-chart-error"
							className="flex flex-col items-center gap-2 py-8 text-center text-xs text-(--color-risk-critical-fg)"
						>
							<p>行情加载失败：{describeApiError(chartQuery.error)}</p>
							<Button
								type="button"
								size="xs"
								variant="outline"
								data-testid="quick-chart-error-retry"
								onClick={() => void chartQuery.refetch()}
							>
								重试加载
							</Button>
						</div>
					) : activeBars.length === 0 ? (
						<div
							data-testid="quick-chart-empty"
							className="py-8 text-center text-xs text-(--color-foreground-secondary)"
						>
							当前观察区间内暂无可用 K 线记录
						</div>
					) : (
						<Suspense
							fallback={
								<div
									data-testid="quick-chart-loading"
									className="py-8 text-center text-xs text-(--color-foreground-secondary)"
								>
									正在初始化 K 线视图…
								</div>
							}
						>
							<LazyChartCockpit
								key={`${target?.instrumentId ?? "none"}-${usingIntraday ? period : "daily"}-${layoutMode}`}
								chartId={`quick-chart-${target?.instrumentId ?? "none"}`}
								rangeId={primaryRangeId}
								ariaLabel={`${target?.ticker ?? ""} ${target?.name ?? ""} 联动 K 线快查`}
								series={[
									{
										id: "price",
										label: target?.ticker ?? "价格",
										kind: "candle",
										color: "var(--chart-series-up)",
										bars: activeBars,
									},
								]}
								overlays={mappedIntraday?.overlays ?? []}
								referenceLines={quickReferenceLines}
								volumeProfile={volumeProfile}
								priceLabels={quickPriceLabels}
								offsetBracket={quickOffsetBracket}
								timeVisible={usingIntraday}
								pricePrecision={pricePrecision}
								showVolumePane
								height={layoutMode === "quad" ? 240 : 340}
								{...(!usingIntraday && target?.markers && target.markers.length > 0 ? { markers: target.markers } : {})}
								{...(!usingIntraday && target?.priceZones && target.priceZones.length > 0
									? { priceZones: target.priceZones }
									: {})}
								{...(!usingIntraday && target?.initialFocusTime !== undefined
									? { initialFocusTime: target.initialFocusTime }
									: {})}
								asOf={
									!usingIntraday && asOfTime !== null ? { time: asOfTime, label: `QueryClock ${clockAsOfDate}` } : null
								}
								asOfIsDecisionClock={clockMode === "historical"}
								identity={{
									dataSourceName: usingIntraday
										? `分钟线 ${intradayQuery.data?.source ?? "eltdx"}`
										: chartQuery.data?.sources.join(",") || "ditto-lake",
									asOfIso: usingIntraday ? (intradayQuery.data?.fetched_at ?? null) : (chartQuery.data?.as_of ?? null),
									snapshotId: usingIntraday ? null : (chartQuery.data?.source_snapshot_ids.join(",") ?? null),
									adjustment: chartQuery.data?.adjustment ?? "none",
									period: usingIntraday ? period : (chartQuery.data?.period ?? "daily"),
								}}
							/>
						</Suspense>
					)}
					{target && layoutMode !== "single" && (
						<div
							data-testid={layoutMode === "quad" ? "quick-chart-quad-grid" : "quick-chart-dual-grid"}
							className={layoutMode === "quad" ? "grid grid-cols-1 gap-2 md:grid-cols-2" : "grid grid-cols-1 gap-2"}
						>
							{(layoutMode === "quad"
								? ([
										{ slot: 1, period: "weekly" as const },
										{ slot: 2, period: "60m" as const },
										{ slot: 3, period: "15m" as const },
									] as const)
								: ([{ slot: 1, period: "60m" as const }] as const)
							).map((pane) => (
								<LinkedQuickChartPaneCard
									key={`grid-slot-${pane.slot}-${pane.period}`}
									paneIndex={pane.slot}
									defaultPeriod={pane.period}
									defaultInstrumentId={target.instrumentId}
									defaultTicker={target.ticker}
									defaultName={target.name}
									startDate={startDate}
									effectiveEndDate={effectiveEndDate}
									minuteClock={minuteClock}
									clockPhase={clockPhase}
									clockAsOfDate={clockAsOfDate}
									inheritedSyncGroup={syncGroup}
									symbolOptions={symbolSearch.options}
									onSymbolSearchQueryChange={symbolSearch.setQuery}
									height={layoutMode === "quad" ? 220 : 260}
								/>
							))}
						</div>
					)}
					{target?.extraPanels && <div data-testid="quick-chart-extra-panels">{target.extraPanels}</div>}
				</div>
			}
		>
			{children}
		</LinkedQuickChartSplit>
	);
}
