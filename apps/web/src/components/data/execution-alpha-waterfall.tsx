import { type Ref, useEffect, useId, useMemo, useRef, useState } from "react";
import { createLinearScale } from "./vis-primitives/scales";

export type ExecutionAlphaLegId = "friction" | "timing" | "veto" | "override_exit" | "unexplained_residual";

export type ExecutionAlphaStepId =
	| "model"
	| "friction"
	| "paper"
	| "timing"
	| "veto"
	| "override_exit"
	| "unexplained_residual"
	| "manual";

export interface ExecutionAlphaLegItem {
	readonly legId: ExecutionAlphaLegId;
	readonly label: string;
	readonly deltaReturn: number;
	readonly linkedTradeIds: readonly string[];
	readonly linkedVetoIds: readonly string[];
	readonly detailNote: string;
}

export interface ExecutionAlphaStepItem {
	readonly stepIndex: number;
	readonly stepId: ExecutionAlphaStepId;
	readonly stepKind: "anchor" | "delta";
	readonly label: string;
	readonly startValue: number;
	readonly endValue: number;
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
	readonly steps?: readonly ExecutionAlphaStepItem[] | undefined;
	readonly identityError: number;
	readonly modelBasis?: string | undefined;
	readonly vetoCounterfactualRule?: string | undefined;
	readonly vetoCoverageText?: string | undefined;
	readonly selectedLegId?: ExecutionAlphaLegId | null | undefined;
	readonly onSelectLeg?: ((legId: ExecutionAlphaLegId | null) => void) | undefined;
	readonly trackRef?: Ref<HTMLDivElement>;
	readonly enterEvidence?: () => boolean;
	readonly activeStepId?: ExecutionAlphaStepId | null | undefined;
	readonly onSelectStep?: ((stepId: ExecutionAlphaStepId) => void) | undefined;
	readonly testId?: string | undefined;
}

const SHORT_AXIS_LABELS: Readonly<Record<string, string>> = {
	model: "Model",
	friction: "摩擦",
	paper: "Paper",
	timing: "择时",
	veto: "主动否决",
	override_exit: "覆盖",
	unexplained_residual: "残差",
	manual: "Manual",
};

const PILL_SHORT_LABELS: Readonly<Record<string, string>> = {
	friction: "执行摩擦",
	timing: "择时价差",
	veto: "主动否决",
	override_exit: "主观覆盖",
	unexplained_residual: "未解释残差",
};

function shortAxisLabel(id: string, fullLabel: string): string {
	return SHORT_AXIS_LABELS[id] ?? (fullLabel.length > 4 ? `${fullLabel.slice(0, 3)}…` : fullLabel);
}

export function formatVetoCounterfactualRuleZh(rule: string): string {
	if (rule === "next_open_to_hold_horizon") return "按次日开盘至持有期末重算";
	const match = /^T\+(\d+)\s+trading_days\s+close\s*\(clamped to end_date\);\s*paper_parity_costs\(([^)]+)\)/i.exec(
		rule.trim(),
	);
	if (!match) return rule;
	const horizon = match[1];
	const paramsRaw = match[2] ?? "";
	const kv = new Map<string, string>();
	for (const part of paramsRaw.split(",")) {
		const [k, v] = part.split("=").map((s) => s.trim());
		if (k && v !== undefined) kv.set(k, v);
	}
	const costParts: string[] = [];
	const slip = kv.get("slippage_bps");
	if (slip !== undefined) costParts.push(`滑点 ${slip} bps`);
	const comm = kv.get("commission");
	if (comm !== undefined) costParts.push(`佣金 ${comm}`);
	const stamp = kv.get("stamp_duty");
	if (stamp !== undefined) costParts.push(`印花税 ${stamp}`);
	const transfer = kv.get("transfer_fee");
	if (transfer !== undefined) costParts.push(`过户费 ${transfer}`);
	if (kv.get("etf_tax_exempt")?.toLowerCase() === "true") costParts.push("ETF 免印花税");
	return `按 T+${horizon} 交易日收盘重算（受复盘截止日截断）；模拟盘同口径计费（${costParts.join("、")}）`;
}

function isInteractiveLegId(id: string): id is ExecutionAlphaLegId {
	return (
		id === "friction" || id === "timing" || id === "veto" || id === "override_exit" || id === "unexplained_residual"
	);
}

function formatSignedPct(fraction: number, unit: "%" | " pp" | " 个百分点" = "%"): string {
	const pct = fraction * 100;
	const sign = pct > 0 ? "+" : pct < 0 ? "−" : "";
	return `${sign}${Math.abs(pct).toFixed(2)}${unit}`;
}

function formatSignedBps(fraction: number): string {
	const bps = fraction * 10_000;
	const sign = bps > 0 ? "+" : bps < 0 ? "−" : "";
	return `${sign}${Math.abs(bps).toFixed(1)} bps`;
}

const CHART_WIDTH = 760;
const MIN_CHART_WIDTH = 640;
const CHART_HEIGHT = 240;
const PAD_TOP = 32;
const PAD_BOTTOM = 48;
const PAD_X = 24;
const PLOT_HEIGHT = CHART_HEIGHT - PAD_TOP - PAD_BOTTOM;

interface BridgeBar {
	readonly id: string;
	readonly axisLabel: string;
	readonly fullLabel: string;
	readonly isAnchor: boolean;
	readonly startVal: number;
	readonly endVal: number;
	readonly displayValue: number;
	readonly fillToken: string;
	readonly interactiveLeg?: ExecutionAlphaLegItem | undefined;
}

function fillTokenForBar(id: string, deltaReturn: number): string {
	if (id === "model") return "var(--chart-combo-model)";
	if (id === "paper") return "var(--chart-combo-paper)";
	if (id === "manual") return "var(--chart-combo-manual)";
	if (id === "friction") return "var(--chart-combo-paper)";
	if (id === "unexplained_residual") return "var(--color-foreground-tertiary)";
	return deltaReturn >= 0 ? "var(--market-up-fg)" : "var(--market-down-fg)";
}

/**
 * 8-step closed Model → Paper → Manual Execution Alpha Waterfall bridge chart.
 * Bars and interactive hitboxes share identical SVG <g> coordinates (zero viewport drift).
 */
export function ExecutionAlphaWaterfall({
	modelReturn,
	paperReturn,
	manualReturn,
	legs,
	steps,
	identityError,
	modelBasis,
	vetoCounterfactualRule,
	vetoCoverageText,
	selectedLegId = null,
	onSelectLeg,
	activeStepId = null,
	onSelectStep,
	trackRef,
	enterEvidence,
	testId = "execution-alpha-waterfall",
}: ExecutionAlphaWaterfallProps) {
	const headingId = useId();
	const internalTrackRef = useRef<HTMLDivElement | null>(null);
	const svgHostRef = useRef<HTMLDivElement | null>(null);
	const [containerWidth, setContainerWidth] = useState(CHART_WIDTH);
	const [hoveredId, setHoveredId] = useState<string | null>(null);
	const [internalStepIndex, setInternalStepIndex] = useState(0);

	useEffect(() => {
		const el = svgHostRef.current;
		if (!el) return;
		const measure = () => {
			const next = Math.round(el.getBoundingClientRect().width);
			if (next >= 240) setContainerWidth(next);
		};
		measure();
		if (typeof ResizeObserver === "undefined") return;
		const observer = new ResizeObserver(measure);
		observer.observe(el);
		return () => observer.disconnect();
	}, []);

	const bridgeBars = useMemo<readonly BridgeBar[]>(() => {
		const legById = new Map(legs.map((leg) => [leg.legId, leg]));

		if (steps && steps.length > 0) {
			return [...steps]
				.sort((a, b) => a.stepIndex - b.stepIndex)
				.map((step) => {
					const interactiveLeg = isInteractiveLegId(step.stepId)
						? (legById.get(step.stepId) ?? {
								legId: step.stepId,
								label: step.label,
								deltaReturn: step.deltaReturn,
								linkedTradeIds: step.linkedTradeIds,
								linkedVetoIds: step.linkedVetoIds,
								detailNote: step.detailNote,
							})
						: undefined;
					return {
						id: step.stepId,
						axisLabel: shortAxisLabel(step.stepId, step.label),
						fullLabel: step.label,
						isAnchor: step.stepKind === "anchor",
						startVal: step.startValue,
						endVal: step.endValue,
						displayValue: step.stepKind === "anchor" ? step.endValue : step.deltaReturn,
						fillToken: fillTokenForBar(step.stepId, step.deltaReturn),
						interactiveLeg,
					};
				});
		}

		const bars: BridgeBar[] = [
			{
				id: "model",
				axisLabel: "Model",
				fullLabel: "Model 理论收益",
				isAnchor: true,
				startVal: 0,
				endVal: modelReturn,
				displayValue: modelReturn,
				fillToken: "var(--chart-combo-model)",
			},
		];
		let running = modelReturn;
		let paperInserted = false;
		for (const leg of legs) {
			const next = running + leg.deltaReturn;
			bars.push({
				id: leg.legId,
				axisLabel: shortAxisLabel(leg.legId, leg.label),
				fullLabel: leg.label,
				isAnchor: false,
				startVal: running,
				endVal: next,
				displayValue: leg.deltaReturn,
				fillToken: fillTokenForBar(leg.legId, leg.deltaReturn),
				interactiveLeg: leg,
			});
			running = next;
			if (leg.legId === "friction") {
				bars.push({
					id: "paper",
					axisLabel: "Paper",
					fullLabel: "Paper 模拟收益",
					isAnchor: true,
					startVal: 0,
					endVal: paperReturn,
					displayValue: paperReturn,
					fillToken: "var(--chart-combo-paper)",
				});
				running = paperReturn;
				paperInserted = true;
			}
		}
		if (!paperInserted) {
			bars.push({
				id: "paper",
				axisLabel: "Paper",
				fullLabel: "Paper 模拟收益",
				isAnchor: true,
				startVal: 0,
				endVal: paperReturn,
				displayValue: paperReturn,
				fillToken: "var(--chart-combo-paper)",
			});
		}
		bars.push({
			id: "manual",
			axisLabel: "Manual",
			fullLabel: "Manual 实盘收益",
			isAnchor: true,
			startVal: 0,
			endVal: manualReturn,
			displayValue: manualReturn,
			fillToken: "var(--chart-combo-manual)",
		});
		return bars;
	}, [legs, manualReturn, modelReturn, paperReturn, steps]);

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

	const yScale = useMemo(
		() => createLinearScale({ domain: [minVal, maxVal], range: [PAD_TOP + PLOT_HEIGHT, PAD_TOP] }),
		[minVal, maxVal],
	);
	const viewWidth = Math.max(MIN_CHART_WIDTH, containerWidth);
	const toY = (val: number) => yScale(val);
	const zeroY = toY(0);
	const slotWidth = (viewWidth - PAD_X * 2) / Math.max(bridgeBars.length, 1);
	const barWidth = Math.min(68, slotWidth * 0.62);

	const resolvedStepIndex = useMemo(() => {
		if (bridgeBars.length === 0) return 0;
		if (activeStepId) {
			const idx = bridgeBars.findIndex((b) => b.id === activeStepId);
			if (idx >= 0) return idx;
		}
		if (selectedLegId) {
			const idx = bridgeBars.findIndex((b) => b.id === selectedLegId);
			if (idx >= 0) return idx;
		}
		return Math.max(0, Math.min(bridgeBars.length - 1, internalStepIndex));
	}, [activeStepId, bridgeBars, internalStepIndex, selectedLegId]);

	const focusedBar = bridgeBars[resolvedStepIndex] ?? bridgeBars[0];

	const moveStepTo = (nextIdx: number) => {
		if (bridgeBars.length === 0) return;
		const clamped = Math.max(0, Math.min(bridgeBars.length - 1, nextIdx));
		// Clear resting hover/focus preview so keyboard stepping always updates the bottom summary immediately.
		setHoveredId(null);
		setInternalStepIndex(clamped);
		const target = bridgeBars[clamped];
		if (!target) return;
		onSelectStep?.(target.id as ExecutionAlphaStepId);
		if (target.interactiveLeg) {
			onSelectLeg?.(target.interactiveLeg.legId);
		} else {
			onSelectLeg?.(null);
		}
	};

	const activeLeg =
		legs.find((leg) => leg.legId === hoveredId) ??
		legs.find((leg) => leg.legId === selectedLegId) ??
		focusedBar?.interactiveLeg ??
		null;
	const totalGap = manualReturn - modelReturn;
	const reconciles = Math.abs(identityError) <= 1e-6;

	return (
		<section aria-labelledby={headingId} data-testid={testId} className="min-w-0">
			<div className="flex flex-wrap items-baseline justify-between gap-2 border-b border-(--color-border-subtle) pb-2">
				<div>
					<h2 id={headingId} className="ditto-sec-title text-(--color-foreground)">
						Model → Paper → Manual 8 步闭合执行 Alpha 瀑布
					</h2>
					<p className="mt-0.5 text-xs text-(--color-foreground-secondary)">
						实盘相对模型 {totalGap > 0 ? "+" : ""}
						{(totalGap * 100).toFixed(2)} 个百分点
					</p>
					{modelBasis && (
						<details className="mt-0.5 text-xs text-(--color-foreground-tertiary)">
							<summary className="cursor-pointer select-none hover:text-(--color-foreground-secondary)">
								口径与溯源
							</summary>
							<span className="font-data">{modelBasis}</span>
						</details>
					)}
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

			<div
				ref={(node) => {
					internalTrackRef.current = node;
					if (typeof trackRef === "function") {
						trackRef(node);
					} else if (trackRef) {
						(trackRef as { current: HTMLDivElement | null }).current = node;
					}
				}}
				role="slider"
				tabIndex={0}
				data-testid={`${testId}-kbd-track`}
				aria-label="8 步归因瀑布单停靠点键盘导航（左右方向键切换步骤，Tab 进入证据个案）"
				aria-valuemin={0}
				aria-valuemax={Math.max(0, bridgeBars.length - 1)}
				aria-valuenow={resolvedStepIndex}
				aria-valuetext={
					focusedBar
						? `第 ${resolvedStepIndex + 1} / ${bridgeBars.length} 步：${focusedBar.fullLabel} ${formatSignedPct(focusedBar.displayValue, focusedBar.interactiveLeg ? " 个百分点" : "%")}`
						: "8 步归因瀑布"
				}
				onKeyDown={(event) => {
					if (event.key === "Tab" && !event.shiftKey && enterEvidence?.()) {
						event.preventDefault();
						return;
					}
					if (event.key === "ArrowLeft") {
						event.preventDefault();
						event.stopPropagation();
						moveStepTo(resolvedStepIndex - 1);
					} else if (event.key === "ArrowRight") {
						event.preventDefault();
						event.stopPropagation();
						moveStepTo(resolvedStepIndex + 1);
					} else if (event.key === "Home") {
						event.preventDefault();
						event.stopPropagation();
						moveStepTo(0);
					} else if (event.key === "End") {
						event.preventDefault();
						event.stopPropagation();
						moveStepTo(bridgeBars.length - 1);
					}
				}}
				onClick={(event) => {
					const legId = (event.target as Element | null)?.closest?.("[data-leg-id]")?.getAttribute("data-leg-id");
					if (legId && isInteractiveLegId(legId) && onSelectLeg) {
						onSelectStep?.(legId);
						onSelectLeg(selectedLegId === legId ? null : legId);
					}
				}}
				onMouseMove={(event) => {
					const legId =
						(event.target as Element | null)?.closest?.("[data-leg-id]")?.getAttribute("data-leg-id") ?? null;
					setHoveredId(legId);
				}}
				onMouseLeave={() => setHoveredId(null)}
				className="mt-2 overflow-x-auto rounded-(--radius-sm) focus-visible:outline-2 focus-visible:outline-(--border-focus)"
			>
				<div ref={svgHostRef} className="w-full min-w-0">
					<svg
						width={viewWidth}
						height={CHART_HEIGHT}
						viewBox={`0 0 ${viewWidth} ${CHART_HEIGHT}`}
						className="block"
						data-testid={`${testId}-svg`}
						aria-hidden="true"
					>
						<title>8 步闭合执行 Alpha 瀑布图</title>
						<line
							x1={PAD_X}
							x2={viewWidth - PAD_X}
							y1={zeroY}
							y2={zeroY}
							stroke="var(--chart-zero-line)"
							strokeWidth={1}
							strokeDasharray="3 3"
						/>
						{bridgeBars.map((bar, index) => {
							const slotX = PAD_X + slotWidth * index;
							const centerX = slotX + slotWidth / 2;
							const x = centerX - barWidth / 2;
							const y1 = toY(bar.startVal);
							const y2 = toY(bar.endVal);
							const rectY = Math.min(y1, y2);
							const rectH = Math.max(4, Math.abs(y2 - y1));
							const isNegativeBar = bar.displayValue < 0 || bar.endVal < bar.startVal;
							const valueLabelY = isNegativeBar
								? Math.min(CHART_HEIGHT - 28, rectY + rectH + 14)
								: Math.max(14, rectY - 6);
							const leg = bar.interactiveLeg;
							const isSelected = leg !== undefined && selectedLegId === leg.legId;
							const isHovered = hoveredId === bar.id;
							const nextBar = bridgeBars[index + 1];
							const connectorY = toY(bar.endVal);
							const nextCenterX = PAD_X + slotWidth * (index + 1) + slotWidth / 2;
							const canInteract = Boolean(leg && onSelectLeg);

							return (
								<g key={bar.id}>
									{nextBar && !nextBar.isAnchor && (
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
									{canInteract && leg ? (
										<g data-testid={`${testId}-svg-${bar.id}`}>
											<title>{`${bar.fullLabel}: ${formatSignedPct(bar.displayValue, bar.isAnchor ? "%" : " 个百分点")}`}</title>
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
												y={valueLabelY}
												textAnchor="middle"
												fill="var(--text-primary)"
												fontSize={12}
												className="font-data tabular-nums"
											>
												{formatSignedPct(bar.displayValue, bar.isAnchor ? "%" : " pp")}
											</text>
											<text
												x={centerX}
												y={CHART_HEIGHT - 10}
												textAnchor="middle"
												fill={isSelected || isHovered ? "var(--text-primary)" : "var(--text-secondary)"}
												fontSize={12}
												fontWeight={isSelected ? 600 : 400}
											>
												{bar.axisLabel}
											</text>
											<rect
												x={slotX}
												y={0}
												width={slotWidth}
												height={CHART_HEIGHT}
												fill="transparent"
												data-leg-id={leg.legId}
												data-testid={`${testId}-svg-hit-${leg.legId}`}
												className="cursor-pointer"
											/>
										</g>
									) : (
										<g data-testid={bar.interactiveLeg ? `${testId}-svg-${bar.id}` : `${testId}-bar-${bar.id}`}>
											<title>{`${bar.fullLabel}: ${formatSignedPct(bar.displayValue, bar.isAnchor ? "%" : " 个百分点")}`}</title>
											<rect
												x={x}
												y={rectY}
												width={barWidth}
												height={rectH}
												rx={2}
												fill={bar.fillToken}
												fillOpacity={0.9}
											/>
											<text
												x={centerX}
												y={valueLabelY}
												textAnchor="middle"
												fill="var(--text-primary)"
												fontSize={12}
												className="font-data tabular-nums"
											>
												{formatSignedPct(bar.displayValue, bar.isAnchor ? "%" : " pp")}
											</text>
											<text
												x={centerX}
												y={CHART_HEIGHT - 10}
												textAnchor="middle"
												fill="var(--text-secondary)"
												fontSize={12}
											>
												{bar.axisLabel}
											</text>
										</g>
									)}
								</g>
							);
						})}
					</svg>
				</div>
			</div>

			{vetoCounterfactualRule && (
				<details
					data-testid={`${testId}-veto-rule`}
					className="mt-2 rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) px-2.5 py-1 text-xs text-(--color-foreground-secondary)"
				>
					<summary className="flex cursor-pointer list-none flex-wrap items-center justify-between gap-2 select-none">
						<span>否决反事实口径与覆盖（展开查看）</span>
						{vetoCoverageText && <span className="font-data">{vetoCoverageText}</span>}
					</summary>
					<p className="mt-1 font-data text-(--color-foreground)" title={vetoCounterfactualRule}>
						{formatVetoCounterfactualRuleZh(vetoCounterfactualRule)}
					</p>
				</details>
			)}

			<div className="mt-2 grid grid-cols-2 gap-1 sm:grid-cols-3 lg:grid-cols-5">
				{legs.map((leg) => {
					const isSelected = selectedLegId === leg.legId;
					const pillLabel = PILL_SHORT_LABELS[leg.legId] ?? leg.label;
					const deltaLabel = formatSignedPct(leg.deltaReturn, " pp");
					const handleToggle = () => {
						if (!onSelectLeg) return;
						onSelectStep?.(leg.legId);
						onSelectLeg(isSelected ? null : leg.legId);
					};
					return (
						<button
							key={leg.legId}
							type="button"
							tabIndex={-1}
							data-testid={`${testId}-bar-${leg.legId}`}
							aria-pressed={isSelected}
							aria-label={`${leg.label} ${deltaLabel}`}
							title={`${leg.label} ${deltaLabel}`}
							onClick={handleToggle}
							onMouseEnter={() => setHoveredId(leg.legId)}
							onMouseLeave={() => setHoveredId((prev) => (prev === leg.legId ? null : prev))}
							onFocus={() => setHoveredId(leg.legId)}
							onBlur={() => setHoveredId((prev) => (prev === leg.legId ? null : prev))}
							onKeyDown={(event) => {
								if (event.key === "Enter" || event.key === " ") {
									event.preventDefault();
									handleToggle();
								} else if (
									event.key === "ArrowLeft" ||
									event.key === "ArrowRight" ||
									event.key === "Home" ||
									event.key === "End"
								) {
									event.preventDefault();
									event.stopPropagation();
									const baseIdx = bridgeBars.findIndex((b) => b.id === leg.legId);
									const cur = baseIdx >= 0 ? baseIdx : resolvedStepIndex;
									const nextIdx =
										event.key === "Home"
											? 0
											: event.key === "End"
												? bridgeBars.length - 1
												: event.key === "ArrowLeft"
													? cur - 1
													: cur + 1;
									moveStepTo(nextIdx);
									internalTrackRef.current?.focus({ preventScroll: true });
								}
							}}
							className={`flex min-w-0 items-center justify-between gap-1 rounded-(--radius-sm) border px-1.5 py-1 text-left text-xs transition-colors focus-visible:outline-2 focus-visible:outline-(--border-focus) ${
								isSelected
									? "border-(--border-focus) bg-(--color-interaction-active-bg) text-(--color-foreground)"
									: "border-(--color-border-subtle) bg-(--color-surface-strip) text-(--color-foreground-secondary) hover:bg-(--color-interaction-hover-subtle-bg)"
							}`}
						>
							<span className="whitespace-nowrap font-medium text-(--color-foreground)">{pillLabel}</span>
							<span className="shrink-0 whitespace-nowrap font-data tabular-nums">{deltaLabel}</span>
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
								{formatSignedPct(activeLeg.deltaReturn, " 个百分点")} ({formatSignedBps(activeLeg.deltaReturn)})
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
				) : focusedBar ? (
					<div className="flex flex-wrap items-center gap-2 text-(--color-foreground)">
						<span className="font-semibold">{focusedBar.fullLabel}</span>
						<span className="font-data tabular-nums text-(--color-foreground-secondary)">
							{formatSignedPct(focusedBar.displayValue, focusedBar.isAnchor ? "%" : " 个百分点")}
						</span>
						<span className="text-(--color-foreground-secondary)">· 锚点快照（使用左右方向键切换归因步骤）</span>
					</div>
				) : (
					<span className="text-(--color-foreground-secondary)">
						悬停或点击摩擦 / 择时 / 否决 / 主观覆盖 / 残差柱体，可展开完整名称并交叉过滤成交表。
					</span>
				)}
			</div>
		</section>
	);
}
