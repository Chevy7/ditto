import { Link } from "@tanstack/react-router";
import { LoadingSkeleton } from "@/components/data/skeleton/loading-skeleton";
import { Button } from "@/components/ui/button";
import { useQueryClockStore } from "@/features/shell";
import { formatSignedPct, pctDirectionClass } from "@/lib/format-market";
import { sessionDateTime } from "@/lib/iso-calendar-date";
import type { LiveQuoteFreshnessState } from "../api/markets";
import { useLiveMarketOverview } from "../hooks/use-markets";
import type { LiveMarketGroupViewModel, LiveMarketQuoteViewModel } from "../model/live-overview";

const FOUR_DECIMAL_FX_TICKERS = new Set(["USDCNH", "USDCNY", "EURUSD", "GBPUSD", "AUDUSD"]);
const BACKUP_SOURCE_BADGES = new Set(["eltdx", "Yahoo"]);

function formatLivePrice(item: LiveMarketQuoteViewModel): string {
	const price = item.lastPrice;
	if (price === null || !Number.isFinite(price)) return "—";
	if (item.isYieldRate) {
		return `${(price * 100).toFixed(3)}%`;
	}
	if (FOUR_DECIMAL_FX_TICKERS.has(item.ticker)) {
		return price.toFixed(4);
	}
	const digits = Math.abs(price) >= 10_000 ? 1 : 2;
	return price.toLocaleString("en-US", {
		minimumFractionDigits: digits,
		maximumFractionDigits: digits,
	});
}

function formatPairedSpread(item: LiveMarketQuoteViewModel): string | null {
	const spread = item.pairedSpreadValue;
	if (spread === null || !Number.isFinite(spread)) return null;
	const label = item.pairedSpreadLabel ?? "价差";
	const sign = spread > 0 ? "+" : spread < 0 ? "−" : "";
	const absVal = Math.abs(spread);
	if (item.pairedSpreadUnit === "bps") {
		const decimals = Number.isInteger(absVal) ? 0 : 1;
		return `${label} ${sign}${absVal.toFixed(decimals)}bp`;
	}
	return `${label} ${sign}${absVal.toFixed(2)}`;
}

function formatUtcClockShort(iso: string | null | undefined): string {
	if (!iso) return "—";
	const parsed = new Date(iso);
	if (Number.isNaN(parsed.getTime())) return "—";
	return parsed.toLocaleTimeString("zh-CN", {
		hour12: false,
		timeZone: "Asia/Shanghai",
		hour: "2-digit",
		minute: "2-digit",
		second: "2-digit",
	});
}

function freshnessMeta(
	state: LiveQuoteFreshnessState,
	sourceBadge?: string,
): {
	readonly label: string;
	readonly title: string;
	readonly dotClass: string | null;
	readonly textClass: string;
} {
	const sourceSuffix = sourceBadge ? ` · 来源 ${sourceBadge}` : "";
	if (state === "live") {
		return {
			label: "实时",
			title: `实时报价${sourceSuffix}`,
			dotClass: "bg-(--color-system-healthy)",
			textClass: "text-(--color-system-healthy)",
		};
	}
	if (state === "delayed_10m") {
		return {
			label: "延迟 10 分",
			title: `免费 10 分钟延迟口径${sourceSuffix}`,
			dotClass: null,
			textClass: "text-(--text-secondary)",
		};
	}
	if (state === "stale") {
		return {
			label: "陈旧",
			title: `上游陈旧或不可达，已回退最近有效内存快照${sourceSuffix}`,
			dotClass: "bg-(--color-risk-warning)",
			textClass: "text-(--color-risk-warning)",
		};
	}
	return {
		label: "休市",
		title: `当前非交易时段${sourceSuffix}`,
		dotClass: null,
		textClass: "text-(--text-tertiary)",
	};
}

function FreshnessBadge({
	state,
	sourceBadge,
}: {
	readonly state: LiveQuoteFreshnessState;
	readonly sourceBadge?: string;
}) {
	const meta = freshnessMeta(state, sourceBadge);
	return (
		<span
			data-testid={`live-freshness-${state}`}
			title={meta.title}
			className={`inline-flex shrink-0 items-center gap-1 font-data text-xs leading-none font-medium tracking-wide ${meta.textClass}`}
		>
			{meta.dotClass ? <span aria-hidden="true" className={`size-1.5 rounded-full ${meta.dotClass}`} /> : null}
			{meta.label}
		</span>
	);
}

function LiveGroupPanel({
	group,
	degraded,
}: {
	readonly group: LiveMarketGroupViewModel;
	readonly degraded: readonly string[];
}) {
	const first = group.items[0]?.freshnessState;
	const headerState = first && group.items.every((item) => item.freshnessState === first) ? first : null;
	return (
		<section
			data-testid={`live-market-group-${group.groupKey}`}
			aria-label={group.title}
			className="flex min-w-0 flex-col border-b border-(--border-subtle) bg-(--surface-panel-base) px-3 py-2.5 md:border-r"
		>
			<div className="mb-1.5 flex items-center justify-between gap-2 border-b border-(--border-subtle) pb-1">
				<div className="flex min-w-0 items-baseline gap-1.5">
					<h3 className="truncate text-sm font-semibold text-(--text-primary)">{group.title}</h3>
					<span className="shrink-0 font-tabular text-sm text-(--text-tertiary)">{group.items.length}</span>
				</div>
				{headerState ? (
					<FreshnessBadge state={headerState} />
				) : (
					<span className="text-sm text-(--text-tertiary)">分项时效</span>
				)}
			</div>

			<div className="flex flex-col divide-y divide-(--border-subtle)">
				{group.items.map((item) => {
					const spreadText = formatPairedSpread(item);
					const hasHistoryLink = item.instrumentId !== null && item.instrumentId > 0;
					const stale = item.freshnessState === "stale";
					const impaired = degraded.includes(item.sourceBadge);
					const showSourceBadge = stale || impaired || BACKUP_SOURCE_BADGES.has(item.sourceBadge);
					return (
						<div
							key={item.ticker}
							data-testid={`live-quote-row-${item.ticker}`}
							className="grid grid-cols-[minmax(0,1fr)_auto_auto] items-center gap-x-2 py-1 text-sm hover:bg-(--interaction-hover-subtle-bg)"
						>
							<div className="flex min-w-0 flex-col">
								<div className="flex min-w-0 items-baseline gap-1.5">
									{hasHistoryLink ? (
										<Link
											to="/instruments/$id"
											params={{ id: String(item.instrumentId) }}
											search={{ tab: "chart" }}
											className="truncate font-medium text-(--text-primary) hover:text-(--text-link)"
										>
											{item.name}
										</Link>
									) : (
										<span className="truncate font-medium text-(--text-primary)">{item.name}</span>
									)}
									<span className="shrink-0 font-data text-xs text-(--text-tertiary)">{item.ticker}</span>
									{showSourceBadge ? (
										<span
											data-testid={`live-source-${item.ticker}`}
											className="shrink-0 font-data text-xs text-(--text-tertiary)"
											title={`当前报价由 ${item.sourceBadge} 提供`}
										>
											{item.sourceBadge}
										</span>
									) : null}
								</div>
								{spreadText ? (
									<span
										data-testid={`live-spread-${item.ticker}`}
										className="truncate font-tabular text-sm text-(--text-secondary)"
									>
										{spreadText}
									</span>
								) : null}
							</div>

							<div className="text-right font-tabular font-medium text-(--text-primary)">{formatLivePrice(item)}</div>

							<div className="flex min-w-[78px] items-center justify-end gap-1.5">
								<span className={`font-tabular ${pctDirectionClass(item.changeRate)}`}>
									{formatSignedPct(item.changeRate)}
								</span>
								{!headerState && <FreshnessBadge state={item.freshnessState} sourceBadge={item.sourceBadge} />}
							</div>
							{(stale || impaired) && (
								<p className="col-span-full text-sm text-(--color-risk-warning)">
									{sessionDateTime(item.quoteTime ?? "")?.slice(5) ?? "报价时间未知"} 北京时间 ·{" "}
									{stale ? "陈旧，不可作当前报价" : "来源降级，交叉核对后使用"}
								</p>
							)}
						</div>
					);
				})}
			</div>
		</section>
	);
}

export function MarketsLiveGlobalBoard() {
	const clockMode = useQueryClockStore((state) => state.mode);
	const liveQuery = useLiveMarketOverview();

	if (clockMode === "historical") {
		return (
			<section
				data-testid="markets-live-global-board"
				aria-label="全球实时行情矩阵"
				className="flex items-center justify-between gap-2 border-b border-(--border-subtle) bg-(--surface-canvas) px-4 py-2 text-sm text-(--text-secondary)"
			>
				<h2 className="font-semibold text-(--text-primary)">全球实时行情矩阵</h2>
				<span>历史时点回放模式已暂停实时行情轮询（零前视隔离）。</span>
			</section>
		);
	}

	const data = liveQuery.data;
	const groups = data?.groups ?? [];
	const degradedLabels = data?.degradedSources ?? [];

	return (
		<section
			data-testid="markets-live-global-board"
			aria-label="全球实时行情矩阵"
			className="flex min-w-0 flex-col border-b border-(--border-subtle) bg-(--surface-panel-base)"
		>
			<div className="flex flex-wrap items-center justify-between gap-2 border-b border-(--border-subtle) bg-(--surface-canvas) px-4 py-1.5 text-sm">
				<div className="flex flex-wrap items-baseline gap-2">
					<h2 className="text-sm font-semibold text-(--text-primary)">全球实时行情矩阵</h2>
					<span className="text-(--text-tertiary)">
						六组跨市场按需直连 · 仅内存态不入历史湖 · 点击标的查看 16 年日 K
					</span>
				</div>
				<div className="flex flex-wrap items-center gap-3">
					{degradedLabels.length > 0 ? (
						<span data-testid="live-market-degraded-banner" className="text-(--color-risk-warning)">
							部分源降级：{degradedLabels.join(" / ")}
						</span>
					) : null}
					<span className="font-tabular text-(--text-tertiary)">刷新 {formatUtcClockShort(data?.fetchedAt)}</span>
					<Button
						type="button"
						size="xs"
						variant="ghost"
						onClick={() => void liveQuery.refetch()}
						disabled={liveQuery.isFetching}
					>
						{liveQuery.isFetching ? "刷新中" : "刷新"}
					</Button>
				</div>
			</div>

			{liveQuery.isLoading ? (
				<div className="p-3">
					<LoadingSkeleton variant="table" />
				</div>
			) : liveQuery.isError ? (
				<div
					role="alert"
					className="flex flex-wrap items-center justify-between gap-2 px-4 py-2.5 text-sm text-(--text-secondary)"
				>
					<span>全球实时行情暂不可达，历史数据湖视图不受影响。</span>
					<Button type="button" size="xs" variant="outline" onClick={() => void liveQuery.refetch()}>
						重试实时行情
					</Button>
				</div>
			) : (
				<div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3">
					{groups.map((group) => (
						<LiveGroupPanel key={group.groupKey} group={group} degraded={data?.degradedBadges ?? []} />
					))}
				</div>
			)}
		</section>
	);
}
