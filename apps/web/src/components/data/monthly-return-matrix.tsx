import { useState } from "react";

export interface MonthlyReturnMatrixRow {
	readonly year: number;
	readonly months: Readonly<Record<string, number | null>>;
	readonly ytdPct: number;
}

export interface MonthlyReturnMatrixProps {
	readonly rows: readonly MonthlyReturnMatrixRow[];
	readonly title?: string;
	readonly testId?: string;
}

const MONTH_KEYS = ["1", "2", "3", "4", "5", "6", "7", "8", "9", "10", "11", "12"] as const;

function formatSignedPct(value: number | null | undefined): string {
	if (value === null || value === undefined || !Number.isFinite(value)) return "—";
	const sign = value > 0 ? "+" : value < 0 ? "−" : "";
	return `${sign}${Math.abs(value).toFixed(2)}%`;
}

function marketToneClass(value: number | null | undefined): string {
	if (value === null || value === undefined || !Number.isFinite(value)) {
		return "text-(--color-foreground-secondary)";
	}
	if (value > 0) return "text-(--color-market-up)";
	if (value < 0) return "text-(--color-market-down)";
	return "text-(--color-market-flat)";
}

export function MonthlyReturnMatrix({
	rows,
	title = "日历月度收益矩阵",
	testId = "monthly-return-matrix",
}: MonthlyReturnMatrixProps) {
	const [selected, setSelected] = useState<{
		readonly year: number;
		readonly label: string;
		readonly value: number | null;
	} | null>(null);

	if (rows.length === 0) {
		return (
			<div
				data-testid={testId}
				className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-4 text-xs text-(--color-foreground-secondary)"
			>
				{title}：暂无月度收益序列。
			</div>
		);
	}

	return (
		<section
			aria-label={title}
			data-testid={testId}
			className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-3"
		>
			<div className="mb-2 flex flex-wrap items-center justify-between gap-2">
				<h3 className="text-xs font-semibold text-(--color-foreground)">{title}</h3>
				<span className="font-data text-xs text-(--color-foreground-secondary) tabular-nums">
					{selected
						? `${selected.year} 年 ${selected.label}：${formatSignedPct(selected.value)}`
						: "单位：月度收益率（%），含显式 +/− 双编码与 YTD"}
				</span>
			</div>

			<div className="overflow-x-auto">
				<table aria-label={title} className="w-full min-w-full border-collapse align-middle">
					<thead>
						<tr className="border-b border-(--color-border)">
							<th
								scope="col"
								className="w-16 px-2 py-1.5 text-left font-data text-xs font-medium text-(--color-foreground-secondary)"
							>
								年度
							</th>
							{MONTH_KEYS.map((month) => (
								<th
									key={month}
									scope="col"
									className="min-w-14 px-1 py-1.5 text-right font-data text-xs font-medium text-(--color-foreground-secondary)"
								>
									{month}月
								</th>
							))}
							<th
								scope="col"
								className="min-w-18 border-l border-(--color-border) px-2 py-1.5 text-right font-data text-xs font-semibold text-(--color-foreground)"
							>
								YTD
							</th>
						</tr>
					</thead>
					<tbody>
						{rows.map((row) => (
							<tr key={row.year} className="border-b border-(--color-border-subtle) last:border-b-0">
								<th
									scope="row"
									className="w-16 px-2 py-1.5 text-left font-data text-xs font-medium text-(--color-foreground)"
								>
									{row.year}
								</th>
								{MONTH_KEYS.map((month) => {
									const raw = row.months[month] ?? row.months[month.padStart(2, "0")] ?? null;
									const missing = raw === null || !Number.isFinite(raw);
									return (
										<td key={`${row.year}-${month}`} className="min-w-14 p-0.5">
											<button
												type="button"
												data-heat={missing ? "none" : undefined}
												onClick={() => setSelected({ year: row.year, label: `${month}月`, value: raw })}
												className={`flex h-7 w-full items-center justify-end rounded-(--radius-xs) border border-(--color-border-subtle) px-1.5 font-data text-xs tabular-nums focus-visible:outline-2 focus-visible:outline-(--border-focus) ${
													missing ? "heat-cell" : "bg-(--color-surface-0)"
												} ${marketToneClass(raw)}`}
											>
												{formatSignedPct(raw)}
											</button>
										</td>
									);
								})}
								<td
									className={`min-w-18 border-l border-(--color-border) px-2 py-1.5 text-right font-data text-xs font-semibold tabular-nums ${marketToneClass(row.ytdPct)}`}
								>
									{formatSignedPct(row.ytdPct)}
								</td>
							</tr>
						))}
					</tbody>
				</table>
			</div>
		</section>
	);
}
