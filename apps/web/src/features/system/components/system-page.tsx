import { useState } from "react";
import { LoadingSkeleton } from "@/components/data/skeleton/loading-skeleton";
import { PageActionBar } from "@/components/domain/page-action-overlay";
import { StatusBadge } from "@/components/status";
import { Button } from "@/components/ui/button";
import { IdentityText } from "@/components/ui/identity-text";
import { OpsConsoleLayout, Panel, PanelBody, PanelHeader, StatusBar } from "@/features/shell";
import type { SystemSourceHealthItem, SystemSourceHealthSummary } from "../api/system-overview";
import { useSystemOverview } from "../hooks/use-system-overview";
import { type SystemOverlayId, SystemOverlays, systemActions } from "./system-overlays";

const ASSET_VISIBLE_LIMIT = 8;
const ATTENTION_VISIBLE_LIMIT = 3;

type SourceHealthState =
	| { kind: "loading" | "unmeasured" }
	| { kind: "unavailable"; error: Error | null }
	| { kind: "previous" | "measured"; data: SystemSourceHealthSummary };

function sourceHealthLabel(state: SourceHealthState): string {
	switch (state.kind) {
		case "loading":
			return "加载中";
		case "unmeasured":
			return "未测";
		case "unavailable":
			return "不可用";
		case "previous":
			return "切日查询中";
		case "measured":
			if (state.data.attentionRequiredCount > 0) return "有待办";
			if (state.data.cutoffEvidenceMissing) return "待办待核验";
			return state.data.sourceNotes.some(({ status }) => status === "missing" || status === "stale")
				? "有来源待补"
				: "无待办";
	}
}

function attentionCount(data: SystemSourceHealthSummary): number | string {
	return data.attentionRequiredCount || (data.cutoffEvidenceMissing ? "待核验" : 0);
}

function formatTimestamp(value: string, timeZone?: string): string {
	const date = new Date(value);
	return Number.isNaN(date.getTime())
		? value
		: new Intl.DateTimeFormat("zh-CN", {
				...(timeZone ? { timeZone, second: "2-digit" as const } : {}),
				month: "2-digit",
				day: "2-digit",
				hour: "2-digit",
				minute: "2-digit",
				hour12: false,
			}).format(date);
}

function errorMessage(error: Error | null): string {
	return error?.message ?? "unknown error";
}

function severityVariant(value: string): "critical" | "warning" | "idle" {
	if (value === "critical" || value === "high") return "critical";
	if (value === "warning" || value === "medium") return "warning";
	return "idle";
}

function SystemHealthStrip({
	assetCount,
	state,
}: {
	readonly assetCount: number | undefined;
	readonly state: SourceHealthState;
}) {
	const sourceHealth = state.kind === "measured" ? state.data : undefined;
	const unavailable = sourceHealthLabel(state);

	const metrics = [
		{ label: "Catalog assets", value: assetCount ?? "—", tone: "text-(--color-accent)" },
		{
			label: "需要关注",
			value: sourceHealth ? attentionCount(sourceHealth) : unavailable,
			tone: sourceHealth
				? sourceHealth.attentionRequiredCount > 0
					? "text-(--color-risk-warning-fg)"
					: sourceHealth.cutoffEvidenceMissing
						? "text-(--color-foreground-secondary)"
						: "text-(--color-system-healthy-fg)"
				: "text-(--color-foreground-secondary)",
		},
		{
			label: "自动切源",
			value: sourceHealth?.failoverCount ?? unavailable,
			tone: sourceHealth
				? sourceHealth.failoverCount > 0
					? "text-(--color-system-degraded-fg)"
					: "text-(--color-system-healthy-fg)"
				: "text-(--color-foreground-secondary)",
		},
	] as const;

	return (
		<div
			className="grid h-9 grid-cols-2 items-center divide-x divide-(--color-border-subtle) px-2 sm:grid-cols-3"
			role="status"
		>
			{metrics.map((metric) => (
				<div key={metric.label} className="flex min-w-0 items-baseline justify-between gap-2 px-3">
					<span className="truncate text-xs text-(--color-foreground-tertiary)">{metric.label}</span>
					<strong className={`font-data text-sm tabular-nums ${metric.tone}`}>{metric.value}</strong>
				</div>
			))}
		</div>
	);
}

const COVERAGE_REASON: Readonly<Record<string, string>> = {
	cycle_not_applicable: "周期不适用",
	market_closed: "休市",
	regime_not_applicable: "制度不适用",
	no_events: "已证实无事件",
	stored_pending_verification: "已存待验",
	partial_market: "市场覆盖不全",
	fetch_failed: "获取失败",
	never_attempted: "从未尝试",
	pending_publication: "正常待发布",
	suspected_supply_stop: "疑似停供",
	registered_not_live: "登记未投产",
	unknown: "原因待查",
};

function SourceHealthItems({
	label,
	items,
}: {
	readonly label: string;
	readonly items: readonly SystemSourceHealthItem[];
}) {
	return (
		<ul className="mt-2 max-h-80 space-y-2 overflow-y-auto" aria-label={label}>
			{items.map((item) => (
				<li
					key={`${item.datasetId}-${item.selectedSource}`}
					className="rounded-(--radius-sm) border border-(--color-border-subtle) p-2"
				>
					<div className="flex items-center justify-between gap-2">
						<code className="truncate font-data text-xs">{item.datasetId}</code>
						<StatusBadge
							label={item.nextStep ? item.severity : item.status}
							variant={item.nextStep ? severityVariant(item.severity) : "idle"}
							size="sm"
						/>
					</div>
					<p className="mt-1 break-words font-data text-xs text-(--color-foreground-tertiary)">
						{item.selectedSource} ·{" "}
						{(item.coverageReason && COVERAGE_REASON[item.coverageReason]) || item.reasons.join(" · ") || item.status}
						{item.rows != null && ` · 已存 ${item.rows.toLocaleString()} 行`}
						{item.errorCode && ` · ${item.errorCode}`}
					</p>
					{item.purpose && (
						<p className="mt-1 text-xs">
							{item.purpose} · {item.nextStep ?? "待来源补齐或复核"}
						</p>
					)}
					{!item.purpose && item.nextStep && <p className="mt-1 text-xs">{item.nextStep}</p>}
				</li>
			))}
		</ul>
	);
}

function FundShareGap({ gap }: { readonly gap: string }) {
	if (gap.length <= 150) return <p className="break-words">{gap}</p>;
	const groups = Array.from(
		gap.matchAll(/, (missing|conflicts) ([\s\S]+?)(?=, (?:missing|conflicts) |$)/g),
		(match) => {
			const codes = match[2]?.split(", ") ?? [];
			return `${match[1] === "missing" ? "缺失" : "冲突"} ${codes.length} 只 · ${codes.slice(0, 3).join("、")}`;
		},
	);
	return (
		<details>
			<summary className="cursor-pointer break-words">
				{groups.length > 0 ? `${groups.join("；")} · 查看完整名单` : "查看份额覆盖明细"}
			</summary>
			<p className="max-h-48 overflow-y-auto break-words">{gap}</p>
		</details>
	);
}

function SourceHealthCard({ state }: { readonly state: SourceHealthState }) {
	const data = state.kind === "measured" || state.kind === "previous" ? state.data : undefined;
	const variant =
		state.kind === "unavailable"
			? "critical"
			: state.kind === "measured"
				? state.data.attentionRequiredCount > 0
					? "warning"
					: "idle"
				: "idle";
	return (
		<Panel data-info-level="l2" data-info-unit="source-health">
			<PanelHeader
				title="Source health"
				count={data?.totalReports}
				actions={<StatusBadge label={sourceHealthLabel(state)} variant={variant} size="sm" />}
			/>
			<PanelBody className="p-3">
				{state.kind === "unavailable" && state.error && (
					<p role="alert" className="text-xs text-(--color-risk-critical-fg)">
						{errorMessage(state.error)}
					</p>
				)}
				{state.kind === "loading" && (
					<div role="status">
						<p className="text-xs">来源健康加载中</p>
						<LoadingSkeleton variant="metric" />
					</div>
				)}
				{state.kind === "unmeasured" && <p className="text-xs">尚无来源健康查询范围</p>}
				{data && (
					<>
						<p className="mb-2 text-xs text-(--color-foreground-secondary)">
							{state.kind === "previous" ? "上次证据" : "证据日期"} ·{" "}
							<time dateTime={data.tradeDate}>{data.tradeDate}</time>
						</p>
						<div className="grid grid-cols-2 gap-2 text-center">
							{[
								["待办", state.kind === "previous" ? "待核验" : attentionCount(data)],
								["no fallback", data.noFallbackSourceCount],
							].map(([label, value]) => (
								<div key={label} className="rounded-(--radius-sm) bg-(--color-surface-strip) p-2">
									<strong className="block font-data text-base">{value}</strong>
									<span className="text-xs text-(--color-foreground-tertiary)">{label}</span>
								</div>
							))}
						</div>
						{data.fundShare && (
							<section aria-label="ETF 市场份额" className="mt-3 space-y-1 text-xs">
								<p>
									ETF 市场份额 · {data.fundShare.freshness === "fresh" ? "已完成" : "待核验"}
									{data.fundShare.rows != null && ` · 市场回执 ${data.fundShare.rows.toLocaleString()} 行`}
								</p>
								{data.fundShare.completedAt && (
									<p>
										完成于{" "}
										<time dateTime={data.fundShare.completedAt}>
											{formatTimestamp(data.fundShare.completedAt, "Asia/Shanghai")}
										</time>
									</p>
								)}
								{data.fundShare.gap && <FundShareGap gap={data.fundShare.gap} />}
							</section>
						)}
						{data.attentionItems.length > 0 ? (
							<SourceHealthItems label="来源待办" items={data.attentionItems.slice(0, ATTENTION_VISIBLE_LIMIT)} />
						) : (
							<p className="mt-3 text-xs">{data.cutoffEvidenceMissing ? "待办尚无法核验" : "当前无待办"}</p>
						)}
						{data.attentionItems.length > ATTENTION_VISIBLE_LIMIT && (
							<details className="mt-2 text-xs">
								<summary className="cursor-pointer">全部待办（{data.attentionItems.length}）</summary>
								<SourceHealthItems label="全部待办" items={data.attentionItems} />
							</details>
						)}
						{data.sourceNotes.length > 0 && (
							<details className="mt-2 text-xs">
								<summary className="cursor-pointer">来源说明与待补（{data.sourceNotes.length}）</summary>
								<SourceHealthItems label="来源说明与待补" items={data.sourceNotes} />
							</details>
						)}
					</>
				)}
			</PanelBody>
		</Panel>
	);
}

export function SystemPage() {
	const [tradeDate, setTradeDate] = useState<string>();
	const [activeOverlay, setActiveOverlay] = useState<SystemOverlayId | null>(null);
	const overview = useSystemOverview(tradeDate);
	const assets = overview.assets.data ?? [];
	const { sourceHealth } = overview;
	let health: SourceHealthState = { kind: "unmeasured" };
	if (sourceHealth.isError || overview.assets.isError) {
		health = { kind: "unavailable", error: sourceHealth.error };
	} else if (sourceHealth.isLoading) {
		health = { kind: "loading" };
	} else if (sourceHealth.data) {
		health = { kind: sourceHealth.isPlaceholderData ? "previous" : "measured", data: sourceHealth.data };
	}
	const isRefreshing = [overview.assets, sourceHealth].some((query) => query.isFetching && query.data !== undefined);
	const focusedTask = health.kind === "measured" ? health.data.attentionItems[0] : undefined;

	function refresh(): void {
		void overview.assets.refetch();
		void sourceHealth.refetch();
	}

	return (
		<>
			<OpsConsoleLayout
				className="pb-(--height-status-bar) [&_[data-slot='detail']]:border-l [&_[data-slot='detail']]:border-(--color-border-subtle) [&_[data-slot='detail']]:bg-(--color-surface-1) [&_[data-slot='health']]:border-b [&_[data-slot='health']]:border-(--color-border-subtle) [&_[data-slot='health']]:bg-(--color-surface-strip)"
				health={<SystemHealthStrip assetCount={overview.assets.data?.length} state={health} />}
				main={
					<main className="flex h-full min-h-0 flex-col" aria-label="平台治理总览">
						<div className="flex min-h-11 flex-wrap items-center gap-3 border-b border-(--color-border-subtle) bg-(--color-surface-strip) px-4 py-2">
							<div className="min-w-0 flex-1">
								<p className="text-xs font-medium text-(--color-foreground)">Catalog-backed operations</p>
								<p className="truncate text-xs text-(--color-foreground-tertiary)">
									{sourceHealth.data?.totalReports ?? overview.datasetIds.length} datasets · exact trade date scope
								</p>
							</div>
							<label className="flex items-center gap-2 text-xs text-(--color-foreground-secondary)">
								<span>交易日</span>
								<input
									type="date"
									value={tradeDate ?? sourceHealth.data?.tradeDate ?? ""}
									onChange={(event) => setTradeDate(event.currentTarget.value || undefined)}
									className="h-7 rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) px-2 font-data text-xs text-(--color-foreground)"
								/>
							</label>
							{isRefreshing && <StatusBadge label="refreshing" variant="idle" size="sm" />}
							<Button type="button" variant="outline" size="xs" onClick={refresh}>
								刷新证据
							</Button>
							<PageActionBar ariaLabel="平台治理操作" actions={systemActions} onOpen={setActiveOverlay} />
						</div>

						<div className="min-h-0 flex-1 overflow-y-auto p-(--density-panel-padding)">
							{overview.assets.isLoading && (
								<div role="status" aria-label="正在加载 Catalog assets">
									<LoadingSkeleton variant="table" rows={6} />
								</div>
							)}
							{overview.assets.isError && (
								<Panel>
									<PanelHeader title="Catalog API 不可用" />
									<PanelBody className="p-4">
										<p role="alert" className="text-sm text-(--color-risk-critical-fg)">
											{errorMessage(overview.assets.error)}
										</p>
										<Button
											className="mt-3"
											type="button"
											variant="outline"
											size="sm"
											onClick={() => void overview.assets.refetch()}
										>
											重试
										</Button>
									</PanelBody>
								</Panel>
							)}
							{overview.assets.isSuccess && assets.length === 0 && (
								<Panel>
									<PanelHeader title="Catalog assets" count={0} />
									<PanelBody className="p-4">
										<p role="status" className="text-sm text-(--color-foreground-secondary)">
											尚无 catalog asset。总览不会用 prototype fixture 伪造 provider、任务或资源指标。
										</p>
									</PanelBody>
								</Panel>
							)}
							{assets.length > 0 && (
								<div className="space-y-(--section-gap)">
									<Panel data-info-level="l1" data-info-unit="catalog-assets">
										<PanelHeader
											title="Catalog assets"
											count={assets.length}
											subtitle="freshness · schema · storage evidence"
										/>
										<PanelBody className="overflow-x-auto">
											<table className="w-full min-w-[44rem] text-left text-xs" aria-label="Catalog assets">
												<thead className="bg-(--color-surface-strip) text-(--color-foreground-tertiary)">
													<tr>
														{["Dataset", "Namespace", "Source", "Freshness", "Rows", "Schema"].map((label) => (
															<th key={label} className="px-3 py-2 font-medium">
																{label}
															</th>
														))}
													</tr>
												</thead>
												<tbody className="divide-y divide-(--color-border-subtle)">
													{assets.slice(0, ASSET_VISIBLE_LIMIT).map((asset) => (
														<tr
															key={`${asset.namespace}:${asset.datasetId}:${asset.source}`}
															className="hover:bg-(--color-interaction-hover-subtle-bg)"
														>
															<td className="px-3 py-2 font-data text-(--color-foreground)">{asset.datasetId}</td>
															<td className="px-3 py-2 text-(--color-foreground-secondary)">{asset.namespace}</td>
															<td className="px-3 py-2">
																<StatusBadge label={asset.source} variant="idle" size="sm" />
															</td>
															<td className="px-3 py-2 font-data text-(--color-foreground-secondary)">
																{formatTimestamp(asset.freshnessAt)}
															</td>
															<td className="px-3 py-2 font-data tabular-nums text-(--color-foreground-secondary)">
																{asset.rowCount?.toLocaleString() ?? "—"}
															</td>
															<td className="px-3 py-2 font-data text-(--color-foreground-tertiary)">
																<IdentityText value={asset.schemaHash} />
															</td>
														</tr>
													))}
												</tbody>
											</table>
										</PanelBody>
									</Panel>
								</div>
							)}
						</div>
					</main>
				}
				detail={
					<aside
						className="flex h-full flex-col gap-(--section-gap) overflow-y-auto p-(--density-panel-padding)"
						aria-label="治理证据"
					>
						<SourceHealthCard state={health} />
					</aside>
				}
			/>
			<StatusBar spanRail />
			<SystemOverlays
				active={activeOverlay}
				datasetId={focusedTask?.datasetId ?? ""}
				emptyTaskLabel={
					health.kind === "measured" && !health.data.cutoffEvidenceMissing ? "当前无待办" : "待办尚无法核验"
				}
				onClose={() => setActiveOverlay(null)}
				onRefresh={refresh}
				reasons={
					focusedTask
						? [focusedTask.purpose, focusedTask.nextStep, ...focusedTask.reasons].filter(Boolean).join(" · ")
						: ""
				}
				status={focusedTask?.status ?? ""}
				tradeDate={tradeDate ?? sourceHealth.data?.tradeDate ?? ""}
			/>
		</>
	);
}
