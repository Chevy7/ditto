import { useId, useMemo, useState } from "react";

export type ExecutionAlphaLegId = "friction" | "timing" | "veto" | "override_exit" | "unexplained_residual";

export interface ExecutionAlphaLegItem {
	readonly legId: ExecutionAlphaLegId;
	readonly label: string;
	readonly deltaReturn: number;
	readonly linkedTradeIds: readonly string[];
	readonly linkedVetoIds: readonly string[];
	readonly detailNote: string;
}

export interface ExecutionAlphaWaterfallProps {
	readonly modelReturn: number;
	readonly paperReturn: number;
	readonly manualReturn: number;
	readonly legs: readonly ExecutionAlphaLegItem[];
	readonly identityError: number;
	readonly selectedLegId?: ExecutionAlphaLegId | null | undefined;
	readonly onSelectLeg?: ((legId: ExecutionAlphaLegId | null) => void) | undefined;
	readonly testId?: string | undefined;
}

function formatSignedPct(fraction: number): string {
	const pct = fraction * 100;
	const sign = pct > 0 ? "+" : pct < 0 ? "−" : "";
	return `${sign}${Math.abs(pct).toFixed(2)}%`;
}

function formatSignedBps(fraction: number): string {
	const bps = fraction * 10_000;
	const sign = bps > 0 ? "+" : bps < 0 ? "−" : "";
	return `${sign}${Math.abs(bps).toFixed(1)} bps`;
}

const CHART_WIDTH = 640;
const CHART_HEIGHT = 216;
const PAD_TOP = 26;
const PAD_BOTTOM = 38;
const PAD_X = 24;
const PLOT_HEIGHT = CHART_HEIGHT - PAD_TOP - PAD_BOTTOM;

interface BridgeBar {
	readonly id: string;
	readonly label: string;
	readonly startVal: number;
	readonly endVal: number;
	readonly displayValue: number;
	readonly fillToken: string;
	readonly interactiveLeg?: ExecutionAlphaLegItem | undefined;
}

/**
 * 4-leg Model → Paper → Manual Execution Alpha Waterfall bridge chart.
 * Pure SVG with Graphite G account identity + market direction tokens; no inline styles.
 */
export function ExecutionAlphaWaterfall({
	modelReturn,
	paperReturn,
	manualReturn,
	legs,
	identityError,
	selectedLegId = null,
	onSelectLeg,
	testId = "execution-alpha-waterfall",
}: ExecutionAlphaWaterfallProps) {
	const headingId = useId();
	const [hoveredId, setHoveredId] = useState<string | null>(null);

	const bridgeBars = useMemo<readonly BridgeBar[]>(() => {
		const bars: BridgeBar[] = [
			{
				id: "model",
				label: "Model",
				startVal: 0,
				endVal: modelReturn,
				displayValue: modelReturn,
				fillToken: "var(--chart-combo-model)",
			},
		];
		let running = modelReturn;
		for (const leg of legs) {
			const next = running + leg.deltaReturn;
			const fillToken =
				leg.legId === "friction"
					? "var(--chart-combo-paper)"
					: leg.deltaReturn >= 0
						? "var(--market-up-fg)"
						: "var(--market-down-fg)";
			bars.push({
				id: leg.legId,
				label: leg.label,
				startVal: running,
				endVal: next,
				displayValue: leg.deltaReturn,
				fillToken,
				interactiveLeg: leg,
			});
			running = next;
		}
		bars.push({
			id: "manual",
			label: "Manual",
			startVal: 0,
			endVal: manualReturn,
			displayValue: manualReturn,
			fillToken: "var(--chart-combo-manual)",
		});
		return bars;
	}, [legs, manualReturn, modelReturn]);

	const { minVal, maxVal } = useMemo(() => {
		const points = [0, modelReturn, paperReturn, manualReturn];
		for (const bar of bridgeBars) {
			points.push(bar.startVal, bar.endVal);
		}
		let lo = Math.min(...points);
		let hi = Math.max(...points);
		if (Math.abs(hi - lo) < 1e-6) {
			lo -= 0.01;
			hi += 0.01;
		} else {
			const pad = (hi - lo) * 0.14;
			lo -= pad;
			hi += pad;
		}
		return { minVal: lo, maxVal: hi };
	}, [bridgeBars, manualReturn, modelReturn, paperReturn]);

	const toY = (val: number) => PAD_TOP + ((maxVal - val) / (maxVal - minVal)) * PLOT_HEIGHT;
	const zeroY = toY(0);
	const slotWidth = (CHART_WIDTH - PAD_X * 2) / Math.max(bridgeBars.length, 1);
	const barWidth = Math.min(68, slotWidth * 0.62);

	const activeLeg =
		legs.find((leg) => leg.legId === hoveredId) ?? legs.find((leg) => leg.legId === selectedLegId) ?? null;
	const totalGap = manualReturn - modelReturn;
	const reconciles = Math.abs(identityError) <= 1e-6;

	return (
		<section
			aria-labelledby={headingId}
			data-testid={testId}
			className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-3"
		>
			<div className="flex flex-wrap items-baseline justify-between gap-2 border-b border-(--color-border-subtle) pb-2">
				<div>
					<h3 id={headingId} className="text-sm font-semibold text-(--color-foreground)">
						Model → Paper → Manual 四腿执行 Alpha 瀑布
					</h3>
					<p className="mt-0.5 text-xs text-(--color-foreground-secondary)">
						点击任意执行腿联动筛选下方成交表 · 恒等式 ΔManual−Model = {formatSignedPct(totalGap)}
					</p>
				</div>
				<div className="flex flex-wrap items-center gap-3 font-data text-xs tabular-nums">
					<span className="inline-flex items-center gap-1 text-(--color-foreground)">
						<span className="inline-block h-2 w-2 rounded-full bg-(--chart-combo-model)" aria-hidden="true" />
						Model {formatSignedPct(modelReturn)}
					</span>
					<span className="inline-flex items-center gap-1 text-(--color-foreground)">
						<span className="inline-block h-2 w-2 rounded-full bg-(--chart-combo-paper)" aria-hidden="true" />
						Paper {formatSignedPct(paperReturn)}
					</span>
					<span className="inline-flex items-center gap-1 text-(--color-foreground)">
						<span className="inline-block h-2 w-2 rounded-full bg-(--chart-combo-manual)" aria-hidden="true" />
						Manual {formatSignedPct(manualReturn)}
					</span>
					<span
						data-testid={`${testId}-reconcile`}
						className={`rounded-(--radius-sm) border px-1.5 py-0.5 text-xs ${
							reconciles
								? "border-(--color-border-subtle) bg-(--color-surface-strip) text-(--color-foreground-secondary)"
								: "border-(--risk-critical-fg) bg-(--risk-critical-bg) text-(--risk-critical-fg)"
						}`}
					>
						{reconciles ? "对平" : `误差 ${formatSignedBps(identityError)}`}
					</span>
				</div>
			</div>

			<div className="relative mt-2 overflow-x-auto">
				<svg
					viewBox={`0 0 ${CHART_WIDTH} ${CHART_HEIGHT}`}
					className="h-52 w-full min-w-[460px]"
					role="img"
					aria-label="四腿执行 Alpha 瀑布图"
				>
					<line
						x1={PAD_X}
						x2={CHART_WIDTH - PAD_X}
						y1={zeroY}
						y2={zeroY}
						stroke="var(--chart-zero-line)"
						strokeWidth={1}
						strokeDasharray="3 3"
					/>
					{bridgeBars.map((bar, index) => {
						const centerX = PAD_X + slotWidth * index + slotWidth / 2;
						const x = centerX - barWidth / 2;
						const y1 = toY(bar.startVal);
						const y2 = toY(bar.endVal);
						const rectY = Math.min(y1, y2);
						const rectH = Math.max(4, Math.abs(y2 - y1));
						const isSelected = bar.interactiveLeg !== undefined && selectedLegId === bar.interactiveLeg.legId;
						const isHovered = hoveredId === bar.id;
						const nextBar = bridgeBars[index + 1];
						const connectorY = toY(bar.endVal);
						const nextCenterX = PAD_X + slotWidth * (index + 1) + slotWidth / 2;

						return (
							<g key={bar.id}>
								{nextBar && index < bridgeBars.length - 2 && (
									<line
										x1={x + barWidth}
										x2={nextCenterX - barWidth / 2}
										y1={connectorY}
										y2={connectorY}
										stroke="var(--chart-axis-line)"
										strokeWidth={1}
										strokeDasharray="2 2"
									/>
								)}
								<g data-testid={bar.interactiveLeg ? `${testId}-svg-${bar.id}` : `${testId}-bar-${bar.id}`}>
									<rect
										x={x}
										y={rectY}
										width={barWidth}
										height={rectH}
										rx={2}
										fill={bar.fillToken}
										fillOpacity={isSelected || isHovered ? 1 : 0.86}
										stroke={isSelected ? "var(--border-focus)" : "none"}
										strokeWidth={isSelected ? 2 : 0}
									/>
									<text
										x={centerX}
										y={Math.max(14, rectY - 6)}
										textAnchor="middle"
										fill="var(--text-primary)"
										fontSize={11}
										className="font-data tabular-nums"
									>
										{formatSignedPct(bar.displayValue)}
									</text>
									<text
										x={centerX}
										y={CHART_HEIGHT - 14}
										textAnchor="middle"
										fill="var(--text-secondary)"
										fontSize={11}
									>
										{bar.label}
									</text>
								</g>
							</g>
						);
					})}
				</svg>
				{onSelectLeg && (
					<div className="pointer-events-none absolute inset-0 grid min-w-[460px] grid-cols-6 px-4 py-3">
						{bridgeBars.map((bar) => {
							const leg = bar.interactiveLeg;
							if (!leg) return <span key={`hit-${bar.id}`} aria-hidden="true" />;
							const isSelected = selectedLegId === leg.legId;
							return (
								<button
									key={`hit-${bar.id}`}
									type="button"
									data-testid={`${testId}-svg-hit-${leg.legId}`}
									aria-label={`点击瀑布柱筛选 ${leg.label}`}
									aria-pressed={isSelected}
									onClick={() => onSelectLeg(isSelected ? null : leg.legId)}
									onMouseEnter={() => setHoveredId(leg.legId)}
									onMouseLeave={() => setHoveredId((prev) => (prev === leg.legId ? null : prev))}
									onFocus={() => setHoveredId(leg.legId)}
									onBlur={() => setHoveredId((prev) => (prev === leg.legId ? null : prev))}
									className="pointer-events-auto h-full w-full cursor-pointer rounded-xs bg-transparent focus-visible:outline-2 focus-visible:outline-(--border-focus)"
								/>
							);
						})}
					</div>
				)}
			</div>

			<div className="mt-2 grid grid-cols-2 gap-1.5 sm:grid-cols-4">
				{legs.map((leg) => {
					const isSelected = selectedLegId === leg.legId;
					const handleToggle = () => {
						if (!onSelectLeg) return;
						onSelectLeg(isSelected ? null : leg.legId);
					};
					return (
						<button
							key={leg.legId}
							type="button"
							data-testid={`${testId}-bar-${leg.legId}`}
							aria-pressed={isSelected}
							onClick={handleToggle}
							onMouseEnter={() => setHoveredId(leg.legId)}
							onMouseLeave={() => setHoveredId((prev) => (prev === leg.legId ? null : prev))}
							onFocus={() => setHoveredId(leg.legId)}
							onBlur={() => setHoveredId((prev) => (prev === leg.legId ? null : prev))}
							onKeyDown={(event) => {
								if (event.key === "Enter" || event.key === " ") {
									event.preventDefault();
									handleToggle();
								}
							}}
							className={`flex items-center justify-between gap-2 rounded-(--radius-sm) border px-2.5 py-1.5 text-left text-xs transition-colors focus-visible:outline-2 focus-visible:outline-(--border-focus) ${
								isSelected
									? "border-(--border-focus) bg-(--color-interaction-active-bg) text-(--color-foreground)"
									: "border-(--color-border-subtle) bg-(--color-surface-strip) text-(--color-foreground-secondary) hover:bg-(--color-interaction-hover-subtle-bg)"
							}`}
						>
							<span className="font-medium text-(--color-foreground)">{leg.label}</span>
							<span className="font-data tabular-nums">{formatSignedPct(leg.deltaReturn)}</span>
						</button>
					);
				})}
			</div>

			<div className="mt-2 flex flex-wrap items-center justify-between gap-2 rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) px-3 py-2 text-xs">
				{activeLeg ? (
					<>
						<div className="flex flex-wrap items-center gap-2 text-(--color-foreground)">
							<span className="font-semibold">{activeLeg.label}</span>
							<span className="font-data tabular-nums text-(--color-foreground-secondary)">
								{formatSignedPct(activeLeg.deltaReturn)} ({formatSignedBps(activeLeg.deltaReturn)})
							</span>
							<span className="text-(--color-foreground-secondary)">
								关联成交 {activeLeg.linkedTradeIds.length} 笔 · 否决 {activeLeg.linkedVetoIds.length} 条
							</span>
							{activeLeg.detailNote && (
								<span className="text-(--color-foreground-secondary)">· {activeLeg.detailNote}</span>
							)}
						</div>
						{selectedLegId && onSelectLeg && (
							<button
								type="button"
								onClick={() => onSelectLeg(null)}
								className="rounded-(--radius-sm) border border-(--color-border-subtle) px-2 py-0.5 text-xs text-(--color-foreground) hover:bg-(--color-interaction-hover-subtle-bg) focus-visible:outline-2 focus-visible:outline-(--border-focus)"
							>
								清除筛选
							</button>
						)}
					</>
				) : (
					<span className="text-(--color-foreground-secondary)">
						悬停或点击摩擦 / 择时 / 否决 / 主观覆盖与离场柱体，可查看明细并交叉过滤成交表。
					</span>
				)}
			</div>
		</section>
	);
}
