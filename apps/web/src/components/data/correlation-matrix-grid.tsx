import { useMemo } from "react";
import { type StatHeatmapCell, StatHeatmapGrid } from "./stat-heatmap-grid";

export interface CorrelationMatrixGridProps {
	readonly factorNames: readonly string[];
	readonly matrix: readonly (readonly (number | null)[])[];
	readonly nDates?: number;
	readonly collinearThreshold?: number;
	readonly title?: string;
	readonly testId?: string;
}

export function CorrelationMatrixGrid({
	factorNames,
	matrix,
	nDates,
	collinearThreshold = 0.7,
	title = "多因子 Spearman 相关性矩阵",
	testId = "correlation-matrix-grid",
}: CorrelationMatrixGridProps) {
	const { cells, highPairs } = useMemo(() => {
		let pairs = 0;
		const grid: StatHeatmapCell[][] = factorNames.map((rowName, r) =>
			factorNames.map((colName, c) => {
				const raw = matrix[r]?.[c] ?? null;
				const isOffDiag = r !== c;
				const isCollinear = isOffDiag && raw !== null && Number.isFinite(raw) && Math.abs(raw) >= collinearThreshold;
				if (isCollinear && r < c) pairs += 1;
				return {
					value: raw,
					displayText: raw !== null && Number.isFinite(raw) ? raw.toFixed(2) : "—",
					detail:
						raw === null || !Number.isFinite(raw)
							? "有效交集不足"
							: isOffDiag && isCollinear
								? `高共线性（|ρ| ≥ ${collinearThreshold.toFixed(1)}），建议正交化或删一`
								: `${rowName} vs ${colName}`,
					highlighted: isCollinear,
				};
			}),
		);
		return { cells: grid, highPairs: pairs };
	}, [factorNames, matrix, collinearThreshold]);

	const subtitle =
		highPairs > 0
			? `发现 ${highPairs} 对高共线因子（|ρ| ≥ ${collinearThreshold.toFixed(1)}），统计发散色阶`
			: nDates !== undefined
				? `覆盖 ${nDates} 个交易日，未见高共线对（|ρ| < ${collinearThreshold.toFixed(1)}）`
				: "统计发散色阶（−1 深蓝 · 0 中性灰 · +1 暖琥珀）";

	return (
		<StatHeatmapGrid
			title={title}
			ariaLabel="多因子 Spearman 相关性矩阵"
			rowHeaderLabel="因子"
			rowLabels={factorNames}
			colLabels={factorNames}
			cells={cells}
			maxAbs={1}
			formatValue={(v) => v.toFixed(2)}
			legendHint={subtitle}
			testId={testId}
		/>
	);
}
