import type { ReactNode } from "react";

export interface InstrumentChartMultiSyncState {
	readonly syncTime: boolean;
	readonly syncSymbol: boolean;
	readonly syncRange: boolean;
}

export interface InstrumentChartMultiLayoutProps {
	readonly primaryChart: ReactNode;
	readonly intradayChart: ReactNode;
	readonly benchmarkChart: ReactNode;
	readonly primaryLabel: string;
	readonly intradayLabel: string;
	readonly benchmarkLabel: string;
	readonly syncState: InstrumentChartMultiSyncState;
	readonly onToggleSync: (dimension: "time" | "symbol" | "range") => void;
}

/**
 * V15 `1+2` Asymmetric Master-Detail Multi-Chart Layout:
 * - Left 56%: Daily structural K-line + VPOC + plan levels
 * - Top-Right 44%: Intraday 15m/5m + VWAP
 * - Bottom-Right 44%: Sector ETF / Benchmark relative comparison
 * - Top explicit sync pills: `[◉ 时间] [○ 标的] [○ 区间]`
 */
export function InstrumentChartMultiLayout({
	primaryChart,
	intradayChart,
	benchmarkChart,
	primaryLabel,
	intradayLabel,
	benchmarkLabel,
	syncState,
	onToggleSync,
}: InstrumentChartMultiLayoutProps) {
	const syncPills = [
		{ id: "time", label: "时间", active: syncState.syncTime },
		{ id: "symbol", label: "标的", active: syncState.syncSymbol },
		{ id: "range", label: "区间", active: syncState.syncRange },
	] as const;

	return (
		<div data-testid="chart-multi-layout-1-plus-2" className="flex flex-col border-b border-(--border-subtle)">
			<div className="flex flex-wrap items-center justify-between gap-2 border-b border-(--border-subtle) bg-(--surface-canvas) px-3 py-1 text-xs">
				<span className="font-medium text-(--text-secondary)">
					1+2 非对称主从多图（日线结构 · 日内 VWAP · 基准对照）
				</span>
				<fieldset className="m-0 flex items-center gap-1.5 border-0 p-0" aria-label="多图联动维度">
					{syncPills.map((pill) => (
						<button
							key={pill.id}
							type="button"
							aria-pressed={pill.active}
							data-testid={`multi-sync-${pill.id}`}
							onClick={() => onToggleSync(pill.id)}
							className={`inline-flex items-center gap-1 rounded-(--radius-2) border px-2 py-0.5 font-data text-xs transition-colors ${
								pill.active
									? "border-(--brand-accent) bg-(--brand-accent-subtle) font-medium text-(--brand-accent-stamp-fg)"
									: "border-(--border-subtle) bg-(--surface-panel-base) text-(--text-tertiary) hover:text-(--text-primary)"
							}`}
						>
							<span
								aria-hidden="true"
								className={`inline-block size-1.5 rounded-full ${pill.active ? "bg-(--brand-accent)" : "border border-(--border-strong)"}`}
							/>
							{pill.label}
						</button>
					))}
				</fieldset>
			</div>

			<div className="grid grid-cols-1 divide-y divide-(--border-subtle) lg:grid-cols-[minmax(0,56fr)_minmax(0,44fr)] lg:divide-x lg:divide-y-0">
				<div className="min-w-0 p-2">
					<p className="mb-1 px-1 text-xs font-medium text-(--text-secondary)">{primaryLabel}</p>
					{primaryChart}
				</div>
				<div className="grid min-w-0 grid-rows-2 divide-y divide-(--border-subtle)">
					<div className="min-w-0 p-2">
						<p className="mb-1 px-1 text-xs font-medium text-(--text-secondary)">{intradayLabel}</p>
						{intradayChart}
					</div>
					<div className="min-w-0 p-2">
						<p className="mb-1 px-1 text-xs font-medium text-(--text-secondary)">{benchmarkLabel}</p>
						{benchmarkChart}
					</div>
				</div>
			</div>
		</div>
	);
}
