import { lazy, Suspense, useMemo } from "react";
import { DittoTable, type DittoTableColumn, MaeMfeScatterPlot, type MaeMfeScatterPoint } from "@/components/data";
import { WorkspaceSplitLayout } from "@/components/layout";
import { Button } from "@/components/ui/button";
import { DittoIcon } from "@/components/ui/ditto-icon";
import type {
	IntradayTcaResponse,
	TagExpectancyRowResponse,
	TradeReplayMetricsResponse,
} from "../../api/review-cockpit";
import { fmtReviewSignedMoney } from "../model/review-view-model";

const LazyIntradayTcaSection = lazy(() =>
	import("./review-intraday-tca-section").then((module) => ({ default: module.ReviewIntradayTcaSection })),
);

export interface ReviewTcaTabProps {
	readonly tca: IntradayTcaResponse | undefined;
	readonly status: "pending" | "success" | "error";
	readonly onRetry: () => void;
	readonly activeDisciplineTag: string | null;
	readonly lastReadTcaTradeId: string | null;
	readonly tradeTagsById: Readonly<Record<string, readonly string[]>> | undefined;
	readonly onClearTagFilter: () => void;
	readonly onReturnToTag: (tag: string, tradeId?: string | null) => void;
	readonly onSelectTrade5m: (tradeId: string, trigger: HTMLButtonElement | SVGCircleElement) => void;
}

/**
 * Tab 2 (`日内成本 TCA`): V15 58/42 `WorkspaceSplitLayout`.
 * Left 58%: 5-Session Intraday Execution Cost Breakdown (T+1 Dual-Caliber TCA).
 * Right 42%: `MaeMfeScatterPlot` (`d3-scale` T+0 5m MAE/MFE) + Extreme Slippage Cases.
 */
export function ReviewTcaTab({
	tca,
	status,
	onRetry,
	activeDisciplineTag,
	lastReadTcaTradeId,
	tradeTagsById,
	onClearTagFilter,
	onReturnToTag,
	onSelectTrade5m,
}: ReviewTcaTabProps) {
	const matchedRows = useMemo(
		() =>
			activeDisciplineTag
				? tca?.trades?.filter((tr) => tradeTagsById?.[tr.trade_id]?.includes(activeDisciplineTag))
				: tca?.trades,
		[activeDisciplineTag, tca?.trades, tradeTagsById],
	);
	const scatterPoints = useMemo<readonly MaeMfeScatterPoint[]>(() => {
		const tcaRows = matchedRows ?? [];

		return tcaRows.flatMap((row) => {
			if (row.t0_lockin_mae_rate == null || row.t0_lockin_mfe_rate == null) {
				return [];
			}
			return [
				{
					id: row.trade_id,
					label: `${row.ticker} ${row.name}`,
					maePct: row.t0_lockin_mae_rate * 100,
					mfePct: row.t0_lockin_mfe_rate * 100,
					rMultiple: row.t0_lockin_mfe_r ?? null,
					tradeDate: row.trade_date,
				},
			];
		});
	}, [matchedRows]);

	const slippageCases = useMemo(
		() =>
			(matchedRows ?? [])
				.flatMap((trade) => {
					const bps = trade.timing_vs_vwap_bps;
					if (trade.vwap_caliber === "unavailable" || trade.day_vwap == null || trade.day_vwap <= 0) return [];
					return bps != null && Number.isFinite(bps) ? [{ trade, bps }] : [];
				})
				.sort((a, b) => Math.abs(b.bps) - Math.abs(a.bps))
				.slice(0, 6),
		[matchedRows],
	);

	if (status === "pending")
		return (
			<p role="status" className="p-4 text-xs text-(--text-secondary)">
				正在读取日内成交分析…
			</p>
		);
	if (status === "error" || !tca)
		return (
			<div role="alert" className="flex items-center gap-2 p-4 text-xs">
				{status === "error" ? "日内成交分析读取失败。" : "日内成交分析与复盘账户、区间或截止日不符。"}
				<Button size="sm" variant="outline" onClick={onRetry}>
					重试日内成交分析
				</Button>
			</div>
		);
	if (activeDisciplineTag && !tradeTagsById)
		return (
			<div role="status" className="flex items-center gap-2 p-4 text-xs">
				成交明细尚未核实，无法按「{activeDisciplineTag}」进行标签筛选。
				<Button size="sm" variant="outline" onClick={onClearTagFilter}>
					清除标签筛选
				</Button>
			</div>
		);
	const through = tca.as_of_date && tca.as_of_date < tca.end_date ? tca.as_of_date : tca.end_date;
	const leftPane = (
		<div className="min-h-full bg-(--surface-panel-base) p-4">
			<p className="mb-2 text-xs text-(--text-secondary)">
				{tca.as_of_date ? `成交按历史时点筛选，交易日截至 ${through}。` : "成交按最新账本修订列示。"}
				分时行情取自现有缓存，可能包含后续修订。
			</p>
			<Suspense
				fallback={<div className="p-4 text-xs text-(--text-tertiary)">正在加载日内微观执行归因（T+1 实盘 TCA）…</div>}
			>
				<LazyIntradayTcaSection
					tca={tca}
					activeTagFilter={activeDisciplineTag}
					highlightedTradeId={lastReadTcaTradeId}
					tradeTagsById={tradeTagsById}
					onClearTagFilter={onClearTagFilter}
					onReturnToTag={onReturnToTag}
					onSelectTrade={onSelectTrade5m}
				/>
			</Suspense>
		</div>
	);

	const rightPane = (
		<div className="flex min-h-full flex-col divide-y divide-(--border-subtle) bg-(--surface-canvas)">
			<section aria-label="T+0 5m MAE/MFE 偏移散点" className="space-y-2 p-4 text-xs">
				<h2 className="ditto-sec-title text-(--text-primary)">T+0 5m MAE / MFE 偏移散点</h2>
				<MaeMfeScatterPlot
					points={scatterPoints}
					selectedId={lastReadTcaTradeId}
					onSelectPoint={(pt, trigger) => onSelectTrade5m(pt.id, trigger)}
				/>
			</section>

			<section aria-label="极端滑点与追高个案" className="space-y-2 p-4 text-xs">
				<h2 className="ditto-sec-title text-(--text-primary)">极端滑点个案（按偏离 VWAP 排序）</h2>
				{slippageCases.length === 0 ? (
					<p className="text-(--text-tertiary)">
						{matchedRows?.length ? "所选成交缺少有效的 VWAP 偏离值，无法排序。" : "暂无可排序的极端滑点记录。"}
					</p>
				) : (
					<ul className="divide-y divide-(--border-subtle) border-y border-(--border-subtle)">
						{slippageCases.map(({ trade, bps }) => (
							<li key={trade.trade_id}>
								<button
									type="button"
									onClick={(event) => onSelectTrade5m(trade.trade_id, event.currentTarget)}
									className="flex w-full items-center justify-between gap-2 py-2 text-left hover:bg-(--interaction-hover-subtle-bg)"
								>
									<span className="flex min-w-0 flex-wrap items-baseline gap-x-2 text-(--text-primary)">
										<span className="font-data wrap-anywhere">
											{trade.ticker} {trade.name} · {trade.side === "buy" ? "买入" : "卖出"}
										</span>
										<span className="font-data text-(--text-secondary)">
											<span className="whitespace-nowrap">{trade.trade_date}</span>{" "}
											{trade.has_exact_timestamp && trade.executed_at ? trade.executed_at : "缺时刻"}
										</span>
									</span>
									<span className="shrink-0 font-tabular whitespace-nowrap text-(--text-secondary)">
										{bps.toFixed(1)} bps
									</span>
								</button>
							</li>
						))}
					</ul>
				)}
			</section>
		</div>
	);

	return (
		<WorkspaceSplitLayout
			splitColumns="minmax(0, 58fr) minmax(0, 42fr)"
			left={leftPane}
			right={rightPane}
			leftHint="点击单笔成交进入 5m 日内回放 · 可返回关联纪律标签"
			rightHint="←/→ 遍历 MAE/MFE 散点 · 点击查看 5m 滑点"
		/>
	);
}

export interface ReviewTagsTabProps {
	readonly tagRows: readonly TagExpectancyRowResponse[] | undefined;
	readonly tagColumns: readonly DittoTableColumn<TagExpectancyRowResponse>[];
	readonly tradeCount: number;
	readonly rSampleCount: number;
	readonly lastReadTag: string | null;
	readonly lastReadTcaTradeId: string | null;
	readonly activeDisciplineTag: string | null;
	readonly allTrades: readonly TradeReplayMetricsResponse[] | undefined;
	readonly onOpenTradeReplay: (tradeId: string, triggerEl: HTMLElement | null) => void;
}

/**
 * Tab 3 (`纪律标签`): V15 58/42 `WorkspaceSplitLayout`.
 * Left 58%: PA / ICT / Wyckoff Tag Expectancy Matrix (`review-tag-expectancy`).
 * Right 42%: Filtered Trade Replay List matching the active or last-read tag.
 */
export function ReviewTagsTab({
	tagRows,
	tagColumns,
	tradeCount,
	rSampleCount,
	lastReadTag,
	lastReadTcaTradeId,
	activeDisciplineTag,
	allTrades,
	onOpenTradeReplay,
}: ReviewTagsTabProps) {
	const focusTag = activeDisciplineTag ?? lastReadTag;
	const matchedTrades = useMemo(
		() => (focusTag ? allTrades?.filter((t) => t.tags.includes(focusTag)) : allTrades),
		[allTrades, focusTag],
	);

	const leftPane = (
		<section
			aria-label="PA/ICT/威科夫标签 1R 期望矩阵"
			className="min-h-full space-y-2.5 bg-(--surface-panel-base) p-4"
		>
			<div className="flex flex-wrap items-baseline justify-between gap-2">
				<div className="flex flex-wrap items-center gap-2">
					<h2 className="ditto-sec-title text-(--text-primary)">PA / ICT / 威科夫与纪律标签胜率期望矩阵</h2>
					{lastReadTag && (
						<span
							data-testid="review-last-read-tag-badge"
							className="rounded-(--radius-2) border border-(--brand-accent) bg-(--brand-accent-subtle) px-2 py-0.5 text-xs text-(--brand-accent)"
						>
							最近阅读标签：{lastReadTag}
							{lastReadTcaTradeId ? ` · 关联 TCA 成交 ${lastReadTcaTradeId}` : ""}
						</span>
					)}
				</div>
				<span className="font-tabular text-xs text-(--text-tertiary)">
					总成交 {tradeCount} 笔 · 有效 1R 样本 {rSampleCount} 笔
				</span>
			</div>
			{tagRows ? (
				<DittoTable
					tableId="review-tag-expectancy"
					caption="标签胜率与 1R 期望矩阵"
					tableAriaLabel="标签胜率与 1R 期望矩阵"
					rows={tagRows}
					columns={tagColumns}
					getRowKey={(r) => r.tag}
					showPresetBar={false}
					emptyMessage="当前周期尚无已打标签成交；可在 Manual 录单或次日信号中勾选 PA/ICT/威科夫标签。"
				/>
			) : (
				<p role="status">当前账户与区间的标签统计尚未核实。</p>
			)}
		</section>
	);

	const rightPane = !matchedTrades ? (
		<p role="status" className="p-4 text-xs text-(--text-secondary)">
			成交明细尚未核实，关联回放暂停。
		</p>
	) : (
		<section aria-label="关联标签成交回放列表" className="min-h-full space-y-2 bg-(--surface-canvas) p-4 text-xs">
			<h2 className="ditto-sec-title text-(--text-primary)">
				{focusTag
					? `标签「${focusTag}」关联成交（${matchedTrades.length} 笔）`
					: `周期全部成交（${matchedTrades.length} 笔）`}
			</h2>
			{matchedTrades.length === 0 ? (
				<p className="text-(--text-tertiary)">暂无关联该标签的闭环成交记录。</p>
			) : (
				<ul className="divide-y divide-(--border-subtle) border-y border-(--border-subtle)">
					{matchedTrades.map((tr) => (
						<li
							key={tr.trade_id}
							data-highlighted={lastReadTcaTradeId === tr.trade_id}
							className="data-[highlighted=true]:bg-(--interaction-selected-bg)"
						>
							<button
								type="button"
								onClick={(e) => onOpenTradeReplay(tr.trade_id, e.currentTarget)}
								className="flex w-full items-center justify-between gap-2 py-2 text-left hover:bg-(--interaction-hover-subtle-bg)"
							>
								<span className="truncate font-data text-(--text-primary)">
									{tr.ticker} {tr.name} · {tr.entry_date}
								</span>
								<span className="inline-flex shrink-0 items-center gap-1.5 font-tabular text-(--text-secondary)">
									<span>{tr.net_pnl !== null ? fmtReviewSignedMoney(tr.net_pnl) : "待核"}</span>
									<DittoIcon name="arrow-right" size={11} />
								</span>
							</button>
						</li>
					))}
				</ul>
			)}
		</section>
	);

	return (
		<WorkspaceSplitLayout
			splitColumns="minmax(0, 58fr) minmax(0, 42fr)"
			left={leftPane}
			right={rightPane}
			leftHint="点击「联动 TCA」切入该标签日内滑点分析"
			rightHint="点击成交直接打开 K 线复盘抽屉"
		/>
	);
}

export interface ReviewBlindTabProps {
	readonly tradeCount: number | undefined;
	readonly onOpenBlindReplay: (() => void) | undefined;
}

/**
 * Tab 4 (`独立盲测`): Focused entry card explaining anti-peeking full-canvas protocol.
 */
export function ReviewBlindTab({ tradeCount, onOpenBlindReplay }: ReviewBlindTabProps) {
	return (
		<div className="mx-auto flex max-w-2xl flex-col items-center gap-4 px-6 py-12 text-center">
			<div className="flex size-11 items-center justify-center rounded-full border border-(--border-subtle) bg-(--surface-canvas) text-(--text-primary)">
				<DittoIcon name="clock" size={20} />
			</div>
			<h2 className="text-base font-semibold text-(--text-primary)">全画布反偷看独立盲测训练营</h2>
			<p className="text-xs leading-relaxed text-(--text-secondary)">
				进入盲测后，界面将自动隐藏全局时钟、未来日历、资金摘要与侧边栏，严格逐根步进（`[` /
				`]`），仅在锁定决策后揭示后续走势与 1R 盈亏结果。
				{tradeCount === undefined
					? "当前账户成交或行情截止尚未核实，无法启动盲测。"
					: `当前周期可抽样成交 ${tradeCount} 笔。`}
			</p>
			<Button size="sm" variant="default" disabled={!onOpenBlindReplay} onClick={onOpenBlindReplay}>
				启动全画布反偷看盲测
			</Button>
		</div>
	);
}
