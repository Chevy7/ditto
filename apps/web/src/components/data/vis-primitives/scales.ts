import { bin, extent, max, min } from "d3-array";
import { scaleBand, scaleLinear } from "d3-scale";
import { area, line } from "d3-shape";

export interface LinearScaleRange {
	readonly domain: readonly [number, number];
	readonly range: readonly [number, number];
	readonly clamp?: boolean;
}

export function createLinearScale({ domain, range, clamp = false }: LinearScaleRange) {
	return scaleLinear().domain([domain[0], domain[1]]).range([range[0], range[1]]).clamp(clamp);
}

export function createBandScale(domain: readonly string[], range: readonly [number, number], padding = 0.2) {
	return scaleBand().domain(domain).range([range[0], range[1]]).padding(padding);
}

/**
 * Computes a clean numeric extent `[lo, hi]` with optional zero-axis anchor and symmetric padding.
 */
export function computeZeroAlignedExtent(
	values: readonly number[],
	options?: { readonly includeZero?: boolean; readonly symmetric?: boolean; readonly padRatio?: number },
): [number, number] {
	const finite = values.filter((v) => Number.isFinite(v));
	if (finite.length === 0) return [-1, 1];
	const [rawMin, rawMax] = extent(finite) as [number, number];
	let lo = rawMin;
	let hi = rawMax;
	if (options?.includeZero !== false) {
		lo = Math.min(0, lo);
		hi = Math.max(0, hi);
	}
	if (options?.symmetric) {
		const bound = Math.max(Math.abs(lo), Math.abs(hi), 1e-6);
		lo = -bound;
		hi = bound;
	}
	const span = hi - lo;
	if (span <= 1e-9) {
		const delta = Math.max(Math.abs(lo) * 0.1, 1);
		return [lo - delta, hi + delta];
	}
	const pad = span * (options?.padRatio ?? 0.08);
	return [options?.includeZero && lo === 0 ? 0 : lo - pad, options?.includeZero && hi === 0 ? 0 : hi + pad];
}

export interface HistogramBinDatum {
	readonly x0: number;
	readonly x1: number;
	readonly midpoint: number;
	readonly count: number;
}

export function computeHistogramBins(values: readonly number[], thresholds = 18): readonly HistogramBinDatum[] {
	const finite = values.filter((v) => Number.isFinite(v));
	if (finite.length === 0) return [];
	const lo = min(finite) ?? -0.05;
	const hi = max(finite) ?? 0.05;
	const domain: [number, number] = lo === hi ? [lo - 0.01, hi + 0.01] : [lo, hi];
	const generator = bin<number, number>().domain(domain).thresholds(thresholds);
	return generator(finite).map((bucket) => {
		const x0 = bucket.x0 ?? domain[0];
		const x1 = bucket.x1 ?? domain[1];
		return {
			x0,
			x1,
			midpoint: (x0 + x1) / 2,
			count: bucket.length,
		};
	});
}

export function buildLinePath<T>(
	data: readonly T[],
	x: (d: T, index: number) => number,
	y: (d: T, index: number) => number,
	defined?: (d: T, index: number) => boolean,
): string {
	const gen = line<T>().x(x).y(y);
	if (defined) gen.defined(defined);
	return gen(data) ?? "";
}

export function buildAreaPath<T>(
	data: readonly T[],
	x: (d: T, index: number) => number,
	y0: number | ((d: T, index: number) => number),
	y1: (d: T, index: number) => number,
): string {
	const gen = area<T>().x(x).y1(y1);
	if (typeof y0 === "number") {
		gen.y0(y0);
	} else {
		gen.y0(y0);
	}
	return gen(data) ?? "";
}
