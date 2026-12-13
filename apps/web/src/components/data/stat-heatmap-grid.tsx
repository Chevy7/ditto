import { useCallback, useId, useMemo, useRef, useState } from "react";

export type StatHeatBucket =
	| "none"
	| "zero"
	| "neg-1"
	| "neg-2"
	| "neg-3"
	| "neg-4"
	| "neg-5"
	| "pos-1"
	| "pos-2"
	| "pos-3"
	| "pos-4"
	| "pos-5";

export interface StatHeatmapCell {
	readonly value: number | null;
	readonly displayText?: string;
	readonly detail?: string;
	readonly badge?: string;
	readonly highlighted?: boolean;
}

export interface StatHeatmapGridProps {
	readonly title: string;
	readonly ariaLabel: string;
	readonly rowLabels: readonly string[];
	readonly colLabels: readonly string[];
	readonly cells: readonly (readonly (StatHeatmapCell | null)[])[];
	readonly rowHeaderLabel?: string;
	readonly maxAbs?: number;
	readonly formatValue?: (value: number) => string;
	readonly activeCell?: { readonly row: number; readonly col: number } | null;
	readonly onSelectCell?: (row: number, col: number, cell: StatHeatmapCell | null) => void;
	readonly legendHint?: string;
	readonly testId?: string;
}

const ZERO_EPSILON = 1e-12;

/**
 * 统计发散色阶映射（物理隔离于市场涨跌红绿，切 CN/Intl 永不翻转）：
 * null/NaN -> none（斜线纹理），严格 0 -> zero（中性灰），正负按分档落 pos-1..5 / neg-1..5。
 */
export function statHeatBucket(value: number | null | undefined, maxAbs: number): StatHeatBucket {
	if (value === null || value === undefined || !Number.isFinite(value)) return "none";
	if (Math.abs(value) <= ZERO_EPSILON) return "zero";
	const scale = maxAbs > ZERO_EPSILON ? maxAbs : 1;
	const ratio = Math.min(1, Math.abs(value) / scale);
	const level = Math.max(1, Math.min(5, Math.ceil(ratio * 5))) as 1 | 2 | 3 | 4 | 5;
	return value > 0 ? (`pos-${level}` as StatHeatBucket) : (`neg-${level}` as StatHeatBucket);
}

function defaultFormatValue(value: number): string {
	const sign = value > 0 ? "+" : value < 0 ? "−" : "";
	return `${sign}${Math.abs(value).toFixed(3)}`;
}

export function StatHeatmapGrid({
	title,
	ariaLabel,
	rowLabels,
	colLabels,
	cells,
	rowHeaderLabel = "行 / 列",
	maxAbs,
	formatValue = defaultFormatValue,
	activeCell,
	onSelectCell,
	legendHint = "统计发散色阶（深蓝负 · 中性灰 0.000 · 暖琥珀正 · 斜线缺失；不随行情红绿翻转）",
	testId,
}: StatHeatmapGridProps) {
	const captionId = useId();
	const buttonRefs = useRef<Map<string, HTMLButtonElement | null>>(new Map());
	const [hoveredCell, setHoveredCell] = useState<{ readonly row: number; readonly col: number } | null>(null);
	const [focusedCell, setFocusedCell] = useState<{ readonly row: number; readonly col: number }>({ row: 0, col: 0 });

	const effectiveMaxAbs = useMemo(() => {
		if (maxAbs !== undefined && Number.isFinite(maxAbs) && maxAbs > ZERO_EPSILON) return maxAbs;
		let peak = 0;
		for (const row of cells) {
			for (const cell of row) {
				if (cell?.value !== null && cell?.value !== undefined && Number.isFinite(cell.value)) {
					peak = Math.max(peak, Math.abs(cell.value));
				}
			}
		}
		return peak > ZERO_EPSILON ? peak : 1;
	}, [cells, maxAbs]);

	const maxRowIdx = Math.max(0, rowLabels.length - 1);
	const maxColIdx = Math.max(0, colLabels.length - 1);
	const clampedFocusedCell = {
		row: Math.max(0, Math.min(maxRowIdx, focusedCell.row)),
		col: Math.max(0, Math.min(maxColIdx, focusedCell.col)),
	};
	const clampedHoveredCell =
		hoveredCell && hoveredCell.row <= maxRowIdx && hoveredCell.col <= maxColIdx ? hoveredCell : null;
	const clampedActiveCell =
		activeCell && activeCell.row <= maxRowIdx && activeCell.col <= maxColIdx ? activeCell : null;

	const inspectTarget =
		clampedHoveredCell ??
		clampedActiveCell ??
		(rowLabels.length > 0 && colLabels.length > 0 ? clampedFocusedCell : null);
	const inspectCell =
		inspectTarget && cells[inspectTarget.row]?.[inspectTarget.col]
			? cells[inspectTarget.row]![inspectTarget.col]!
			: null;

	const moveFocus = useCallback(
		(nextRow: number, nextCol: number) => {
			if (rowLabels.length === 0 || colLabels.length === 0) return;
			const r = Math.max(0, Math.min(rowLabels.length - 1, nextRow));
			const c = Math.max(0, Math.min(colLabels.length - 1, nextCol));
			setFocusedCell({ row: r, col: c });
			buttonRefs.current.get(`${r}:${c}`)?.focus();
		},
		[rowLabels.length, colLabels.length],
	);

	const handleKeyDown = useCallback(
		(row: number, col: number, event: React.KeyboardEvent<HTMLButtonElement>) => {
			if (event.key === "ArrowRight") {
				event.preventDefault();
				moveFocus(row, col + 1);
			} else if (event.key === "ArrowLeft") {
				event.preventDefault();
				moveFocus(row, col - 1);
			} else if (event.key === "ArrowDown") {
				event.preventDefault();
				moveFocus(row + 1, col);
			} else if (event.key === "ArrowUp") {
				event.preventDefault();
				moveFocus(row - 1, col);
			} else if (event.key === "Home") {
				event.preventDefault();
				moveFocus(row, 0);
			} else if (event.key === "End") {
				event.preventDefault();
				moveFocus(row, colLabels.length - 1);
			} else if (event.key === "Enter" || event.key === " ") {
				if (onSelectCell) {
					event.preventDefault();
					onSelectCell(row, col, cells[row]?.[col] ?? null);
				}
			}
		},
		[cells, colLabels.length, moveFocus, onSelectCell],
	);

	if (rowLabels.length === 0 || colLabels.length === 0) {
		return (
			<div
				data-testid={testId}
				data-palette="statistics-diverging"
				className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-4 text-xs text-(--color-foreground-secondary)"
			>
				{title}：暂无可用矩阵数据。
			</div>
		);
	}

	return (
		<section
			aria-labelledby={captionId}
			data-testid={testId}
			data-palette="statistics-diverging"
			className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-3"
		>
			<div className="mb-2 flex flex-wrap items-center justify-between gap-2">
				<h3 id={captionId} className="text-xs font-semibold text-(--color-foreground)">
					{title}
				</h3>
				<div className="flex flex-wrap items-center gap-2 text-xs text-(--color-foreground-secondary)">
					<span className="inline-flex items-center gap-1">
						<span
							aria-hidden="true"
							className="heat-cell inline-block h-2.5 w-2.5 rounded-(--radius-xs)"
							data-heat="neg-4"
						/>
						<span>负值</span>
					</span>
					<span className="inline-flex items-center gap-1">
						<span
							aria-hidden="true"
							className="heat-cell inline-block h-2.5 w-2.5 rounded-(--radius-xs)"
							data-heat="zero"
						/>
						<span>0.000</span>
					</span>
					<span className="inline-flex items-center gap-1">
						<span
							aria-hidden="true"
							className="heat-cell inline-block h-2.5 w-2.5 rounded-(--radius-xs)"
							data-heat="pos-4"
						/>
						<span>正值</span>
					</span>
					<span className="inline-flex items-center gap-1">
						<span
							aria-hidden="true"
							className="heat-cell inline-block h-2.5 w-2.5 rounded-(--radius-xs) border border-(--color-border)"
							data-heat="none"
						/>
						<span>缺失</span>
					</span>
				</div>
			</div>

			<div className="overflow-x-auto">
				<table aria-label={ariaLabel} className="w-full min-w-full border-collapse align-middle">
					<thead>
						<tr className="border-b border-(--color-border)">
							<th
								scope="col"
								className="w-24 px-2 py-1.5 text-left text-xs font-medium text-(--color-foreground-secondary)"
							>
								{rowHeaderLabel}
							</th>
							{colLabels.map((colLabel) => (
								<th
									key={colLabel}
									scope="col"
									className="min-w-14 px-1.5 py-1.5 text-center font-data text-xs font-medium text-(--color-foreground-secondary)"
								>
									{colLabel}
								</th>
							))}
						</tr>
					</thead>
					<tbody>
						{rowLabels.map((rowLabel, rowIdx) => (
							<tr key={rowLabel} className="border-b border-(--color-border-subtle) last:border-b-0">
								<th
									scope="row"
									className="w-24 truncate px-2 py-1 text-left font-data text-xs font-medium text-(--color-foreground)"
									title={rowLabel}
								>
									{rowLabel}
								</th>
								{colLabels.map((colLabel, colIdx) => {
									const cell = cells[rowIdx]?.[colIdx] ?? null;
									const bucket = statHeatBucket(cell?.value ?? null, effectiveMaxAbs);
									const isSelected = clampedActiveCell?.row === rowIdx && clampedActiveCell?.col === colIdx;
									const isRoving = clampedFocusedCell.row === rowIdx && clampedFocusedCell.col === colIdx;
									const text =
										cell?.displayText ??
										(cell?.value !== null && cell?.value !== undefined && Number.isFinite(cell.value)
											? formatValue(cell.value)
											: "—");
									return (
										<td key={`${rowLabel}-${colLabel}`} className="min-w-14 p-0.5">
											<button
												ref={(el) => {
													buttonRefs.current.set(`${rowIdx}:${colIdx}`, el);
												}}
												type="button"
												tabIndex={isRoving ? 0 : -1}
												data-heat={bucket}
												data-selected={isSelected ? "true" : undefined}
												data-highlighted={cell?.highlighted ? "true" : undefined}
												data-testid={testId ? `${testId}-cell-${rowIdx}-${colIdx}` : undefined}
												aria-label={`${rowLabel} × ${colLabel}: ${text}${cell?.detail ? ` (${cell.detail})` : ""}`}
												aria-pressed={onSelectCell ? isSelected : undefined}
												onFocus={() => setFocusedCell({ row: rowIdx, col: colIdx })}
												onMouseEnter={() => setHoveredCell({ row: rowIdx, col: colIdx })}
												onMouseLeave={() => setHoveredCell(null)}
												onClick={() => {
													setFocusedCell({ row: rowIdx, col: colIdx });
													onSelectCell?.(rowIdx, colIdx, cell);
												}}
												onKeyDown={(event) => handleKeyDown(rowIdx, colIdx, event)}
												className={`heat-cell flex h-8 w-full flex-col items-center justify-center rounded-(--radius-xs) border px-1 font-data text-xs tabular-nums transition-colors focus-visible:outline-2 focus-visible:outline-(--border-focus) focus-visible:outline-offset-1 ${
													isSelected
														? "border-(--brand-accent) ring-1 ring-(--brand-accent)"
														: cell?.highlighted
															? "border-(--color-foreground)"
															: "border-(--color-border-subtle)"
												} text-(--color-foreground)`}
											>
												<span className="leading-none">{text}</span>
												{cell?.badge && <span className="mt-0.5 text-xs leading-none opacity-80">{cell.badge}</span>}
											</button>
										</td>
									);
								})}
							</tr>
						))}
					</tbody>
				</table>
			</div>

			<div className="mt-2 flex flex-wrap items-center justify-between gap-2 border-t border-(--color-border-subtle) pt-1.5 text-xs text-(--color-foreground-secondary)">
				<span data-testid={testId ? `${testId}-readout` : undefined} className="font-data tabular-nums">
					{inspectTarget
						? `${rowLabels[inspectTarget.row]} × ${colLabels[inspectTarget.col]}：${
								inspectCell?.value !== null && inspectCell?.value !== undefined && Number.isFinite(inspectCell.value)
									? (inspectCell.displayText ?? formatValue(inspectCell.value))
									: "缺失"
							}${inspectCell?.detail ? ` · ${inspectCell.detail}` : ""}`
						: "悬停或键盘方向键查看单元数值"}
				</span>
				<span>{legendHint}</span>
			</div>
		</section>
	);
}
