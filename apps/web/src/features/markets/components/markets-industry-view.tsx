import { Link } from "@tanstack/react-router";
import { lazy, Suspense, useMemo, useState } from "react";
import { DittoTable, type DittoTableColumn } from "@/components/data/ditto-table";
import { LoadingSkeleton } from "@/components/data/skeleton/loading-skeleton";
import type { TreemapColorMode, TreemapNode } from "@/components/data/treemap";
import { ErrorState } from "@/lib/error-boundary";
import {
	HEATMAP_STATUS_LABELS,
	type HeatmapStatusKey,
	type IndustryHeatmapConstituentResponse,
	type IndustryHeatmapGroupResponse,
} from "../api/markets-v2";
import { useIndustryHeatmap } from "../hooks/use-markets-v2";

const LazyIndustryTreemap = lazy(() =>
	import("@/components/data/treemap").then((mod) => ({ default: mod.IndustryTreemap })),
);

export type HeatmapAreaMode = "amount" | "circ_mv";

export interface MarketsQuickChartTarget {
	readonly instrumentId: number;
	readonly ticker: string;
	readonly name: string;
	readonly observeDate?: string | null;
}

export interface MarketsIndustryViewProps {
	readonly onToggleQuickChart?: (target: MarketsQuickChartTarget, el: HTMLElement | null) => void;
}

function formatCnyCompact(value: number | null | undefined): string {
	if (value === null || value === undefined || !Number.isFinite(value)) return "—";
	const abs = Math.abs(value);
	const sign = value < 0 ? "−" : "";
	if (abs >= 1e12) return `${sign}${(abs / 1e12).toFixed(2)}万亿`;
	if (abs >= 1e8) return `${sign}${(abs / 1e8).toFixed(2)}亿`;
	if (abs >= 1e4) return `${sign}${(abs / 1e4).toFixed(1)}万`;
	return `${sign}${Math.round(abs)}`;
}

function formatSignedPct(ratio: number | null | undefined): string {
	if (ratio === null || ratio === undefined || !Number.isFinite(ratio)) return "—";
	const pct = ratio * 100;
	const sign = pct > 0 ? "+" : pct < 0 ? "−" : "";
	return `${sign}${Math.abs(pct).toFixed(2)}%`;
}

function pctColorClass(ratio: number | null | undefined): string {
	if (ratio === null || ratio === undefined || !Number.isFinite(ratio) || ratio === 0) {
		return "text-(--color-foreground-secondary)";
	}
	return ratio > 0 ? "text-(--color-market-up)" : "text-(--color-market-down)";
}

function StatusCell({ status }: { readonly status: HeatmapStatusKey }) {
	if (status === "missing_quote") {
		return (
			<span className="inline-flex items-center gap-1 rounded-(--radius-sm) border border-(--color-border) bg-(--color-surface-muted) px-1.5 py-0.5 text-xs text-(--color-foreground-secondary)">
				<span className="heat-cell inline-block h-2 w-2 rounded-xs" data-heat="none" />
				{HEATMAP_STATUS_LABELS.missing_quote}
			</span>
		);
	}
	if (status === "suspended") {
		return (
			<span className="rounded-(--radius-sm) border border-(--color-border-strong) bg-(--color-surface-strip) px-1.5 py-0.5 text-xs text-(--color-foreground-secondary)">
				{HEATMAP_STATUS_LABELS.suspended}
			</span>
		);
	}
	if (status === "unclassified") {
		return (
			<span className="rounded-(--radius-sm) border border-dashed border-(--color-border) px-1.5 py-0.5 text-xs text-(--color-foreground-tertiary)">
				{HEATMAP_STATUS_LABELS.unclassified}
			</span>
		);
	}
	if (status === "flat_zero") {
		return (
			<span className="font-data rounded-(--radius-sm) bg-(--color-surface-muted) px-1.5 py-0.5 text-xs text-(--color-foreground-secondary)">
				{HEATMAP_STATUS_LABELS.flat_zero}
			</span>
		);
	}
	return <span className="text-xs text-(--color-foreground-tertiary)">{HEATMAP_STATUS_LABELS.active}</span>;
}

export function MarketsIndustryView({ onToggleQuickChart }: MarketsIndustryViewProps) {
	const query = useIndustryHeatmap();
	const [areaMode, setAreaMode] = useState<HeatmapAreaMode>("amount");
	const [colorMode, setColorMode] = useState<TreemapColorMode>("pct_change");
	const [drilledIndustryCode, setDrilledIndustryCode] = useState<string | null>(null);
	const [selectedIndustryCode, setSelectedIndustryCode] = useState<string | null>(null);

	const data = query.data;
	const industries = data?.industries ?? [];

	const drilledIndustry: IndustryHeatmapGroupResponse | null = useMemo(
		() => (drilledIndustryCode ? (industries.find((g) => g.industry_code === drilledIndustryCode) ?? null) : null),
		[industries, drilledIndustryCode],
	);

	const selectedIndustry: IndustryHeatmapGroupResponse | null = useMemo(
		() => (selectedIndustryCode ? (industries.find((g) => g.industry_code === selectedIndustryCode) ?? null) : null),
		[industries, selectedIndustryCode],
	);

	const treemapNodes = useMemo<readonly TreemapNode[]>(() => {
		if (drilledIndustry) {
			return (drilledIndustry.constituents ?? []).map((c) => ({
				id: String(c.instrument_id),
				code: c.ts_code,
				name: c.name,
				areaValue: Math.max(1, (areaMode === "amount" ? c.amount : c.circ_mv) ?? 1),
				colorValue: colorMode === "pct_change" ? (c.pct_change ?? null) : (c.industry_net_flow ?? null),
				status: c.status,
				subtitle:
					c.status === "missing_quote"
						? "缺值"
						: c.status === "suspended"
							? "停牌"
							: c.status === "flat_zero"
								? "0.00%"
								: colorMode === "pct_change"
									? formatSignedPct(c.pct_change)
									: formatCnyCompact(c.industry_net_flow),
				groupName: drilledIndustry.industry_name,
			}));
		}
		return industries.map((group) => ({
			id: group.industry_code,
			code: group.industry_code,
			name: group.industry_name,
			areaValue: areaMode === "amount" ? group.total_amount : group.total_circ_mv,
			colorValue: colorMode === "pct_change" ? (group.weighted_pct_change ?? null) : (group.industry_net_flow ?? null),
			status:
				group.industry_code === "UNCLASSIFIED"
					? "unclassified"
					: group.weighted_pct_change === null || group.weighted_pct_change === undefined
						? "missing_quote"
						: group.weighted_pct_change === 0
							? "flat_zero"
							: "active",
			subtitle:
				colorMode === "pct_change"
					? formatSignedPct(group.weighted_pct_change)
					: formatCnyCompact(group.industry_net_flow),
		}));
	}, [drilledIndustry, industries, areaMode, colorMode]);

	const allConstituents = useMemo<readonly IndustryHeatmapConstituentResponse[]>(
		() => (drilledIndustry ? (drilledIndustry.constituents ?? []) : industries.flatMap((g) => g.constituents ?? [])),
		[drilledIndustry, industries],
	);

	const constituentColumns = useMemo<readonly DittoTableColumn<IndustryHeatmapConstituentResponse>[]>(
		() => [
			{
				id: "name",
				header: "标的",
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
								...(data?.trade_date ? { observeDate: data.trade_date } : {}),
							}}
							className="font-medium text-(--color-foreground) hover:text-(--text-link)"
						>
							{row.name}
						</Link>
						<span className="font-data text-(--color-foreground-tertiary)">{row.ts_code}</span>
					</div>
				),
			},
			{
				id: "status",
				header: "状态",
				accessor: (row) => row.status,
				render: (row) => <StatusCell status={row.status} />,
			},
			{
				id: "close",
				header: "收盘价",
				numeric: true,
				accessor: (row) => (row.status === "missing_quote" ? null : row.close),
				render: (row) =>
					row.status === "missing_quote" || row.close === null || row.close === undefined ? "—" : row.close.toFixed(2),
			},
			{
				id: "pct_change",
				header: "涨跌幅",
				numeric: true,
				accessor: (row) => (row.status === "missing_quote" ? null : row.pct_change),
				render: (row) => {
					if (row.status === "missing_quote") return <span className="text-(--color-foreground-tertiary)">—</span>;
					if (row.status === "flat_zero") return <span className="text-(--color-foreground-secondary)">0.00%</span>;
					return (
						<span className={`font-medium ${pctColorClass(row.pct_change)}`}>{formatSignedPct(row.pct_change)}</span>
					);
				},
			},
			{
				id: "amount",
				header: "成交额",
				numeric: true,
				accessor: (row) => row.amount,
				render: (row) => formatCnyCompact(row.amount),
			},
			{
				id: "circ_mv",
				header: "流通市值",
				numeric: true,
				accessor: (row) => row.circ_mv,
				render: (row) => formatCnyCompact(row.circ_mv),
			},
			{
				id: "industry_net_flow",
				header: "行业主力净流",
				numeric: true,
				accessor: (row) => row.industry_net_flow,
				render: (row) => (
					<span className={pctColorClass(row.industry_net_flow)}>{formatCnyCompact(row.industry_net_flow)}</span>
				),
			},
			{
				id: "adj_status",
				header: "复权状态",
				accessor: (row) => row.adj_status ?? "OK",
				render: (row) =>
					row.adj_status === "SUSPECT_JUMP" ? (
						<span className="rounded-(--radius-sm) border border-(--border-warning) bg-(--feedback-banner-warning-bg) px-1.5 py-0.5 text-xs text-(--text-warning)">
							复权隔离
						</span>
					) : (
						<span className="text-(--color-foreground-tertiary)">{row.adj_status ?? "正常"}</span>
					),
			},
		],
		[data?.trade_date],
	);

	if (query.isLoading) {
		return <LoadingSkeleton variant="chart" />;
	}

	if (query.isError) {
		return (
			<ErrorState
				title="申万行业热力图加载失败"
				description={query.error instanceof Error ? query.error.message : "未知错误"}
				onRetry={() => void query.refetch()}
			/>
		);
	}

	return (
		<div data-info-level="l1" data-info-unit="markets-industry-heatmap" className="space-y-4">
			{/* Controls Toolbar: Area dual-mode + Color dual-mode + Drilldown Breadcrumb */}
			<div className="flex flex-wrap items-center justify-between gap-3 border-b border-(--color-border-subtle) pb-2.5 text-xs">
				<div className="flex flex-wrap items-center gap-3">
					<span className="font-medium text-(--color-foreground)">申万一级行业热力图</span>
					<span className="font-data text-(--color-foreground-tertiary)">交易日 {data?.trade_date ?? "—"}</span>
					{selectedIndustry && !drilledIndustry && (
						<span
							data-testid="industry-selected-badge"
							className="rounded-(--radius-sm) border border-(--brand-accent) bg-(--interaction-selected-bg) px-2 py-0.5 text-(--color-foreground)"
						>
							上次选中：{selectedIndustry.industry_name}
						</span>
					)}
				</div>

				<div className="flex flex-wrap items-center gap-3">
					<fieldset
						className="m-0 inline-flex overflow-hidden rounded-(--radius-sm) border border-(--color-border) p-0"
						aria-label="面积模式"
					>
						<button
							type="button"
							aria-pressed={areaMode === "amount"}
							data-testid="industry-area-amount"
							onClick={() => setAreaMode("amount")}
							className={
								areaMode === "amount"
									? "bg-(--interaction-selected-bg) px-2.5 py-1 font-medium text-(--color-foreground)"
									: "bg-(--color-surface-1) px-2.5 py-1 text-(--color-foreground-secondary) hover:bg-(--color-interaction-hover-subtle-bg)"
							}
						>
							面积：成交额
						</button>
						<button
							type="button"
							aria-pressed={areaMode === "circ_mv"}
							data-testid="industry-area-circ_mv"
							onClick={() => setAreaMode("circ_mv")}
							className={
								areaMode === "circ_mv"
									? "bg-(--interaction-selected-bg) px-2.5 py-1 font-medium text-(--color-foreground)"
									: "bg-(--color-surface-1) px-2.5 py-1 text-(--color-foreground-secondary) hover:bg-(--color-interaction-hover-subtle-bg)"
							}
						>
							面积：流通市值
						</button>
					</fieldset>

					<fieldset
						className="m-0 inline-flex overflow-hidden rounded-(--radius-sm) border border-(--color-border) p-0"
						aria-label="着色模式"
					>
						<button
							type="button"
							aria-pressed={colorMode === "pct_change"}
							data-testid="industry-color-pct_change"
							onClick={() => setColorMode("pct_change")}
							className={
								colorMode === "pct_change"
									? "bg-(--interaction-selected-bg) px-2.5 py-1 font-medium text-(--color-foreground)"
									: "bg-(--color-surface-1) px-2.5 py-1 text-(--color-foreground-secondary) hover:bg-(--color-interaction-hover-subtle-bg)"
							}
						>
							着色：当日涨跌
						</button>
						<button
							type="button"
							aria-pressed={colorMode === "industry_net_flow"}
							data-testid="industry-color-industry_net_flow"
							onClick={() => setColorMode("industry_net_flow")}
							className={
								colorMode === "industry_net_flow"
									? "bg-(--interaction-selected-bg) px-2.5 py-1 font-medium text-(--color-foreground)"
									: "bg-(--color-surface-1) px-2.5 py-1 text-(--color-foreground-secondary) hover:bg-(--color-interaction-hover-subtle-bg)"
							}
						>
							着色：行业主力净流
						</button>
					</fieldset>
				</div>
			</div>

			{/* Drilldown Breadth Header */}
			{drilledIndustry && (
				<div
					data-testid="industry-drilldown-header"
					className="flex flex-wrap items-center justify-between gap-3 rounded-(--radius-sm) border border-(--color-border) bg-(--color-surface-strip) px-3 py-2 text-xs"
				>
					<div className="flex flex-wrap items-center gap-3">
						<button
							type="button"
							data-testid="industry-drilldown-back"
							onClick={() => {
								setSelectedIndustryCode(drilledIndustry.industry_code);
								setDrilledIndustryCode(null);
							}}
							className="rounded-(--radius-sm) border border-(--color-border) bg-(--color-surface-1) px-2.5 py-1 font-medium text-(--color-foreground) hover:bg-(--color-interaction-hover-subtle-bg)"
						>
							← 返回全市场行业
						</button>
						<strong className="text-sm text-(--color-foreground)">{drilledIndustry.industry_name}</strong>
						<span className={`font-data font-medium ${pctColorClass(drilledIndustry.weighted_pct_change)}`}>
							{formatSignedPct(drilledIndustry.weighted_pct_change)}
						</span>
					</div>
					<div className="flex flex-wrap items-center gap-3 font-data text-(--color-foreground-secondary)">
						<span className="text-(--color-market-up)">涨 {drilledIndustry.up_count}</span>
						<span className="text-(--color-market-down)">跌 {drilledIndustry.down_count}</span>
						<span>平 {drilledIndustry.flat_count}</span>
						<span>停牌 {drilledIndustry.suspended_count}</span>
						<span>缺值 {drilledIndustry.missing_quote_count}</span>
						<span>
							龙头集中度{" "}
							<strong className="text-(--color-foreground)">
								{drilledIndustry.leader_concentration !== null && drilledIndustry.leader_concentration !== undefined
									? `${(drilledIndustry.leader_concentration * 100).toFixed(1)}%`
									: "—"}
							</strong>
						</span>
					</div>
				</div>
			)}

			{/* Lazy-loaded 60Hz Canvas Treemap */}
			<Suspense fallback={<LoadingSkeleton variant="chart" />}>
				<LazyIndustryTreemap
					nodes={treemapNodes}
					colorMode={colorMode}
					areaLabel={areaMode === "amount" ? "成交额" : "流通市值"}
					colorLabel={colorMode === "pct_change" ? "当日涨跌" : "行业主力净流"}
					selectedId={drilledIndustry ? null : selectedIndustryCode}
					onSelectNode={(node) => {
						if (!drilledIndustry) {
							setSelectedIndustryCode(node.id);
							setDrilledIndustryCode(node.id);
						} else {
							const numericId = Number(node.id);
							if (Number.isInteger(numericId) && numericId > 0) {
								onToggleQuickChart?.(
									{
										instrumentId: numericId,
										ticker: node.code,
										name: node.name,
										observeDate: data?.trade_date ?? null,
									},
									null,
								);
							}
						}
					}}
				/>
			</Suspense>

			{/* Keyboard-accessible SW L1 Industry Quick-Drill Strip */}
			{!drilledIndustry && industries.length > 0 && (
				<fieldset className="m-0 flex flex-wrap items-center gap-1.5 border-0 p-0" aria-label="申万一级行业快速下钻">
					{industries.map((group) => (
						<button
							key={group.industry_code}
							type="button"
							data-testid={`industry-drill-${group.industry_code}`}
							onClick={() => {
								setSelectedIndustryCode(group.industry_code);
								setDrilledIndustryCode(group.industry_code);
							}}
							className={
								selectedIndustryCode === group.industry_code
									? "inline-flex items-center gap-1.5 rounded-(--radius-sm) border border-(--brand-accent) bg-(--interaction-selected-bg) px-2 py-1 text-xs text-(--color-foreground)"
									: "inline-flex items-center gap-1.5 rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) px-2 py-1 text-xs text-(--color-foreground-secondary) hover:bg-(--color-interaction-hover-subtle-bg)"
							}
						>
							<span>{group.industry_name}</span>
							<span className={`font-data ${pctColorClass(group.weighted_pct_change)}`}>
								{formatSignedPct(group.weighted_pct_change)}
							</span>
						</button>
					))}
				</fieldset>
			)}

			{/* Equivalent Keyboard-Sortable DittoTable (Accessibility & Full 4-State Parity) */}
			<div className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1)">
				<DittoTable
					tableId={
						drilledIndustry ? `markets-industry-${drilledIndustry.industry_code}` : "markets-industry-constituents"
					}
					caption={drilledIndustry ? `${drilledIndustry.industry_name} 成分股行情表` : "申万行业全市场成分股等价表"}
					rows={allConstituents}
					columns={constituentColumns}
					getRowKey={(row) => String(row.instrument_id)}
					defaultPreset="basic_quote"
					showPresetBar
					enableGlobalKeys
					onToggleQuickChart={(row, el) =>
						onToggleQuickChart?.(
							{
								instrumentId: row.instrument_id,
								ticker: row.ts_code,
								name: row.name,
								observeDate: data?.trade_date ?? null,
							},
							el,
						)
					}
					emptyMessage="当前时点暂无行业成分股记录"
				/>
			</div>
		</div>
	);
}
