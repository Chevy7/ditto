/**
 * Single authoritative vertical end-label anti-collision solver (`local-202` S2A / `local-206` B8).
 * Consolidates the 3 previously duplicated implementations:
 *  - `components/chart/cockpit/right-end-labels.ts` (`resolveLabelPositions`)
 *  - `components/chart/cockpit/collision-price-labels-overlay.ts` (`resolveCollisionPriceLabels`)
 *  - `components/data/macro-mini-chart/macro-mini-chart.tsx` (`spreadEndLabels`)
 *
 * Rules:
 *  1. Clamp every desired Y to `[minY, maxY]`.
 *  2. Sort ascending by desired Y (stable tie-break by optional `priority`, then original index).
 *  3. Forward pass pushes overlapping neighbors downward by at least `minGap`.
 *  4. Backward pass pulls overflowing tail upward from `maxY`, enforcing `minGap` upward.
 *  5. If the track `[minY, maxY]` is shorter than `(n - 1) * minGap`:
 *     - when `overflowMode === "even"`, distributes items evenly across `[minY, maxY]`
 *     - when `overflowMode === "clamp"`, clamps the top back to `minY` (preserving bottom anchor).
 */

export interface VerticalLabelItem {
	readonly desiredY: number;
	readonly priority?: number;
}

export interface VerticalLabelLayoutOptions {
	readonly minY: number;
	readonly maxY: number;
	readonly minGap: number;
	readonly overflowMode?: "even" | "clamp";
}

export function resolveVerticalLabelPositions(
	items: readonly VerticalLabelItem[],
	options: VerticalLabelLayoutOptions,
): number[] {
	const count = items.length;
	if (count === 0) return [];
	const minY = Math.min(options.minY, options.maxY);
	const maxY = Math.max(options.minY, options.maxY);
	const minGap = Math.max(0, options.minGap);
	const overflowMode = options.overflowMode ?? "clamp";

	const order = items
		.map((item, index) => ({
			desiredY: item.desiredY,
			priority: item.priority ?? 0,
			index,
		}))
		.sort((a, b) => {
			if (a.desiredY !== b.desiredY) return a.desiredY - b.desiredY;
			if (a.priority !== b.priority) return a.priority - b.priority;
			return a.index - b.index;
		});

	const ys = order.map((entry) => Math.min(maxY, Math.max(minY, entry.desiredY)));

	// Forward push
	for (let i = 1; i < count; i += 1) {
		const prev = ys[i - 1] ?? minY;
		const curr = ys[i] ?? minY;
		if (curr - prev < minGap) {
			ys[i] = prev + minGap;
		}
	}

	// Backward pull on bottom overflow
	const lastIdx = count - 1;
	if ((ys[lastIdx] ?? maxY) > maxY) {
		ys[lastIdx] = maxY;
		for (let i = lastIdx - 1; i >= 0; i -= 1) {
			const next = ys[i + 1] ?? maxY;
			const curr = ys[i] ?? minY;
			if (next - curr < minGap) {
				ys[i] = next - minGap;
			}
		}
	}

	// Handle track shorter than required span
	if ((ys[0] ?? minY) < minY) {
		if (overflowMode === "even") {
			const step = count > 1 ? (maxY - minY) / (count - 1) : 0;
			for (let i = 0; i < count; i += 1) {
				ys[i] = minY + i * step;
			}
		} else {
			for (let i = 0; i < count; i += 1) {
				if ((ys[i] ?? minY) < minY) {
					ys[i] = minY;
				}
			}
		}
	}

	const positioned = new Array<number>(count);
	for (let i = 0; i < count; i += 1) {
		const entry = order[i];
		if (entry) {
			positioned[entry.index] = ys[i] ?? minY;
		}
	}
	return positioned;
}
