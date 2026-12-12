import type {
	Coordinate,
	IChartApiBase,
	IPanePrimitive,
	IPanePrimitivePaneView,
	IPrimitivePaneRenderer,
	PaneAttachedParameter,
	Time,
} from "lightweight-charts";

/**
 * 价格区间矩形原语（如支撑/阻力带、箱体、目标价区间）：
 * 兼具时间起止（from→to）与价格上下界（lowPrice→highPrice），
 * 以 pane primitive 绘制，随缩放平移重算坐标并随 PNG 导出保留。
 */

type DrawTarget = Parameters<IPrimitivePaneRenderer["draw"]>[0];
type MediaScope = Parameters<Parameters<DrawTarget["useMediaCoordinateSpace"]>[0]>[0];

export type PriceZoneRect = {
	readonly from: number;
	readonly to: number;
	readonly lowPrice: number;
	readonly highPrice: number;
	readonly fill: string;
	readonly borderColor?: string;
	readonly label?: string;
	readonly labelColor?: string;
};

export type PriceZonesOptions = {
	readonly zones: readonly PriceZoneRect[];
	readonly priceToCoordinate: (price: number) => Coordinate | null;
};

type ComputedZone = {
	readonly x: number;
	readonly y: number;
	readonly width: number;
	readonly height: number;
	readonly fill: string;
	readonly borderColor?: string;
	readonly label?: string;
	readonly labelColor?: string;
};

export class PriceZones implements IPanePrimitive<Time> {
	private options: PriceZonesOptions;
	private chart: IChartApiBase<Time> | null = null;
	private requestUpdate: (() => void) | null = null;
	private rects: ComputedZone[] = [];
	private readonly view: IPanePrimitivePaneView;

	constructor(options: PriceZonesOptions) {
		this.options = options;
		this.view = {
			zOrder: () => "bottom",
			renderer: () => (this.rects.length > 0 ? this.renderer() : null),
		};
	}

	attached(param: PaneAttachedParameter<Time>): void {
		this.chart = param.chart;
		this.requestUpdate = param.requestUpdate;
	}

	detached(): void {
		this.chart = null;
		this.requestUpdate = null;
	}

	updateOptions(options: PriceZonesOptions): void {
		this.options = options;
		this.requestUpdate?.();
	}

	updateAllViews(): void {
		const timeScale = this.chart?.timeScale();
		if (!timeScale) {
			this.rects = [];
			return;
		}
		const computed: ComputedZone[] = [];
		for (const zone of this.options.zones) {
			const x1 = timeScale.timeToCoordinate(zone.from as Time);
			const x2 = timeScale.timeToCoordinate(zone.to as Time);
			const y1 = this.options.priceToCoordinate(zone.highPrice);
			const y2 = this.options.priceToCoordinate(zone.lowPrice);
			if (x1 === null || x2 === null || y1 === null || y2 === null) continue;
			const left = Math.min(x1, x2);
			const top = Math.min(y1, y2);
			computed.push({
				x: left,
				y: top,
				width: Math.max(1, Math.abs(x2 - x1)),
				height: Math.max(1, Math.abs(y2 - y1)),
				fill: zone.fill,
				...(zone.borderColor ? { borderColor: zone.borderColor } : {}),
				...(zone.label ? { label: zone.label } : {}),
				...(zone.labelColor ? { labelColor: zone.labelColor } : {}),
			});
		}
		this.rects = computed;
	}

	paneViews(): readonly IPanePrimitivePaneView[] {
		return [this.view];
	}

	private renderer(): IPrimitivePaneRenderer {
		const rects = this.rects;
		return {
			draw: (target: DrawTarget) => {
				target.useMediaCoordinateSpace((scope: MediaScope) => {
					const ctx = scope.context;
					ctx.save();
					for (const rect of rects) {
						ctx.fillStyle = rect.fill;
						ctx.fillRect(rect.x, rect.y, rect.width, rect.height);
						if (rect.borderColor) {
							ctx.strokeStyle = rect.borderColor;
							ctx.lineWidth = 1;
							ctx.strokeRect(rect.x, rect.y, rect.width, rect.height);
						}
						if (rect.label) {
							ctx.font = "10px sans-serif";
							ctx.fillStyle = rect.labelColor ?? rect.borderColor ?? rect.fill;
							ctx.fillText(rect.label, rect.x + 4, rect.y + 11);
						}
					}
					ctx.restore();
				});
			},
		};
	}
}
