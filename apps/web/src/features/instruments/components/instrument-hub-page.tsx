import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useParams } from "@tanstack/react-router";
import { useEffect, useRef, useState } from "react";
import { ApiError } from "@/api/errors";
import { PageActionBar } from "@/components/domain/page-action-overlay";
import { Button } from "@/components/ui/button";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import {
	deleteWatchlistItem,
	instrumentEntityQueries,
	upsertWatchlistItem,
	watchlistItemsKeys,
} from "@/entities/instrument";
import { ObjectHubLayout } from "@/features/shell";
import { useMeasuredRead } from "@/hooks/use-measured-read";
import { ErrorState } from "@/lib/error-boundary";
import { attachGlobalShortcuts } from "@/lib/keyboard-registry";
import { hasValidId, InstrumentSourceClock, useActiveQueryClockKey } from "../hooks/use-instrument-workspace";
import { type InstrumentHubSearch, type InstrumentHubTab, signalSourceClock } from "../model/instrument-hub-search";
import type { TechnicalResearchEvidence } from "../model/technical-evidence";
import { instrumentQueries } from "../queries/instrument-queries";
import { InstrumentCapitalView } from "./instrument-capital-view";
import { InstrumentChartView } from "./instrument-chart-view";
import { InstrumentFundamentalsView } from "./instrument-fundamentals-view";
import { InstrumentMetaStrip } from "./instrument-meta-strip";
import { type InstrumentOverlayId, InstrumentPageOverlays, instrumentActions } from "./instrument-page-overlays";
import { InstrumentTechnicalView } from "./instrument-technical-view";

function normalizeTab(raw: InstrumentHubSearch["tab"]): InstrumentHubTab {
	if (raw === "fundamentals" || raw === "capital" || raw === "technical") return raw;
	// Merge legacy "overview" directly into "chart" so naked K-line chart occupies primary visual first.
	return "chart";
}

export function InstrumentHubPage({
	search = {},
	onTabChange,
}: {
	readonly search?: InstrumentHubSearch;
	readonly onTabChange?: (nextTab: InstrumentHubTab) => void;
}) {
	const queryClient = useQueryClient();
	const { id } = useParams({ strict: false }) as { id: string };
	const instrumentId = id ?? "";
	const { query: detailQuery, retry: retryIdentity } = useMeasuredRead("instrument", (beginRead) =>
		instrumentQueries.detail(instrumentId, { enabled: hasValidId(instrumentId), beginRead }),
	);
	const clock = useActiveQueryClockKey();
	// Identity is the gate for the whole page: an id missing from the master table
	// must never fan out into six more 404s from the views below.
	const unknownInstrument =
		!hasValidId(instrumentId) || (detailQuery.error instanceof ApiError && detailQuery.error.status === 404);
	const identityKnown = detailQuery.data !== undefined;
	const watchlistQuery = useQuery(
		instrumentEntityQueries.watchlistItems({
			enabled: identityKnown,
			staleTime: 30_000,
		}),
	);
	const instrumentLabel = detailQuery.data
		? `${detailQuery.data.ticker}${detailQuery.data.exchange === "SSE" ? ".SH" : detailQuery.data.exchange === "SZSE" ? ".SZ" : detailQuery.data.exchange === "BSE" ? ".BJ" : ""} ${detailQuery.data.name}`
		: `标的 #${instrumentId}`;
	const [localTab, setLocalTab] = useState<InstrumentHubTab>(() => normalizeTab(search.tab));
	const [chartObjectMode, setChartObjectMode] = useState<"tomorrow_candidate" | "today_plan" | undefined>(
		search.source === "screener" && !search.plan_id
			? "tomorrow_candidate"
			: search.source === "signals" || search.plan_id
				? "today_plan"
				: undefined,
	);
	const [activeOverlay, setActiveOverlay] = useState<InstrumentOverlayId | null>(null);
	const [feedback, setFeedback] = useState<string | null>(null);
	const [technicalEvidence, setTechnicalEvidence] = useState<TechnicalResearchEvidence | null>(null);

	// Bidirectional sync when search.tab changes via URL navigation or back/forward.
	const resolvedSearchTab = normalizeTab(search.tab);
	useEffect(() => {
		setLocalTab(resolvedSearchTab);
	}, [resolvedSearchTab]);

	const activeTab: InstrumentHubTab = onTabChange ? resolvedSearchTab : localTab;

	const research =
		activeTab === "technical" && technicalEvidence?.instrumentId === instrumentId ? technicalEvidence : null;

	const handleTabChange = (nextValue: string) => {
		const nextTab = normalizeTab(nextValue as InstrumentHubSearch["tab"]);
		const wasChart = activeTab === "chart";
		const isChart = nextTab === "chart";
		setLocalTab(nextTab);
		onTabChange?.(nextTab);
		// TabsList moves between InstrumentMetaStrip (chart) and ObjectHubLayout.tabs (other tabs),
		// so restore keyboard focus to the newly mounted active trigger after switching across that seam.
		if (wasChart !== isChart) {
			requestAnimationFrame(() => {
				const activeTrigger = document.querySelector<HTMLElement>(
					'[data-testid="object-hub-tabs"] [role="tab"][data-state="active"], [data-testid="object-hub-tabs"] [role="tab"][aria-selected="true"]',
				);
				activeTrigger?.focus();
			});
		}
	};

	const numericInstrumentId = Number(instrumentId);
	const serverInWatchlist =
		Number.isInteger(numericInstrumentId) &&
		numericInstrumentId > 0 &&
		(watchlistQuery.data ?? []).some((item) => item.instrument_id === numericInstrumentId);
	const inWatchlistRef = useRef(serverInWatchlist);
	useEffect(() => {
		inWatchlistRef.current = serverInWatchlist;
	}, [serverInWatchlist]);

	function addWatchlist(): void {
		const numericId = Number(instrumentId);
		if (!Number.isInteger(numericId) || numericId <= 0) {
			setFeedback("标的 identity 无效，未写入本机自选");
		} else {
			inWatchlistRef.current = true;
			void upsertWatchlistItem(numericId, {})
				.then(() => queryClient.invalidateQueries({ queryKey: watchlistItemsKeys.all }))
				.catch(() => null);
			setFeedback(`${instrumentLabel} 已加入自选股`);
		}
		setActiveOverlay(null);
	}

	useEffect(() => {
		if (!identityKnown) return;
		const numericId = Number(instrumentId);
		if (!Number.isInteger(numericId) || numericId <= 0) return;
		return attachGlobalShortcuts({
			onListKey: (key) => {
				if (key !== "w") return;
				const nextAdded = !inWatchlistRef.current;
				inWatchlistRef.current = nextAdded;
				if (nextAdded) {
					void upsertWatchlistItem(numericId, {})
						.then(() => queryClient.invalidateQueries({ queryKey: watchlistItemsKeys.all }))
						.catch(() => null);
				} else {
					void deleteWatchlistItem(numericId)
						.then(() => queryClient.invalidateQueries({ queryKey: watchlistItemsKeys.all }))
						.catch(() => null);
				}
				setFeedback(nextAdded ? `${instrumentLabel} 已加入自选股` : `${instrumentLabel} 已移出自选股`);
			},
		});
	}, [identityKnown, instrumentId, instrumentLabel, queryClient]);

	// Esc goes back like the button says. Registered at default priority so it joins
	// the layered unwind: a modal (⌘K) still wins and the shell's trail fallback never runs with it.
	useEffect(() => {
		if (!unknownInstrument) return;
		return attachGlobalShortcuts({
			onEscape: () => {
				window.history.back();
				return true;
			},
		});
	}, [unknownInstrument]);

	if (unknownInstrument) {
		return (
			<section
				data-testid="instrument-missing"
				data-info-level="l1"
				data-info-unit="instrument-missing"
				className="flex h-full flex-col items-center justify-center gap-3 p-8 text-center"
			>
				<h1 className="ditto-page-title font-semibold leading-tight text-(--color-foreground)">
					标的主表里没有这只标的
				</h1>
				<p className="max-w-xl text-sm text-(--color-foreground-secondary)">
					标的 <span className="font-mono">#{instrumentId}</span>{" "}
					不在当前的标的主表里，行情、财务与风险数据都无从读取。常见原因：数据还没有初始化，或者这条引用来自旧账户的历史持仓。
					数据初始化完成后回到本页即可。
				</p>
				<div className="flex items-center gap-2">
					<Button variant="outline" onClick={() => window.history.back()}>
						返回上一页（Esc）
					</Button>
					<Button asChild variant="secondary">
						<Link to="/system">前往系统页</Link>
					</Button>
				</div>
			</section>
		);
	}
	// Loading and failure keep the page title: every state has exactly one h1.
	const pageTitle = <h1 className="ditto-page-title font-semibold text-(--color-foreground)">标的详情</h1>;
	// A failed background refetch must not replace a working page: only a missing identity is an error state.
	if (detailQuery.error && !detailQuery.data) {
		return (
			<section className="flex h-full flex-col gap-3 p-6">
				{pageTitle}
				<ErrorState title="标的身份读取失败" onRetry={retryIdentity} />
			</section>
		);
	}
	if (!detailQuery.data) {
		return (
			<section className="p-6">
				{pageTitle}
				<p role="status" className="mt-2 text-sm text-(--color-foreground-tertiary)">
					正在读取标的…
				</p>
			</section>
		);
	}

	if (!clock.asOfDate)
		return (
			<section className="p-6">
				{pageTitle}
				<p role="status">等待业务时钟 · 暂停读取行情、净值和计划</p>
			</section>
		);
	const isIdentityStale = detailQuery.isError && detailQuery.data !== undefined;

	return (
		<>
			{isIdentityStale && (
				<div
					role="status"
					data-testid="instrument-identity-stale-banner"
					className="flex items-center justify-between gap-2 border-b border-(--feedback-banner-warning-border) bg-(--feedback-banner-warning-bg) px-3 py-1 text-xs text-(--text-primary)"
				>
					<span>身份信息可能已过期（后台刷新失败，当前展示最近一次缓存身份）。</span>
					<Button type="button" size="xs" variant="outline" disabled={detailQuery.isFetching} onClick={retryIdentity}>
						{detailQuery.isFetching ? "重试中…" : "重新核对"}
					</Button>
				</div>
			)}
			<InstrumentSourceClock.Provider value={signalSourceClock(search)}>
				<Tabs value={activeTab} onValueChange={handleTabChange} className="h-full">
					<ObjectHubLayout
						meta={
							<div data-info-level="l1" data-info-unit="instrument-meta">
								<InstrumentMetaStrip
									visit={search.visit}
									source={search.source}
									accountId={search.account_id}
									planId={search.plan_id}
									planVersion={search.plan_version}
									id={instrumentId}
									observeDate={search.observeDate}
									activeObjectMode={activeTab === "chart" ? chartObjectMode : undefined}
									hideBareQuote={activeTab === "chart"}
									trailingActions={
										activeTab === "chart" ? (
											<div
												data-testid="object-hub-tabs"
												data-info-level="l1"
												data-info-unit="instrument-tabs"
												className="flex items-center gap-2"
											>
												<TabsList>
													<TabsTrigger value="chart">行情</TabsTrigger>
													<TabsTrigger value="fundamentals">财务与事件</TabsTrigger>
													<TabsTrigger value="capital">资金</TabsTrigger>
													<TabsTrigger value="technical">技术证据</TabsTrigger>
												</TabsList>
												{feedback && (
													<span className="max-w-48 truncate text-xs text-(--color-foreground-secondary)">
														{feedback}
													</span>
												)}
												<PageActionBar ariaLabel="标的页面操作" actions={instrumentActions} onOpen={setActiveOverlay} />
											</div>
										) : undefined
									}
								/>
							</div>
						}
						tabs={
							activeTab === "chart" ? undefined : (
								<div
									className="hairline-band flex h-7 items-center justify-between gap-2 px-3"
									data-info-level="l1"
									data-info-unit="instrument-tabs"
								>
									<TabsList>
										<TabsTrigger value="chart">行情</TabsTrigger>
										<TabsTrigger value="fundamentals">财务与事件</TabsTrigger>
										<TabsTrigger value="capital">资金</TabsTrigger>
										<TabsTrigger value="technical">技术证据</TabsTrigger>
									</TabsList>
								</div>
							)
						}
						main={
							<>
								<TabsContent value="chart" className="m-0 h-full min-h-0 overflow-y-auto">
									<div data-info-level="l1" data-info-unit="instrument-chart">
										<InstrumentChartView
											visit={search.visit}
											id={instrumentId}
											drill={search.drill}
											observeDate={search.observeDate}
											source={search.source}
											accountId={search.account_id}
											planId={search.plan_id}
											planVersion={search.plan_version}
											returnTo={search.returnTo}
											contextAnomalies={search.contextAnomalies}
											initialPeriod={search.period}
											initialBenchmark={search.compare}
											initialLayout={search.layout}
											onActiveObjectModeChange={setChartObjectMode}
										/>
									</div>
								</TabsContent>
								<TabsContent value="fundamentals" className="m-0 h-full min-h-0 overflow-y-auto">
									<div data-info-level="l1" data-info-unit="instrument-fundamentals">
										<InstrumentFundamentalsView id={instrumentId} observeDate={search.observeDate} />
									</div>
								</TabsContent>
								<TabsContent value="capital">
									<div data-info-level="l1" data-info-unit="instrument-capital">
										<InstrumentCapitalView id={instrumentId} />
									</div>
								</TabsContent>
								<TabsContent value="technical" className="h-full min-h-0 overflow-hidden">
									<div data-info-level="l1" data-info-unit="instrument-technical" className="h-full">
										<InstrumentTechnicalView
											id={instrumentId}
											observeDate={search.observeDate}
											onSnapshotIdentity={setTechnicalEvidence}
										/>
									</div>
								</TabsContent>
							</>
						}
						bottom={
							activeTab === "chart" ? undefined : (
								<div className="flex h-9 items-center gap-3 overflow-hidden border-t border-(--color-border-subtle) bg-(--color-surface-0) px-3">
									<span className="min-w-0 flex-1 truncate text-xs text-(--color-foreground-tertiary)">
										{feedback ?? "按查询时钟严格截断 · 按 W 快速加入/移出自选"}
									</span>
									<PageActionBar ariaLabel="标的页面操作" actions={instrumentActions} onOpen={setActiveOverlay} />
								</div>
							)
						}
					/>
				</Tabs>
			</InstrumentSourceClock.Provider>
			<InstrumentPageOverlays
				active={activeOverlay}
				instrumentId={instrumentId}
				observeDate={search.observeDate}
				onAddWatchlist={addWatchlist}
				onClose={() => setActiveOverlay(null)}
				technicalEvidence={research}
			/>
		</>
	);
}
