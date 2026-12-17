/**
 * Zero-dependency Bruls-Huizing-van Wijk squarified treemap layout engine.
 *
 * Deterministic O(N log N) tiling tuned for 5,000+ A-share equities at 60Hz (<5ms).
 */
export type TreemapCellStatus = "active" | "suspended" | "unclassified" | "missing_quote" | "flat_zero";

export interface TreemapNode {
	readonly id: string;
	readonly code: string;
	readonly name: string;
	readonly areaValue: number;
	readonly colorValue: number | null;
	readonly status: TreemapCellStatus;
	readonly subtitle?: string;
	readonly groupName?: string;
}

export interface TreemapRect {
	readonly x: number;
	readonly y: number;
	readonly width: number;
	readonly height: number;
}

export interface TreemapLayoutCell {
	readonly node: TreemapNode;
	readonly x: number;
	readonly y: number;
	readonly width: number;
	readonly height: number;
}

interface WeightedItem {
	readonly node: TreemapNode;
	readonly area: number;
}

function worstAspectRatio(sum: number, minArea: number, maxArea: number, sideLength: number): number {
	if (sum <= 0 || minArea <= 0 || sideLength <= 0) return Number.POSITIVE_INFINITY;
	const s2 = sideLength * sideLength;
	const sum2 = sum * sum;
	return Math.max((s2 * maxArea) / sum2, sum2 / (s2 * minArea));
}

function layoutRow(
	row: readonly WeightedItem[],
	rowSum: number,
	rect: TreemapRect,
	out: TreemapLayoutCell[],
): TreemapRect {
	if (rowSum <= 0 || rect.width <= 0 || rect.height <= 0) {
		return rect;
	}

	if (rect.width >= rect.height) {
		const rowWidth = rowSum / rect.height;
		let offsetY = rect.y;
		for (const item of row) {
			const cellHeight = item.area / rowWidth;
			out.push({
				node: item.node,
				x: rect.x,
				y: offsetY,
				width: rowWidth,
				height: cellHeight,
			});
			offsetY += cellHeight;
		}
		return {
			x: rect.x + rowWidth,
			y: rect.y,
			width: Math.max(0, rect.width - rowWidth),
			height: rect.height,
		};
	}

	const rowHeight = rowSum / rect.width;
	let offsetX = rect.x;
	for (const item of row) {
		const cellWidth = item.area / rowHeight;
		out.push({
			node: item.node,
			x: offsetX,
			y: rect.y,
			width: cellWidth,
			height: rowHeight,
		});
		offsetX += cellWidth;
	}
	return {
		x: rect.x,
		y: rect.y + rowHeight,
		width: rect.width,
		height: Math.max(0, rect.height - rowHeight),
	};
}

export function computeSquarifiedLayout(
	nodes: readonly TreemapNode[],
	bounds: TreemapRect,
): readonly TreemapLayoutCell[] {
	if (bounds.width <= 0 || bounds.height <= 0 || nodes.length === 0) {
		return [];
	}

	const positive: TreemapNode[] = [];
	let totalValue = 0;
	for (const node of nodes) {
		if (Number.isFinite(node.areaValue) && node.areaValue > 0) {
			positive.push(node);
			totalValue += node.areaValue;
		}
	}
	if (positive.length === 0 || totalValue <= 0) {
		return [];
	}

	positive.sort((left, right) => {
		const delta = right.areaValue - left.areaValue;
		if (delta !== 0) return delta;
		return left.id < right.id ? -1 : left.id > right.id ? 1 : 0;
	});

	const areaScale = (bounds.width * bounds.height) / totalValue;
	const weighted: WeightedItem[] = positive.map((node) => ({
		node,
		area: node.areaValue * areaScale,
	}));

	const cells: TreemapLayoutCell[] = [];
	let currentRect = bounds;
	let row: WeightedItem[] = [];
	let rowSum = 0;
	let rowMin = 0;
	let rowMax = 0;

	for (const item of weighted) {
		const shortSide = Math.min(currentRect.width, currentRect.height);
		if (shortSide <= 0) break;
		if (row.length === 0) {
			row.push(item);
			rowSum = item.area;
			rowMin = item.area;
			rowMax = item.area;
			continue;
		}
		const currentWorst = worstAspectRatio(rowSum, rowMin, rowMax, shortSide);
		const nextSum = rowSum + item.area;
		const nextWorst = worstAspectRatio(nextSum, item.area, rowMax, shortSide);
		if (nextWorst <= currentWorst) {
			row.push(item);
			rowSum = nextSum;
			rowMin = item.area;
		} else {
			currentRect = layoutRow(row, rowSum, currentRect, cells);
			row = [item];
			rowSum = item.area;
			rowMin = item.area;
			rowMax = item.area;
		}
	}

	if (row.length > 0) {
		layoutRow(row, rowSum, currentRect, cells);
	}

	return cells;
}
