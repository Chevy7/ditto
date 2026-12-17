import type { MouseEvent as ReactMouseEvent } from "react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { CHART_FALLBACK_COLORS, cssColorToEngineColor, withAlpha } from "@/lib/oklch";
import { cn } from "@/lib/utils";
import { computeSquarifiedLayout, type TreemapLayoutCell, type TreemapNode } from "./squarify";

export type TreemapColorMode = "pct_change" | "industry_net_flow";

export interface IndustryTreemapProps {
	readonly nodes: readonly TreemapNode[];
	readonly colorMode: TreemapColorMode;
	readonly areaLabel: string;
	readonly colorLabel: string;
	readonly selectedId?: string | null;
	readonly onSelectNode?: (node: TreemapNode) => void;
	readonly height?: number;
	readonly emptyMessage?: string;
	readonly className?: string;
}

interface ResolvedPalette {
	readonly up: string;
	readonly down: string;
	readonly neutral: string;
	readonly bg: string;
	readonly surfaceMuted: string;
	readonly border: string;
	readonly focusBorder: string;
	readonly textPrimary: string;
	readonly textMuted: string;
}

function resolveCssToken(styles: CSSStyleDeclaration | null, token: string, fallbackKey: string): string {
	const raw = styles?.getPropertyValue(token).trim() ?? "";
	const resolved = raw ? cssColorToEngineColor(raw) : null;
	if (resolved) return resolved;
	return CHART_FALLBACK_COLORS[fallbackKey] ?? CHART_FALLBACK_COLORS["var(--chart-series-neutral)"]!;
}

function readPalette(): ResolvedPalette {
	if (typeof document === "undefined" || typeof window === "undefined") {
		return {
			up: CHART_FALLBACK_COLORS["var(--chart-series-up)"]!,
			down: CHART_FALLBACK_COLORS["var(--chart-series-down)"]!,
			neutral: CHART_FALLBACK_COLORS["var(--chart-series-neutral)"]!,
			bg: CHART_FALLBACK_COLORS["var(--chart-bg)"]!,
			surfaceMuted: CHART_FALLBACK_COLORS["var(--chart-bg)"]!,
			border: CHART_FALLBACK_COLORS["var(--chart-axis-line)"]!,
			focusBorder: CHART_FALLBACK_COLORS["var(--chart-axis-text)"]!,
			textPrimary: CHART_FALLBACK_COLORS["var(--chart-axis-text)"]!,
			textMuted: CHART_FALLBACK_COLORS["var(--chart-axis-text)"]!,
		};
	}
	const styles = window.getComputedStyle(document.documentElement);
	return {
		up: resolveCssToken(styles, "--chart-series-up", "var(--chart-series-up)"),
		down: resolveCssToken(styles, "--chart-series-down", "var(--chart-series-down)"),
		neutral: resolveCssToken(styles, "--chart-series-neutral", "var(--chart-series-neutral)"),
		bg: resolveCssToken(styles, "--surface-app", "var(--chart-bg)"),
		surfaceMuted: resolveCssToken(styles, "--surface-muted", "var(--chart-bg)"),
		border: resolveCssToken(styles, "--border-subtle", "var(--chart-axis-line)"),
		focusBorder: resolveCssToken(styles, "--brand-accent", "var(--chart-axis-text)"),
		textPrimary: resolveCssToken(styles, "--text-primary", "var(--chart-axis-text)"),
		textMuted: resolveCssToken(styles, "--text-secondary", "var(--chart-axis-text)"),
	};
}

function isMissingMetricCell(node: TreemapNode, colorMode: TreemapColorMode): boolean {
	if (node.status === "suspended" || node.status === "unclassified") return false;
	if (colorMode === "industry_net_flow") {
		return node.colorValue === null || !Number.isFinite(node.colorValue);
	}
	return node.status === "missing_quote" || node.colorValue === null || !Number.isFinite(node.colorValue);
}

function cellFillColor(
	node: TreemapNode,
	colorMode: TreemapColorMode,
	maxAbsFlow: number,
	palette: ResolvedPalette,
): string {
	if (node.status === "suspended") return withAlpha(palette.neutral, 0.16);
	if (node.status === "unclassified") return withAlpha(palette.neutral, 0.12);
	if (isMissingMetricCell(node, colorMode)) return withAlpha(palette.surfaceMuted, 0.95);
	// In industry_net_flow mode, color by net flow even if daily price change is 0.00% (flat_zero).
	const value = node.colorValue;
	if (
		value === null ||
		!Number.isFinite(value) ||
		value === 0 ||
		(colorMode === "pct_change" && node.status === "flat_zero")
	) {
		return withAlpha(palette.neutral, 0.24);
	}
	const intensity =
		colorMode === "pct_change"
			? Math.min(1, Math.max(0.18, Math.abs(value) / 0.06))
			: maxAbsFlow > 0
				? Math.min(1, Math.max(0.18, Math.abs(value) / maxAbsFlow))
				: 0.35;
	const base = value > 0 ? palette.up : palette.down;
	return withAlpha(base, 0.18 + intensity * 0.42);
}

function drawHatch(
	ctx: CanvasRenderingContext2D,
	rect: { readonly x: number; readonly y: number; readonly w: number; readonly h: number },
	strokeColor: string,
): void {
	const { x, y, w, h } = rect;
	if (w < 6 || h < 6) return;
	ctx.save();
	ctx.beginPath();
	ctx.rect(x, y, w, h);
	ctx.clip();
	ctx.strokeStyle = strokeColor;
	ctx.lineWidth = 1;
	const step = 8;
	for (let offset = -h; offset < w + h; offset += step) {
		ctx.beginPath();
		ctx.moveTo(x + offset, y);
		ctx.lineTo(x + offset + h, y + h);
		ctx.stroke();
	}
	ctx.restore();
}

export function IndustryTreemap({
	nodes,
	colorMode,
	areaLabel,
	colorLabel,
	selectedId = null,
	onSelectNode,
	height = 420,
	emptyMessage = "当前时点暂无热力图数据",
	className,
}: IndustryTreemapProps) {
	const containerRef = useRef<HTMLDivElement | null>(null);
	const canvasRef = useRef<HTMLCanvasElement | null>(null);
	const [containerWidth, setContainerWidth] = useState(960);
	const [hoveredCell, setHoveredCell] = useState<TreemapLayoutCell | null>(null);
	const [themeTick, setThemeTick] = useState(0);
	const [lastRenderMs, setLastRenderMs] = useState(0);

	// Observe container width changes and root theme/market-region mutations so Canvas stays crisp.
	useEffect(() => {
		const el = containerRef.current;
		if (el && typeof ResizeObserver !== "undefined") {
			const observer = new ResizeObserver((entries) => {
				const rect = entries[0]?.contentRect;
				if (rect && rect.width > 0) {
					setContainerWidth(Math.round(rect.width));
				}
			});
			observer.observe(el);
			if (el.clientWidth > 0) {
				setContainerWidth(Math.round(el.clientWidth));
			}
			return () => observer.disconnect();
		}
		return undefined;
	}, []);

	useEffect(() => {
		if (typeof document === "undefined" || typeof MutationObserver === "undefined") return;
		const observer = new MutationObserver(() => {
			setThemeTick((t) => t + 1);
		});
		observer.observe(document.documentElement, {
			attributes: true,
			attributeFilter: ["data-theme", "data-market-region"],
		});
		return () => observer.disconnect();
	}, []);

	// Clear stale hover readout whenever nodes or colorMode change (drilldown, QueryClock step, mode switch).
	useEffect(() => {
		void nodes;
		void colorMode;
		setHoveredCell(null);
	}, [nodes, colorMode]);

	const layout = useMemo(
		() => computeSquarifiedLayout(nodes, { x: 0, y: 0, width: Math.max(320, containerWidth), height }),
		[nodes, containerWidth, height],
	);

	const maxAbsFlow = useMemo(() => {
		let maxVal = 0;
		for (const node of nodes) {
			if (node.colorValue !== null && Number.isFinite(node.colorValue)) {
				const abs = Math.abs(node.colorValue);
				if (abs > maxVal) maxVal = abs;
			}
		}
		return maxVal;
	}, [nodes]);

	// Paint Canvas 2D surface in <5ms even for 5,000 cells.
	useEffect(() => {
		const canvas = canvasRef.current;
		if (!canvas || layout.length === 0) return;
		const started = performance.now();
		const width = Math.max(320, containerWidth);
		const dpr = typeof window !== "undefined" ? Math.min(2, window.devicePixelRatio || 1) : 1;
		canvas.width = Math.round(width * dpr);
		canvas.height = Math.round(height * dpr);

		const ctx = canvas.getContext?.("2d");
		if (!ctx) return;

		// Reference themeTick so Biome/React keep palette synced on theme/region toggles.
		void themeTick;
		const palette = readPalette();
		ctx.save();
		ctx.scale(dpr, dpr);
		ctx.fillStyle = palette.bg;
		ctx.fillRect(0, 0, width, height);

		const hatchColor = withAlpha(palette.neutral, 0.35);

		for (const cell of layout) {
			const pad = cell.width > 6 && cell.height > 6 ? 1 : 0;
			const x = cell.x + pad;
			const y = cell.y + pad;
			const w = Math.max(1, cell.width - pad * 2);
			const h = Math.max(1, cell.height - pad * 2);

			ctx.fillStyle = cellFillColor(cell.node, colorMode, maxAbsFlow, palette);
			ctx.fillRect(x, y, w, h);

			if (isMissingMetricCell(cell.node, colorMode)) {
				drawHatch(ctx, { x, y, w, h }, hatchColor);
			}

			const isSelected = selectedId !== null && cell.node.id === selectedId;
			const isHovered = hoveredCell?.node.id === cell.node.id;
			ctx.strokeStyle = isSelected || isHovered ? palette.focusBorder : palette.border;
			ctx.lineWidth = isSelected ? 2 : 1;
			ctx.strokeRect(x + 0.5, y + 0.5, Math.max(0, w - 1), Math.max(0, h - 1));

			// Draw legible labels only inside blocks large enough to avoid overlap.
			if (w >= 54 && h >= 28) {
				ctx.save();
				ctx.beginPath();
				ctx.rect(x + 4, y + 3, w - 8, h - 6);
				ctx.clip();
				ctx.fillStyle = palette.textPrimary;
				ctx.font = w >= 110 && h >= 48 ? "600 12px Inter, sans-serif" : "500 12px Inter, sans-serif";
				ctx.textBaseline = "top";
				ctx.fillText(cell.node.name, x + 5, y + 4);
				if (h >= 44 && cell.node.subtitle) {
					ctx.fillStyle = palette.textMuted;
					ctx.font = "500 12px 'Geist Mono', ui-monospace, monospace";
					ctx.fillText(cell.node.subtitle, x + 5, y + 21);
				}
				ctx.restore();
			}
		}

		ctx.restore();
		setLastRenderMs(Number((performance.now() - started).toFixed(2)));
	}, [layout, containerWidth, height, colorMode, maxAbsFlow, selectedId, hoveredCell, themeTick]);

	const hitTest = useCallback(
		(event: ReactMouseEvent<HTMLCanvasElement>): TreemapLayoutCell | null => {
			const canvas = canvasRef.current;
			if (!canvas || layout.length === 0) return null;
			const rect = canvas.getBoundingClientRect();
			const scaleX = rect.width > 0 ? Math.max(320, containerWidth) / rect.width : 1;
			const scaleY = rect.height > 0 ? height / rect.height : 1;
			const px = (event.clientX - rect.left) * scaleX;
			const py = (event.clientY - rect.top) * scaleY;
			for (const cell of layout) {
				if (px >= cell.x && px <= cell.x + cell.width && py >= cell.y && py <= cell.y + cell.height) {
					return cell;
				}
			}
			return null;
		},
		[layout, containerWidth, height],
	);

	if (layout.length === 0) {
		return (
			<div
				data-slot="industry-treemap"
				className={cn(
					"flex items-center justify-center rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-10 text-sm text-(--color-foreground-tertiary)",
					className,
				)}
			>
				{emptyMessage}
			</div>
		);
	}

	return (
		<div ref={containerRef} data-slot="industry-treemap" className={cn("flex flex-col gap-2", className)}>
			<div className="relative overflow-hidden rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-0)">
				<canvas
					ref={canvasRef}
					data-testid="industry-treemap-canvas"
					data-node-count={layout.length}
					data-render-ms={lastRenderMs}
					aria-label={`热力图（面积：${areaLabel} · 着色：${colorLabel} · 共 ${layout.length} 项）`}
					style={{ height: `${height}px` }}
					className="block w-full cursor-pointer"
					onMouseMove={(event) => {
						const cell = hitTest(event);
						setHoveredCell((prev) => (prev?.node.id === cell?.node.id ? prev : cell));
					}}
					onMouseLeave={() => setHoveredCell(null)}
					onClick={(event) => {
						const cell = hitTest(event);
						if (cell) onSelectNode?.(cell.node);
					}}
				/>
			</div>

			<div
				data-testid="treemap-legend"
				className="flex flex-wrap items-center justify-between gap-3 px-1 text-xs text-(--color-foreground-tertiary)"
			>
				<div className="flex flex-wrap items-center gap-3">
					<span>
						面积：<strong className="font-medium text-(--color-foreground-secondary)">{areaLabel}</strong>
					</span>
					<span>
						着色：<strong className="font-medium text-(--color-foreground-secondary)">{colorLabel}</strong>
					</span>
					<span className="inline-flex items-center gap-1">
						<span className="inline-block h-2.5 w-2.5 rounded-xs bg-(--chart-series-up) opacity-70" />
						上涨 / 净流入
					</span>
					<span className="inline-flex items-center gap-1">
						<span className="inline-block h-2.5 w-2.5 rounded-xs bg-(--chart-series-down) opacity-70" />
						下跌 / 净流出
					</span>
					<span className="inline-flex items-center gap-1">
						<span className="inline-block h-2.5 w-2.5 rounded-xs bg-(--chart-series-neutral) opacity-40" />
						0.00% 平盘
					</span>
					<span className="inline-flex items-center gap-1">
						<span className="inline-block h-2.5 w-2.5 rounded-xs border border-(--color-border-strong) bg-(--color-surface-muted)" />
						停牌 / 未归类
					</span>
					<span className="inline-flex items-center gap-1">
						<span
							className="heat-cell inline-block h-2.5 w-2.5 rounded-xs border border-(--color-border)"
							data-heat="none"
						/>
						缺值
					</span>
				</div>
				{hoveredCell && (
					<div data-testid="treemap-hover-readout" className="font-data text-(--color-foreground)">
						{hoveredCell.node.name} ({hoveredCell.node.code}) · {hoveredCell.node.subtitle ?? "—"}
					</div>
				)}
			</div>
		</div>
	);
}
