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
import { PRICE_LABEL_MARGIN_PX } from "./collision-price-labels-overlay";

type DrawTarget = Parameters<IPrimitivePaneRenderer["draw"]>[0];
type MediaScope = Parameters<Parameters<DrawTarget["useMediaCoordinateSpace"]>[0]>[0];

export interface OffsetBracketSpec {
	readonly planPrice: number;
	readonly measurePrice: number;
	readonly label: string;
	/** Resolved brass warning stroke color (`--status-warn-fg`). */
	readonly color: string;
	/** Resolved plan anchor circle color (`--brand-accent`). */
	readonly planColor: string;
	readonly kind?: "live" | "fill" | undefined;
}

export interface LiveInFlightBarSpec {
	readonly time: number;
	readonly open: number;
	readonly high: number;
	readonly low: number;
	readonly close: number;
	readonly isComplete: false;
}

export interface DecisionBracketLiveBarOverlayOptions {
	readonly bracket: OffsetBracketSpec | null;
	readonly liveBar: LiveInFlightBarSpec | null;
	/** Resolved chart background (`--chart-bg`) used to hollow out in-flight candle body. */
	readonly backgroundColor: string;
	/** Resolved market up color (`--chart-series-up`). */
	readonly upColor: string;
	/** Resolved market down color (`--chart-series-down`). */
	readonly downColor: string;
}

export interface BracketGeometry {
	readonly xRight: number;
	readonly xArm: number;
	readonly planY: number;
	readonly measureY: number;
	readonly midY: number;
	readonly deltaPx: number;
}

const MIN_BRACKET_DELTA_PX = 24;

/** Pure geometry solver for the right-margin brass offset connector bracket `[`. */
export function computeBracketGeometry(params: {
	readonly planY: number;
	readonly measureY: number;
	readonly paneWidth: number;
	readonly paneHeight: number;
	readonly minDeltaPx?: number | undefined;
}): BracketGeometry | null {
	const { planY, measureY, paneWidth, paneHeight, minDeltaPx = MIN_BRACKET_DELTA_PX } = params;
	if (!Number.isFinite(planY) || !Number.isFinite(measureY)) return null;
	if (planY < 0 || planY > paneHeight || measureY < 0 || measureY > paneHeight) return null;
	const deltaPx = Math.abs(measureY - planY);
	if (deltaPx < minDeltaPx) return null;
	const xRight = paneWidth - PRICE_LABEL_MARGIN_PX;
	if (xRight < 24) return null;
	const xArm = xRight - 8;
	return {
		xRight,
		xArm,
		planY,
		measureY,
		midY: (planY + measureY) / 2,
		deltaPx,
	};
}

/**
 * LWC 5.x `ISeriesPrimitive` rendering:
 * 1. Hollow in-flight live candle (`isComplete === false`) filled with `--chart-bg` and crisp 1.7px stroke.
 * 2. Brass offset connector bracket `[` linking `planPrice` (hollow `○` anchor) to `measurePrice`
 *    (`3×10px` live quote tick — never diamond, reserving diamonds for what-if sizing).
 */
export class DecisionBracketLiveBarOverlay implements ISeriesPrimitive<Time> {
	private options: DecisionBracketLiveBarOverlayOptions;
	private chart: IChartApiBase<Time> | null = null;
	private series: ISeriesApi<SeriesType, Time> | null = null;
	private requestUpdate: (() => void) | null = null;
	private readonly view: IPrimitivePaneView;

	constructor(options: DecisionBracketLiveBarOverlayOptions) {
		this.options = options;
		this.view = {
			zOrder: () => "top",
			renderer: () => (this.series && (this.options.bracket || this.options.liveBar) ? this.renderer() : null),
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

	updateOptions(options: DecisionBracketLiveBarOverlayOptions): void {
		this.options = options;
		this.requestUpdate?.();
	}

	autoscaleInfo(): null {
		return null;
	}

	updateAllViews(): void {
		// Coordinates projected live in draw pass for crisp pixel alignment.
	}

	paneViews(): readonly IPrimitivePaneView[] {
		return [this.view];
	}

	private renderer(): IPrimitivePaneRenderer {
		const chart = this.chart;
		const series = this.series;
		const { bracket, liveBar, backgroundColor, upColor, downColor } = this.options;
		return {
			draw: (target: DrawTarget) => {
				target.useMediaCoordinateSpace((scope: MediaScope) => {
					if (!chart || !series) return;
					const ctx = scope.context;
					const { width, height } = scope.mediaSize;
					ctx.save();

					// 1. Hollow live in-flight candle (`isComplete === false`)
					if (liveBar) {
						const x = chart.timeScale().timeToCoordinate(liveBar.time as Time);
						const yOpen = series.priceToCoordinate(liveBar.open);
						const yClose = series.priceToCoordinate(liveBar.close);
						const yHigh = series.priceToCoordinate(liveBar.high);
						const yLow = series.priceToCoordinate(liveBar.low);
						if (x !== null && yOpen !== null && yClose !== null && yHigh !== null && yLow !== null) {
							const strokeColor = liveBar.close >= liveBar.open ? upColor : downColor;
							const bodyTop = Math.min(yOpen, yClose);
							const bodyHeight = Math.max(3, Math.abs(yClose - yOpen));
							const timeScale = chart.timeScale() as {
								options?: () => { readonly barSpacing?: number };
							};
							const barSpacing = typeof timeScale.options === "function" ? timeScale.options().barSpacing : undefined;
							const bodyWidth =
								typeof barSpacing === "number" && Number.isFinite(barSpacing) && barSpacing > 0
									? Math.max(4, Math.min(18, Math.round(barSpacing * 0.72)))
									: 8;
							const left = Math.round(x - bodyWidth / 2);

							// Wick
							ctx.strokeStyle = strokeColor;
							ctx.lineWidth = 1.2;
							ctx.beginPath();
							ctx.moveTo(x, yHigh);
							ctx.lineTo(x, bodyTop);
							ctx.moveTo(x, bodyTop + bodyHeight);
							ctx.lineTo(x, yLow);
							ctx.stroke();

							// Hollow body
							ctx.fillStyle = backgroundColor;
							ctx.fillRect(left, bodyTop, bodyWidth, bodyHeight);
							ctx.strokeStyle = strokeColor;
							ctx.lineWidth = 1.7;
							ctx.strokeRect(left, bodyTop, bodyWidth, bodyHeight);
						}
					}

					// 2. Brass offset connector bracket `[`
					if (bracket) {
						const planY = series.priceToCoordinate(bracket.planPrice);
						const measureY = series.priceToCoordinate(bracket.measurePrice);
						if (planY !== null && measureY !== null) {
							const geom = computeBracketGeometry({
								planY,
								measureY,
								paneWidth: width,
								paneHeight: height,
							});
							if (geom) {
								ctx.strokeStyle = bracket.color;
								ctx.lineWidth = 1.4;
								ctx.setLineDash([]);
								ctx.beginPath();
								ctx.moveTo(geom.xArm, geom.planY);
								ctx.lineTo(geom.xRight, geom.planY);
								ctx.lineTo(geom.xRight, geom.measureY);
								ctx.lineTo(geom.xArm, geom.measureY);
								ctx.stroke();

								// Hollow circle ○ at planY
								ctx.fillStyle = backgroundColor;
								ctx.strokeStyle = bracket.planColor;
								ctx.lineWidth = 1.6;
								ctx.beginPath();
								ctx.arc(geom.xArm, geom.planY, 3.5, 0, Math.PI * 2);
								ctx.fill();
								ctx.stroke();

								// 3x10px live tick bar at measureY (never a diamond)
								ctx.fillStyle = bracket.color;
								ctx.fillRect(geom.xArm - 1.5, geom.measureY - 5, 3, 10);

								// Midpoint brass label pill (e.g. "偏离 +2.10%") drawn directly on canvas
								const labelText = bracket.label.trim();
								if (labelText.length > 0) {
									ctx.font = '600 12px "Geist Mono", ui-monospace, SFMono-Regular, Menlo, monospace';
									const textWidth = Math.ceil(ctx.measureText(labelText).width);
									const padX = 5;
									const pillHeight = 20;
									const pillWidth = textWidth + padX * 2;
									const pillX = Math.max(4, geom.xArm - 8 - pillWidth);
									const pillY = Math.max(4, Math.min(height - pillHeight - 4, geom.midY - pillHeight / 2));

									ctx.fillStyle = backgroundColor;
									ctx.fillRect(pillX, pillY, pillWidth, pillHeight);
									ctx.strokeStyle = bracket.color;
									ctx.lineWidth = 1;
									ctx.strokeRect(pillX + 0.5, pillY + 0.5, pillWidth - 1, pillHeight - 1);

									ctx.fillStyle = bracket.color;
									ctx.textAlign = "left";
									ctx.textBaseline = "middle";
									ctx.fillText(labelText, pillX + padX, pillY + pillHeight / 2);
								}
							}
						}
					}

					ctx.restore();
				});
			},
		};
	}
}
