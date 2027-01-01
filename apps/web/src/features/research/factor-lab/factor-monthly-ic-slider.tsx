import { useEffect, useMemo, useRef, useState } from "react";
import { toDisplayRegime } from "@/entities/query-clock";
import type { FactorEvaluateResult } from "../api/factor-lab";

type MonthlyIcPoint = FactorEvaluateResult["monthlyIc"][number];

export interface MonthlyIcObservation {
	readonly ym: string;
	readonly meanIc: number;
	readonly days: number;
	readonly regime: string;
	readonly regimeReason: string | null;
	readonly benchmarkReturn: number | null;
	readonly benchmarkMaxDrawdown: number | null;
	readonly q4Return: number | null;
	readonly q5Return: number | null;
	readonly ruleVersion: string | null;
}

export interface FactorMonthlyIcSliderProps {
	readonly monthlyIc: readonly MonthlyIcPoint[];
	readonly regimeNames: readonly string[];
	readonly regimeHighlight: string | null;
	readonly observationMonth: string | null;
	readonly hoverMonth?: string | null;
	readonly onHoverMonth?: (month: string | null) => void;
	readonly onPinMonth?: (month: string | null) => void;
	readonly pinnedMonth?: string | null;
	readonly onObservationMonthChange: (ym: string) => void;
	readonly autoFocusTargetMonth?: string | null | undefined;
}

const DEFAULT_SVG_W = 640;
const SVG_H = 72;
const PAD_X = 24;
const PAD_TOP = 8;
const PAD_BOTTOM = 24;
const PLOT_H = SVG_H - PAD_TOP - PAD_BOTTOM;

function pad2(n: number): string {
	return String(n).padStart(2, "0");
}

function formatSigned(v: number): string {
	const sign = v > 0 ? "+" : v < 0 ? "−" : "";
	return `${sign}${Math.abs(v).toFixed(3)}`;
}

/**
 * Derive deterministic monthly observations with regime tags so Axis 1 (Regime Highlight Band)
 * and Axis 2 (Observation Month Cursor) operate independently without resetting each other.
 */
export function buildMonthlyIcObservations(
	monthlyIc: readonly MonthlyIcPoint[],
	_regimeNames?: readonly string[],
): readonly MonthlyIcObservation[] {
	const sorted = [...monthlyIc].sort((a, b) => (a.year !== b.year ? a.year - b.year : a.month - b.month));
	return sorted.map((pt) => {
		const ym = `${pt.year}-${pad2(pt.month)}`;
		return {
			ym,
			meanIc: pt.meanIc,
			days: pt.days,
			regime: toDisplayRegime(pt.regime),
			regimeReason: pt.regimeReason ?? null,
			benchmarkReturn: pt.benchmarkReturn ?? null,
			benchmarkMaxDrawdown: pt.benchmarkMaxDrawdown ?? null,
			q4Return: pt.q4Return ?? null,
			q5Return: pt.q5Return ?? null,
			ruleVersion: pt.ruleVersion ?? null,
		};
	});
}

/**
 * Single-Stop ARIA `slider` Monthly IC Keyboard Navigator (US 20):
 * - Entire chart occupies strictly ONE tab stop (`role="slider"` + `tabIndex={0}`)
 * - `ArrowLeft` / `ArrowRight` / `Home` / `End` step months cleanly
 * - `Tab` exits chart immediately without trapping arrow keys
 * - Supports `?month=YYYY-MM` auto-focus and preserves exact element focus across Cmd+K -> Esc
 */
export function FactorMonthlyIcSlider({
	monthlyIc,
	regimeNames,
	regimeHighlight,
	observationMonth,
	hoverMonth,
	onHoverMonth,
	onPinMonth,
	pinnedMonth,
	onObservationMonthChange,
	autoFocusTargetMonth = null,
}: FactorMonthlyIcSliderProps) {
	const sliderRef = useRef<HTMLDivElement | null>(null);
	const autoFocusedMonthRef = useRef<string | null>(null);
	const [svgWidth, setSvgWidth] = useState(DEFAULT_SVG_W);

	useEffect(() => {
		const el = sliderRef.current;
		if (!el) return;
		const measure = () => {
			const w = el.getBoundingClientRect().width;
			if (w > 120) setSvgWidth(Math.max(240, Math.round(w - 8)));
		};
		measure();
		if (typeof ResizeObserver === "undefined") return;
		const observer = new ResizeObserver(measure);
		observer.observe(el);
		return () => observer.disconnect();
	}, []);

	const observations = useMemo(() => buildMonthlyIcObservations(monthlyIc, regimeNames), [monthlyIc, regimeNames]);

	const activeIndex = useMemo(() => {
		if (observations.length === 0) return -1;
		const selected = hoverMonth ?? observationMonth;
		if (selected) {
			const idx = observations.findIndex((o) => o.ym === selected);
			if (idx >= 0) return idx;
		}
		return observations.length - 1;
	}, [hoverMonth, observationMonth, observations]);

	const pinned = observations.find((o) => o.ym === pinnedMonth);
	const activeObs = activeIndex >= 0 ? observations[activeIndex] : null;

	// Focus slider immediately when arriving via ?month=YYYY-MM (Today card or Cmd+K jump)
	useEffect(() => {
		if (!autoFocusTargetMonth || observations.length === 0) return;
		if (autoFocusedMonthRef.current === autoFocusTargetMonth) return;
		const matched = observations.find((o) => o.ym === autoFocusTargetMonth);
		if (!matched) return;
		autoFocusedMonthRef.current = autoFocusTargetMonth;
		if (observationMonth !== matched.ym) {
			onObservationMonthChange(matched.ym);
		}
		sliderRef.current?.focus({ preventScroll: true });
	}, [autoFocusTargetMonth, observationMonth, observations, onObservationMonthChange]);

	if (observations.length === 0 || !activeObs) {
		return <p>暂无有效月份</p>;
	}

	const maxAbs = Math.max(0.05, ...observations.map((o) => Math.abs(o.meanIc)));
	const zeroY = PAD_TOP + PLOT_H / 2;
	const slotW = (svgWidth - PAD_X * 2) / observations.length;
	const barW = Math.min(28, Math.max(3, slotW * 0.62));
	const labelEvery = Math.max(1, Math.ceil(52 / slotW));

	const stepTo = (nextIdx: number) => {
		const clamped = Math.max(0, Math.min(observations.length - 1, nextIdx));
		const next = observations[clamped];
		if (next) {
			onHoverMonth?.(null);
			onObservationMonthChange(next.ym);
		}
	};

	return (
		<section
			aria-label="月度 Rank IC 单停靠点键盘观察条"
			className="rounded-(--radius-4) border border-(--border-subtle) bg-(--surface-panel-base) px-2.5 py-1.5"
		>
			<div className="mb-1 flex flex-wrap items-center justify-between gap-2 text-xs">
				<div className="flex flex-wrap items-center gap-2">
					<h3 className="font-semibold text-(--text-primary)">月度 Rank IC</h3>
					{regimeHighlight && (
						<span
							data-testid="factor-monthly-regime-band-badge"
							className="rounded-(--radius-2) border border-(--status-warn-fg)/40 bg-(--status-warn-bg) px-1.5 py-0.5 text-xs text-(--status-warn-fg)"
						>
							环境色带：{regimeHighlight}
						</span>
					)}
				</div>
				<div
					data-testid="factor-monthly-ic-readout"
					className="flex flex-wrap items-baseline gap-x-2 font-data text-xs text-(--text-secondary) tabular-nums"
				>
					<strong className="text-(--text-primary)">
						{hoverMonth === activeObs.ym ? "悬停" : activeObs.ym === observationMonth ? "观察月" : "预览"}{" "}
						{activeObs.ym} IC {formatSigned(activeObs.meanIc)}
					</strong>
					<span>
						({activeObs.days}日 · {activeObs.regime})
					</span>
					{pinned && (
						<span>
							已固定 {pinned.ym} IC {formatSigned(pinned.meanIc)}
						</span>
					)}
				</div>
			</div>

			<div
				ref={sliderRef}
				role="slider"
				tabIndex={0}
				data-testid="factor-monthly-ic-slider"
				aria-label="月度 Rank IC 观察月份"
				aria-valuemin={0}
				aria-valuemax={observations.length - 1}
				aria-valuenow={activeIndex}
				aria-valuetext={`${activeObs.ym} Rank IC ${formatSigned(activeObs.meanIc)} · ${activeObs.regime}`}
				onKeyDown={(event) => {
					if (event.key === "ArrowLeft") {
						event.preventDefault();
						event.stopPropagation();
						stepTo(activeIndex - 1);
					} else if (event.key === "ArrowRight") {
						event.preventDefault();
						event.stopPropagation();
						stepTo(activeIndex + 1);
					} else if (event.key === "Home") {
						event.preventDefault();
						event.stopPropagation();
						stepTo(0);
					} else if (event.key === "End") {
						event.preventDefault();
						event.stopPropagation();
						stepTo(observations.length - 1);
					}
				}}
				onPointerMove={(event) => {
					const el = event.target;
					if (el instanceof Element)
						onHoverMonth?.(el.closest("[data-month-ym]")?.getAttribute("data-month-ym") ?? null);
				}}
				onPointerLeave={() => onHoverMonth?.(null)}
				onClick={(event) => {
					const ym =
						event.target instanceof Element
							? event.target.closest("[data-month-ym]")?.getAttribute("data-month-ym")
							: null;
					if (ym) {
						onHoverMonth?.(null);
						onObservationMonthChange(ym);
						sliderRef.current?.focus({ preventScroll: true });
					}
				}}
				className="cursor-pointer rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-canvas) p-1 focus-visible:outline-2 focus-visible:outline-(--border-focus)"
			>
				<svg
					viewBox={`0 0 ${svgWidth} ${SVG_H}`}
					width="100%"
					height={SVG_H}
					className="block w-full"
					aria-hidden="true"
				>
					<line
						x1={PAD_X}
						x2={svgWidth - PAD_X}
						y1={zeroY}
						y2={zeroY}
						stroke="var(--chart-zero-line)"
						strokeWidth={1}
					/>
					{observations.map((obs, idx) => {
						const slotX = PAD_X + idx * slotW;
						const centerX = slotX + slotW / 2;
						const isActive = idx === activeIndex;
						const inHighlightedRegime = Boolean(regimeHighlight && obs.regime === regimeHighlight);
						const h = obs.meanIc === 0 ? 0 : Math.max(1, (Math.abs(obs.meanIc) / maxAbs) * (PLOT_H / 2 - 4));
						const y = obs.meanIc >= 0 ? zeroY - h : zeroY;
						const fill = obs.meanIc >= 0 ? "var(--st-p3)" : "var(--st-n3)";
						return (
							<g key={obs.ym}>
								{inHighlightedRegime && (
									<rect
										data-testid={`factor-regime-band-${obs.ym}`}
										x={slotX + 1}
										y={PAD_TOP - 6}
										width={Math.max(4, slotW - 2)}
										height={PLOT_H + 10}
										rx={2}
										fill="var(--chart-risk-band)"
									/>
								)}
								{isActive && (
									<line
										x1={centerX}
										x2={centerX}
										y1={PAD_TOP - 8}
										y2={SVG_H - PAD_BOTTOM + 4}
										stroke="var(--border-focus)"
										strokeWidth={1.5}
										strokeDasharray="2 2"
									/>
								)}
								<rect
									x={centerX - barW / 2}
									y={y}
									width={barW}
									height={h}
									rx={1.5}
									fill={fill}
									stroke={isActive ? "var(--border-focus)" : "none"}
									strokeWidth={isActive ? 1.5 : 0}
								/>
								{(isActive || (idx % labelEvery === 0 && Math.abs(idx - activeIndex) >= labelEvery)) && (
									<text
										x={centerX}
										y={SVG_H - 6}
										textAnchor="middle"
										fill={isActive ? "var(--text-primary)" : "var(--text-tertiary)"}
										fontSize={12}
										fontWeight={isActive ? 700 : 400}
										className="font-data"
									>
										{obs.ym.slice(2)}
									</text>
								)}
								<rect
									x={slotX}
									y={0}
									width={slotW}
									height={SVG_H}
									fill="transparent"
									data-month-ym={obs.ym}
									className="cursor-pointer"
								/>
							</g>
						);
					})}
				</svg>
			</div>
			<div className="flex min-h-6 flex-wrap items-center gap-x-2 text-xs text-(--text-secondary)">
				{onPinMonth && (
					<>
						{!pinnedMonth && <span>未固定对照月</span>}
						<button
							type="button"
							onClick={() => onPinMonth(pinnedMonth ? null : activeObs.ym)}
							className="min-h-6 rounded-(--radius-2) border border-(--border-default) px-2 text-(--text-link) hover:bg-(--interaction-hover-subtle-bg)"
						>
							{pinnedMonth ? `取消固定 ${pinnedMonth}` : `固定 ${activeObs.ym}`}
						</button>
					</>
				)}
				<span>← → 浏览 · Home / End 首尾</span>
			</div>
		</section>
	);
}
