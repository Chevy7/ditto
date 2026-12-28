import type {
	BarPeriod,
	CockpitBar,
	CockpitMarker,
	CockpitOverlay,
	CockpitPriceZone,
	CollisionPriceLabelSpec,
	IntradayBarPeriod,
	ReferenceLineSpec,
	VolumeProfileSpec,
} from "@/components/chart";
import type { IntradayBarsResponseModel, IntradayVolumeProfileResponse } from "../api/intraday";

export const INTRADAY_LABEL_PRIORITY = {
	stop: 0,
	plan: 1,
	cost: 1,
	drift: 2,
	prevClose: 3,
	vpoc: 3,
	note: 4,
} as const;

export function isIntradayBarPeriod(period: BarPeriod): period is IntradayBarPeriod {
	return period === "5m" || period === "15m" || period === "30m" || period === "60m" || period === "120m";
}

/** V15 5-tier chart period switcher: 周 | 日 | 60m | 15m | 5m. */
export const INTRADAY_PERIOD_OPTIONS: ReadonlyArray<{ readonly value: BarPeriod; readonly label: string }> = [
	{ value: "weekly", label: "周" },
	{ value: "daily", label: "日" },
	{ value: "60m", label: "60m" },
	{ value: "15m", label: "15m" },
	{ value: "5m", label: "5m" },
];

export interface IntradayMappingToggles {
	readonly showReferenceLines: boolean;
	readonly showVwap: boolean;
	readonly showStructure: boolean;
}

export interface MappedIntradayChartData {
	readonly bars: readonly CockpitBar[];
	readonly overlays: readonly CockpitOverlay[];
	readonly referenceLines: readonly ReferenceLineSpec[];
	readonly priceLabels: readonly CollisionPriceLabelSpec[];
	readonly priceZones: readonly CockpitPriceZone[];
	readonly markers: readonly CockpitMarker[];
}

function isoToUnixSeconds(iso: string | null | undefined): number | null {
	if (!iso) return null;
	const ms = Date.parse(iso);
	return Number.isFinite(ms) ? Math.floor(ms / 1000) : null;
}

export function mapIntradayBarsToCockpit(
	response: IntradayBarsResponseModel | null | undefined,
	toggles: IntradayMappingToggles,
	pricePrecision?: { readonly precision: number; readonly derivativePrecision?: number },
): MappedIntradayChartData {
	if (!response?.bars || response.bars.length === 0) {
		return { bars: [], overlays: [], referenceLines: [], priceLabels: [], priceZones: [], markers: [] };
	}
	const dp = pricePrecision?.precision ?? 2;
	const vwapDp = pricePrecision?.derivativePrecision ?? dp + 1;
	const formatVwap = (value: number) => value.toFixed(vwapDp);

	const bars: CockpitBar[] = [];
	for (const b of response.bars) {
		const time = isoToUnixSeconds(b.bar_end);
		if (time === null) continue;
		bars.push({
			time,
			open: b.open,
			high: b.high,
			low: b.low,
			close: b.close,
			volume: b.volume,
			amount: b.amount,
			isComplete: b.is_complete,
		});
	}
	bars.sort((a, b) => a.time - b.time);

	const overlays: CockpitOverlay[] = [];
	if (toggles.showVwap && response.vwap_bands && response.vwap_bands.length > 0) {
		const sortedBands = [...response.vwap_bands]
			.map((pt) => ({ time: isoToUnixSeconds(pt.bar_end), pt }))
			.filter(
				(entry): entry is { time: number; pt: NonNullable<typeof response.vwap_bands>[number] } => entry.time !== null,
			)
			.sort((a, b) => a.time - b.time);
		if (sortedBands.length > 0) {
			overlays.push(
				{
					id: "vwap",
					label: "VWAP",
					color: "var(--brand-accent)",
					lineWidth: 2,
					format: formatVwap,
					points: sortedBands.map(({ time, pt }) => ({ time, close: pt.vwap, volume: null })),
				},
				{
					id: "vwap-u1",
					isBand: true,
					label: "VWAP +1σ",
					color: "var(--chart-run-3)",
					lineWidth: 1,
					lineStyle: "dashed",
					format: formatVwap,
					points: sortedBands.map(({ time, pt }) => ({ time, close: pt.upper_1s, volume: null })),
				},
				{
					id: "vwap-l1",
					isBand: true,
					label: "VWAP -1σ",
					color: "var(--chart-run-3)",
					lineWidth: 1,
					lineStyle: "dashed",
					format: formatVwap,
					points: sortedBands.map(({ time, pt }) => ({ time, close: pt.lower_1s, volume: null })),
				},
				{
					id: "vwap-u2",
					isBand: true,
					label: "VWAP +2σ",
					color: "var(--chart-run-5)",
					lineWidth: 1,
					lineStyle: "dotted",
					format: formatVwap,
					points: sortedBands.map(({ time, pt }) => ({ time, close: pt.upper_2s, volume: null })),
				},
				{
					id: "vwap-l2",
					isBand: true,
					label: "VWAP -2σ",
					color: "var(--chart-run-5)",
					lineWidth: 1,
					lineStyle: "dotted",
					format: formatVwap,
					points: sortedBands.map(({ time, pt }) => ({ time, close: pt.lower_2s, volume: null })),
				},
			);
		}
	}

	const referenceLines: ReferenceLineSpec[] = [];
	const priceLabels: CollisionPriceLabelSpec[] = [];
	if (toggles.showReferenceLines && response.session_reference_levels && response.session_reference_levels.length > 0) {
		const latestRef = response.session_reference_levels.at(-1);
		if (latestRef) {
			if (latestRef.pdh != null) {
				referenceLines.push({
					id: "pdh",
					label: "PDH",
					price: latestRef.pdh,
					color: "var(--brand-accent)",
					lineStyle: "dashed",
				});
				priceLabels.push({
					id: "lbl-pdh",
					label: "PDH",
					price: latestRef.pdh,
					valueText: latestRef.pdh.toFixed(dp),
					color: "var(--brand-accent)",
					priority: INTRADAY_LABEL_PRIORITY.prevClose,
				});
			}
			if (latestRef.pdl != null) {
				referenceLines.push({
					id: "pdl",
					label: "PDL",
					price: latestRef.pdl,
					color: "var(--brand-accent)",
					lineStyle: "dashed",
				});
				priceLabels.push({
					id: "lbl-pdl",
					label: "PDL",
					price: latestRef.pdl,
					valueText: latestRef.pdl.toFixed(dp),
					color: "var(--brand-accent)",
					priority: INTRADAY_LABEL_PRIORITY.prevClose,
				});
			}
			if (latestRef.pdc != null) {
				referenceLines.push({
					id: "pdc",
					label: "昨收",
					price: latestRef.pdc,
					color: "var(--chart-axis-text)",
					lineStyle: "dotted",
				});
				priceLabels.push({
					id: "lbl-pdc",
					label: "昨收",
					price: latestRef.pdc,
					valueText: latestRef.pdc.toFixed(dp),
					color: "var(--chart-axis-text)",
					priority: INTRADAY_LABEL_PRIORITY.prevClose,
				});
			}
			const orb15Confirmed = isoToUnixSeconds(latestRef.orb15_confirmed_at) ?? undefined;
			if (latestRef.orb15_high != null) {
				referenceLines.push({
					id: "orb15-h",
					label: "ORB-15 H",
					price: latestRef.orb15_high,
					bandLowPrice: latestRef.orb15_low ?? undefined,
					bandFill: "var(--chart-risk-band)",
					color: "var(--status-warn-fg)",
					lineStyle: "dashed",
					confirmedTime: orb15Confirmed,
				});
			}
			if (latestRef.orb15_low != null) {
				referenceLines.push({
					id: "orb15-l",
					label: "ORB-15 L",
					price: latestRef.orb15_low,
					color: "var(--status-warn-fg)",
					lineStyle: "dashed",
					confirmedTime: orb15Confirmed,
				});
			}
			const orb30Confirmed = isoToUnixSeconds(latestRef.orb30_confirmed_at) ?? undefined;
			if (latestRef.orb30_high != null) {
				referenceLines.push({
					id: "orb30-h",
					label: "ORB-30 H",
					price: latestRef.orb30_high,
					color: "var(--chart-run-6)",
					lineStyle: "dotted",
					confirmedTime: orb30Confirmed,
				});
			}
			if (latestRef.orb30_low != null) {
				referenceLines.push({
					id: "orb30-l",
					label: "ORB-30 L",
					price: latestRef.orb30_low,
					color: "var(--chart-run-6)",
					lineStyle: "dotted",
					confirmedTime: orb30Confirmed,
				});
			}
		}
	}

	const priceZones: CockpitPriceZone[] = [];
	const markers: CockpitMarker[] = [];
	const lastBarTime = bars.at(-1)?.time ?? 0;
	if (toggles.showStructure && response.structure_events) {
		for (const fvg of response.structure_events.fvgs ?? []) {
			const from = isoToUnixSeconds(fvg.start_time);
			const confirmed = isoToUnixSeconds(fvg.confirmed_time);
			if (from === null || confirmed === null) continue;
			const to = isoToUnixSeconds(fvg.mitigated_at) ?? lastBarTime;
			priceZones.push({
				id: `intraday-fvg-${fvg.start_time}-${fvg.direction}`,
				from,
				to: Math.max(from, to),
				confirmedTime: confirmed,
				lowPrice: fvg.low_price,
				highPrice: fvg.high_price,
				color: fvg.direction === "bullish" ? "var(--market-up-fg)" : "var(--market-down-fg)",
				label: fvg.direction === "bullish" ? "FVG↑" : "FVG↓",
			});
		}
		for (const sweep of response.structure_events.sweeps ?? []) {
			const time = isoToUnixSeconds(sweep.event_time);
			const confirmed = isoToUnixSeconds(sweep.confirmed_time);
			if (time === null || confirmed === null) continue;
			markers.push({
				id: `sweep-${sweep.event_time}-${sweep.direction}`,
				time,
				confirmedTime: confirmed,
				kind: sweep.direction === "bullish" ? "swing_low" : "swing_high",
				label: sweep.direction === "bullish" ? "Sweep↑" : "Sweep↓",
			});
		}
		for (const wy of response.structure_events.wyckoff_events ?? []) {
			const time = isoToUnixSeconds(wy.bar_end);
			const confirmed = isoToUnixSeconds(wy.confirmed_time);
			if (time === null || confirmed === null) continue;
			markers.push({
				id: `wyckoff-${wy.bar_end}-${wy.kind}`,
				time,
				confirmedTime: confirmed,
				kind: "signal",
				label: wy.kind === "climax_expansion" ? `放量 ${wy.relative_volume.toFixed(1)}x` : "缩幅吸筹",
			});
		}
	}

	return { bars, overlays, referenceLines, priceLabels, priceZones, markers };
}

export function mapVolumeProfileToSpec(
	response: IntradayVolumeProfileResponse | null | undefined,
): VolumeProfileSpec | null {
	const profile = response?.profile;
	if (!profile?.bins || profile.bins.length === 0) return null;
	return {
		tradeDate: profile.trade_date,
		vpocPrice: profile.vpoc_price ?? null,
		vahPrice: profile.vah_price ?? null,
		valPrice: profile.val_price ?? null,
		bins: profile.bins.map((bin) => ({
			priceLow: bin.price_low,
			priceHigh: bin.price_high,
			totalVolume: bin.total_volume,
			buyVolumeEst: bin.buy_volume_est,
			sellVolumeEst: bin.sell_volume_est,
		})),
	};
}

/**
 * Anchors a fill's `tradeDate` + optional `executedAt` (`HH:MM:SS` CST) to the exact
 * containing/nearest intraday bar timestamp (`bar_end` Unix seconds).
 */
export function anchorFillMinuteBarTime(
	bars: readonly CockpitBar[],
	tradeDate: string,
	executedAt?: string | null,
): number | null {
	if (bars.length === 0) return null;
	const dayStart = Math.floor(Date.parse(`${tradeDate}T09:15:00+08:00`) / 1000);
	const dayEnd = Math.floor(Date.parse(`${tradeDate}T15:05:00+08:00`) / 1000);
	const dayBars = bars.filter((b) => b.time >= dayStart && b.time <= dayEnd);
	const candidates = dayBars.length > 0 ? dayBars : bars;

	if (!executedAt) {
		return candidates[0]?.time ?? null;
	}
	const targetUnix = Math.floor(Date.parse(`${tradeDate}T${executedAt}+08:00`) / 1000);
	if (!Number.isFinite(targetUnix)) return candidates[0]?.time ?? null;

	// First bar closing at or after `executedAt` contains that fill tick.
	const containing = candidates.find((b) => b.time >= targetUnix);
	if (containing) return containing.time;
	return candidates.at(-1)?.time ?? null;
}
