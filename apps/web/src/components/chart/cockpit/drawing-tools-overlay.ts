import type {
	IChartApiBase,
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

export type ChartDrawingItem =
	| {
			readonly id: string;
			readonly kind: "horizontal";
			readonly price: number;
			readonly label?: string | undefined;
	  }
	| {
			readonly id: string;
			readonly kind: "trendline";
			readonly startTime: number;
			readonly startPrice: number;
			readonly endTime: number;
			readonly endPrice: number;
	  }
	| {
			readonly id: string;
			readonly kind: "ruler";
			readonly startTime: number;
			readonly startPrice: number;
			readonly endTime: number;
			readonly endPrice: number;
			readonly barsCount: number;
	  };

export interface DrawingToolsOverlayOptions {
	readonly drawings: readonly ChartDrawingItem[];
	readonly accentColor: string;
	readonly upColor: string;
	readonly downColor: string;
	readonly backgroundColor: string;
	readonly textColor: string;
	readonly fillUpColor: string;
	readonly fillDownColor: string;
}

export function formatRulerSummary(startPrice: number, endPrice: number, barsCount: number): string {
	const delta = endPrice - startPrice;
	const pct = startPrice !== 0 ? (delta / Math.abs(startPrice)) * 100 : 0;
	const sign = delta > 0 ? "+" : delta < 0 ? "−" : "";
	const absDelta = Math.abs(delta).toFixed(2);
	const absPct = Math.abs(pct).toFixed(2);
	return `${sign}${absDelta} (${sign}${absPct}%) · ${Math.abs(barsCount)}根`;
}

/**
 * LWC 5.x `ISeriesPrimitive` rendering interactive user annotations:
 * horizontal support/resistance lines, 2-point trendlines, and price-range rulers.
 */
export class DrawingToolsOverlay implements ISeriesPrimitive<Time> {
	private options: DrawingToolsOverlayOptions;
	private chart: IChartApiBase<Time> | null = null;
	private series: ISeriesApi<SeriesType, Time> | null = null;
	private requestUpdate: (() => void) | null = null;
	private readonly view: IPrimitivePaneView;

	constructor(options: DrawingToolsOverlayOptions) {
		this.options = options;
		this.view = {
			zOrder: () => "top",
			renderer: () => (this.chart && this.series && this.options.drawings.length > 0 ? this.renderer() : null),
		};
	}

	attached(param: SeriesAttachedParameter<Time>): void {
		this.chart = param.chart;
		this.series = param.series;
		this.requestUpdate = param.requestUpdate;
	}

	detached(): void {
		this.chart = null;
		this.series = null;
		this.requestUpdate = null;
	}

	updateOptions(options: DrawingToolsOverlayOptions): void {
		this.options = options;
		this.requestUpdate?.();
	}

	autoscaleInfo(): null {
		return null;
	}

	updateAllViews(): void {
		// Coordinates projected live in media coordinate space.
	}

	paneViews(): readonly IPrimitivePaneView[] {
		return [this.view];
	}

	private renderer(): IPrimitivePaneRenderer {
		const chart = this.chart;
		const series = this.series;
		const { drawings, accentColor, upColor, downColor, backgroundColor, textColor, fillUpColor, fillDownColor } =
			this.options;

		return {
			draw: (target: DrawTarget) => {
				target.useMediaCoordinateSpace((scope: MediaScope) => {
					if (!chart || !series) return;
					const ctx = scope.context;
					const { width, height } = scope.mediaSize;
					const timeScale = chart.timeScale();
					ctx.save();
					ctx.font = '500 12px "Geist Mono", ui-monospace, monospace';

					for (const item of drawings) {
						if (item.kind === "horizontal") {
							const y = series.priceToCoordinate(item.price);
							if (y === null || !Number.isFinite(y) || y < 0 || y > height) continue;
							const py = Math.round(y) + 0.5;
							ctx.strokeStyle = accentColor;
							ctx.lineWidth = 1.25;
							ctx.setLineDash([5, 3]);
							ctx.beginPath();
							ctx.moveTo(0, py);
							ctx.lineTo(width, py);
							ctx.stroke();
							ctx.setLineDash([]);

							const badge = item.label ? `${item.label} ${item.price.toFixed(2)}` : item.price.toFixed(2);
							const bw = Math.ceil(ctx.measureText(badge).width) + 12;
							const bh = 20;
							const bx = 8;
							const by = Math.max(4, Math.min(height - bh - 4, py - bh / 2));
							ctx.fillStyle = backgroundColor;
							ctx.fillRect(bx, by, bw, bh);
							ctx.strokeStyle = accentColor;
							ctx.lineWidth = 1;
							ctx.strokeRect(bx + 0.5, by + 0.5, bw - 1, bh - 1);
							ctx.fillStyle = textColor;
							ctx.textBaseline = "middle";
							ctx.textAlign = "left";
							ctx.fillText(badge, bx + 6, by + bh / 2);
							continue;
						}

						const x1 = timeScale.timeToCoordinate(item.startTime as Time);
						const x2 = timeScale.timeToCoordinate(item.endTime as Time);
						const y1 = series.priceToCoordinate(item.startPrice);
						const y2 = series.priceToCoordinate(item.endPrice);
						if (x1 === null || x2 === null || y1 === null || y2 === null) continue;

						if (item.kind === "trendline") {
							ctx.strokeStyle = accentColor;
							ctx.lineWidth = 1.6;
							ctx.setLineDash([]);
							ctx.beginPath();
							ctx.moveTo(x1, y1);
							ctx.lineTo(x2, y2);
							ctx.stroke();
							for (const [cx, cy] of [
								[x1, y1],
								[x2, y2],
							] as const) {
								ctx.fillStyle = backgroundColor;
								ctx.beginPath();
								ctx.arc(cx, cy, 3.5, 0, Math.PI * 2);
								ctx.fill();
								ctx.stroke();
							}
							continue;
						}

						// Price-range ruler
						const isUp = item.endPrice >= item.startPrice;
						const stroke = isUp ? upColor : downColor;
						const fill = isUp ? fillUpColor : fillDownColor;
						const left = Math.min(x1, x2);
						const top = Math.min(y1, y2);
						const rectW = Math.max(2, Math.abs(x2 - x1));
						const rectH = Math.max(2, Math.abs(y2 - y1));

						ctx.fillStyle = fill;
						ctx.fillRect(left, top, rectW, rectH);
						ctx.strokeStyle = stroke;
						ctx.lineWidth = 1.25;
						ctx.setLineDash([4, 2]);
						ctx.strokeRect(left + 0.5, top + 0.5, Math.max(1, rectW - 1), Math.max(1, rectH - 1));
						ctx.setLineDash([]);

						const summary = formatRulerSummary(item.startPrice, item.endPrice, item.barsCount);
						const tw = Math.ceil(ctx.measureText(summary).width) + 12;
						const th = 20;
						const tx = Math.max(4, Math.min(width - tw - 4, left + (rectW - tw) / 2));
						const ty = Math.max(4, Math.min(height - th - 4, top - th - 4 >= 4 ? top - th - 4 : top + rectH + 4));
						ctx.fillStyle = backgroundColor;
						ctx.fillRect(tx, ty, tw, th);
						ctx.strokeStyle = stroke;
						ctx.lineWidth = 1;
						ctx.strokeRect(tx + 0.5, ty + 0.5, tw - 1, th - 1);
						ctx.fillStyle = stroke;
						ctx.textBaseline = "middle";
						ctx.textAlign = "left";
						ctx.fillText(summary, tx + 6, ty + th / 2);
					}

					ctx.restore();
				});
			},
		};
	}
}
