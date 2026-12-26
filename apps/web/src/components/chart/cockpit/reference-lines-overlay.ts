import type { IPrimitivePaneRenderer, IPrimitivePaneView, ISeriesPrimitive, Time } from "lightweight-charts";

type DrawTarget = Parameters<IPrimitivePaneRenderer["draw"]>[0];
type MediaScope = Parameters<Parameters<DrawTarget["useMediaCoordinateSpace"]>[0]>[0];

export function priceStrokeCenter(y: number): number {
	return Math.floor(y) + 0.5;
}

export type ReferenceLineStyle = "solid" | "dashed" | "dotted";

export interface ReferenceLineSpec {
	readonly id: string;
	readonly label: string;
	readonly price: number;
	/** Resolved CSS color string or CSS variable token (resolved by ChartCockpit before passing to primitive). */
	readonly color: string;
	readonly lineStyle?: ReferenceLineStyle | undefined;
	/** Optional lower bound price to shade a translucent risk/ORB band down to `bandLowPrice`. */
	readonly bandLowPrice?: number | undefined;
	/** Resolved band fill color (e.g. from `--chart-risk-band`). */
	readonly bandFill?: string | undefined;
	/** Causal confirmation timestamp (Unix seconds); hidden during Bar Replay when > cutoffTime. */
	readonly confirmedTime?: number | undefined;
}

interface PriceProjection {
	priceToCoordinate(price: number): number | null;
}

export interface ReferenceLinesOverlayOptions {
	/** Same stroke centres as the canvas. Runs on each LWC layout, including autoscale. */
	readonly onProject?: (centres: ReadonlyMap<string, number>) => void;
	readonly levels: readonly ReferenceLineSpec[];
}

interface ComputedLine {
	readonly y: number;
	readonly color: string;
	readonly lineStyle: ReferenceLineStyle;
}

interface ComputedBand {
	readonly top: number;
	readonly height: number;
	readonly fill: string;
}

/** Strict PIT filter for Bar Replay: strips levels whose `confirmedTime` is in the future. */
export function filterReferenceLinesByCutoff(
	levels: readonly ReferenceLineSpec[],
	cutoffTime: number | null,
): readonly ReferenceLineSpec[] {
	if (cutoffTime === null) return levels;
	return levels.filter((level) => level.confirmedTime === undefined || level.confirmedTime <= cutoffTime);
}

function dashPattern(style: ReferenceLineStyle): number[] {
	if (style === "dashed") return [5, 4];
	if (style === "dotted") return [2, 3];
	return [];
}

/**
 * LWC 5.x `ISeriesPrimitive` rendering session reference lines (`PDH/PDL/PDC`, `ORB-15/30`,
 * `VWAP`, `stop`, `planEntry`, `cost`) and optional translucent risk bands without distorting
 * series autoscale (`autoscaleInfo` returns `null`).
 */
export class ReferenceLinesOverlay implements ISeriesPrimitive<Time> {
	private options: ReferenceLinesOverlayOptions;
	private series: PriceProjection | null = null;
	private requestUpdate: (() => void) | null = null;
	private computedLines: ComputedLine[] = [];
	private computedBands: ComputedBand[] = [];
	private readonly bandView: IPrimitivePaneView;
	private readonly lineView: IPrimitivePaneView;

	constructor(options: ReferenceLinesOverlayOptions) {
		this.options = options;
		this.bandView = {
			zOrder: () => "bottom",
			renderer: () => (this.computedBands.length > 0 ? this.bandRenderer() : null),
		};
		this.lineView = {
			zOrder: () => "normal",
			renderer: () => (this.computedLines.length > 0 ? this.lineRenderer() : null),
		};
	}

	attached(param: { readonly series: PriceProjection; readonly requestUpdate: () => void }): void {
		this.series = param.series;
		this.requestUpdate = param.requestUpdate;
	}

	detached(): void {
		this.series = null;
		this.requestUpdate = null;
		this.computedLines = [];
		this.computedBands = [];
	}

	updateOptions(options: ReferenceLinesOverlayOptions): void {
		this.options = options;
		this.requestUpdate?.();
	}

	autoscaleInfo(): null {
		return null;
	}

	updateAllViews(): void {
		const series = this.series;
		if (!series) {
			this.computedLines = [];
			this.computedBands = [];
			return;
		}
		const lines: ComputedLine[] = [];
		const centres = this.options.onProject ? new Map<string, number>() : null;
		const bands: ComputedBand[] = [];
		for (const level of this.options.levels) {
			if (!Number.isFinite(level.price)) continue;
			const y = series.priceToCoordinate(level.price);
			if (y === null || !Number.isFinite(y)) continue;
			const center = priceStrokeCenter(y);
			centres?.set(level.id, center);
			lines.push({
				y: center,
				color: level.color,
				lineStyle: level.lineStyle ?? "dashed",
			});
			if (level.bandLowPrice !== undefined && Number.isFinite(level.bandLowPrice) && level.bandFill) {
				const yLow = series.priceToCoordinate(level.bandLowPrice);
				if (yLow !== null && Number.isFinite(yLow)) {
					const top = Math.min(y, yLow);
					const height = Math.abs(yLow - y);
					if (height > 0.5) {
						bands.push({ top, height, fill: level.bandFill });
					}
				}
			}
		}
		if (centres) this.options.onProject?.(centres);
		this.computedLines = lines;
		this.computedBands = bands;
	}

	paneViews(): readonly IPrimitivePaneView[] {
		return [this.bandView, this.lineView];
	}

	private bandRenderer(): IPrimitivePaneRenderer {
		const bands = this.computedBands;
		return {
			draw: (target: DrawTarget) => {
				target.useMediaCoordinateSpace((scope: MediaScope) => {
					const ctx = scope.context;
					const { width } = scope.mediaSize;
					ctx.save();
					for (const band of bands) {
						ctx.fillStyle = band.fill;
						ctx.fillRect(0, band.top, width, band.height);
					}
					ctx.restore();
				});
			},
		};
	}

	private lineRenderer(): IPrimitivePaneRenderer {
		const lines = this.computedLines;
		return {
			draw: (target: DrawTarget) => {
				target.useMediaCoordinateSpace((scope: MediaScope) => {
					const ctx = scope.context;
					const { width } = scope.mediaSize;
					ctx.save();
					ctx.lineWidth = 1;
					for (const line of lines) {
						ctx.strokeStyle = line.color;
						ctx.setLineDash(dashPattern(line.lineStyle));
						ctx.beginPath();
						ctx.moveTo(0, line.y);
						ctx.lineTo(width, line.y);
						ctx.stroke();
					}
					ctx.restore();
				});
			},
		};
	}
}
