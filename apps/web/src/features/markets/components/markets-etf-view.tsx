import { Link, useNavigate } from "@tanstack/react-router";
import { useCallback, useMemo, useState } from "react";
import { DittoTable, type DittoTableColumn } from "@/components/data/ditto-table";
import { LoadingSkeleton } from "@/components/data/skeleton/loading-skeleton";
import { useNavigationTrailStore } from "@/features/navigation";
import { describeApiError } from "@/lib/api-error-text";
import { ErrorState } from "@/lib/error-boundary";
import { formatCnyCompact, formatSignedCnyFlow, formatSignedPct, pctDirectionClass } from "@/lib/format-market";
import {
	ETF_BUCKET_LABELS,
	type ETFBucketKey,
	type ETFExcludedItemResponse,
	type ETFRotationItemResponse,
} from "../api/markets";
import { useEtfRotation } from "../hooks/use-markets";
import { formatEtfExclusionReason, formatShortMd, formatSlopeR2, SLOPE_R2_UNIT } from "../model/slope-format";
import type { MarketsQuickChartTarget } from "./markets-industry-view";

export interface MarketsETFViewProps {
	readonly onToggleQuickChart?: (target: MarketsQuickChartTarget, el: HTMLElement | null) => void;
	readonly onActiveInstrumentChange?: (target: MarketsQuickChartTarget) => void;
	readonly initialBucket?: ETFBucketKey | "all" | undefined;
	readonly onBucketChange?: ((next: ETFBucketKey | "all") => void) | undefined;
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

function readBucketFromUrl(): ETFBucketKey | "all" {
	if (typeof window === "undefined" || !window.location.pathname.startsWith("/markets")) return "all";
	const raw = new URLSearchParams(window.location.search).get("bucket");
	if (raw && (BUCKET_ORDER as readonly string[]).includes(raw)) return raw as ETFBucketKey;
	return "all";
}

function writeBucketToUrl(next: ETFBucketKey | "all"): void {
	if (typeof window === "undefined" || !window.location.pathname.startsWith("/markets")) return;
	try {
		const url = new URL(window.location.href);
		if (next === "all") url.searchParams.delete("bucket");
		else url.searchParams.set("bucket", next);
		window.history.replaceState(window.history.state, "", `${url.pathname}${url.search}${url.hash}`);
	} catch {
		// Ignore history sync failures in restricted environments.
	}
}

export function MarketsETFView({
	onToggleQuickChart,
	onActiveInstrumentChange,
	initialBucket,
	onBucketChange,
}: MarketsETFViewProps) {
	const query = useEtfRotation();
	const navigate = useNavigate();
	const restoreNotice = useNavigationTrailStore((s) => s.lastRestoreNotice);
	const clearRestoreNotice = useNavigationTrailStore((s) => s.setRestoreNotice);
	const [selectedBucket, setSelectedBucketState] = useState<ETFBucketKey | "all">(
		() => initialBucket ?? readBucketFromUrl(),
	);

	const handleSelectBucket = useCallback(
		(next: ETFBucketKey | "all") => {
			setSelectedBucketState(next);
			writeBucketToUrl(next);
			onBucketChange?.(next);
		},
		[onBucketChange],
	);

	const data = query.data;
	const groups = data?.groups ?? [];
	const targetDate = data?.target_date ?? data?.trade_date ?? null;

	const pushEtfTrail = useCallback(
		(row: ETFRotationItemResponse) => {
			useNavigationTrailStore.getState().pushFrame({
				route: "/markets",
				destination: `/instruments/${row.instrument_id}`,
				search: { view: "etf", ...(selectedBucket !== "all" ? { bucket: selectedBucket } : {}) },
				label: "ETF 轮动",
				selectionKey: String(row.instrument_id),
				groupKey: selectedBucket,
				focusSelector: `[data-row-key="${row.instrument_id}"]`,
			});
		},
		[selectedBucket],
	);

	const bucketCounts = useMemo(() => {
		const map = new Map<ETFBucketKey, number>();
		for (const g of groups) {
			const eligibleCount = targetDate
				? (g.items ?? []).filter((item) => item.trade_date === targetDate).length
				: g.count;
			map.set(g.asset_class_group, g.items ? eligibleCount : g.count);
		}
		return map;
	}, [groups, targetDate]);

	// Defensive filter: never mix stale trade_date !== target_date rows into top-N rank sorting.
	const visibleItems = useMemo<readonly ETFRotationItemResponse[]>(() => {
		const raw =
			selectedBucket === "all"
				? groups.flatMap((g) => g.items ?? [])
				: (groups.find((g) => g.asset_class_group === selectedBucket)?.items ?? []);
		if (!targetDate) return raw;
		return raw.filter((item) => item.trade_date === targetDate);
	}, [groups, selectedBucket, targetDate]);

	const totalCount = useMemo(() => {
		let sum = 0;
		for (const count of bucketCounts.values()) sum += count;
		return sum;
	}, [bucketCounts]);

	const excludedItems = useMemo<readonly ETFExcludedItemResponse[]>(() => data?.excluded_items ?? [], [data]);
	const exclusionSummaryEntries = useMemo(
		() =>
			Object.entries(data?.exclusion_counts ?? {})
				.filter(([, count]) => count > 0)
				.sort((a, b) => b[1] - a[1]),
		[data?.exclusion_counts],
	);
	const return20dEligible = data?.metric_eligible_counts?.["return_20d"];
	const hasFunnelCounts =
		data !== undefined &&
		(data.raw_candidate_count > 0 ||
			data.category_eligible_count > 0 ||
			data.target_date_eligible_count > 0 ||
			data.ranked_count > 0);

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
							onClick={() => pushEtfTrail(row)}
							className="font-medium text-(--color-foreground) hover:text-(--text-link)"
						>
							{row.name}
						</Link>
						<span className="shrink-0 whitespace-nowrap font-data text-(--color-foreground-tertiary)">
							{row.ticker}
						</span>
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
				render: (row) => <span title={SLOPE_R2_UNIT}>{formatSlopeR2(row.slope_r2_20d)}</span>,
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
		[pushEtfTrail],
	);

	if (!query.isEnabled) return <p role="status">等待业务时钟 · 暂停读取 ETF 轮动</p>;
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
			{restoreNotice && (
				<div
					role="status"
					data-testid="trail-restore-notice"
					className="flex items-center justify-between gap-2 rounded-(--radius-sm) border border-(--border-warning) bg-(--feedback-banner-warning-bg) px-3 py-1.5 text-xs text-(--text-primary)"
				>
					<span>{restoreNotice}</span>
					<button
						type="button"
						onClick={() => clearRestoreNotice(null)}
						className="underline underline-offset-2 text-(--text-secondary) hover:text-(--text-primary)"
					>
						知道了
					</button>
				</div>
			)}

			{/* 6 Canonical Asset-Class Bucket Filter Chips */}
			<div className="flex flex-wrap items-center justify-between gap-2 border-b border-(--color-border-subtle) pb-2.5 text-xs">
				<fieldset className="m-0 flex flex-wrap items-center gap-1.5 border-0 p-0" aria-label="ETF 资产大类筛选">
					<button
						type="button"
						aria-pressed={selectedBucket === "all"}
						data-testid="etf-bucket-all"
						onClick={() => handleSelectBucket("all")}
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
							onClick={() => handleSelectBucket(bucket)}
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
				<span className="font-data text-(--color-foreground-tertiary)" title={`斜率单位：${SLOPE_R2_UNIT}`}>
					目标日 {targetDate ?? "—"} · 斜率单位 {SLOPE_R2_UNIT} · J/K 切行 · Space 联动 K 线 · Enter 详情
				</span>
			</div>

			{hasFunnelCounts && (
				<div
					data-testid="etf-denominator-funnel"
					className="flex flex-wrap items-center gap-x-2 gap-y-1 rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) px-3 py-1.5 font-data text-xs tabular-nums text-(--color-foreground-secondary)"
				>
					<span className="font-sans font-medium text-(--color-foreground)">可比口径分母</span>
					<span>原集合 {data.raw_candidate_count}</span>
					<span aria-hidden="true">→</span>
					<span>品种有效 {data.category_eligible_count}</span>
					<span aria-hidden="true">→</span>
					<span>目标日有效 {data.target_date_eligible_count}</span>
					{return20dEligible !== undefined && (
						<>
							<span aria-hidden="true">→</span>
							<span>20D指标有效 {return20dEligible}</span>
						</>
					)}
					<span aria-hidden="true">→</span>
					<span className="font-medium text-(--color-foreground)">入榜 {data.ranked_count}</span>
				</div>
			)}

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
						})
					}
					onEnterRow={(row) => {
						pushEtfTrail(row);
						void navigate({
							to: "/instruments/$id",
							params: { id: String(row.instrument_id) },
							search: {
								tab: "chart",
								...(row.trade_date ? { observeDate: row.trade_date } : {}),
							},
						});
					}}
					onToggleQuickChart={(row, el) =>
						onToggleQuickChart?.(
							{
								instrumentId: row.instrument_id,
								ticker: row.ticker,
								name: row.name,
							},
							el,
						)
					}
					emptyMessage="当前资产大类下暂无 ETF 行情数据"
				/>
			</div>

			{(excludedItems.length > 0 || exclusionSummaryEntries.length > 0) && (
				<details
					data-testid="etf-excluded-inspector"
					className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-canvas) text-xs"
				>
					<summary className="flex cursor-pointer flex-wrap items-center justify-between gap-2 px-3 py-2 font-medium text-(--color-foreground) hover:bg-(--color-interaction-hover-subtle-bg)">
						<span>未入榜与旧行情检查（{excludedItems.length} 项）</span>
						<span className="flex flex-wrap items-center gap-1.5 font-normal text-(--color-foreground-secondary)">
							{exclusionSummaryEntries.slice(0, 6).map(([reason, count]) => (
								<span
									key={reason}
									className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) px-1.5 py-0.5 font-data tabular-nums"
								>
									{formatEtfExclusionReason(reason)} {count}
								</span>
							))}
						</span>
					</summary>
					<div className="max-h-72 overflow-auto border-t border-(--color-border-subtle) px-3 py-2">
						{excludedItems.length === 0 ? (
							<p className="text-(--color-foreground-tertiary)">当前汇总已计数，无逐项明细。</p>
						) : (
							<table className="w-full border-collapse text-xs">
								<thead>
									<tr className="border-b border-(--color-border-subtle) text-left text-(--color-foreground-tertiary)">
										<th className="py-1 pr-2 font-medium">标的</th>
										<th className="px-2 py-1 font-medium">行情日</th>
										<th className="px-2 py-1 font-medium">首要排除原因</th>
										<th className="px-2 py-1 font-medium">其余原因</th>
										<th className="px-2 py-1 text-right font-medium">参考价</th>
										<th className="py-1 pl-2 text-right font-medium">参考 20D</th>
									</tr>
								</thead>
								<tbody className="divide-y divide-(--color-border-subtle)">
									{excludedItems.map((item) => {
										const isStale = item.first_exclusion_reason === "stale_quote_date";
										const dateLabel = item.trade_date
											? `${formatShortMd(item.trade_date)}${isStale ? " 旧行情" : ""}`
											: "缺日期";
										const extraReasons = (item.exclusion_reasons ?? []).filter(
											(code) => code !== item.first_exclusion_reason,
										);
										return (
											<tr key={`${item.instrument_id}-${item.ticker}`} data-testid={`etf-excluded-${item.ticker}`}>
												<td className="py-1.5 pr-2">
													<span className="font-medium text-(--color-foreground)">{item.name}</span>{" "}
													<span className="shrink-0 whitespace-nowrap font-data text-(--color-foreground-tertiary)">
														{item.ticker}
													</span>
												</td>
												<td className="px-2 py-1.5 whitespace-nowrap">
													<span
														className={
															isStale
																? "rounded-(--radius-sm) border border-(--border-warning) bg-(--feedback-banner-warning-bg) px-1.5 py-0.5 font-data text-(--text-warning)"
																: "font-data text-(--color-foreground-secondary)"
														}
													>
														{dateLabel}
													</span>
												</td>
												<td className="px-2 py-1.5 font-medium text-(--color-foreground)">
													{formatEtfExclusionReason(item.first_exclusion_reason)}
												</td>
												<td className="px-2 py-1.5 text-(--color-foreground-tertiary)">
													{extraReasons.length > 0 ? extraReasons.map(formatEtfExclusionReason).join("、") : "—"}
												</td>
												<td className="px-2 py-1.5 text-right font-tabular text-(--color-foreground-secondary)">
													{item.close != null && Number.isFinite(item.close) ? item.close.toFixed(3) : "—"}
												</td>
												<td className="py-1.5 pl-2 text-right font-tabular text-(--color-foreground-secondary)">
													{formatSignedPct(item.return_20d)}
												</td>
											</tr>
										);
									})}
								</tbody>
							</table>
						)}
					</div>
				</details>
			)}
		</div>
	);
}
