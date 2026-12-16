import { useQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import {
	ChartCockpit,
	type CockpitBar,
	type CockpitMarker,
	type CockpitPriceZone,
	type CockpitSubPane,
} from "@/components/chart";
import { Button } from "@/components/ui/button";
import { useBarReplay } from "@/hooks/use-bar-replay";
import {
	fetchReplayMoneyflow,
	type TradeOverlayBundleResponse,
	type TradeReplayMetricsResponse,
} from "../api/review-cockpit";

function isoToUnix(iso: string): number {
	return Math.floor(Date.parse(`${iso}T00:00:00Z`) / 1000);
}

function fmtSignedPct(val: number): string {
	const sign = val > 0 ? "+" : val < 0 ? "−" : "";
	return `${sign}${(Math.abs(val) * 100).toFixed(2)}%`;
}

export interface TradeReplayDrawerProps {
	readonly trade: TradeReplayMetricsResponse;
	readonly overlayBundle: TradeOverlayBundleResponse | null;
	readonly onClose: () => void;
}

export function TradeReplayDrawer({ trade, overlayBundle, onClose }: TradeReplayDrawerProps) {
	const [showSwing, setShowSwing] = useState(false);
	const [showFvg, setShowFvg] = useState(false);
	const [showRvol, setShowRvol] = useState(false);
	const [showSmartMoney, setShowSmartMoney] = useState(false);

	const barDateStart = overlayBundle?.bars[0]?.trade_date ?? trade.entry_date;
	const barDateEnd = overlayBundle?.bars.at(-1)?.trade_date ?? trade.exit_date ?? trade.entry_date;
	const moneyflowQuery = useQuery({
		queryKey: ["portfolio-review-replay-moneyflow", trade.instrument_id, barDateStart, barDateEnd],
		queryFn: () =>
			fetchReplayMoneyflow({
				instrumentId: trade.instrument_id,
				startDate: barDateStart,
				endDate: barDateEnd,
			}),
		enabled: showSmartMoney && Boolean(trade.instrument_id),
	});

	const rawBars = useMemo<readonly CockpitBar[]>(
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

	const rawMarkers = useMemo<readonly CockpitMarker[]>(() => {
		const list: CockpitMarker[] = [];
		const entryTime = isoToUnix(trade.entry_date);
		if (trade.signal_id) {
			list.push({
				id: `sig-${trade.trade_id}`,
				time: entryTime,
				kind: "signal",
				direction: "buy",
				label: "模型信号日",
			});
		}
		list.push({
			id: `buy-${trade.trade_id}`,
			time: entryTime,
			kind: "buy",
			label: `买入 @${trade.entry_price.toFixed(2)}`,
		});
		if (trade.exit_date) {
			list.push({
				id: `sell-${trade.trade_id}`,
				time: isoToUnix(trade.exit_date),
				kind: "sell",
				label: `卖出 @${trade.exit_price.toFixed(2)}`,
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
	}, [overlayBundle, showSwing, trade]);

	const rawPriceZones = useMemo<readonly CockpitPriceZone[]>(() => {
		const zones: CockpitPriceZone[] = [];
		const entryTime = isoToUnix(trade.entry_date);
		const endTime = trade.exit_date ? isoToUnix(trade.exit_date) : (rawBars.at(-1)?.time ?? entryTime);
		if (trade.mae_price > 0 && trade.mfe_price > trade.mae_price) {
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
			const lastTime = rawBars.at(-1)?.time ?? endTime;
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
	}, [overlayBundle, rawBars, showFvg, trade]);

	const rawSubPanes = useMemo<readonly CockpitSubPane[]>(() => {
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
	}, [moneyflowQuery.data, overlayBundle, showRvol, showSmartMoney]);

	const replay = useBarReplay({
		bars: rawBars,
		markers: rawMarkers,
		priceZones: rawPriceZones,
		subPanes: rawSubPanes,
	});

	const entryUnix = isoToUnix(trade.entry_date);
	const exitUnix = trade.exit_date ? isoToUnix(trade.exit_date) : null;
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
		if (!Number.isFinite(minLow) || !Number.isFinite(maxHigh) || trade.entry_price <= 0) return null;
		return {
			maePct: (minLow - trade.entry_price) / trade.entry_price,
			mfePct: (maxHigh - trade.entry_price) / trade.entry_price,
		};
	}, [entryUnix, replay.cutoffTime, replay.replayActive, replay.visibleBars, trade.entry_price]);

	return (
		<section
			aria-label="K 线交易回放与逐根推演"
			data-testid="review-trade-replay-drawer"
			className="space-y-3 rounded-(--radius-md) border border-(--brand-accent) bg-(--color-surface-1) p-3"
		>
			<div className="flex flex-wrap items-center justify-between gap-2 border-b border-(--color-border-subtle) pb-2">
				<div>
					<h3 className="text-sm font-semibold text-(--color-foreground)">
						K 线交易回放 · {trade.ts_code} {trade.name}
					</h3>
					<p
						data-testid="review-replay-header-metrics"
						className="mt-0.5 font-data text-xs text-(--color-foreground-secondary)"
					>
						{replay.replayActive && !replayRevealsExit ? (
							<>
								推演截止第 {replay.cutoffIndex + 1}/{replay.totalBars} 根 · 入场 {trade.entry_date} @
								{trade.entry_price.toFixed(2)}
								{replayRunningExtremes
									? ` · 截至当前 MAE ${fmtSignedPct(replayRunningExtremes.maePct)} · MFE ${fmtSignedPct(replayRunningExtremes.mfePct)}`
									: " · 尚未到达入场日"}
								{" · 未来离场与终态 R 已隐匿"}
							</>
						) : (
							<>
								入场 {trade.entry_date} @{trade.entry_price.toFixed(2)} · 离场 {trade.exit_date ?? "持仓中"} @
								{trade.exit_price.toFixed(2)} · MAE {fmtSignedPct(trade.mae_pct)} · MFE {fmtSignedPct(trade.mfe_pct)}
								{trade.realized_r !== null ? ` · 实际 ${trade.realized_r.toFixed(2)}R` : ""}
							</>
						)}
					</p>
				</div>
				<div className="flex flex-wrap items-center gap-2 text-xs">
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

			{replay.visibleBars.length === 0 ? (
				<p className="py-6 text-center text-xs text-(--color-foreground-secondary)">
					该交易区间内暂无本地日 K 线快照。
				</p>
			) : (
				<ChartCockpit
					chartId={`review-replay-${trade.trade_id}`}
					rangeId={`review-replay-${trade.trade_id}`}
					ariaLabel={`${trade.ts_code} 交易 K 线回放`}
					series={[
						{
							id: "price",
							label: trade.ts_code,
							kind: "candle",
							color: "var(--chart-series-up)",
							bars: replay.visibleBars,
						},
					]}
					markers={replay.visibleMarkers}
					priceZones={replay.visiblePriceZones}
					subPanes={replay.visibleSubPanes}
					showVolumePane
					height={340}
					identity={{
						dataSourceName: `ReviewReplay ${trade.trade_id}`,
						asOfIso: trade.exit_date ?? trade.entry_date,
					}}
				/>
			)}
		</section>
	);
}
