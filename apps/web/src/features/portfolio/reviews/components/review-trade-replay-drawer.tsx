import { useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState } from "react";
import {
	type BarPeriod,
	ChartCockpit,
	type CockpitBar,
	type CockpitMarker,
	type CockpitPriceZone,
	type CockpitSubPane,
	type CollisionPriceLabelSpec,
	type OffsetBracketSpec,
	type ReferenceLineSpec,
} from "@/components/chart";
import { Button } from "@/components/ui/button";
import {
	anchorFillMinuteBarTime,
	INTRADAY_LABEL_PRIORITY,
	INTRADAY_PERIOD_OPTIONS,
	type IntradayOverlayLiteral,
	instrumentEntityQueries,
	isIntradayBarPeriod,
	mapIntradayBarsToCockpit,
	mapVolumeProfileToSpec,
} from "@/entities/instrument";
import { useBarReplay } from "@/hooks/use-bar-replay";
import { attachGlobalShortcuts } from "@/lib/keyboard-registry";
import type {
	TradeIntradayTcaResponse,
	TradeOverlayBundleResponse,
	TradeReplayMetricsResponse,
} from "../../api/review-cockpit";
import { reviewsQueries } from "../queries/reviews-queries";

function isoToUnix(iso: string): number {
	return Math.floor(Date.parse(`${iso}T00:00:00Z`) / 1000);
}

function replayPrice(value: number | null | undefined) {
	if (value == null || !Number.isFinite(value) || value <= 0) return "待核";
	const cents = value.toFixed(2);
	return Number(cents) === value ? cents : String(value);
}

function priceUnitForTicker(ticker: string): string {
	return /^(?:5[0168]|15|16|18)\d{4}\./.test(ticker) ? "元/份" : "元/股";
}

function fmtSignedPct(val: number): string {
	const sign = val > 0 ? "+" : val < 0 ? "−" : "";
	return `${sign}${(Math.abs(val) * 100).toFixed(2)}%`;
}

type ReplayFill = Pick<
	TradeIntradayTcaResponse,
	"side" | "trade_id" | "trade_date" | "instrument_id" | "ticker" | "name" | "fill_price" | "quantity"
>;

export interface TradeReplayDrawerProps {
	readonly trade: TradeReplayMetricsResponse | ReplayFill;
	readonly overlayBundle: TradeOverlayBundleResponse | null;
	/** Optional exact HH:MM:SS fill timestamp (Asia/Shanghai) for minute-bar drill-down anchoring. */
	readonly executedAt?: string | null | undefined;
	/** Optional planned / benchmark reference price (e.g. signal plan price, day VWAP, or open) for fill offset bracket. */
	readonly referencePrice?: number | null | undefined;
	/** Optional initial timeframe (defaults to daily; set "5m" when drilling from Intraday TCA). */
	readonly initialPeriod?: BarPeriod | undefined;
	readonly onClose: () => void;
}

export function TradeReplayDrawer({
	trade,
	overlayBundle,
	executedAt = null,
	referencePrice = null,
	initialPeriod = "daily",
	onClose,
}: TradeReplayDrawerProps) {
	const isFill = "side" in trade;
	const fillDay = isFill ? trade.trade_date : trade.entry_date;
	const fillPrice = isFill ? trade.fill_price : trade.entry_price;
	const side = isFill ? trade.side : "buy";
	const sideLabel = side === "sell" ? "卖出" : "买入";
	const exitPrice = !isFill && trade.exit_price !== null && trade.exit_price > 0 ? trade.exit_price : null;
	const exitDay = isFill || !trade.is_closed || exitPrice === null ? null : trade.exit_date;
	const plannedStop = isFill ? null : trade.planned_stop;
	const priceUnit = priceUnitForTicker(trade.ticker);
	const fillSourceLabel = isFill ? "实盘成交" : trade.signal_id ? "关联信号成交" : "手工成交";
	const drawerRef = useRef<HTMLElement>(null);
	// Move focus off the initiating evidence button, whose own Escape returns to the waterfall.
	useEffect(() => {
		drawerRef.current?.focus();
	}, []);
	const [period, setPeriod] = useState<BarPeriod>(initialPeriod);
	const [showSwing, setShowSwing] = useState(false);
	const [showFvg, setShowFvg] = useState(false);
	const [showRvol, setShowRvol] = useState(false);
	const [showSmartMoney, setShowSmartMoney] = useState(false);
	const [showVwap, setShowVwap] = useState(true);
	const [showVpoc, setShowVpoc] = useState(true);

	useEffect(() => {
		return attachGlobalShortcuts({
			priority: "default",
			onEscape: () => {
				onClose();
				return true;
			},
		});
	}, [onClose]);

	const intradaySelected = isIntradayBarPeriod(period);
	const barDateStart = overlayBundle?.bars[0]?.trade_date ?? fillDay;
	const barDateEnd = overlayBundle?.bars.at(-1)?.trade_date ?? exitDay ?? fillDay;

	const moneyflowQuery = useQuery(
		reviewsQueries.replayMoneyflow({
			instrumentId: trade.instrument_id,
			startDate: barDateStart,
			endDate: barDateEnd,
			enabled: !intradaySelected && showSmartMoney && Boolean(trade.instrument_id),
		}),
	);

	const intradayOverlays = useMemo<readonly IntradayOverlayLiteral[]>(() => {
		const list: IntradayOverlayLiteral[] = ["reference_lines"];
		if (showVwap) list.push("vwap");
		if (showFvg || showSwing) list.push("structure_events");
		return list;
	}, [showFvg, showSwing, showVwap]);

	const intradayQuery = useQuery(
		instrumentEntityQueries.intradayBars({
			keyInstrumentId: trade.instrument_id,
			period: intradaySelected ? period : "5m",
			adjustment: "none",
			clockMode: "historical",
			asOfDate: fillDay,
			phase: "POST_CLOSE",
			lookbackDays: 3,
			overlays: intradayOverlays,
			refresh: false,
			enabled: intradaySelected && Boolean(trade.instrument_id),
		}),
	);

	const intradayFallbackActive =
		intradaySelected && (intradayQuery.isError || Boolean(intradayQuery.data?.fallback_to_daily));
	const usingIntraday = intradaySelected && !intradayFallbackActive && (intradayQuery.data?.bars?.length ?? 0) > 0;

	const vpQuery = useQuery(
		instrumentEntityQueries.volumeProfile({
			keyInstrumentId: trade.instrument_id,
			tradeDate: fillDay,
			asOfDate: fillDay,
			phase: "POST_CLOSE",
			numBins: 32,
			enabled: usingIntraday && showVpoc && Boolean(trade.instrument_id),
		}),
	);

	const rawDailyBars = useMemo<readonly CockpitBar[]>(
		() =>
			(overlayBundle?.bars ?? []).map((b) => ({
				time: isoToUnix(b.trade_date),
				open: b.open,
				high: b.high,
				low: b.low,
				close: b.close,
				volume: b.volume,
			})),
		[overlayBundle?.bars],
	);

	const mappedIntraday = useMemo(
		() =>
			usingIntraday
				? mapIntradayBarsToCockpit(intradayQuery.data, {
						showReferenceLines: true,
						showVwap,
						showStructure: showFvg || showSwing,
					})
				: null,
		[intradayQuery.data, showFvg, showSwing, showVwap, usingIntraday],
	);

	const intradayVolumeProfile = useMemo(
		() => (usingIntraday && showVpoc ? mapVolumeProfileToSpec(vpQuery.data) : null),
		[showVpoc, usingIntraday, vpQuery.data],
	);

	const anchoredFillBarTime = useMemo(() => {
		if (!mappedIntraday || !executedAt) return null;
		const time = anchorFillMinuteBarTime(mappedIntraday.bars, fillDay, executedAt);
		if (time === null) return null;
		const dayStart = Date.parse(`${fillDay}T00:00:00+08:00`);
		return time * 1000 >= dayStart && time * 1000 < dayStart + 86_400_000 ? time : null;
	}, [executedAt, mappedIntraday, fillDay]);

	const rawBars = mappedIntraday ? mappedIntraday.bars : rawDailyBars;

	const rawMarkers = useMemo<readonly CockpitMarker[]>(() => {
		if (mappedIntraday) {
			const list: CockpitMarker[] = [...mappedIntraday.markers];
			if (anchoredFillBarTime !== null) {
				list.push({
					id: `${side}-minute-${trade.trade_id}`,
					time: anchoredFillBarTime,
					kind: side,
					// Date/direction anchor only: true price is drawn via off-axis label + ReferenceLineSpec.
					label: `${sideLabel} ${executedAt}`,
				});
			}
			return list;
		}
		const list: CockpitMarker[] = [];
		const entryTime = isoToUnix(fillDay);
		if (!isFill && trade.signal_id) {
			list.push({
				id: `sig-${trade.trade_id}`,
				time: entryTime,
				kind: "signal",
				direction: "buy",
				label: "模型信号日",
			});
		}
		list.push({
			id: `${side}-${trade.trade_id}`,
			time: entryTime,
			kind: side,
			// Date/direction anchor only (no @price on bar marker so arrow y is never misread as fill price).
			label: `${sideLabel}`,
		});
		if (!isFill && exitDay) {
			list.push({
				id: `sell-${trade.trade_id}`,
				time: isoToUnix(exitDay),
				kind: "sell",
				label: "卖出",
			});
		}
		if (showSwing && overlayBundle) {
			for (const pt of overlayBundle.swing_points) {
				list.push({
					id: `sw-${pt.trade_date}-${pt.kind}`,
					time: isoToUnix(pt.trade_date),
					confirmedTime: isoToUnix(pt.confirmed_date),
					kind: pt.kind,
					label: pt.kind === "swing_high" ? "SH" : "SL",
				});
			}
		}
		return list;
	}, [
		anchoredFillBarTime,
		executedAt,
		mappedIntraday,
		overlayBundle,
		showSwing,
		trade,
		side,
		sideLabel,
		isFill,
		exitDay,
		fillDay,
	]);

	const rawPriceZones = useMemo<readonly CockpitPriceZone[]>(() => {
		if (mappedIntraday) return mappedIntraday.priceZones;
		const zones: CockpitPriceZone[] = [];
		const entryTime = isoToUnix(fillDay);
		const endTime = exitDay ? isoToUnix(exitDay) : (rawDailyBars.at(-1)?.time ?? entryTime);
		if (
			!isFill &&
			trade.mae_price !== null &&
			trade.mfe_price !== null &&
			trade.mae_price > 0 &&
			trade.mfe_price > trade.mae_price
		) {
			zones.push({
				id: `mae-mfe-${trade.trade_id}`,
				from: entryTime,
				to: Math.max(entryTime, endTime),
				// Full-trade MAE/MFE extremes are only known at trade exit (PIT anti-lookahead).
				confirmedTime: Math.max(entryTime, endTime),
				lowPrice: trade.mae_price,
				highPrice: trade.mfe_price,
				color: "var(--chart-run-5)",
				label: `MAE ${trade.mae_price.toFixed(2)} / MFE ${trade.mfe_price.toFixed(2)}`,
			});
		}
		if (showFvg && overlayBundle) {
			const lastTime = rawDailyBars.at(-1)?.time ?? endTime;
			for (const fvg of overlayBundle.fvg_zones) {
				zones.push({
					id: `fvg-${fvg.start_date}-${fvg.kind}`,
					from: isoToUnix(fvg.start_date),
					to: lastTime,
					confirmedTime: isoToUnix(fvg.confirmed_date),
					lowPrice: fvg.low_price,
					highPrice: fvg.high_price,
					color: fvg.kind === "bullish" ? "var(--market-up-fg)" : "var(--market-down-fg)",
					label: fvg.kind === "bullish" ? "ICT Bull FVG" : "ICT Bear FVG",
				});
			}
		}
		return zones;
	}, [mappedIntraday, overlayBundle, rawDailyBars, showFvg, trade, isFill, exitDay, fillDay]);

	const rawSubPanes = useMemo<readonly CockpitSubPane[]>(() => {
		if (mappedIntraday) return [];
		const panes: CockpitSubPane[] = [];
		if (showRvol && overlayBundle && overlayBundle.relative_volume.length > 0) {
			panes.push({
				id: "rvol",
				label: "相对成交量 RVOL（纯前序基准）",
				series: [
					{
						id: "rvol",
						label: "RVOL",
						kind: "histogram",
						color: "var(--chart-run-1)",
						points: overlayBundle.relative_volume.map((pt) => ({
							time: isoToUnix(pt.trade_date),
							close: pt.relative_volume,
							volume: null,
						})),
					},
				],
			});
		}
		const mfRows = moneyflowQuery.data?.moneyflow?.rows ?? [];
		if (showSmartMoney && mfRows.length > 0) {
			const pts = mfRows
				.filter((row) => row.net_mf_amount != null)
				.map((row) => ({
					time: isoToUnix(row.trade_date),
					close: row.net_mf_amount as number,
					volume: null,
				}))
				.sort((a, b) => a.time - b.time);
			if (pts.length > 0) {
				panes.push({
					id: "smart-money",
					label: "主力资金净流（Smart Money）",
					series: [
						{
							id: "smart_money_net_flow",
							label: "主力净流",
							kind: "histogram",
							color: "var(--chart-run-3)",
							points: pts,
						},
					],
				});
			}
		}
		return panes;
	}, [mappedIntraday, moneyflowQuery.data, overlayBundle, showRvol, showSmartMoney]);

	const tradeReferenceLines = useMemo<readonly ReferenceLineSpec[]>(() => {
		const lines: ReferenceLineSpec[] = [...(mappedIntraday?.referenceLines ?? [])];
		if (Number.isFinite(fillPrice) && fillPrice > 0) {
			lines.push({
				id: `trade-fill-line-${trade.trade_id}`,
				price: fillPrice,
				label: `${sideLabel}成交 ${replayPrice(fillPrice)} ${priceUnit}`,
				color: "var(--action-primary-bg)",
				lineStyle: "solid",
			});
		}
		if (!isFill && exitDay && exitPrice !== null) {
			lines.push({
				id: `trade-exit-line-${trade.trade_id}`,
				price: exitPrice,
				label: `离场 ${replayPrice(exitPrice)} ${priceUnit}`,
				color: "var(--status-warn-fg)",
				lineStyle: "dashed",
			});
		}
		if (plannedStop != null && Number.isFinite(plannedStop) && plannedStop > 0) {
			lines.push({
				id: `trade-stop-line-${trade.trade_id}`,
				price: plannedStop,
				label: `止损 ${replayPrice(plannedStop)} ${priceUnit}`,
				color: "var(--status-danger-fg)",
				lineStyle: "dashed",
			});
		}
		return lines;
	}, [
		mappedIntraday?.referenceLines,
		fillPrice,
		trade.trade_id,
		sideLabel,
		priceUnit,
		isFill,
		exitDay,
		exitPrice,
		plannedStop,
	]);

	const tradePriceLabels = useMemo<readonly CollisionPriceLabelSpec[]>(() => {
		const labels: CollisionPriceLabelSpec[] = [...(mappedIntraday?.priceLabels ?? [])];
		labels.push({
			id: "trade-fill",
			label: `${sideLabel}成交（原始成交价 · 未复权）`,
			price: fillPrice,
			valueText: `${replayPrice(fillPrice)} ${priceUnit}`,
			color: "var(--action-primary-bg)",
			priority: INTRADAY_LABEL_PRIORITY.cost,
			solid: true,
		});
		if (!isFill && exitDay && exitPrice !== null) {
			labels.push({
				id: "trade-exit",
				label: "离场成交",
				price: exitPrice,
				valueText: `${replayPrice(exitPrice)} ${priceUnit}`,
				color: "var(--status-warn-fg)",
				priority: INTRADAY_LABEL_PRIORITY.cost,
				solid: true,
			});
		}
		if (plannedStop != null) {
			labels.push({
				id: "trade-stop",
				label: "止损",
				price: plannedStop,
				valueText: `${plannedStop.toFixed(2)} ${priceUnit}`,
				color: "var(--status-danger-fg)",
				priority: INTRADAY_LABEL_PRIORITY.stop,
			});
		}
		return labels;
	}, [mappedIntraday?.priceLabels, sideLabel, fillPrice, priceUnit, isFill, exitDay, exitPrice, plannedStop]);

	const tradeOffsetBracket = useMemo<OffsetBracketSpec | null>(() => {
		// The minute window can begin before the fill day or midway through a session.
		const entryBarOpen = overlayBundle?.bars.find((b) => b.trade_date === fillDay)?.open ?? null;
		const anchorPrice =
			referencePrice !== null && Number.isFinite(referencePrice) && referencePrice > 0
				? referencePrice
				: entryBarOpen !== null && Number.isFinite(entryBarOpen) && entryBarOpen > 0
					? entryBarOpen
					: null;
		if (
			anchorPrice === null ||
			!Number.isFinite(fillPrice) ||
			fillPrice <= 0 ||
			Math.abs(fillPrice - anchorPrice) <= 1e-6
		) {
			return null;
		}
		const diffPct = ((fillPrice - anchorPrice) / anchorPrice) * 100;
		const sign = diffPct > 0 ? "+" : diffPct < 0 ? "−" : "";
		return {
			planPrice: anchorPrice,
			measurePrice: fillPrice,
			label: `成交偏离 ${sign}${Math.abs(diffPct).toFixed(2)}%`,
			color: "var(--status-warn-fg)",
			planColor: "var(--brand-accent)",
			kind: "fill",
		};
	}, [overlayBundle?.bars, referencePrice, fillDay, fillPrice]);

	const replay = useBarReplay({
		bars: rawBars,
		overlays: mappedIntraday?.overlays ?? [],
		markers: rawMarkers,
		priceZones: rawPriceZones,
		subPanes: rawSubPanes,
		referenceLines: tradeReferenceLines,
		volumeProfile: intradayVolumeProfile,
	});
	const { stopReplay } = replay;
	useEffect(() => {
		if (period || trade.trade_id) {
			stopReplay();
		}
	}, [period, stopReplay, trade.trade_id]);

	const entryUnix = isoToUnix(fillDay);
	const exitUnix = exitDay ? isoToUnix(exitDay) : null;
	const replayRevealsExit =
		!replay.replayActive || (exitUnix !== null && replay.cutoffTime !== null && replay.cutoffTime >= exitUnix);
	const replayRunningExtremes = useMemo(() => {
		if (!replay.replayActive || replay.cutoffTime === null || replay.cutoffTime < entryUnix) return null;
		let minLow = Number.POSITIVE_INFINITY;
		let maxHigh = Number.NEGATIVE_INFINITY;
		for (const bar of replay.visibleBars) {
			if (bar.time < entryUnix) continue;
			const lo = bar.low ?? bar.close;
			const hi = bar.high ?? bar.close;
			if (lo !== null && lo < minLow) minLow = lo;
			if (hi !== null && hi > maxHigh) maxHigh = hi;
		}
		if (!Number.isFinite(minLow) || !Number.isFinite(maxHigh) || fillPrice <= 0) return null;
		return {
			maePct: (minLow - fillPrice) / fillPrice,
			mfePct: (maxHigh - fillPrice) / fillPrice,
		};
	}, [entryUnix, replay.cutoffTime, replay.replayActive, replay.visibleBars, fillPrice]);

	return (
		<section
			ref={drawerRef}
			tabIndex={-1}
			aria-label="K 线交易回放与逐根推演"
			data-testid="review-trade-replay-drawer"
			data-trade-id={trade.trade_id}
			className="space-y-3 rounded-(--radius-md) border border-(--brand-accent) bg-(--color-surface-1) p-3"
		>
			<div className="flex flex-wrap items-center justify-between gap-2 border-b border-(--color-border-subtle) pb-2">
				<div>
					<h3 className="text-sm font-semibold text-(--color-foreground)">
						K 线交易回放 · {trade.ticker} {trade.name}
						{executedAt ? (
							<span
								data-testid="review-replay-executed-at"
								className="ml-2 rounded-(--radius-2) bg-(--brand-accent-subtle) px-1.5 py-0.5 font-data text-xs text-(--brand-accent-stamp-fg)"
							>
								成交时刻 {executedAt}
							</span>
						) : null}
					</h3>
					<p
						data-testid="review-replay-header-metrics"
						className="mt-0.5 font-data text-xs text-(--color-foreground-secondary)"
					>
						{isFill ? (
							<>
								{sideLabel} {fillDay} {replayPrice(fillPrice)} {priceUnit} · {trade.quantity} 股 · {fillSourceLabel} ·
								原始成交价 · 未复权
							</>
						) : replay.replayActive && !replayRevealsExit ? (
							<>
								推演截止第 {replay.cutoffIndex + 1}/{replay.totalBars} 根 · 入场 {fillDay} {replayPrice(fillPrice)}{" "}
								{priceUnit}
								{replayRunningExtremes
									? ` · 截至当前 MAE ${fmtSignedPct(replayRunningExtremes.maePct)} · MFE ${fmtSignedPct(replayRunningExtremes.mfePct)}`
									: " · 尚未到达入场日"}
								{" · 未来离场与终态 R 已隐匿"}
							</>
						) : (
							<>
								{fillSourceLabel} · 入场 {fillDay} {replayPrice(fillPrice)} {priceUnit} · {trade.quantity} 股 ·{" "}
								{trade.is_closed
									? exitDay && exitPrice !== null
										? `离场 ${exitDay} ${replayPrice(exitPrice)} ${priceUnit}`
										: "离场日期或价格待核"
									: `持仓未平${trade.mtm_valuation_complete && trade.exit_price !== null ? `（${trade.mtm_quote_date ? `${trade.mtm_quote_date} ` : ""}估值参考 ${replayPrice(trade.exit_price)} ${priceUnit}）` : trade.mtm_reference_price != null ? `（缺当日价 · 参考 ${replayPrice(trade.mtm_reference_price)} ${priceUnit}${trade.mtm_reference_quote_date ? ` ${trade.mtm_reference_quote_date}` : ""}）` : "（估值待核）"}`}{" "}
								· 原始成交价 · 未复权 · MAE {trade.mae_rate !== null ? fmtSignedPct(trade.mae_rate) : "—"} · MFE{" "}
								{trade.mfe_rate !== null ? fmtSignedPct(trade.mfe_rate) : "—"}
								{trade.realized_r !== null ? ` · 实际 ${trade.realized_r.toFixed(2)}R` : ""}
								{trade.note ? ` · ${trade.note}` : " · 未记录理由"}
							</>
						)}
					</p>
				</div>
				<div className="flex flex-wrap items-center gap-2 text-xs">
					<fieldset
						aria-label="复盘回放周期"
						className="inline-flex overflow-hidden rounded-(--radius-3) border border-(--border-strong) p-0"
					>
						{INTRADAY_PERIOD_OPTIONS.map((opt) => (
							<button
								key={opt.value}
								type="button"
								aria-pressed={period === opt.value}
								data-testid={`review-replay-period-${opt.value}`}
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
					{intradaySelected ? (
						<>
							<label className="inline-flex items-center gap-1 text-(--color-foreground-secondary)">
								<input type="checkbox" checked={showVwap} onChange={(e) => setShowVwap(e.currentTarget.checked)} />
								VWAP
							</label>
							<label className="inline-flex items-center gap-1 text-(--color-foreground-secondary)">
								<input type="checkbox" checked={showVpoc} onChange={(e) => setShowVpoc(e.currentTarget.checked)} />
								VPOC
							</label>
						</>
					) : (
						<>
							<label className="inline-flex items-center gap-1 text-(--color-foreground-secondary)">
								<input type="checkbox" checked={showSwing} onChange={(e) => setShowSwing(e.currentTarget.checked)} />
								Swing H/L
							</label>
							<label className="inline-flex items-center gap-1 text-(--color-foreground-secondary)">
								<input type="checkbox" checked={showFvg} onChange={(e) => setShowFvg(e.currentTarget.checked)} />
								ICT FVG
							</label>
							<label className="inline-flex items-center gap-1 text-(--color-foreground-secondary)">
								<input type="checkbox" checked={showRvol} onChange={(e) => setShowRvol(e.currentTarget.checked)} />
								相对量 RVOL
							</label>
							<label className="inline-flex items-center gap-1 text-(--color-foreground-secondary)">
								<input
									type="checkbox"
									checked={showSmartMoney}
									onChange={(e) => setShowSmartMoney(e.currentTarget.checked)}
								/>
								主力资金流
							</label>
						</>
					)}
					<Button
						size="sm"
						variant={replay.replayActive ? "default" : "secondary"}
						onClick={replay.toggleReplay}
						data-testid="review-bar-replay-toggle"
					>
						{replay.replayActive ? `推演中 (${replay.cutoffIndex + 1}/${replay.totalBars}) · 退出` : "逐根推演 [ / ]"}
					</Button>
					{replay.replayActive && (
						<>
							<Button size="sm" variant="secondary" disabled={!replay.canStepBack} onClick={() => replay.step(-1)}>
								上根 [
							</Button>
							<Button size="sm" variant="secondary" disabled={!replay.canStepForward} onClick={() => replay.step(1)}>
								下根 ]
							</Button>
						</>
					)}
					<Button size="sm" variant="secondary" onClick={onClose}>
						关闭回放
					</Button>
				</div>
			</div>

			{intradayFallbackActive && (
				<div
					role="status"
					data-testid="review-replay-intraday-fallback"
					className="flex flex-wrap items-center justify-between gap-2 rounded-(--radius-3) border border-(--feedback-banner-warning-border) bg-(--status-warn-bg) px-3 py-1.5 text-xs text-(--status-warn-fg)"
				>
					<span>
						{rawDailyBars.length > 0
							? `分钟源暂不可用，已自动回退日线回放（保留所选周期 ${period}）`
							: "分钟源暂不可用，当前时点没有可回退的日线。"}
					</span>
					<Button type="button" size="xs" variant="outline" onClick={() => void intradayQuery.refetch()}>
						恢复分钟源
					</Button>
				</div>
			)}

			{intradaySelected && intradayQuery.isPending ? (
				<p role="status">正在读取分钟行情…</p>
			) : replay.visibleBars.length === 0 ? (
				<p className="py-6 text-center text-xs text-(--color-foreground-secondary)">该交易区间内暂无本地 K 线快照。</p>
			) : (
				<ChartCockpit
					chartId={`review-replay-${trade.trade_id}`}
					rangeId={`review-replay-${trade.trade_id}`}
					ariaLabel={`${trade.ticker} 交易 K 线回放`}
					series={[
						{
							id: "price",
							label: trade.ticker,
							kind: "candle",
							color: "var(--chart-series-up)",
							bars: replay.visibleBars,
						},
					]}
					overlays={replay.visibleOverlays}
					markers={replay.visibleMarkers}
					priceZones={replay.visiblePriceZones}
					subPanes={replay.visibleSubPanes}
					referenceLines={replay.visibleReferenceLines}
					volumeProfile={replay.visibleVolumeProfile}
					priceLabels={tradePriceLabels}
					offsetBracket={tradeOffsetBracket}
					timeVisible={usingIntraday}
					initialFocusTime={usingIntraday ? anchoredFillBarTime : null}
					showVolumePane
					height={340}
					identity={{
						dataSourceName: usingIntraday
							? `ReviewReplay ${trade.trade_id} (${period})`
							: `ReviewReplay ${trade.trade_id}`,
						asOfIso: exitDay ?? fillDay,
						period: usingIntraday ? period : "daily",
					}}
				/>
			)}
		</section>
	);
}
