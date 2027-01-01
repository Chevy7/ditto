import type {
	IPrimitivePaneRenderer,
	IPrimitivePaneView,
	ISeriesApi,
	ISeriesPrimitive,
	SeriesAttachedParameter,
	SeriesType,
	Time,
} from "lightweight-charts";
import { resolveVerticalLabelPositions } from "@/components/data/vis-primitives";
import { resolveCanvasUiColorFallback } from "@/lib/oklch";
import { priceStrokeCenter } from "./reference-lines-overlay";

type DrawTarget = Parameters<IPrimitivePaneRenderer["draw"]>[0];
type MediaScope = Parameters<Parameters<DrawTarget["useMediaCoordinateSpace"]>[0]>[0];

/** Reserve the merged plan/what-if label, its elbow and the gap before the price scale. */
export const PRICE_LABEL_MARGIN_PX = 180;

/** Strict V15 right price label priority hierarchy: stop > plan/cost > drift > prevClose/VPOC > note. */
export const PRICE_LABEL_PRIORITY = {
	stop: 0,
	plan: 1,
	cost: 1,
	drift: 2,
	prevClose: 3,
	vpoc: 3,
	note: 4,
} as const;

export type PriceLabelPriority = 0 | 1 | 2 | 3 | 4;

export interface CollisionPriceLabelSpec {
	readonly id: string;
	readonly label: string;
	readonly price: number;
	readonly valueText: string;
	/** Resolved CSS color string. */
	readonly color: string;
	readonly priority: PriceLabelPriority;
	/** Solid filled badge (e.g. executed fill fact). */
	readonly solid?: boolean | undefined;
}

export interface CollisionPriceLabelInput extends CollisionPriceLabelSpec {
	readonly rawY: number;
}

export interface ResolvedPriceLabel {
	readonly id: string;
	readonly label: string;
	readonly valueText: string;
	readonly color: string;
	readonly priority: PriceLabelPriority;
	readonly solid: boolean;
	readonly rawY: number;
	readonly top: number;
	readonly height: number;
	readonly centerY: number;
	readonly offscreen: "above" | "below" | null;
}

export interface CollisionPriceLabelsOverlayOptions {
	readonly labels: readonly CollisionPriceLabelSpec[];
	/** Zoom and linked ranges can consume the initial right margin. */
	readonly avoidCandles?: boolean;
	readonly bracketLabel?: string | undefined;
	/** Resolved chart background plate color (`--chart-bg`). */
	readonly backgroundColor: string;
	/** Resolved primary text color (`--text-primary`). */
	readonly textColor: string;
	/** Resolved text color on solid badges (`--action-primary-fg`). */
	readonly solidTextColor: string;
}

const LABEL_HEIGHT_PX = 22;
const LABEL_GAP_PX = 4;
const PANE_EDGE_PAD_PX = 6;

/**
 * Merge exact same-price / same-coordinate specs into a single combined badge
 * so two elbow leaders never fight at the same `rawY` (local-240 R03).
 */
export function mergeEqualPriceLabels(
	inputs: readonly CollisionPriceLabelInput[],
): readonly CollisionPriceLabelInput[] {
	if (inputs.length <= 1) return inputs;
	const groups: CollisionPriceLabelInput[][] = [];
	for (const item of inputs) {
		const match = groups.find((group) => {
			const rep = group[0];
			if (!rep) return false;
			return Math.abs(rep.rawY - item.rawY) <= 0.5 && rep.price === item.price && rep.valueText === item.valueText;
		});
		if (match) match.push(item);
		else groups.push([item]);
	}
	return groups.flatMap((group) => {
		const [first] = group;
		if (!first) return [];
		if (group.length === 1) return [first];
		const ordered = [...group].sort((a, b) => a.priority - b.priority);
		const primary = ordered[0] ?? first;
		const mergedLabels: string[] = [];
		for (const entry of ordered) {
			const text = entry.label.trim();
			if (text && !mergedLabels.includes(text)) mergedLabels.push(text);
		}
		return [
			{
				...primary,
				id: ordered.map((e) => e.id).join("+"),
				label: mergedLabels.join(" / "),
				solid: ordered.some((e) => e.solid),
			},
		];
	});
}

/**
 * Pure 2-pass priority + vertical collision solver (V15 `drawPriceLabels` contract):
 * 1. Merges exact same-price specs into one combined badge (single elbow pointer).
 * 2. Computes capacity = max labels fitting in `paneHeight` with `LABEL_HEIGHT_PX + gap`.
 * 3. Keeps highest-priority labels (lowest `priority` integer: stop=0 > plan/cost=1 > drift=2 > prevClose=3 > note=4).
 * 4. Sorts survivors by `rawY` ascending, forward-pushes collisions (`>= gap`), and backward-clamps to pane bottom.
 * 5. Flags out-of-frame entries (`above` / `below`) for `↑`/`↓` directional indicators.
 */
export function resolveCollisionPriceLabels(
	inputs: readonly CollisionPriceLabelInput[],
	paneHeight: number,
	minGapPx: number = LABEL_GAP_PX,
): readonly ResolvedPriceLabel[] {
	if (inputs.length === 0 || paneHeight <= PANE_EDGE_PAD_PX * 2) return [];
	const merged = mergeEqualPriceLabels(inputs);

	const usableHeight = paneHeight - PANE_EDGE_PAD_PX * 2;
	const maxCount = Math.max(1, Math.floor((usableHeight + minGapPx) / (LABEL_HEIGHT_PX + minGapPx)));

	// Drop lowest priority (largest priority number) first when pane is tight.
	const kept = [...merged]
		.map((item, idx) => ({ item, idx }))
		.sort((a, b) => (a.item.priority === b.item.priority ? a.idx - b.idx : a.item.priority - b.item.priority))
		.slice(0, maxCount)
		.map((entry) => entry.item);

	const minTop = PANE_EDGE_PAD_PX;
	const maxBottom = paneHeight - PANE_EDGE_PAD_PX;

	// Sort vertically by rawY ascending for clean non-crossing leader lines.
	const sorted = [...kept].sort((a, b) => (a.rawY === b.rawY ? a.priority - b.priority : a.rawY - b.rawY));

	const tops = resolveVerticalLabelPositions(
		sorted.map((entry) => ({
			desiredY: entry.rawY - LABEL_HEIGHT_PX / 2,
			priority: entry.priority,
		})),
		{
			minY: minTop,
			maxY: Math.max(minTop, maxBottom - LABEL_HEIGHT_PX),
			minGap: LABEL_HEIGHT_PX + minGapPx,
			overflowMode: "clamp",
		},
	);

	const maxTop = Math.max(minTop, maxBottom - LABEL_HEIGHT_PX);
	return sorted.map((entry, idx) => {
		const clampedDesiredTop = Math.max(minTop, Math.min(maxTop, entry.rawY - LABEL_HEIGHT_PX / 2));
		const top = tops[idx] ?? clampedDesiredTop;
		const offscreen: "above" | "below" | null = entry.rawY < 0 ? "above" : entry.rawY >= paneHeight ? "below" : null;
		return {
			id: entry.id,
			label: entry.label,
			valueText: entry.valueText,
			color: entry.color,
			priority: entry.priority,
			solid: Boolean(entry.solid),
			rawY: entry.rawY,
			top,
			height: LABEL_HEIGHT_PX,
			centerY: top + LABEL_HEIGHT_PX / 2,
			offscreen,
		};
	});
}

/**
 * LWC 5.x `ISeriesPrimitive` rendering collision-avoiding right-edge price labels
 * with priority dropping (`stop > plan/cost > drift > prevClose > note`) and automatic
 * 3-segment elbow leader connectors.
 */
export class CollisionPriceLabelsOverlay implements ISeriesPrimitive<Time> {
	private options: CollisionPriceLabelsOverlayOptions;
	private chart: SeriesAttachedParameter<Time>["chart"] | null = null;
	private series: ISeriesApi<SeriesType, Time> | null = null;
	private requestUpdate: (() => void) | null = null;
	private resolvedInputs: CollisionPriceLabelInput[] = [];
	private readonly view: IPrimitivePaneView;

	constructor(options: CollisionPriceLabelsOverlayOptions) {
		this.options = options;
		this.view = {
			zOrder: () => "top",
			renderer: () => (this.resolvedInputs.length > 0 ? this.renderer() : null),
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
		this.resolvedInputs = [];
	}

	updateOptions(options: CollisionPriceLabelsOverlayOptions): void {
		this.options = options;
		this.requestUpdate?.();
	}

	autoscaleInfo(): null {
		return null;
	}

	updateAllViews(): void {
		const series = this.series;
		if (!series) {
			this.resolvedInputs = [];
			return;
		}
		const inputs: CollisionPriceLabelInput[] = [];
		for (const label of this.options.labels) {
			if (!Number.isFinite(label.price)) continue;
			const y = series.priceToCoordinate(label.price);
			if (y !== null && Number.isFinite(y)) {
				inputs.push({ ...label, rawY: priceStrokeCenter(y) });
			}
		}
		this.resolvedInputs = inputs;
	}

	paneViews(): readonly IPrimitivePaneView[] {
		return [this.view];
	}

	// Only inspect the right edge of the visible range, including the space a badge
	// can move into. Process right to left so a dense band protects the newest wick first.
	private candleBounds(width: number) {
		const bounds: { left: number; right: number; top: number; bottom: number }[] = [];
		const series = this.series;
		if (!this.options.avoidCandles || !this.chart || !series) return bounds;
		const scale = this.chart.timeScale();
		const range = scale.getVisibleLogicalRange();
		if (!range) return bounds;
		const spacing = scale.options().barSpacing;
		const pad = spacing / 2 + 4;
		const start = Math.max(0, Math.floor(range.from), Math.floor(range.to - (3 * PRICE_LABEL_MARGIN_PX) / spacing));
		for (let index = Math.ceil(range.to); index >= start; index--) {
			const bar = series.dataByIndex(index);
			if (!bar || !("high" in bar)) continue;
			const x = scale.timeToCoordinate(bar.time);
			const high = series.priceToCoordinate(bar.high);
			const low = series.priceToCoordinate(bar.low);
			if (x === null || high === null || low === null || x - pad > width) continue;
			bounds.push({ left: x - pad, right: x + pad, top: Math.min(high, low) - 2, bottom: Math.max(high, low) + 2 });
		}
		return bounds;
	}

	private renderer(): IPrimitivePaneRenderer {
		const entries = this.resolvedInputs;
		const { backgroundColor, textColor, solidTextColor } = this.options;
		// Canvas 2D silently ignores unparsed CSS expressions like var(--text-primary)
		// and reuses the previous fillStyle (pill backgroundColor), making glyphs invisible.
		const isDark = typeof document !== "undefined" && document.documentElement.getAttribute("data-theme") === "carbon";
		const safeBg = /^var\(/iu.test(backgroundColor.trim())
			? (resolveCanvasUiColorFallback("var(--chart-bg)", isDark) ?? backgroundColor)
			: backgroundColor;
		const safeText = /^var\(/iu.test(textColor.trim())
			? (resolveCanvasUiColorFallback("var(--text-primary)", isDark) ?? textColor)
			: textColor;
		const safeSolidText = /^var\(/iu.test(solidTextColor.trim())
			? (resolveCanvasUiColorFallback("var(--action-primary-fg)", isDark) ?? solidTextColor)
			: solidTextColor;
		return {
			draw: (target: DrawTarget) => {
				target.useMediaCoordinateSpace((scope: MediaScope) => {
					const ctx = scope.context;
					const { width, height } = scope.mediaSize;
					const layout = resolveCollisionPriceLabels(entries, height);
					if (layout.length === 0) return;

					ctx.save();
					// Strict >= 12px floor typography
					ctx.font = '500 12px "Geist Mono", ui-monospace, monospace';
					ctx.textBaseline = "middle";
					ctx.textAlign = "left";

					const candles = this.candleBounds(width);
					const bracket = this.options.bracketLabel;
					const bracketLeft = bracket ? width - PRICE_LABEL_MARGIN_PX - 32 - ctx.measureText(bracket).width : width;
					for (const item of layout) {
						const prefix = item.offscreen === "above" ? "↑ " : item.offscreen === "below" ? "↓ " : "";
						const text = `${prefix}${item.label} ${item.valueText}`.trim();
						const textWidth = ctx.measureText(text).width;
						const pillWidth = Math.min(Math.max(48, textWidth + 14), Math.max(48, width - 24));
						let x = Math.max(18, width - pillWidth - 6);
						for (const candle of candles) {
							if (candle.right < x - 15) break;
							if (candle.left > x + pillWidth || candle.top > item.top + item.height || candle.bottom < item.top)
								continue;
							const next = Math.floor(Math.min(candle.left, bracketLeft) - pillWidth);
							if (next < PRICE_LABEL_MARGIN_PX) break; // Keep the left drag handles usable.
							x = next;
						}

						// 3-segment elbow leader polyline for in-frame labels
						if (item.offscreen === null) {
							ctx.strokeStyle = item.color;
							ctx.lineWidth = 1;
							ctx.setLineDash([]);
							ctx.beginPath();
							ctx.moveTo(x - 15, item.rawY);
							ctx.lineTo(x - 11, item.rawY);
							ctx.lineTo(x - 3, item.centerY);
							ctx.lineTo(x, item.centerY);
							ctx.stroke();
						}

						ctx.fillStyle = item.solid ? item.color : safeBg;
						ctx.fillRect(x, item.top, pillWidth, item.height);
						ctx.strokeStyle = item.color;
						ctx.lineWidth = 1;
						ctx.strokeRect(x + 0.5, item.top + 0.5, pillWidth - 1, item.height - 1);

						ctx.fillStyle = item.solid ? safeSolidText : safeText;
						ctx.fillText(text, x + 7, item.centerY);
					}
					ctx.restore();
				});
			},
		};
	}
}
