export interface SharedZeroCashAxisRow {
	readonly id: string;
	readonly label: string;
	readonly cashAfter: number;
	readonly cashDelta?: number | undefined;
	readonly isShortfall?: boolean | undefined;
	readonly canRemove?: boolean | undefined;
	readonly fixedConfirmedShares?: number | undefined;
	readonly removableShares?: number | undefined;
	readonly actionLabel?: string | undefined;
	readonly onAction?: (() => void) | undefined;
}

export interface SharedZeroCashAxisProps {
	readonly rows: readonly SharedZeroCashAxisRow[];
	readonly baselineCash?: number | undefined;
	readonly ariaLabel?: string | undefined;
}

const SVG_W = 240;
const SVG_H = 18;
const PAD_X = 8;

function formatCnyInt(value: number): string {
	return new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 0 }).format(Math.round(Math.abs(value)));
}

/**
 * V15 Shared Zero Cash Axis:
 * Multi-row leave-one-out cash comparison where every row shares the exact same
 * pixel zero line coordinate (`data-zero-x`), making shortfall vs available cash
 * immediately comparable across rows.
 */
export function SharedZeroCashAxis({
	rows,
	baselineCash,
	ariaLabel = "逐笔留一现金共用零点标尺",
}: SharedZeroCashAxisProps) {
	if (rows.length === 0) {
		return (
			<p data-slot="shared-zero-cash-axis" className="text-xs text-(--text-tertiary)">
				当前暂无可比较的批量试算行。
			</p>
		);
	}

	const allValues = [0, ...rows.map((r) => r.cashAfter)];
	if (baselineCash !== undefined && Number.isFinite(baselineCash)) {
		allValues.push(baselineCash);
	}
	const minVal = Math.min(...allValues);
	const maxVal = Math.max(...allValues);
	const span = Math.max(1, maxVal - minVal);
	const plotW = SVG_W - PAD_X * 2;
	const toX = (v: number): number => Number((PAD_X + ((v - minVal) / span) * plotW).toFixed(2));
	const zeroX = toX(0);

	return (
		<section
			data-slot="shared-zero-cash-axis"
			data-testid="shared-zero-cash-axis"
			aria-label={ariaLabel}
			className="divide-y divide-(--border-subtle) rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-panel-base)"
		>
			{rows.map((row) => {
				const valueX = toX(row.cashAfter);
				const barX = Math.min(zeroX, valueX);
				const barW = Math.max(2, Number(Math.abs(valueX - zeroX).toFixed(2)));
				const shortfall = row.isShortfall ?? row.cashAfter < 0;
				const statusText = shortfall ? `缺口 ¥${formatCnyInt(row.cashAfter)}` : `可用 ¥${formatCnyInt(row.cashAfter)}`;
				const rowAria = `${row.label}：${statusText}`;

				return (
					<div
						key={row.id}
						data-testid={`shared-zero-row-${row.id}`}
						className="grid grid-cols-1 items-center gap-2 px-3 py-2 text-xs md:grid-cols-[minmax(12rem,1.2fr)_minmax(11rem,1fr)_minmax(8rem,auto)_auto]"
					>
						<div className="min-w-0">
							<div className="truncate font-medium text-(--text-primary)">{row.label}</div>
							{(row.fixedConfirmedShares !== undefined || row.removableShares !== undefined) && (
								<div className="font-data text-xs text-(--text-tertiary)">
									{row.fixedConfirmedShares && row.fixedConfirmedShares > 0
										? `已确认固定 ${row.fixedConfirmedShares} 股`
										: "无已确认腿"}
									{row.canRemove === false
										? " · 全部已确认（无可移除余量）"
										: row.removableShares !== undefined
											? ` · 可移除余量 ${row.removableShares} 股`
											: ""}
								</div>
							)}
						</div>

						<svg
							role="img"
							aria-label={rowAria}
							viewBox={`0 0 ${SVG_W} ${SVG_H}`}
							className="h-4.5 w-full"
							preserveAspectRatio="none"
						>
							<rect x={PAD_X} y={6} width={plotW} height={6} rx={2} fill="var(--surface-muted)" />
							<rect
								data-axis-bar={row.id}
								x={barX}
								y={4}
								width={barW}
								height={10}
								rx={2}
								fill={shortfall ? "var(--status-danger-fg)" : "var(--brand-accent)"}
							/>
							<line
								data-zero-x={zeroX}
								x1={zeroX}
								y1={1}
								x2={zeroX}
								y2={SVG_H - 1}
								stroke="var(--text-primary)"
								strokeWidth={1.5}
							/>
						</svg>

						<div
							className={`text-right font-data font-medium tabular-nums ${
								shortfall ? "text-(--status-danger-fg)" : "text-(--text-primary)"
							}`}
						>
							{statusText}
						</div>

						<div className="flex justify-end">
							{row.canRemove !== false && row.actionLabel && row.onAction ? (
								<button
									type="button"
									onClick={row.onAction}
									className="rounded-(--radius-3) border border-(--border-default) bg-(--surface-canvas) px-2 py-0.5 text-xs text-(--text-primary) hover:bg-(--surface-hover) focus-visible:outline-2 focus-visible:outline-(--border-focus)"
								>
									{row.actionLabel}
								</button>
							) : row.canRemove === false ? (
								<span className="text-xs text-(--text-tertiary)">已锁定</span>
							) : null}
						</div>
					</div>
				);
			})}
		</section>
	);
}
