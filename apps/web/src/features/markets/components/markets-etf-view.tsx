import { Link, useNavigate } from "@tanstack/react-router";
import { useMemo, useState } from "react";
import { DittoTable, type DittoTableColumn } from "@/components/data/ditto-table";
import { LoadingSkeleton } from "@/components/data/skeleton/loading-skeleton";
import { describeApiError } from "@/lib/api-error-text";
import { ErrorState } from "@/lib/error-boundary";
import { formatCnyCompact, formatSignedCnyFlow, formatSignedPct, pctDirectionClass } from "@/lib/format-market";
import { ETF_BUCKET_LABELS, type ETFBucketKey, type ETFRotationItemResponse } from "../api/markets";
import { useEtfRotation } from "../hooks/use-markets";
import type { MarketsQuickChartTarget } from "./markets-industry-view";

export interface MarketsETFViewProps {
	readonly onToggleQuickChart?: (target: MarketsQuickChartTarget, el: HTMLElement | null) => void;
	readonly onActiveInstrumentChange?: (target: MarketsQuickChartTarget) => void;
}

const DEFAULT_ETF_SORT = { columnId: "return_20d", direction: "desc" } as const;

const BUCKET_ORDER: readonly ETFBucketKey[] = [
	"broad_index",
	"sector_theme",
	"dividend",
	"bond",
	"gold_commodity",
	"cross_border_qdii",
];

export function MarketsETFView({ onToggleQuickChart, onActiveInstrumentChange }: MarketsETFViewProps) {
	const query = useEtfRotation();
	const navigate = useNavigate();
	const [selectedBucket, setSelectedBucket] = useState<ETFBucketKey | "all">("all");

	const data = query.data;
	const groups = data?.groups ?? [];

	const bucketCounts = useMemo(() => {
		const map = new Map<ETFBucketKey, number>();
		for (const g of groups) map.set(g.asset_class_group, g.count);
		return map;
	}, [groups]);

	const visibleItems = useMemo<readonly ETFRotationItemResponse[]>(() => {
		if (selectedBucket === "all") return groups.flatMap((g) => g.items ?? []);
		return groups.find((g) => g.asset_class_group === selectedBucket)?.items ?? [];
	}, [groups, selectedBucket]);

	const totalCount = useMemo(() => groups.reduce((acc, g) => acc + g.count, 0), [groups]);

	const columns = useMemo<readonly DittoTableColumn<ETFRotationItemResponse>[]>(
		() => [
			{
				id: "name",
				header: "ETF",
				sticky: true,
				alwaysVisible: true,
				accessor: (row) => row.name,
				render: (row) => (
					<div className="flex items-baseline gap-2">
						<Link
							to="/instruments/$id"
							params={{ id: String(row.instrument_id) }}
							search={{
								tab: "chart",
								...(row.trade_date ? { observeDate: row.trade_date } : {}),
							}}
							className="font-medium text-(--color-foreground) hover:text-(--text-link)"
						>
							{row.name}
						</Link>
						<span className="font-data text-(--color-foreground-tertiary)">{row.ticker}</span>
					</div>
				),
			},
			{
				id: "asset_class_group",
				header: "资产大类",
				accessor: (row) => ETF_BUCKET_LABELS[row.asset_class_group],
				render: (row) => (
					<span className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-muted) px-1.5 py-0.5 text-xs text-(--color-foreground-secondary)">
						{ETF_BUCKET_LABELS[row.asset_class_group]}
					</span>
				),
			},
			{
				id: "close",
				header: "最新价",
				numeric: true,
				accessor: (row) => row.close,
				render: (row) => (row.close !== null && row.close !== undefined ? row.close.toFixed(3) : "—"),
			},
			{
				id: "pct_change",
				header: "当日",
				numeric: true,
				accessor: (row) => row.change_rate,
				render: (row) => (
					<span className={`font-medium ${pctDirectionClass(row.change_rate)}`}>
						{formatSignedPct(row.change_rate)}
					</span>
				),
			},
			{
				id: "return_5d",
				header: "5D",
				numeric: true,
				accessor: (row) => row.return_5d,
				render: (row) => <span className={pctDirectionClass(row.return_5d)}>{formatSignedPct(row.return_5d)}</span>,
			},
			{
				id: "return_20d",
				header: "20D",
				numeric: true,
				accessor: (row) => row.return_20d,
				render: (row) => <span className={pctDirectionClass(row.return_20d)}>{formatSignedPct(row.return_20d)}</span>,
			},
			{
				id: "return_60d",
				header: "60D",
				numeric: true,
				accessor: (row) => row.return_60d,
				render: (row) => <span className={pctDirectionClass(row.return_60d)}>{formatSignedPct(row.return_60d)}</span>,
			},
			{
				id: "return_ytd",
				header: "YTD",
				numeric: true,
				accessor: (row) => row.return_ytd,
				render: (row) => <span className={pctDirectionClass(row.return_ytd)}>{formatSignedPct(row.return_ytd)}</span>,
			},
			{
				id: "slope_r2_20d",
				header: "斜率 R²",
				numeric: true,
				accessor: (row) => row.slope_r2_20d,
				render: (row) =>
					row.slope_r2_20d !== null && row.slope_r2_20d !== undefined ? row.slope_r2_20d.toFixed(2) : "—",
			},
			{
				id: "vol_20d",
				header: "20D 波动率",
				numeric: true,
				accessor: (row) => row.vol_20d,
				render: (row) =>
					row.vol_20d !== null && row.vol_20d !== undefined ? `${(row.vol_20d * 100).toFixed(1)}%` : "—",
			},
			{
				id: "net_flow_5d_cny",
				header: "近5日净申赎",
				numeric: true,
				accessor: (row) => row.net_flow_5d_cny,
				render: (row) => (
					<span className={pctDirectionClass(row.net_flow_5d_cny)}>{formatSignedCnyFlow(row.net_flow_5d_cny)}</span>
				),
			},
			{
				id: "nav_premium_rate",
				header: "折溢价",
				numeric: true,
				accessor: (row) => (row.nav_lag_days > 0 ? row.lagged_premium_rate : row.nav_premium_rate),
				render: (row) => {
					const rate = row.nav_lag_days > 0 ? row.lagged_premium_rate : row.nav_premium_rate;
					return <span className={pctDirectionClass(rate)}>{formatSignedPct(rate)}</span>;
				},
			},
			{
				id: "nav_lag_days",
				header: "QDII 净值滞后",
				numeric: true,
				accessor: (row) => row.nav_lag_days,
				render: (row) =>
					row.nav_lag_days > 0 ? (
						<span
							data-testid={`etf-qdii-lag-${row.instrument_id}`}
							title={row.nav_as_of_date ? `净值截至 ${row.nav_as_of_date}` : "跨境 QDII 净值滞后"}
							className="rounded-(--radius-sm) border border-(--border-warning) bg-(--feedback-banner-warning-bg) px-1.5 py-0.5 font-data text-xs text-(--text-warning)"
						>
							T-{row.nav_lag_days}
						</span>
					) : (
						<span className="font-data text-(--color-foreground-tertiary)">T-0</span>
					),
			},
			{
				id: "settlement_cycle",
				header: "交收",
				numeric: true,
				accessor: (row) => row.settlement_cycle,
				render: (row) =>
					row.settlement_cycle !== null && row.settlement_cycle !== undefined ? `T+${row.settlement_cycle}` : "—",
			},
			{
				id: "amount",
				header: "成交额",
				numeric: true,
				accessor: (row) => row.amount,
				render: (row) => formatCnyCompact(row.amount),
			},
		],
		[],
	);

	if (query.isLoading) {
		return <LoadingSkeleton variant="table" rows={6} />;
	}

	if (query.isError) {
		return (
			<ErrorState
				title="ETF 轮动矩阵加载失败"
				description={describeApiError(query.error)}
				onRetry={() => void query.refetch()}
			/>
		);
	}

	return (
		<div data-info-level="l1" data-info-unit="markets-etf-rotation" className="space-y-3">
			{/* 6 Canonical Asset-Class Bucket Filter Chips */}
			<div className="flex flex-wrap items-center justify-between gap-2 border-b border-(--color-border-subtle) pb-2.5 text-xs">
				<fieldset className="m-0 flex flex-wrap items-center gap-1.5 border-0 p-0" aria-label="ETF 资产大类筛选">
					<button
						type="button"
						aria-pressed={selectedBucket === "all"}
						data-testid="etf-bucket-all"
						onClick={() => setSelectedBucket("all")}
						className={
							selectedBucket === "all"
								? "rounded-(--radius-sm) border border-(--brand-accent) bg-(--interaction-selected-bg) px-2.5 py-1 font-medium text-(--color-foreground)"
								: "rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) px-2.5 py-1 text-(--color-foreground-secondary) hover:bg-(--color-interaction-hover-subtle-bg)"
						}
					>
						全部 ({totalCount})
					</button>
					{BUCKET_ORDER.map((bucket) => (
						<button
							key={bucket}
							type="button"
							aria-pressed={selectedBucket === bucket}
							data-testid={`etf-bucket-${bucket}`}
							onClick={() => setSelectedBucket(bucket)}
							className={
								selectedBucket === bucket
									? "rounded-(--radius-sm) border border-(--brand-accent) bg-(--interaction-selected-bg) px-2.5 py-1 font-medium text-(--color-foreground)"
									: "rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) px-2.5 py-1 text-(--color-foreground-secondary) hover:bg-(--color-interaction-hover-subtle-bg)"
							}
						>
							{ETF_BUCKET_LABELS[bucket]} ({bucketCounts.get(bucket) ?? 0})
						</button>
					))}
				</fieldset>
				<span className="font-data text-(--color-foreground-tertiary)">
					交易日 {data?.trade_date ?? "—"} · J/K 切行 · Space 联动 K 线 · Enter 详情
				</span>
			</div>

			<div className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1)">
				<DittoTable
					tableId="markets-etf-rotation"
					caption="ETF 全景轮动矩阵"
					rows={visibleItems}
					columns={columns}
					getRowKey={(row) => String(row.instrument_id)}
					defaultPreset="etf_momentum_flow"
					defaultSort={DEFAULT_ETF_SORT}
					showPresetBar
					enableGlobalKeys
					onActiveRowChange={(row) =>
						onActiveInstrumentChange?.({
							instrumentId: row.instrument_id,
							ticker: row.ticker,
							name: row.name,
							observeDate: row.trade_date ?? data?.trade_date ?? null,
						})
					}
					onEnterRow={(row) => {
						const observeDate = row.trade_date ?? data?.trade_date ?? undefined;
						void navigate({
							to: "/instruments/$id",
							params: { id: String(row.instrument_id) },
							search: {
								tab: "chart",
								...(observeDate ? { observeDate } : {}),
							},
						});
					}}
					onToggleQuickChart={(row, el) =>
						onToggleQuickChart?.(
							{
								instrumentId: row.instrument_id,
								ticker: row.ticker,
								name: row.name,
								observeDate: row.trade_date ?? data?.trade_date ?? null,
							},
							el,
						)
					}
					emptyMessage="当前资产大类下暂无 ETF 行情数据"
				/>
			</div>
		</div>
	);
}
