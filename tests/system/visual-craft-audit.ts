export interface RgbaPixel {
	readonly r: number;
	readonly g: number;
	readonly b: number;
	readonly a: number;
}

export interface PriceTagContrastReport {
	readonly tagPixelsChecked: number;
	readonly contrastingPixels: number;
	readonly maxInteriorContrast: number;
	readonly passed: boolean;
	readonly reason: string;
}

export interface PillRegionAudit {
	readonly kind: "solid" | "outlined";
	readonly x: number;
	readonly y: number;
	readonly width: number;
	readonly height: number;
	readonly contrast: PriceTagContrastReport;
}

export interface PriceTagStripAuditReport {
	readonly pillsDetected: number;
	readonly pillsChecked: number;
	readonly worstContrast: number;
	readonly pills: readonly PillRegionAudit[];
	readonly passed: boolean;
	readonly reason: string;
}

export interface RectLike {
	readonly top: number;
	readonly left: number;
	readonly right: number;
	readonly bottom: number;
	readonly width: number;
	readonly height: number;
}

export interface ClipAncestorInput {
	readonly label: string;
	readonly rect: RectLike;
	readonly overflowY: string;
	readonly overflowX?: string;
}

export interface FixedOccluderInput {
	readonly label: string;
	readonly rect: RectLike;
}

export interface ViewportBoundsInput {
	readonly minTop?: number;
	readonly minLeft?: number;
	readonly maxRight?: number;
	readonly maxBottom: number;
}

export interface ClipChainAuditReport {
	readonly ok: boolean;
	readonly elementBottom: number;
	readonly effectiveMaxBottom: number;
	readonly culpritAncestor: string | null;
	readonly reason: string;
}

export interface StudyScopeHonestyInput {
	readonly totalMonths: number;
	readonly eligibleMonths: number;
	readonly monthlyCalibratedIcs: readonly (number | null)[];
	readonly scope: "all_target_regime" | "failed_only";
	readonly displayedNumerator: number;
	readonly displayedDenominator: number;
}

export interface StartingCashHonestyInput {
	readonly availableCash: number;
	readonly positionMarketValue: number;
	readonly totalEquity: number;
	readonly displayedStartingCash: number;
	readonly tolerance?: number;
}

export interface ExplicitPlanIdentityInput {
	readonly requestedPlanId: string | null;
	readonly activePlanIds: readonly string[];
	readonly focusedPlanId: string | null;
	readonly missingPlanAlertVisible: boolean;
}

export interface DomainAuditReport {
	readonly passed: boolean;
	readonly reason: string;
}

export interface InnerScrollPanelReport {
	readonly selector: string;
	readonly scrollHeight: number;
	readonly clientHeight: number;
	readonly ratio: number;
}

export interface TypographyStats {
	readonly smallCount: number;
	readonly totalCount: number;
	readonly ratio: number;
	readonly sampleSmall: readonly string[];
}

export interface SvgTextFontSizeViolation {
	readonly text: string;
	readonly fontSizePx: number;
	readonly scaleX: number;
	readonly scaleY: number;
	readonly effectivePx: number;
	readonly svgLabel: string;
}

export interface SvgFontSizeAuditReport {
	readonly checkedCount: number;
	readonly minEffectivePx: number | null;
	readonly violations: readonly SvgTextFontSizeViolation[];
	readonly passed: boolean;
	readonly reason: string;
}

export interface ValuationHonestyInput {
	readonly missingQuoteCount: number;
	readonly marketValueUsesCost: boolean;
	readonly displayedResidual: number;
	readonly showsReconciledBadge: boolean;
	readonly tolerance?: number;
}

export interface EtfTopNRowInput {
	readonly symbol: string;
	readonly isStale: boolean;
	readonly assetKind: string;
	readonly observedDate: string;
}

export interface EtfTopNRankingInput {
	readonly rows: readonly EtfTopNRowInput[];
	readonly expectedDate: string;
	readonly maxRows: number;
}

export interface HistogramTailBinFocusInput {
	readonly totalBins: number;
	readonly zeroCountBucketIndices: readonly number[];
	readonly reachableIndices: readonly number[];
	readonly focusableIndices: readonly number[];
}

export interface ReplayHighlightSyncInput {
	readonly activeCaseId: string | null;
	readonly highlightedTableRowIds: readonly string[];
	readonly replayTargetOccluded: boolean;
}

export interface PageCraftEvaluation {
	readonly h1Count: number;
	readonly titlePx: number;
	readonly skippedHeading: boolean;
	readonly headings: readonly number[];
	readonly overflowPx: number;
	readonly nativeDateInputs: number;
	readonly nativeCheckboxes: number;
	readonly nestedRoundedCards: number;
	readonly minFigureFontPx: number | null;
	readonly jargonHits: readonly string[];
	readonly rawEnumHits: readonly string[];
	readonly rawUtcHits: readonly string[];
	readonly scrollPanels: readonly InnerScrollPanelReport[];
	readonly maxPrimaryPanelRatio: number;
	readonly typography: TypographyStats;
	readonly svgTextFont: SvgFontSizeAuditReport;
}

type RgbTuple = readonly [number, number, number];

function channelToLinear(channel: number): number {
	const s = Math.max(0, Math.min(255, channel)) / 255;
	return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
}

export function relativeLuminance(rgb: RgbTuple): number {
	return 0.2126 * channelToLinear(rgb[0]) + 0.7152 * channelToLinear(rgb[1]) + 0.0722 * channelToLinear(rgb[2]);
}

export function computeWcagContrastRatio(fg: RgbTuple, bg: RgbTuple): number {
	const l1 = relativeLuminance(fg);
	const l2 = relativeLuminance(bg);
	return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
}

function blendOverBg(r: number, g: number, b: number, a: number, bg: RgbTuple): [number, number, number] {
	if (a >= 255) return [r, g, b];
	const alpha = a / 255;
	return [
		Math.round(r * alpha + bg[0] * (1 - alpha)),
		Math.round(g * alpha + bg[1] * (1 - alpha)),
		Math.round(b * alpha + bg[2] * (1 - alpha)),
	];
}

function dominantBucketMeanRgb(pixels: readonly RgbTuple[]): [number, number, number] {
	const buckets = new Map<string, { count: number; rSum: number; gSum: number; bSum: number }>();
	for (const px of pixels) {
		const key = `${px[0] >> 3},${px[1] >> 3},${px[2] >> 3}`;
		const existing = buckets.get(key);
		if (existing) {
			existing.count += 1;
			existing.rSum += px[0];
			existing.gSum += px[1];
			existing.bSum += px[2];
		} else {
			buckets.set(key, { count: 1, rSum: px[0], gSum: px[1], bSum: px[2] });
		}
	}
	let best = { count: -1, rSum: 0, gSum: 0, bSum: 0 };
	for (const bucket of buckets.values()) {
		if (bucket.count > best.count) best = bucket;
	}
	if (best.count <= 0) return [0, 0, 0];
	return [Math.round(best.rSum / best.count), Math.round(best.gSum / best.count), Math.round(best.bSum / best.count)];
}

function maxChannelDiff(a: RgbTuple, b: RgbTuple): number {
	return Math.max(Math.abs(a[0] - b[0]), Math.abs(a[1] - b[1]), Math.abs(a[2] - b[2]));
}

/**
 * Inspect interior pixels of a single rendered Canvas price-tag pill region.
 * Alpha-blends semi-transparent pixels over `compositedOverBg`, computes the dominant
 * fill color as a quantized bucket mean, and requires at least `minContrastPixels`
 * glyph pixels meeting WCAG >= `threshold` against that fill.
 */
export function analyzePriceTagImageContrast(
	rgba: Uint8ClampedArray | readonly number[],
	width: number,
	height: number,
	options?: {
		readonly insetPx?: number;
		readonly minTagPixels?: number;
		readonly minContrastPixels?: number;
		readonly threshold?: number;
		readonly compositedOverBg?: RgbTuple;
	},
): PriceTagContrastReport {
	const inset = options?.insetPx ?? 3;
	const minTagPixels = options?.minTagPixels ?? 40;
	const minContrastPixels = options?.minContrastPixels ?? 8;
	const threshold = options?.threshold ?? 4.5;
	const bg = options?.compositedOverBg ?? ([255, 255, 255] as const);

	if (width <= inset * 2 || height <= inset * 2 || rgba.length < width * height * 4) {
		return {
			tagPixelsChecked: 0,
			contrastingPixels: 0,
			maxInteriorContrast: 0,
			passed: false,
			reason: "invalid or empty price-tag bitmap region",
		};
	}

	const interiorPixels: Array<[number, number, number]> = [];
	for (let y = inset; y < height - inset; y += 1) {
		for (let x = inset; x < width - inset; x += 1) {
			const idx = (y * width + x) * 4;
			const a = rgba[idx + 3] ?? 0;
			if (a < 32) continue;
			const rgb = blendOverBg(rgba[idx] ?? 0, rgba[idx + 1] ?? 0, rgba[idx + 2] ?? 0, a, bg);
			interiorPixels.push(rgb);
		}
	}

	if (interiorPixels.length < minTagPixels) {
		return {
			tagPixelsChecked: interiorPixels.length,
			contrastingPixels: 0,
			maxInteriorContrast: 0,
			passed: false,
			reason: `insufficient interior pixels (${interiorPixels.length} < ${minTagPixels})`,
		};
	}

	const dominantRgb = dominantBucketMeanRgb(interiorPixels);
	let maxContrast = 1;
	let contrastingPixels = 0;
	for (const px of interiorPixels) {
		const ratio = computeWcagContrastRatio(px, dominantRgb);
		if (ratio > maxContrast) maxContrast = ratio;
		if (ratio >= threshold) contrastingPixels += 1;
	}

	const passed = contrastingPixels >= minContrastPixels && maxContrast >= threshold;
	return {
		tagPixelsChecked: interiorPixels.length,
		contrastingPixels,
		maxInteriorContrast: Number(maxContrast.toFixed(2)),
		passed,
		reason: passed
			? `interior glyph contrast ${maxContrast.toFixed(2)}:1 >= ${threshold}:1 (${contrastingPixels} glyph px)`
			: `same-color or low-contrast price-tag interior (${maxContrast.toFixed(2)}:1 < ${threshold}:1, glyphPx=${contrastingPixels}/${minContrastPixels})`,
	};
}

function cropRgba(
	rgba: Uint8ClampedArray | readonly number[],
	srcWidth: number,
	x0: number,
	y0: number,
	cropW: number,
	cropH: number,
): Uint8ClampedArray {
	const out = new Uint8ClampedArray(cropW * cropH * 4);
	for (let row = 0; row < cropH; row += 1) {
		const srcOffset = ((y0 + row) * srcWidth + x0) * 4;
		const dstOffset = row * cropW * 4;
		for (let i = 0; i < cropW * 4; i += 1) {
			out[dstOffset + i] = rgba[srcOffset + i] ?? 0;
		}
	}
	return out;
}

/**
 * Segment individual price-tag pills (both solid-fill and 1px-outlined pills) from a
 * native-resolution right price-scale or right-margin overlay strip and verify EVERY
 * detected pill interior independently so unrelated axis ticks or borders cannot fake pass.
 */
export function auditPriceTagStripPills(
	rgba: Uint8ClampedArray | readonly number[],
	width: number,
	height: number,
	options?: {
		readonly dpr?: number;
		readonly threshold?: number;
		readonly minContrastPixels?: number;
		readonly compositedOverBg?: RgbTuple;
	},
): PriceTagStripAuditReport {
	const dpr = Math.max(1, options?.dpr ?? 1);
	const threshold = options?.threshold ?? 4.5;
	const minContrastPixels = options?.minContrastPixels ?? 8;
	const bgFallback = options?.compositedOverBg ?? ([255, 255, 255] as const);

	if (width < 32 || height < 12 || rgba.length < width * height * 4) {
		return {
			pillsDetected: 0,
			pillsChecked: 0,
			worstContrast: 0,
			pills: [],
			passed: false,
			reason: "invalid or empty price-tag strip",
		};
	}

	const getPx = (x: number, y: number): [number, number, number] => {
		const idx = (y * width + x) * 4;
		return blendOverBg(rgba[idx] ?? 0, rgba[idx + 1] ?? 0, rgba[idx + 2] ?? 0, rgba[idx + 3] ?? 255, bgFallback);
	};

	// Sample grid to determine dominant strip background color (bucket mean)
	const bgSamples: Array<[number, number, number]> = [];
	const stepY = Math.max(1, Math.floor(height / 120));
	const stepX = Math.max(1, Math.floor(width / 80));
	for (let y = 0; y < height; y += stepY) {
		for (let x = 0; x < width; x += stepX) {
			bgSamples.push(getPx(x, y));
		}
	}
	const stripBg = dominantBucketMeanRgb(bgSamples);

	const inset = Math.max(3, Math.ceil(dpr * 2.5));
	const minBandH = Math.round(10 * dpr);
	const maxBandH = Math.round(64 * dpr);
	const minSpanW = Math.round(30 * dpr);
	const minOutlinedH = Math.round(14 * dpr);
	const maxOutlinedH = Math.round(56 * dpr);

	const candidates: Array<{ kind: "solid" | "outlined"; x: number; y: number; w: number; h: number }> = [];
	const overlapsExisting = (x: number, y: number, w: number, h: number): boolean =>
		candidates.some((c) => {
			const ix = Math.max(0, Math.min(c.x + c.w, x + w) - Math.max(c.x, x));
			const iy = Math.max(0, Math.min(c.y + c.h, y + h) - Math.max(c.y, y));
			return ix > 0 && iy > 0 && (ix * iy) / Math.min(c.w * c.h, w * h) >= 0.4;
		});

	// (a) Detect solid-filled pill bands differing from stripBg
	const solidRunsByRow: Array<{ x0: number; x1: number } | null> = new Array(height).fill(null);
	for (let y = 0; y < height; y += 1) {
		let bestStart = -1;
		let bestEnd = -1;
		let runStart = -1;
		let runNonBg = 0;
		for (let x = 0; x < width; x += 1) {
			const diff = maxChannelDiff(getPx(x, y), stripBg);
			if (diff >= 24) {
				if (runStart === -1) {
					runStart = x;
					runNonBg = 0;
				}
				runNonBg += 1;
			} else if (runStart !== -1) {
				if (runNonBg >= minSpanW && x - runStart > bestEnd - bestStart) {
					bestStart = runStart;
					bestEnd = x - 1;
				}
				runStart = -1;
			}
		}
		if (runStart !== -1 && runNonBg >= minSpanW && width - 1 - runStart > bestEnd - bestStart) {
			bestStart = runStart;
			bestEnd = width - 1;
		}
		if (bestStart !== -1) {
			// Verify >= 55% of span differs from stripBg (rejects sparse horizontal grid/text rows)
			let diffCount = 0;
			for (let x = bestStart; x <= bestEnd; x += 1) {
				if (maxChannelDiff(getPx(x, y), stripBg) >= 24) diffCount += 1;
			}
			if (diffCount / (bestEnd - bestStart + 1) >= 0.55) {
				solidRunsByRow[y] = { x0: bestStart, x1: bestEnd };
			}
		}
	}

	let row = 0;
	while (row < height) {
		const startRun = solidRunsByRow[row];
		if (!startRun) {
			row += 1;
			continue;
		}
		let endRow = row;
		let minX = startRun.x0;
		let maxX = startRun.x1;
		while (endRow + 1 < height) {
			// Glyphs can have the same colour as the plot. Test the intact band
			// across the preceding span before splitting it into fragments.
			const ny = endRow + 1;
			if (maxChannelDiff(getPx(minX, ny), stripBg) >= 24 && maxChannelDiff(getPx(maxX, ny), stripBg) >= 24) {
				let filled = 0;
				for (let x = minX; x <= maxX; x++) if (maxChannelDiff(getPx(x, ny), stripBg) >= 24) filled++;
				if (filled / (maxX - minX + 1) >= 0.55) {
					endRow = ny;
					continue;
				}
			}
			const next = solidRunsByRow[ny];
			if (!next) break;
			const overlap = Math.min(maxX, next.x1) - Math.max(minX, next.x0) + 1;
			if (overlap < minSpanW * 0.6) break;
			minX = Math.max(minX, next.x0);
			maxX = Math.min(maxX, next.x1);
			endRow += 1;
		}
		const bandH = endRow - row + 1;
		const spanW = maxX - minX + 1;
		if (bandH >= minBandH && bandH <= maxBandH && spanW >= minSpanW) {
			// Check whether the interior is genuinely filled (solid) vs just a pair of borders
			let innerDiffCount = 0;
			let innerTotal = 0;
			for (let y = row + inset; y <= endRow - inset; y += 1) {
				for (let x = minX + inset; x <= maxX - inset; x += 1) {
					innerTotal += 1;
					if (maxChannelDiff(getPx(x, y), stripBg) >= 24) innerDiffCount += 1;
				}
			}
			const isSolidFill = innerTotal > 0 && innerDiffCount / innerTotal >= 0.5;
			if (isSolidFill && !overlapsExisting(minX, row, spanW, bandH)) {
				candidates.push({ kind: "solid", x: minX, y: row, w: spanW, h: bandH });
			}
		}
		row = endRow + 1;
	}

	// (b) Detect 1px-outlined background-filled pills (matching top/bottom border runs + left/right borders)
	const borderRows: Array<{ y: number; x0: number; x1: number }> = [];
	const minBorderSpan = Math.round(34 * dpr);
	for (let y = 0; y < height; y += 1) {
		let runStart = -1;
		for (let x = 0; x <= width; x += 1) {
			const isBorder = x < width && maxChannelDiff(getPx(x, y), stripBg) >= 28;
			if (isBorder) {
				if (runStart === -1) runStart = x;
			} else if (runStart !== -1) {
				const span = x - runStart;
				if (span >= minBorderSpan) {
					borderRows.push({ y, x0: runStart, x1: x - 1 });
				}
				runStart = -1;
			}
		}
	}

	for (let i = 0; i < borderRows.length; i += 1) {
		const top = borderRows[i];
		if (!top) continue;
		for (let j = i + 1; j < borderRows.length; j += 1) {
			const bot = borderRows[j];
			if (!bot) continue;
			const dy = bot.y - top.y;
			if (dy < minOutlinedH) continue;
			if (dy > maxOutlinedH) break;
			if (Math.abs(top.x0 - bot.x0) > Math.ceil(2 * dpr) || Math.abs(top.x1 - bot.x1) > Math.ceil(2 * dpr)) continue;
			const x0 = Math.max(top.x0, bot.x0);
			const x1 = Math.min(top.x1, bot.x1);
			const spanW = x1 - x0 + 1;
			const h = dy + 1;
			if (spanW < minBorderSpan || overlapsExisting(x0, top.y, spanW, h)) continue;

			// Confirm left and right vertical borders connect top to bottom
			let leftHits = 0;
			let rightHits = 0;
			const totalMidRows = Math.max(1, dy - 1);
			for (let y = top.y + 1; y < bot.y; y += 1) {
				if (
					maxChannelDiff(getPx(x0, y), stripBg) >= 28 ||
					(x0 + 1 < width && maxChannelDiff(getPx(x0 + 1, y), stripBg) >= 28)
				) {
					leftHits += 1;
				}
				if (
					maxChannelDiff(getPx(x1, y), stripBg) >= 28 ||
					(x1 - 1 >= 0 && maxChannelDiff(getPx(x1 - 1, y), stripBg) >= 28)
				) {
					rightHits += 1;
				}
			}
			if (leftHits / totalMidRows >= 0.7 && rightHits / totalMidRows >= 0.7) {
				candidates.push({ kind: "outlined", x: x0, y: top.y, w: spanW, h });
				break;
			}
		}
	}

	if (candidates.length === 0) {
		return {
			pillsDetected: 0,
			pillsChecked: 0,
			worstContrast: 0,
			pills: [],
			passed: false,
			reason: "no price-tag pill regions detected in strip",
		};
	}

	const pills: PillRegionAudit[] = [];
	let worstContrast = Number.POSITIVE_INFINITY;
	for (const cand of candidates) {
		const ix = cand.x + inset;
		const iy = cand.y + inset;
		const iw = cand.w - inset * 2;
		const ih = cand.h - inset * 2;
		if (iw <= 4 || ih <= 4) continue;
		const cropped = cropRgba(rgba, width, ix, iy, iw, ih);
		const contrast = analyzePriceTagImageContrast(cropped, iw, ih, {
			insetPx: 0,
			minTagPixels: 24,
			minContrastPixels,
			threshold,
			compositedOverBg: stripBg,
		});
		if (contrast.maxInteriorContrast < worstContrast) {
			worstContrast = contrast.maxInteriorContrast;
		}
		pills.push({ kind: cand.kind, x: cand.x, y: cand.y, width: cand.w, height: cand.h, contrast });
	}

	if (pills.length === 0) {
		return {
			pillsDetected: candidates.length,
			pillsChecked: 0,
			worstContrast: 0,
			pills: [],
			passed: false,
			reason: "detected pill candidates were too narrow after border inset",
		};
	}

	const failed = pills.find((p) => !p.contrast.passed);
	const resolvedWorst = Number.isFinite(worstContrast) ? Number(worstContrast.toFixed(2)) : 0;
	return {
		pillsDetected: candidates.length,
		pillsChecked: pills.length,
		worstContrast: resolvedWorst,
		pills,
		passed: !failed,
		reason: failed
			? `${failed.kind} pill @ (${failed.x},${failed.y} ${failed.width}x${failed.height}) failed: ${failed.contrast.reason}`
			: `${pills.length} pill(s) verified, worst interior contrast ${resolvedWorst}:1 >= ${threshold}:1`,
	};
}

/**
 * Real ancestor clip-chain + 4-edge + fixed/sticky occluder evaluator (C5.2 & C5.3 Fault #2).
 */
export function evaluateClipChain(input: {
	readonly elementRect: RectLike;
	readonly clipAncestors: readonly ClipAncestorInput[];
	readonly viewportMaxBottom: number;
	readonly viewportBounds?: ViewportBoundsInput;
	readonly fixedOccluders?: readonly FixedOccluderInput[];
}): ClipChainAuditReport {
	if (input.elementRect.width <= 0 || input.elementRect.height <= 0) {
		return {
			ok: false,
			elementBottom: Math.round(input.elementRect.bottom),
			effectiveMaxBottom: Math.round(input.viewportBounds?.maxBottom ?? input.viewportMaxBottom),
			culpritAncestor: "collapsed-element",
			reason: `collapsed/zero-area element (${input.elementRect.width}x${input.elementRect.height})`,
		};
	}

	let effectiveMinTop = input.viewportBounds?.minTop ?? 0;
	let effectiveMinLeft = input.viewportBounds?.minLeft ?? 0;
	let effectiveMaxRight = input.viewportBounds?.maxRight ?? Number.POSITIVE_INFINITY;
	let effectiveMaxBottom = input.viewportBounds?.maxBottom ?? input.viewportMaxBottom;
	let bottomCulprit: string | null = `viewport-max(${effectiveMaxBottom}px)`;
	let topCulprit: string | null = `viewport-min-top(${effectiveMinTop}px)`;
	let leftCulprit: string | null = `viewport-min-left(${effectiveMinLeft}px)`;
	let rightCulprit: string | null = `viewport-max-right(${effectiveMaxRight}px)`;

	const isClip = (val: string | undefined): boolean =>
		val === "hidden" || val === "clip" || val === "auto" || val === "scroll";

	for (const anc of input.clipAncestors) {
		if (isClip(anc.overflowY)) {
			if (anc.rect.bottom < effectiveMaxBottom) {
				effectiveMaxBottom = anc.rect.bottom;
				bottomCulprit = anc.label;
			}
			if (anc.rect.top > effectiveMinTop) {
				effectiveMinTop = anc.rect.top;
				topCulprit = anc.label;
			}
		}
		if (isClip(anc.overflowX)) {
			if (anc.rect.left > effectiveMinLeft) {
				effectiveMinLeft = anc.rect.left;
				leftCulprit = anc.label;
			}
			if (anc.rect.right < effectiveMaxRight) {
				effectiveMaxRight = anc.rect.right;
				rightCulprit = anc.label;
			}
		}
	}

	// Check intersecting bottom-docked fixed/sticky occluders (e.g., StatusBar)
	for (const occ of input.fixedOccluders ?? []) {
		const overlapsX = Math.min(input.elementRect.right, occ.rect.right) > Math.max(input.elementRect.left, occ.rect.left);
		if (!overlapsX) continue;
		const overlapsY = Math.min(input.elementRect.bottom, occ.rect.bottom) > Math.max(input.elementRect.top, occ.rect.top);
		if (overlapsY && occ.rect.top > input.elementRect.top && occ.rect.top < effectiveMaxBottom) {
			effectiveMaxBottom = occ.rect.top;
			bottomCulprit = `fixed-occluder:${occ.label}`;
		}
	}

	if (input.elementRect.bottom > effectiveMaxBottom + 0.5) {
		return {
			ok: false,
			elementBottom: Math.round(input.elementRect.bottom),
			effectiveMaxBottom: Math.round(effectiveMaxBottom),
			culpritAncestor: bottomCulprit,
			reason: `clipped by ${bottomCulprit}: element bottom ${Math.round(input.elementRect.bottom)}px > ${Math.round(effectiveMaxBottom)}px`,
		};
	}
	if (input.elementRect.top < effectiveMinTop - 0.5) {
		return {
			ok: false,
			elementBottom: Math.round(input.elementRect.bottom),
			effectiveMaxBottom: Math.round(effectiveMaxBottom),
			culpritAncestor: topCulprit,
			reason: `clipped by ${topCulprit}: element top ${Math.round(input.elementRect.top)}px < ${Math.round(effectiveMinTop)}px`,
		};
	}
	if (input.elementRect.left < effectiveMinLeft - 0.5) {
		return {
			ok: false,
			elementBottom: Math.round(input.elementRect.bottom),
			effectiveMaxBottom: Math.round(effectiveMaxBottom),
			culpritAncestor: leftCulprit,
			reason: `clipped by ${leftCulprit}: element left ${Math.round(input.elementRect.left)}px < ${Math.round(effectiveMinLeft)}px`,
		};
	}
	if (input.elementRect.right > effectiveMaxRight + 0.5) {
		return {
			ok: false,
			elementBottom: Math.round(input.elementRect.bottom),
			effectiveMaxBottom: Math.round(effectiveMaxBottom),
			culpritAncestor: rightCulprit,
			reason: `clipped by ${rightCulprit}: element right ${Math.round(input.elementRect.right)}px > ${Math.round(effectiveMaxRight)}px`,
		};
	}

	return {
		ok: true,
		elementBottom: Math.round(input.elementRect.bottom),
		effectiveMaxBottom: Math.round(effectiveMaxBottom),
		culpritAncestor: null,
		reason: `bottom ${Math.round(input.elementRect.bottom)}px <= effective clip bottom ${Math.round(effectiveMaxBottom)}px`,
	};
}

/**
 * C5.3 Fault #3 validator: enforces 0 <= K <= E <= N, finite ICs, and exact scope denominator.
 */
export function validateStudyScopeHonesty(input: StudyScopeHonestyInput): DomainAuditReport {
	const { totalMonths, eligibleMonths, monthlyCalibratedIcs, scope, displayedNumerator, displayedDenominator } = input;
	if (!Number.isFinite(totalMonths) || totalMonths <= 0) {
		return { passed: false, reason: `invalid totalMonths: N=${totalMonths}` };
	}
	if (!Number.isFinite(eligibleMonths) || eligibleMonths < 0 || eligibleMonths > totalMonths) {
		return { passed: false, reason: `invalid eligible/total ratio: E=${eligibleMonths}, N=${totalMonths}` };
	}
	if (monthlyCalibratedIcs.length !== eligibleMonths) {
		return {
			passed: false,
			reason: `monthly observation count (${monthlyCalibratedIcs.length}) != eligibleMonths (${eligibleMonths})`,
		};
	}
	for (let i = 0; i < monthlyCalibratedIcs.length; i += 1) {
		const ic = monthlyCalibratedIcs[i];
		if (ic !== null && !Number.isFinite(ic)) {
			return { passed: false, reason: `non-finite calibrated IC at index ${i}: ${String(ic)}` };
		}
	}
	if (eligibleMonths === 0 && (displayedNumerator !== 0 || displayedDenominator !== 0)) {
		return {
			passed: false,
			reason: `empty eligible scope must report 0/0 (got ${displayedNumerator}/${displayedDenominator})`,
		};
	}
	const expectedNumerator =
		scope === "all_target_regime"
			? eligibleMonths
			: monthlyCalibratedIcs.filter((ic) => ic !== null && Number.isFinite(ic) && ic < 0).length;
	const expectedDenominator = eligibleMonths;
	if (displayedNumerator !== expectedNumerator || displayedDenominator !== expectedDenominator) {
		return {
			passed: false,
			reason: `sample mismatch for scope=${scope}: displayed ${displayedNumerator}/${displayedDenominator}, expected ${expectedNumerator}/${expectedDenominator}`,
		};
	}
	return {
		passed: true,
		reason: `scope=${scope} verified exact ${displayedNumerator}/${displayedDenominator} (N=${totalMonths})`,
	};
}

/**
 * C5.3 Fault #4 validator: rejects non-finite inputs and starting-cash overwrite by total equity.
 */
export function validateStartingCashHonesty(input: StartingCashHonestyInput): DomainAuditReport {
	const tol = input.tolerance ?? 0.05;
	if (
		!Number.isFinite(input.availableCash) ||
		!Number.isFinite(input.positionMarketValue) ||
		!Number.isFinite(input.totalEquity) ||
		!Number.isFinite(input.displayedStartingCash) ||
		!Number.isFinite(tol)
	) {
		return {
			passed: false,
			reason: `non-finite starting-cash input (cash=${input.availableCash}, pos=${input.positionMarketValue}, equity=${input.totalEquity}, displayed=${input.displayedStartingCash})`,
		};
	}
	const equityResidual = Math.abs(input.availableCash + input.positionMarketValue - input.totalEquity);
	if (equityResidual > tol) {
		return {
			passed: false,
			reason: `equity conservation mismatch: cash(${input.availableCash}) + positions(${input.positionMarketValue}) != totalEquity(${input.totalEquity})`,
		};
	}
	const cashDelta = Math.abs(input.displayedStartingCash - input.availableCash);
	if (cashDelta > tol) {
		const looksLikeEquityOverwrite =
			input.positionMarketValue > tol && Math.abs(input.displayedStartingCash - input.totalEquity) <= tol;
		return {
			passed: false,
			reason: looksLikeEquityOverwrite
				? `starting cash overwritten by totalEquity (${input.displayedStartingCash} == ${input.totalEquity}, expected availableCash ${input.availableCash})`
				: `starting cash mismatch: displayed ${input.displayedStartingCash} != availableCash ${input.availableCash}`,
		};
	}
	return {
		passed: true,
		reason: `starting cash verified ${input.displayedStartingCash} (equity=${input.totalEquity})`,
	};
}

/**
 * C5.3 Fault #5 validator: rejects silent fallback to activePlans[0] on missing/stale plan_id
 * and rejects spurious missing-plan alerts on valid plans.
 */
export function validateExplicitPlanIdentity(input: ExplicitPlanIdentityInput): DomainAuditReport {
	if (input.requestedPlanId === null) {
		return { passed: true, reason: "independent scenario without explicit plan_id" };
	}
	const exists = input.activePlanIds.includes(input.requestedPlanId);
	if (!exists) {
		if (input.focusedPlanId !== null) {
			return {
				passed: false,
				reason: `plan identity violation: missing plan '${input.requestedPlanId}' silently fell back to '${input.focusedPlanId}'`,
			};
		}
		if (!input.missingPlanAlertVisible) {
			return {
				passed: false,
				reason: `plan identity violation: missing plan '${input.requestedPlanId}' did not display explicit missing-plan alert`,
			};
		}
		return { passed: true, reason: `missing plan '${input.requestedPlanId}' failed closed with explicit alert` };
	}
	if (input.missingPlanAlertVisible) {
		return {
			passed: false,
			reason: `plan identity violation: valid plan '${input.requestedPlanId}' displayed spurious missing-plan alert`,
		};
	}
	if (input.focusedPlanId !== input.requestedPlanId) {
		return {
			passed: false,
			reason: `plan identity violation: requested '${input.requestedPlanId}' but focused '${input.focusedPlanId}'`,
		};
	}
	return { passed: true, reason: `explicit plan '${input.requestedPlanId}' matched exactly` };
}

/**
 * #47 Fault validator: rejects missing-quote cost-as-MV masking as zero residual / reconciled green badge.
 */
export function validateValuationHonesty(input: ValuationHonestyInput): DomainAuditReport {
	const tol = input.tolerance ?? 0.01;
	if (!Number.isFinite(input.missingQuoteCount) || input.missingQuoteCount < 0) {
		return { passed: false, reason: `invalid missingQuoteCount: ${String(input.missingQuoteCount)}` };
	}
	if (!Number.isFinite(input.displayedResidual) || !Number.isFinite(tol)) {
		return { passed: false, reason: `non-finite valuation residual: ${String(input.displayedResidual)}` };
	}
	if (input.missingQuoteCount > 0) {
		if (input.marketValueUsesCost) {
			return {
				passed: false,
				reason: `cost-as-MV deception: ${input.missingQuoteCount} missing quote(s) substituted with cost basis`,
			};
		}
		if (input.showsReconciledBadge) {
			return {
				passed: false,
				reason: `valuation deception: reconciled badge shown while ${input.missingQuoteCount} quote(s) are missing`,
			};
		}
		if (Math.abs(input.displayedResidual) <= tol) {
			return {
				passed: false,
				reason: `valuation deception: missing quote masked as ${input.displayedResidual.toFixed(2)} residual`,
			};
		}
		return { passed: true, reason: `missing quotes (${input.missingQuoteCount}) honestly flagged unvalued` };
	}
	if (input.marketValueUsesCost) {
		return { passed: false, reason: "unexpected cost-as-MV flag when all quotes are present" };
	}
	return { passed: true, reason: "all quotes present and valuation honesty preserved" };
}

/**
 * #47 Fault validator: rejects stale rows, non-ETF rows (e.g. REIT), wrong dates, or >maxRows in ETF top-N ranking.
 */
export function validateEtfTopNRankingPurity(input: EtfTopNRankingInput): DomainAuditReport {
	if (input.rows.length > input.maxRows) {
		return {
			passed: false,
			reason: `ETF top-N overflow: ${input.rows.length} rows exceed maxRows=${input.maxRows}`,
		};
	}
	for (const row of input.rows) {
		if (row.isStale) {
			return { passed: false, reason: `stale row leaked into ETF top-N ranking: ${row.symbol}` };
		}
		if (row.assetKind.trim().toLowerCase() !== "etf") {
			return {
				passed: false,
				reason: `non-ETF row (${row.assetKind}) leaked into ETF top-N ranking: ${row.symbol}`,
			};
		}
		if (row.observedDate !== input.expectedDate) {
			return {
				passed: false,
				reason: `out-of-date row (${row.observedDate} != ${input.expectedDate}) leaked into ETF top-N: ${row.symbol}`,
			};
		}
	}
	return { passed: true, reason: `${input.rows.length} ETF top-N row(s) verified fresh and pure` };
}

/**
 * #47 Fault validator: rejects unreachable or unfocusable zero-count tail bins in histograms.
 */
export function validateHistogramTailBinFocus(input: HistogramTailBinFocusInput): DomainAuditReport {
	if (input.totalBins <= 0) {
		return { passed: false, reason: `invalid totalBins: ${input.totalBins}` };
	}
	for (const idx of input.zeroCountBucketIndices) {
		if (idx < 0 || idx >= input.totalBins) {
			return { passed: false, reason: `tail-bin index out of range: ${idx}` };
		}
		if (!input.reachableIndices.includes(idx)) {
			return { passed: false, reason: `tail-bin focus loss: zero-count bucket #${idx} is not pointer/DOM reachable` };
		}
		if (!input.focusableIndices.includes(idx)) {
			return { passed: false, reason: `tail-bin focus loss: zero-count bucket #${idx} is not keyboard focusable` };
		}
	}
	return {
		passed: true,
		reason: `${input.zeroCountBucketIndices.length} zero-count tail bin(s) verified reachable and focusable`,
	};
}

/**
 * #47 Fault validator: rejects replay occlusion or active case / linked table highlight mismatch.
 */
export function validateReplayHighlightSync(input: ReplayHighlightSyncInput): DomainAuditReport {
	if (input.replayTargetOccluded) {
		return { passed: false, reason: "step 6 occlusion: replay target is covered by an occluding layer" };
	}
	if (input.activeCaseId === null) {
		if (input.highlightedTableRowIds.length > 0) {
			return {
				passed: false,
				reason: `highlight mismatch: no active case but table highlights [${input.highlightedTableRowIds.join(",")}]`,
			};
		}
		return { passed: true, reason: "no active case and no stray highlights" };
	}
	if (input.highlightedTableRowIds.length !== 1 || input.highlightedTableRowIds[0] !== input.activeCaseId) {
		return {
			passed: false,
			reason: `highlight mismatch: active case '${input.activeCaseId}' vs table rows [${input.highlightedTableRowIds.join(",")}]`,
		};
	}
	return { passed: true, reason: `replay highlight synchronized on '${input.activeCaseId}'` };
}

/**
 * Self-contained browser SVG CTM effective font-size audit executed via `page.evaluate(...)`.
 * Flags any visible non-aria-hidden SVG `<text>` whose rendered CSS font size drops below `minEffectivePx` (default 11.95px).
 */
export function runSvgTextFontSizeAudit(minEffectivePx = 11.95): SvgFontSizeAuditReport {
	const root = document.querySelector("main") ?? document.body;
	const isVisible = (el: Element): boolean => {
		const box = el.getBoundingClientRect();
		if (box.width <= 0 || box.height <= 0) return false;
		let cur: Element | null = el;
		while (cur && cur !== document.documentElement) {
			const style = window.getComputedStyle(cur);
			if (style.display === "none" || style.visibility === "hidden" || Number.parseFloat(style.opacity || "1") === 0) {
				return false;
			}
			cur = cur.parentElement;
		}
		return true;
	};

	const violations: SvgTextFontSizeViolation[] = [];
	let checkedCount = 0;
	let minFound = Number.POSITIVE_INFINITY;

	for (const node of root.querySelectorAll("svg text")) {
		if (node.closest("[aria-hidden='true']")) continue;
		const text = (node.textContent ?? "").trim();
		if (!text) continue;
		if (!isVisible(node)) continue;
		const svgEl = node as SVGTextElement;
		if (typeof svgEl.getScreenCTM !== "function") continue;
		const ctm = svgEl.getScreenCTM();
		if (!ctm) continue;
		const fontSizePx = Number.parseFloat(window.getComputedStyle(svgEl).fontSize || "0");
		if (!Number.isFinite(fontSizePx) || fontSizePx <= 0) continue;
		const scaleX = Math.hypot(ctm.a, ctm.b);
		const scaleY = Math.hypot(ctm.c, ctm.d);
		const effectivePx = Number((fontSizePx * Math.min(scaleX, scaleY)).toFixed(2));
		checkedCount += 1;
		if (effectivePx < minFound) minFound = effectivePx;
		if (effectivePx < minEffectivePx) {
			const svg = svgEl.closest("svg");
			const svgLabel =
				svg?.getAttribute("data-testid") || svg?.getAttribute("aria-label") || svg?.getAttribute("role") || "svg";
			violations.push({
				text: text.slice(0, 24),
				fontSizePx: Number(fontSizePx.toFixed(2)),
				scaleX: Number(scaleX.toFixed(3)),
				scaleY: Number(scaleY.toFixed(3)),
				effectivePx,
				svgLabel,
			});
		}
	}

	const minEffective = Number.isFinite(minFound) ? minFound : null;
	const passed = violations.length === 0;
	return {
		checkedCount,
		minEffectivePx: minEffective,
		violations,
		passed,
		reason: passed
			? checkedCount === 0
				? "no visible non-aria-hidden SVG text elements found"
				: `${checkedCount} SVG text element(s) verified >= ${minEffectivePx}px (min=${minEffective}px)`
			: `${violations.length} SVG text element(s) below ${minEffectivePx}px: ${violations
					.slice(0, 4)
					.map((v) => `${v.svgLabel}:"${v.text}"=${v.effectivePx}px`)
					.join(", ")}`,
	};
}

/**
 * Self-contained browser DOM audit executed via `page.evaluate(...)`.
 * Keep zero outer-scope imports inside this function body so Playwright can serialize it cleanly.
 */
export function runDomVisualCraftAudit(viewportMaxBottom: number): PageCraftEvaluation {
	const main = document.querySelector("main") ?? document.body;
	const isVisible = (el: Element): boolean => {
		const box = el.getBoundingClientRect();
		if (box.width <= 1 || box.height <= 1) return false;
		let cur: Element | null = el;
		while (cur && cur !== document.documentElement) {
			const style = window.getComputedStyle(cur);
			if (
				style.display === "none" ||
				style.visibility === "hidden" ||
				Number.parseFloat(style.opacity || "1") === 0
			) {
				return false;
			}
			cur = cur.parentElement;
		}
		return true;
	};

	const headings = [...document.querySelectorAll("h1,h2,h3,h4,h5,h6")]
		.filter(isVisible)
		.map((el) => Number(el.tagName[1]));
	const h1Count = headings.filter((lvl) => lvl === 1).length;
	const title = [...document.querySelectorAll("h1")].find(isVisible);
	const titlePx = title ? Number.parseFloat(getComputedStyle(title).fontSize) : 0;
	const skippedHeading = headings.some((lvl, idx) => lvl > (headings[idx - 1] ?? 0) + 1);
	const overflowPx = document.documentElement.scrollWidth - window.innerWidth;

	const nativeDateInputs = [...main.querySelectorAll('input[type="date"]')].filter(isVisible).length;
	const nativeCheckboxes = [...main.querySelectorAll('input[type="checkbox"]')].filter(isVisible).length;

	const isRoundedCard = (el: Element): boolean => {
		const style = window.getComputedStyle(el);
		const radius = Number.parseFloat(style.borderTopLeftRadius || "0");
		const borderW = Number.parseFloat(style.borderTopWidth || "0");
		const borderColor = style.borderTopColor || "";
		if (borderColor === "transparent" || borderColor === "rgba(0, 0, 0, 0)") return false;
		const box = el.getBoundingClientRect();
		return radius >= 6 && borderW >= 1 && box.width >= 160 && box.height >= 80;
	};
	let nestedRoundedCards = 0;
	const cardCandidates = [
		...main.querySelectorAll("section, article, div, aside, form, fieldset, nav, dialog"),
	].filter(isRoundedCard);
	for (const el of cardCandidates) {
		let parent = el.parentElement;
		while (parent && parent !== main) {
			if (isRoundedCard(parent)) {
				nestedRoundedCards += 1;
				break;
			}
			parent = parent.parentElement;
		}
	}

	const figures = [...main.querySelectorAll(".ditto-figure")].filter(isVisible);
	const minFigureFontPx =
		figures.length > 0
			? Math.min(...figures.map((el) => Number.parseFloat(window.getComputedStyle(el).fontSize || "0")))
			: null;

	// Visible text scan (excluding scripts, styles, closed details bodies)
	const visibleTextChunks: string[] = [];
	const textWalker = document.createTreeWalker(main, NodeFilter.SHOW_TEXT);
	let textNode = textWalker.nextNode();
	while (textNode) {
		const val = textNode.nodeValue?.trim() ?? "";
		const parent = textNode.parentElement;
		if (val && parent && !parent.closest("script,style,svg,canvas,[aria-hidden='true'],.sr-only")) {
			const closedDetails = parent.closest("details:not([open])");
			if (!closedDetails || parent.closest("summary")?.parentElement === closedDetails) {
				if (isVisible(parent)) visibleTextChunks.push(val);
			}
		}
		textNode = textWalker.nextNode();
	}
	const combinedText = visibleTextChunks.join("\n");
	const jargonRe =
		/\bSQLite\b|workstation\.sqlite|reference\.sqlite|lake_catalog\.sqlite|落盘|绝不填零|缺报价绝不填\s*0|活体预览|ADR\s*0024|RPO=0|nav\.parquet/gu;
	const rawEnumRe =
		/\b(?:not_initialized|circuit_open|missing_expected_session|all_crash_3of3|failed_only_2of3|degraded_tencent_fallback)\b/g;
	const rawUtcRe = /\b20\d{2}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z\b/g;

	const jargonHits = [...new Set(combinedText.match(jargonRe) ?? [])];
	const rawEnumHits = [...new Set(combinedText.match(rawEnumRe) ?? [])];
	const rawUtcHits = [...new Set(combinedText.match(rawUtcRe) ?? [])];

	// Inner scrollable panels (real overflow containers, not outer 100vh shell)
	const scrollPanels: InnerScrollPanelReport[] = [];
	for (const el of main.querySelectorAll("*")) {
		const style = window.getComputedStyle(el);
		if (style.overflowY !== "auto" && style.overflowY !== "scroll") continue;
		if (el.clientHeight < 180 || el.clientWidth < 220) continue;
		if (!isVisible(el)) continue;
		const ratio = el.scrollHeight / Math.max(el.clientHeight, 1);
		const testId = el.getAttribute("data-testid");
		const scrollPane = el.getAttribute("data-scroll-pane");
		const label = testId
			? `[data-testid="${testId}"]`
			: scrollPane
				? `[data-scroll-pane="${scrollPane}"]`
				: `${el.tagName.toLowerCase()}.${(el.className || "").toString().split(/\s+/).slice(0, 2).join(".")}`;
		scrollPanels.push({
			selector: label,
			scrollHeight: el.scrollHeight,
			clientHeight: el.clientHeight,
			ratio: Number(ratio.toFixed(3)),
		});
	}
	const maxPrimaryPanelRatio = scrollPanels.length > 0 ? Math.max(...scrollPanels.map((p) => p.ratio)) : 1;

	// Deduplicated visible <= 12px typography counter (C5.2)
	const seen = new Set<Element>();
	let smallCount = 0;
	let totalCount = 0;
	const sampleSmall: string[] = [];

	const isClip = (val: string): boolean => val === "hidden" || val === "clip" || val === "auto" || val === "scroll";

	for (const el of main.querySelectorAll("*")) {
		if (seen.has(el)) continue;
		seen.add(el);
		if (el.closest("script,style,svg,canvas,[aria-hidden='true'],.sr-only")) continue;
		const closedDetails = el.closest("details:not([open])");
		if (closedDetails && el.closest("summary")?.parentElement !== closedDetails) continue;
		const chunks = Array.from(el.childNodes).filter(
			(child) => child.nodeType === Node.TEXT_NODE && child.nodeValue?.trim(),
		);
		if (chunks.length === 0 || !isVisible(el)) continue;

		// Intersect the text itself with the viewport and every scroll port.
		// Sampling both ends keeps partially covered rows in the denominator.
		let left = 0;
		let right = innerWidth;
		let top = 44;
		let bottom = viewportMaxBottom;
		for (let owner: Element | null = el; owner && owner !== document.body; owner = owner.parentElement) {
			const style = getComputedStyle(owner);
			const box = owner.getBoundingClientRect();
			if (isClip(style.overflowY)) {
				top = Math.max(top, box.top + owner.clientTop);
				bottom = Math.min(bottom, box.top + owner.clientTop + owner.clientHeight);
			}
			if (isClip(style.overflowX)) {
				left = Math.max(left, box.left + owner.clientLeft);
				right = Math.min(right, box.left + owner.clientLeft + owner.clientWidth);
			}
		}
		if (right <= left || bottom <= top) continue;
		const range = document.createRange();
		const exposed = chunks.some((chunk) => {
			range.selectNodeContents(chunk);
			return Array.from(range.getClientRects()).some((rect) => {
				const x = Math.max(left, rect.left);
				const y = Math.max(top, rect.top);
				const width = Math.min(right, rect.right) - x;
				const height = Math.min(bottom, rect.bottom) - y;
				if (width < 1 || height < 1) return false;
				return [0.5, 0.08, 0.92].some((fraction) => {
					const hit = document.elementFromPoint(x + fraction * width, y + height / 2);
					return hit === el || (hit?.contains(el) && getComputedStyle(el).pointerEvents === "none");
				});
			});
		});
		if (!exposed) continue;

		const fontSize = Number.parseFloat(window.getComputedStyle(el).fontSize || "0");
		if (fontSize <= 0) continue;
		totalCount += 1;
		if (fontSize <= 12.05) {
			smallCount += 1;
			if (sampleSmall.length < 5) {
				sampleSmall.push(`${el.tagName}:${fontSize}px:"${(el.textContent ?? "").trim().slice(0, 18)}"`);
			}
		}
	}

	// Visible SVG <text> CTM effective font-size gate (02.4 / V03: >= 11.95 CSS px)
	const svgViolations: SvgTextFontSizeViolation[] = [];
	let svgCheckedCount = 0;
	let svgMinPx = Number.POSITIVE_INFINITY;
	for (const node of main.querySelectorAll("svg text")) {
		if (node.closest("[aria-hidden='true']")) continue;
		const text = (node.textContent ?? "").trim();
		if (!text || !isVisible(node)) continue;
		const svgEl = node as SVGTextElement;
		if (typeof svgEl.getScreenCTM !== "function") continue;
		const ctm = svgEl.getScreenCTM();
		if (!ctm) continue;
		const fontSizePx = Number.parseFloat(window.getComputedStyle(svgEl).fontSize || "0");
		if (!Number.isFinite(fontSizePx) || fontSizePx <= 0) continue;
		const scaleX = Math.hypot(ctm.a, ctm.b);
		const scaleY = Math.hypot(ctm.c, ctm.d);
		const effectivePx = Number((fontSizePx * Math.min(scaleX, scaleY)).toFixed(2));
		svgCheckedCount += 1;
		if (effectivePx < svgMinPx) svgMinPx = effectivePx;
		if (effectivePx < 11.95) {
			const svg = svgEl.closest("svg");
			const svgLabel =
				svg?.getAttribute("data-testid") || svg?.getAttribute("aria-label") || svg?.getAttribute("role") || "svg";
			svgViolations.push({
				text: text.slice(0, 24),
				fontSizePx: Number(fontSizePx.toFixed(2)),
				scaleX: Number(scaleX.toFixed(3)),
				scaleY: Number(scaleY.toFixed(3)),
				effectivePx,
				svgLabel,
			});
		}
	}
	const svgMinEffective = Number.isFinite(svgMinPx) ? svgMinPx : null;
	const svgTextFont: SvgFontSizeAuditReport = {
		checkedCount: svgCheckedCount,
		minEffectivePx: svgMinEffective,
		violations: svgViolations,
		passed: svgViolations.length === 0,
		reason:
			svgViolations.length === 0
				? svgCheckedCount === 0
					? "no visible non-aria-hidden SVG text elements found"
					: `${svgCheckedCount} SVG text element(s) verified >= 11.95px (min=${svgMinEffective}px)`
				: `${svgViolations.length} SVG text element(s) below 11.95px: ${svgViolations
						.slice(0, 4)
						.map((v) => `${v.svgLabel}:"${v.text}"=${v.effectivePx}px`)
						.join(", ")}`,
	};

	return {
		h1Count,
		titlePx,
		skippedHeading,
		headings,
		overflowPx,
		nativeDateInputs,
		nativeCheckboxes,
		nestedRoundedCards,
		minFigureFontPx,
		jargonHits,
		rawEnumHits,
		rawUtcHits,
		scrollPanels,
		maxPrimaryPanelRatio,
		typography: {
			smallCount,
			totalCount,
			ratio: totalCount > 0 ? Number((smallCount / totalCount).toFixed(4)) : 0,
			sampleSmall,
		},
		svgTextFont,
	};
}
