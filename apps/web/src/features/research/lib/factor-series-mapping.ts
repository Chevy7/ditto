import type { CockpitBar, CockpitSeriesSpec } from "@/components/chart";
import type { FactorEvaluationSeries } from "../api/factor-evaluation-runs";

/**
 * 因子评估序列视图模型：列式响应 → Cockpit 序列与热力图模型的纯函数映射。
 * 缺失值（null，如滚动 IR warm-up）映射为断口；月度 IC 聚合为年份×月份网格。
 */

export type MonthlyIcRow = {
	readonly year: number;
	readonly cells: ReadonlyArray<{ readonly month: number; readonly meanIc: number | null; readonly days: number }>;
};

function dateToUnix(tradeDate: string): number {
	return Date.parse(`${tradeDate}T00:00:00Z`) / 1000;
}

function toBars(dates: readonly string[], values: ReadonlyArray<number | null>): CockpitBar[] {
	return dates.map((tradeDate, index) => ({
		time: dateToUnix(tradeDate),
		close: values[index] ?? null,
		volume: null,
	}));
}

/** IC（左轴）+ 滚动 IR（右轴）双轴序列。 */
export function icSeries(response: FactorEvaluationSeries): CockpitSeriesSpec[] {
	const dates = response.dates;
	const formatIc = (value: number): string => `${value > 0 ? "+" : ""}${value.toFixed(3)}`;
	return [
		{
			id: "ic",
			label: "Rank IC",
			bars: toBars(dates, response.ic),
			color: "var(--chart-run-1)",
			lineWidth: 1,
			format: formatIc,
			priceScaleId: "left",
		},
		{
			id: "rolling_ir",
			label: `滚动IR(${response.rollingIrWindow}d)`,
			bars: toBars(dates, response.rollingIr),
			color: "var(--chart-run-6)",
			lineWidth: 2,
			format: (value) => `${value > 0 ? "+" : ""}${value.toFixed(2)}`,
			priceScaleId: "right",
		},
	];
}

/** New runs keep H-day observations. Historical runs keep their saved values. */
export function quantileSeries(response: FactorEvaluationSeries): CockpitSeriesSpec[] {
	const { dates, grossForwardReturns: gross } = response;
	const columns = gross?.quantiles ?? response.quantileNav.map(({ quantile, nav }) => ({ quantile, returns: nav }));
	const format = (value: number) => (gross ? `${(value * 100).toFixed(3)}%` : value.toFixed(3));
	return [
		...columns.map(
			({ quantile, returns }): CockpitSeriesSpec => ({
				id: `q_${quantile}`,
				label: `Q${quantile}`,
				bars: toBars(dates, returns),
				color: `var(--chart-quantile-${quantile})`,
				lineWidth: quantile === 1 || quantile === response.nQuantiles ? 2 : 1,
				format,
			}),
		),
		{
			id: "ls_spread",
			label: gross ? `分位差 Q${response.nQuantiles} − Q1` : "历史多空复利序列",
			bars: toBars(dates, gross?.spread ?? response.lsNav),
			color: "var(--chart-ls-spread)",
			lineWidth: 2,
			format,
		},
	];
}

/**
 * 新运行在决策日按全部有限值固定分组；此前的运行只按有未来收益的样本事后分组。
 * 每一组都带应有成员数才认定为决策日分组。
 */
export function decisionDayGroups(response: FactorEvaluationSeries): boolean {
	const quantiles = response.grossForwardReturns?.quantiles ?? [];
	return quantiles.length > 0 && quantiles.every(({ expectedCounts }) => expectedCounts != null);
}

/** 月度 IC 热力图模型：按年份分行的 12 月网格（缺月为 null）。 */
export function monthlyIcRows(response: FactorEvaluationSeries): MonthlyIcRow[] {
	const byYear = new Map<number, Map<number, { meanIc: number | null; days: number }>>();
	for (const cell of response.monthlyIc) {
		const months = byYear.get(cell.year) ?? new Map();
		months.set(cell.month, { meanIc: cell.meanIc ?? null, days: cell.days });
		byYear.set(cell.year, months);
	}
	return [...byYear.entries()]
		.sort(([a], [b]) => a - b)
		.map(([year, months]) => ({
			year,
			cells: Array.from(
				{ length: 12 },
				(_, month) =>
					months.get(month + 1) ?? {
						meanIc: null,
						days: 0,
					},
			).map((cell, index) => ({ month: index + 1, ...cell })),
		}));
}

/**
 * 热力图单元格统计发散热度桶（物理隔离于市场涨跌色，切换 CN/Intl 不翻色）：
 * - null → "none"（斜线纹理空缺）
 * - 严格 0 → "zero"（中性灰）
 * - 正值 → "pos-1".."pos-5"（暖橙琥珀）
 * - 负值 → "neg-1".."neg-5"（深蓝）
 * 幅度按每 0.02 IC 一档，封顶 0.1。
 */
export function heatmapBucket(meanIc: number | null): string {
	if (meanIc === null) return "none";
	if (meanIc === 0) return "zero";
	const level = Math.min(Math.trunc(Math.abs(meanIc) / 0.02) + 1, 5);
	return `${meanIc > 0 ? "pos" : "neg"}-${level}`;
}
