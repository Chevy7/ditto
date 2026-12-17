import type {
	IPrimitivePaneRenderer,
	IPrimitivePaneView,
	ISeriesApi,
	ISeriesPrimitive,
	SeriesAttachedParameter,
	SeriesType,
	Time,
} from "lightweight-charts";

type DrawTarget = Parameters<IPrimitivePaneRenderer["draw"]>[0];
type MediaScope = Parameters<Parameters<DrawTarget["useMediaCoordinateSpace"]>[0]>[0];

export interface VolumeProfileBinSpec {
	readonly priceLow: number;
	readonly priceHigh: number;
	readonly totalVolume: number;
	readonly buyVolumeEst?: number | undefined;
	readonly sellVolumeEst?: number | undefined;
}

export interface VolumeProfileSpec {
	readonly bins: readonly VolumeProfileBinSpec[];
	readonly vpocPrice?: number | null | undefined;
	readonly vahPrice?: number | null | undefined;
	readonly valPrice?: number | null | undefined;
	readonly tradeDate?: string | undefined;
}

export interface VolumeProfileOverlayOptions {
	readonly profile: VolumeProfileSpec | null;
	/** Resolved color for regular volume profile bars (`--chart-vpoc-bar`). */
	readonly barColor: string;
	/** Resolved highlight color for the VPOC bin (`--chart-vpoc`). */
	readonly vpocColor: string;
	/** Resolved accent line color for VPOC horizontal line (`--brand-accent`). */
	readonly vpocLineColor: string;
	/** Resolved muted hairline color for VAH/VAL (`--chart-axis-text`). */
	readonly valueAreaLineColor: string;
	/** Optional right channel inset (px) keeping profile clear of collision price labels & offset bracket. */
	readonly rightInsetPx?: number | undefined;
	/** Optional buy-volume delta bar tint (Market up alpha) when buyVolumeEst/sellVolumeEst are populated. */
	readonly buyColor?: string | undefined;
	/** Optional sell-volume delta bar tint (Market down alpha) when buyVolumeEst/sellVolumeEst are populated. */
	readonly sellColor?: string | undefined;
}

export interface ComputedVolumeProfileBar {
	readonly x: number;
	readonly y: number;
	readonly width: number;
	readonly height: number;
	readonly isVpoc: boolean;
	/** Buy-side share in [0, 1] when buyVolumeEst & sellVolumeEst are provided; null otherwise. */
	readonly buyRatio: number | null;
}

export interface ComputedVolumeProfileGeometry {
	readonly maxBarWidth: number;
	readonly rightEdgeX: number;
	readonly rects: readonly ComputedVolumeProfileBar[];
	readonly vpocY: number | null;
	readonly vahY: number | null;
	readonly valY: number | null;
}

const VOLUME_PROFILE_WIDTH_RATIO = 0.14;

/**
 * Pure geometry solver for right-anchored 14%-width 32-bin Volume Profile (VPOC/VAH/VAL),
 * supporting a dedicated non-overlapping right channel (`rightInsetPx`) and Buy/Sell delta split.
 */
export function computeVolumeProfileBars(
	profile: VolumeProfileSpec | null,
	priceToCoordinate: (price: number) => number | null,
	paneWidth: number,
	rightInsetPx = 0,
): ComputedVolumeProfileGeometry {
	const safeInset = Math.max(0, Math.min(Math.round(rightInsetPx), Math.max(0, Math.round(paneWidth * 0.4))));
	const availableWidth = Math.max(0, paneWidth - safeInset);
	const maxBarWidth = Math.max(0, Math.round(availableWidth * VOLUME_PROFILE_WIDTH_RATIO));
	const rightEdgeX = paneWidth - safeInset;
	if (!profile || profile.bins.length === 0 || maxBarWidth <= 0) {
		return { maxBarWidth, rightEdgeX, rects: [], vpocY: null, vahY: null, valY: null };
	}

	let maxVolume = 0;
	let maxIdx = -1;
	for (let i = 0; i < profile.bins.length; i += 1) {
		const vol = profile.bins[i]!.totalVolume;
		if (vol > maxVolume) {
			maxVolume = vol;
			maxIdx = i;
		}
	}
	if (maxVolume <= 0) {
		return { maxBarWidth, rightEdgeX, rects: [], vpocY: null, vahY: null, valY: null };
	}

	let vpocBinIdx = maxIdx;
	if (profile.vpocPrice != null && Number.isFinite(profile.vpocPrice)) {
		let bestVol = -1;
		for (let i = 0; i < profile.bins.length; i += 1) {
			const b = profile.bins[i]!;
			if (profile.vpocPrice >= b.priceLow && profile.vpocPrice <= b.priceHigh && b.totalVolume > bestVol) {
				bestVol = b.totalVolume;
				vpocBinIdx = i;
			}
		}
	}

	const rects: ComputedVolumeProfileBar[] = [];
	for (let i = 0; i < profile.bins.length; i += 1) {
		const bin = profile.bins[i]!;
		const yHigh = priceToCoordinate(bin.priceHigh);
		const yLow = priceToCoordinate(bin.priceLow);
		if (yHigh === null || yLow === null || !Number.isFinite(yHigh) || !Number.isFinite(yLow)) continue;
		const top = Math.min(yHigh, yLow);
		const height = Math.max(1.5, Math.abs(yLow - yHigh) - 0.8);
		const barWidth = Math.max(1, Math.round((bin.totalVolume / maxVolume) * maxBarWidth));
		const isVpoc = i === vpocBinIdx;
		const buyVol = bin.buyVolumeEst;
		const sellVol = bin.sellVolumeEst;
		const hasDelta =
			buyVol != null &&
			sellVol != null &&
			Number.isFinite(buyVol) &&
			Number.isFinite(sellVol) &&
			buyVol >= 0 &&
			sellVol >= 0 &&
			buyVol + sellVol > 0;
		rects.push({
			x: rightEdgeX - barWidth,
			y: top,
			width: barWidth,
			height,
			isVpoc,
			buyRatio: hasDelta ? buyVol / (buyVol + sellVol) : null,
		});
	}

	const project = (price: number | null | undefined): number | null => {
		if (price == null || !Number.isFinite(price)) return null;
		const y = priceToCoordinate(price);
		return y !== null && Number.isFinite(y) ? y : null;
	};

	return {
		maxBarWidth,
		rightEdgeX,
		rects,
		vpocY: project(profile.vpocPrice),
		vahY: project(profile.vahPrice),
		valY: project(profile.valPrice),
	};
}

/**
 * LWC 5.x `ISeriesPrimitive` drawing the right-anchored 14% width 32-bin Volume Profile
 * (`VPOC / VAH / VAL`) directly on the series pane canvas so `chart.takeScreenshot()` PNG
 * exports capture it automatically.
 */
export class VolumeProfileOverlay implements ISeriesPrimitive<Time> {
	private options: VolumeProfileOverlayOptions;
	private series: ISeriesApi<SeriesType, Time> | null = null;
	private requestUpdate: (() => void) | null = null;
	private readonly view: IPrimitivePaneView;

	constructor(options: VolumeProfileOverlayOptions) {
		this.options = options;
		this.view = {
			zOrder: () => "bottom",
			renderer: () =>
				this.series && this.options.profile && this.options.profile.bins.length > 0 ? this.renderer() : null,
		};
	}

	attached(param: SeriesAttachedParameter<Time>): void {
		this.series = param.series;
		this.requestUpdate = param.requestUpdate;
	}

	detached(): void {
		this.series = null;
		this.requestUpdate = null;
	}

	updateOptions(options: VolumeProfileOverlayOptions): void {
		this.options = options;
		this.requestUpdate?.();
	}

	autoscaleInfo(): null {
		return null;
	}

	updateAllViews(): void {
		// Coordinates are resolved directly inside media coordinate space so pane width is exact.
	}

	paneViews(): readonly IPrimitivePaneView[] {
		return [this.view];
	}

	private renderer(): IPrimitivePaneRenderer {
		const series = this.series;
		const {
			profile,
			barColor,
			vpocColor,
			vpocLineColor,
			valueAreaLineColor,
			rightInsetPx = 0,
			buyColor,
			sellColor,
		} = this.options;
		return {
			draw: (target: DrawTarget) => {
				target.useMediaCoordinateSpace((scope: MediaScope) => {
					if (!series || !profile) return;
					const ctx = scope.context;
					const { width } = scope.mediaSize;
					const geom = computeVolumeProfileBars(profile, (p) => series.priceToCoordinate(p), width, rightInsetPx);
					if (geom.rects.length === 0) return;

					ctx.save();
					for (const rect of geom.rects) {
						if (!rect.isVpoc && rect.buyRatio !== null && buyColor && sellColor) {
							const buyWidth = Math.round(rect.width * rect.buyRatio);
							const sellWidth = Math.max(0, rect.width - buyWidth);
							if (sellWidth > 0) {
								ctx.fillStyle = sellColor;
								ctx.fillRect(rect.x, rect.y, sellWidth, rect.height);
							}
							if (buyWidth > 0) {
								ctx.fillStyle = buyColor;
								ctx.fillRect(rect.x + sellWidth, rect.y, buyWidth, rect.height);
							}
						} else {
							ctx.fillStyle = rect.isVpoc ? vpocColor : barColor;
							ctx.fillRect(rect.x, rect.y, rect.width, rect.height);
						}
					}
					if (geom.vpocY !== null) {
						ctx.strokeStyle = vpocLineColor;
						ctx.lineWidth = 1.2;
						ctx.setLineDash([4, 3]);
						ctx.beginPath();
						const y = Math.round(geom.vpocY) + 0.5;
						ctx.moveTo(0, y);
						ctx.lineTo(geom.rightEdgeX, y);
						ctx.stroke();
					}
					ctx.strokeStyle = valueAreaLineColor;
					ctx.lineWidth = 1;
					ctx.setLineDash([2, 4]);
					for (const vaY of [geom.vahY, geom.valY]) {
						if (vaY === null) continue;
						ctx.beginPath();
						const y = Math.round(vaY) + 0.5;
						ctx.moveTo(geom.rightEdgeX - geom.maxBarWidth, y);
						ctx.lineTo(geom.rightEdgeX, y);
						ctx.stroke();
					}
					ctx.restore();
				});
			},
		};
	}
}
