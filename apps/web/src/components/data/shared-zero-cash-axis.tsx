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
	readonly actionRef?: ((button: HTMLButtonElement | null) => void) | undefined;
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

function formatCny(value: number): string {
	return new Intl.NumberFormat("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(Math.abs(value));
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
			className="@container/axis divide-y divide-(--border-subtle) rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-panel-base)"
		>
			{rows.map((row) => {
				const valueX = toX(row.cashAfter);
				const barX = Math.min(zeroX, valueX);
				const barW = Number(Math.abs(valueX - zeroX).toFixed(2));
				const shortfall = row.isShortfall ?? row.cashAfter < 0;
				const statusText = shortfall ? `缺口 ¥${formatCny(row.cashAfter)}` : `可用 ¥${formatCny(row.cashAfter)}`;
				const rowAria = row.canRemove === false ? `${row.label}，无可移除余量` : `${row.label}，${statusText}`;

				return (
					<div
						key={row.id}
						data-testid={`shared-zero-row-${row.id}`}
						className="grid grid-cols-1 items-center gap-2 px-2.5 py-1 text-sm @min-[39rem]/axis:grid-cols-[minmax(13.5rem,1.7fr)_minmax(6rem,1fr)_9rem_6.5rem]"
					>
						<div className="flex min-w-0 flex-wrap items-baseline gap-x-2">
							<div className="font-medium text-(--text-primary)">{row.label}</div>
							{(row.fixedConfirmedShares !== undefined || row.removableShares !== undefined) && (
								<div className="font-data text-sm text-(--text-secondary)">
									{!!row.fixedConfirmedShares && `待登记 ${row.fixedConfirmedShares} 股 · `}
									{row.canRemove === false
										? "无可移除余量"
										: row.removableShares != null
											? `暂不计 ${row.removableShares} 股`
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
								width={row.canRemove === false ? 0 : barW}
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
							{row.canRemove === false ? "—" : statusText}
						</div>

						<div className="flex justify-end">
							{row.canRemove !== false && row.actionLabel && row.onAction ? (
								<button
									type="button"
									aria-label={`${row.actionLabel} · ${row.label}`}
									ref={row.actionRef}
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
