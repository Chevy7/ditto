export interface DeviationBarItem {
	readonly label: string;
	readonly topWeight: number;
	readonly universeWeight: number;
	readonly deviation: number;
}

export interface DeviationBarProps {
	readonly title: string;
	readonly items: readonly DeviationBarItem[];
	readonly maxAbsDeviation?: number;
	readonly testId?: string;
}

function formatPct(weight: number): string {
	return `${(weight * 100).toFixed(1)}%`;
}

function formatSignedPp(deviation: number): string {
	const pp = deviation * 100;
	const sign = pp > 0 ? "+" : pp < 0 ? "−" : "";
	return `${sign}${Math.abs(pp).toFixed(1)} pp`;
}

/**
 * 行业/市值偏离条（零 features 内联 style，纯 SVG 属性几何绘制）：
 * 以 50% 为零轴，正向超配向右延展，负向低配向左延展。
 */
export function DeviationBar({ title, items, maxAbsDeviation, testId }: DeviationBarProps) {
	if (items.length === 0) {
		return (
			<div
				data-testid={testId}
				className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-3 text-xs text-(--color-foreground-secondary)"
			>
				{title}：暂无截面权重偏离数据。
			</div>
		);
	}

	const scale =
		maxAbsDeviation && maxAbsDeviation > 0
			? maxAbsDeviation
			: Math.max(0.05, ...items.map((item) => Math.abs(item.deviation)));

	return (
		<section
			aria-label={title}
			data-testid={testId}
			className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-3"
		>
			<div className="mb-2 flex items-center justify-between gap-2">
				<h4 className="text-xs font-semibold text-(--color-foreground)">{title}</h4>
				<span className="text-xs text-(--color-foreground-secondary)">Top 组 − 基准池（百分点 pp）</span>
			</div>
			<ul className="space-y-1.5">
				{items.map((item) => {
					const ratio = Math.min(1, Math.abs(item.deviation) / scale);
					const halfWidth = ratio * 48;
					const rectX = item.deviation >= 0 ? 50 : 50 - halfWidth;
					const fill = item.deviation >= 0 ? "var(--stat-pos-3)" : "var(--stat-neg-3)";
					return (
						<li key={item.label} className="grid grid-cols-[6rem_minmax(0,1fr)_8.5rem] items-center gap-2 text-xs">
							<span className="truncate text-(--color-foreground)" title={item.label}>
								{item.label}
							</span>
							<svg
								role="img"
								aria-label={`${item.label} 偏离 ${formatSignedPp(item.deviation)}`}
								viewBox="0 0 100 12"
								preserveAspectRatio="none"
								className="h-3 w-full"
							>
								<rect x="0" y="3" width="100" height="6" rx="1" fill="var(--color-surface-strip)" />
								<rect x={rectX} y="2" width={Math.max(0.8, halfWidth)} height="8" rx="1" fill={fill} />
								<line x1="50" y1="0" x2="50" y2="12" stroke="var(--chart-zero-line)" strokeWidth="1" />
							</svg>
							<span className="text-right font-data text-xs text-(--color-foreground-secondary) tabular-nums">
								{formatPct(item.topWeight)}/{formatPct(item.universeWeight)}{" "}
								<strong className="font-medium text-(--color-foreground)">{formatSignedPp(item.deviation)}</strong>
							</span>
						</li>
					);
				})}
			</ul>
		</section>
	);
}
