import type {
	IPanePrimitive,
	IPanePrimitivePaneView,
	IPrimitivePaneRenderer,
	PaneAttachedParameter,
	Time,
} from "lightweight-charts";

/**
 * 曲线右端直接标注（Phase 2 / 12-03 对比规约）：
 * 以 pane primitive 在主图右侧直接绘制曲线名称与终值，自动垂直避碰，
 * 随缩放/平移重算坐标，并天然进入 PNG 截图导出。
 */

type DrawTarget = Parameters<IPrimitivePaneRenderer["draw"]>[0];
type MediaScope = Parameters<Parameters<DrawTarget["useMediaCoordinateSpace"]>[0]>[0];

export type RightEndLabelItem = {
	readonly id: string;
	readonly label: string;
	readonly valueText: string;
	readonly value: number;
	/** 已解析 CSS 颜色 */
	readonly color: string;
	/** 可选单序列坐标投影器（双轴图表每条序列使用自身 priceScale） */
	readonly priceToCoordinate?: (price: number) => number | null;
};

export type PositionedRightEndLabel = {
	readonly item: RightEndLabelItem;
	readonly rawY: number;
	readonly y: number;
};

export type RightEndLabelsOptions = {
	readonly items: readonly RightEndLabelItem[];
	readonly priceToCoordinate: (price: number) => number | null;
	readonly backgroundColor: string;
	readonly borderColor: string;
	readonly textColor: string;
};

const LABEL_HEIGHT = 18;
const EDGE_PADDING = 10;

/**
 * 垂直防重叠布局求解器（纯函数，便于单测）：
 * 先按 rawY 升序钳位，再前向推开最小间距，若底边溢出则整体上移并后向回推。
 */
export function resolveLabelPositions(
	entries: readonly { readonly item: RightEndLabelItem; readonly rawY: number }[],
	minGapPx: number,
	paneHeight: number,
): PositionedRightEndLabel[] {
	if (entries.length === 0 || paneHeight <= 0) return [];
	const minY = Math.min(EDGE_PADDING, paneHeight / 2);
	const maxY = Math.max(minY, paneHeight - EDGE_PADDING);
	const sorted = entries
		.map((entry, index) => ({ ...entry, index }))
		.sort((a, b) => (a.rawY === b.rawY ? a.index - b.index : a.rawY - b.rawY));

	const ys = sorted.map((entry) => Math.max(minY, Math.min(maxY, entry.rawY)));
	for (let i = 1; i < ys.length; i += 1) {
		const prev = ys[i - 1]!;
		if (ys[i]! - prev < minGapPx) {
			ys[i] = prev + minGapPx;
		}
	}
	const lastIdx = ys.length - 1;
	const overflow = ys[lastIdx]! - maxY;
	if (overflow > 0) {
		ys[lastIdx] = maxY;
		for (let i = lastIdx - 1; i >= 0; i -= 1) {
			const next = ys[i + 1]!;
			if (next - ys[i]! < minGapPx) {
				ys[i] = Math.max(minY, next - minGapPx);
			}
		}
	}

	return sorted.map((entry, idx) => ({
		item: entry.item,
		rawY: entry.rawY,
		y: ys[idx]!,
	}));
}

function truncateLabel(label: string, maxChars = 14): string {
	return label.length > maxChars ? `${label.slice(0, maxChars - 1)}…` : label;
}

export class RightEndLabels implements IPanePrimitive<Time> {
	private options: RightEndLabelsOptions;
	private requestUpdate: (() => void) | null = null;
	private positioned: Array<{ readonly item: RightEndLabelItem; readonly rawY: number }> = [];
	private readonly view: IPanePrimitivePaneView;

	constructor(options: RightEndLabelsOptions) {
		this.options = options;
		this.view = {
			zOrder: () => "top",
			renderer: () => (this.positioned.length > 0 ? this.renderer() : null),
		};
	}

	attached(param: PaneAttachedParameter<Time>): void {
		this.requestUpdate = param.requestUpdate;
	}

	detached(): void {
		this.requestUpdate = null;
	}

	updateOptions(options: RightEndLabelsOptions): void {
		this.options = options;
		this.requestUpdate?.();
	}

	updateAllViews(): void {
		const resolved: Array<{ readonly item: RightEndLabelItem; readonly rawY: number }> = [];
		for (const item of this.options.items) {
			if (!Number.isFinite(item.value)) continue;
			const project = item.priceToCoordinate ?? this.options.priceToCoordinate;
			const y = project(item.value);
			if (y !== null && Number.isFinite(y)) {
				resolved.push({ item, rawY: y });
			}
		}
		this.positioned = resolved;
	}

	paneViews(): readonly IPanePrimitivePaneView[] {
		return [this.view];
	}

	private renderer(): IPrimitivePaneRenderer {
		const entries = this.positioned;
		const { backgroundColor, borderColor, textColor } = this.options;
		return {
			draw: (target: DrawTarget) => {
				target.useMediaCoordinateSpace((scope: MediaScope) => {
					const ctx = scope.context;
					const { width, height } = scope.mediaSize;
					const layout = resolveLabelPositions(entries, LABEL_HEIGHT, height);
					if (layout.length === 0) return;

					ctx.save();
					ctx.font = '500 11px "JetBrains Mono", ui-monospace, monospace';
					ctx.textBaseline = "middle";

					for (const { item, y } of layout) {
						const text = `${truncateLabel(item.label)} ${item.valueText}`;
						const textWidth = ctx.measureText(text).width;
						const pillWidth = Math.min(width - 8, textWidth + 18);
						const x = Math.max(4, width - pillWidth - 4);
						const top = y - LABEL_HEIGHT / 2;

						ctx.fillStyle = backgroundColor;
						ctx.strokeStyle = borderColor;
						ctx.lineWidth = 1;
						ctx.beginPath();
						ctx.rect(x, top, pillWidth, LABEL_HEIGHT);
						ctx.fill();
						ctx.stroke();

						ctx.fillStyle = item.color;
						ctx.beginPath();
						ctx.arc(x + 6, y, 3, 0, Math.PI * 2);
						ctx.fill();

						ctx.fillStyle = textColor;
						ctx.fillText(text, x + 13, y);
					}
					ctx.restore();
				});
			},
		};
	}
}
