import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { lazy, Suspense, useEffect, useMemo, useRef, useState } from "react";
import type { InstrumentAutocompleteOption } from "@/components/data";
import { Button } from "@/components/ui/button";
import { DittoCheckbox } from "@/components/ui/ditto-checkbox";
import { DittoIcon } from "@/components/ui/ditto-icon";
import { useQueryClockStore } from "@/features/shell";
import { describeApiError } from "@/lib/api-error-text";
import { shanghaiTodayIso } from "@/lib/format-market";
import { isConsolidatedManualAccountId } from "../../api/manual-accounts";
import { configurePaperAutoFollow, runPaperAutoFollow } from "../../api/paper-accounts";
import type { PortfolioComparisonIdentity } from "../../api/portfolio-comparison";
import { tradingKeys } from "../../api/query-keys";
import {
	accountPerformanceSummaryQueryOptions,
	activeStrategyPortfoliosForPaperQueryOptions,
	manualAccountsQueryOptions,
	manualLedgerQueryOptions,
	paperAccountsQueryOptions,
	paperAutoFollowQueryOptions,
	paperLedgerQueryOptions,
	paperSessionsQueryOptions,
	pendingCorporateActionsQueryOptions,
} from "../queries/accounts-queries";
import type { IncomingManualPlanDraft } from "../stores/manual-drafts-store";
import { AccountPerformanceStrip } from "./account-performance-strip";
import { PendingCorporateActionsCard } from "./pending-corporate-actions-card";

const LazyHistoryComparisonPanel = lazy(() =>
	import("./history-comparison-panel").then((module) => ({ default: module.HistoryComparisonPanel })),
);
const LazyManualAccountWorkspace = lazy(() =>
	import("./manual-account-workspace").then((module) => ({ default: module.ManualAccountWorkspace })),
);
const LazyPaperAccountWorkspace = lazy(() =>
	import("./paper-account-workspace").then((module) => ({ default: module.PaperAccountWorkspace })),
);
const LazyPortfolioComparisonWorkspace = lazy(() =>
	import("./portfolio-comparison-workspace").then((module) => ({ default: module.PortfolioComparisonWorkspace })),
);

export type UnifiedAccountTab = "model" | "paper" | "manual";

export interface ReturnToReviewContext {
	readonly accountId?: string | undefined;
	readonly accountKind?: "manual" | "paper" | undefined;
	readonly startDate?: string | undefined;
	readonly endDate?: string | undefined;
	readonly planId?: string | undefined;
}

export interface UnifiedAccountsPageProps {
	readonly activeTab?: UnifiedAccountTab | undefined;
	readonly onTabChange?: ((tab: UnifiedAccountTab) => void) | undefined;
	readonly initialAccountId?: string | undefined;
	readonly initialSessionId?: string | undefined;
	readonly initialOnboarding?: boolean | undefined;
	readonly returnToReview?: ReturnToReviewContext | undefined;
	readonly strategyOptions?:
		| readonly { readonly strategyId: string; readonly name: string; readonly version?: number | undefined }[]
		| undefined;
	readonly availableDataVersionIds?: readonly string[] | undefined;
	readonly instrumentOptions?: readonly InstrumentAutocompleteOption[] | undefined;
	readonly isSearchingInstruments?: boolean | undefined;
	readonly onInstrumentSearchChange?: ((query: string) => void) | undefined;
	readonly incomingPlanDraft?: IncomingManualPlanDraft | undefined;
	readonly onConsumeIncomingDraft?: (() => void) | undefined;
}

const TAB_CONFIG: readonly {
	readonly id: UnifiedAccountTab;
	readonly label: string;
	readonly dotClass: string;
}[] = [
	{ id: "model", label: "Model 目标", dotClass: "bg-(--chart-combo-model)" },
	{ id: "paper", label: "Paper 模拟", dotClass: "bg-(--chart-combo-paper)" },
	{ id: "manual", label: "Manual 实盘", dotClass: "bg-(--chart-combo-manual)" },
];

const INPUT_CLASS =
	"h-7 rounded-(--radius-xs) border border-(--border-subtle) bg-(--surface-panel-base) px-2 font-data text-xs text-(--text-primary) focus-visible:outline-2 focus-visible:outline-(--border-focus)";

function formatCnyFigure(raw: string | undefined): string {
	if (!raw) return "—";
	const parsed = Number(raw);
	if (!Number.isFinite(parsed)) return "—";
	return `¥${new Intl.NumberFormat("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(parsed)}`;
}

function PaperAutoFollowStrip({
	accountId,
	strategyOptions,
	asOfDate,
}: {
	readonly accountId: string;
	readonly strategyOptions: readonly { readonly strategyId: string; readonly name: string }[];
	readonly asOfDate: string;
}) {
	const queryClient = useQueryClient();
	const autoFollowQuery = useQuery(paperAutoFollowQueryOptions(accountId));
	const portfoliosQuery = useQuery(activeStrategyPortfoliosForPaperQueryOptions());
	const portfolioOptions = portfoliosQuery.data ?? [];

	const [strategyId, setStrategyId] = useState("");
	const [enabled, setEnabled] = useState(false);
	const [priceMode, setPriceMode] = useState<"next_open" | "next_vwap">("next_open");
	const [slippageBps, setSlippageBps] = useState("2");
	const [dirty, setDirty] = useState(false);
	const [lastSavedAutoFollow, setLastSavedAutoFollow] = useState<boolean | null>(null);
	const [statusNote, setStatusNote] = useState<string | null>(null);

	const fallbackStrategyId = strategyOptions[0]?.strategyId ?? "";
	useEffect(() => {
		if (!autoFollowQuery.data || dirty) return;
		setStrategyId(autoFollowQuery.data.strategy_id ?? fallbackStrategyId);
		setEnabled(autoFollowQuery.data.auto_follow);
		setPriceMode(autoFollowQuery.data.price_mode);
		setSlippageBps(String(autoFollowQuery.data.slippage_bps));
	}, [autoFollowQuery.data, dirty, fallbackStrategyId]);

	const saveMutation = useMutation({
		mutationFn: () => {
			const parsedSlippage = Number(slippageBps);
			const validSlippage =
				slippageBps.trim() !== "" && Number.isFinite(parsedSlippage) && parsedSlippage >= 0 ? parsedSlippage : 2;
			const isPortfolioBinding = strategyId.startsWith("portfolio:");
			return configurePaperAutoFollow(accountId, {
				strategy_id: isPortfolioBinding ? null : strategyId,
				strategy_portfolio_id: isPortfolioBinding ? strategyId.slice("portfolio:".length) : null,
				auto_follow: enabled,
				price_mode: priceMode,
				slippage_bps: validSlippage,
			});
		},
		onSuccess: (saved) => {
			setDirty(false);
			setLastSavedAutoFollow(saved.auto_follow);
			queryClient.setQueryData(["paper-auto-follow", accountId], saved);
			setStatusNote(
				`已保存 Paper 自动跟跑配置：${saved.auto_follow ? "已启用" : "已暂停"} · ${saved.strategy_id} · ${saved.price_mode}`,
			);
			void queryClient.invalidateQueries({ queryKey: ["paper-auto-follow", accountId] });
		},
		onError: (err) => setStatusNote(`配置失败：${describeApiError(err)}`),
	});

	const runMutation = useMutation({
		mutationFn: () => runPaperAutoFollow(accountId, asOfDate),
		onSuccess: (receipt) => {
			const deferredOrRejected = receipt.deferred_count + receipt.rejected_count;
			const detail = receipt.skipped_reason ? `（${receipt.skipped_reason}）` : "";
			setStatusNote(
				`自动跟跑执行完成（${receipt.trade_date}）：成交 ${receipt.filled_count} 笔，顺延/拒绝 ${deferredOrRejected} 笔${detail}。`,
			);
			void queryClient.invalidateQueries({ queryKey: tradingKeys.all });
		},
		onError: (err) => setStatusNote(`触发跟跑失败：${describeApiError(err)}`),
	});

	if (!accountId) return null;

	const savedAutoFollowEnabled = lastSavedAutoFollow ?? Boolean(autoFollowQuery.data?.auto_follow);

	return (
		<section
			aria-label="Paper Wave 2 自动跟跑设置"
			data-testid="paper-auto-follow-panel"
			className="border-b border-(--border-subtle) bg-(--surface-canvas) px-4 py-2 text-xs"
		>
			<div className="flex flex-wrap items-center justify-between gap-2">
				<div className="flex items-center gap-2">
					<span className="inline-block size-2 rounded-full bg-(--chart-combo-paper)" aria-hidden="true" />
					<h2 className="font-semibold text-(--text-primary)">Wave 2 盘后机械自动跟跑（Paper）</h2>
				</div>
				<div className="flex flex-wrap items-center gap-2">
					<select
						aria-label="绑定策略"
						data-testid="paper-auto-follow-target-select"
						value={strategyId}
						onChange={(e) => {
							setStrategyId(e.currentTarget.value);
							setDirty(true);
						}}
						className={INPUT_CLASS}
					>
						<option value="">选择 Active 策略或策略组合</option>
						{strategyOptions.length > 0 && (
							<optgroup label="单策略">
								{strategyOptions.map((opt) => (
									<option key={opt.strategyId} value={opt.strategyId}>
										{opt.name} ({opt.strategyId})
									</option>
								))}
							</optgroup>
						)}
						{portfolioOptions.length > 0 && (
							<optgroup label="多策略组合（净头寸）">
								{portfolioOptions.map((p) => (
									<option key={`portfolio:${p.portfolioId}`} value={`portfolio:${p.portfolioId}`}>
										组合 · {p.name} ({p.portfolioId})
									</option>
								))}
							</optgroup>
						)}
					</select>
					<select
						aria-label="模拟成交价口径"
						value={priceMode}
						onChange={(e) => {
							setPriceMode(e.currentTarget.value as "next_open" | "next_vwap");
							setDirty(true);
						}}
						className={INPUT_CLASS}
					>
						<option value="next_open">次日开盘价</option>
						<option value="next_vwap">次日成交均价</option>
					</select>
					<label className="inline-flex items-center gap-1 text-(--text-secondary)">
						滑点(bps)
						<input
							aria-label="自动跟跑滑点"
							type="number"
							step="0.5"
							value={slippageBps}
							onChange={(e) => {
								setSlippageBps(e.currentTarget.value);
								setDirty(true);
							}}
							className={`${INPUT_CLASS} w-14`}
						/>
					</label>
					<DittoCheckbox
						checked={enabled}
						onCheckedChange={(next) => {
							setEnabled(next);
							setDirty(true);
						}}
						label="开启自动跟跑"
						testId="paper-auto-follow-toggle"
					/>
					<Button
						size="xs"
						variant="secondary"
						disabled={!strategyId || saveMutation.isPending || autoFollowQuery.isLoading}
						onClick={() => saveMutation.mutate()}
					>
						保存绑定
					</Button>
					<Button
						size="xs"
						variant="default"
						disabled={!savedAutoFollowEnabled || dirty || runMutation.isPending}
						onClick={() => runMutation.mutate()}
					>
						立即按日跟跑
					</Button>
				</div>
			</div>
			{statusNote && (
				<p role="status" className="mt-1.5 text-xs text-(--text-secondary)">
					{statusNote}
				</p>
			)}
		</section>
	);
}

function readUrlComparisonIdentity(): PortfolioComparisonIdentity | undefined {
	if (typeof window === "undefined") return undefined;
	const params = new URLSearchParams(window.location.search);
	if (params.get("mode") !== "comparison") return undefined;
	const strategy_id = params.get("strategy_id");
	const model_portfolio_id = params.get("model_portfolio_id");
	const paper_account_id = params.get("paper_account_id");
	const manual_account_id = params.get("manual_account_id");
	const paper_session_id = params.get("paper_session_id");
	const as_of_date = params.get("as_of_date") ?? params.get("as_of");
	const rawPhase = params.get("phase");
	const phase = rawPhase === "PRE_OPEN" || rawPhase === "POST_CLOSE" ? rawPhase : "POST_CLOSE";
	const data_version_ids = params.getAll("data_version_ids").filter(Boolean);
	if (
		!strategy_id ||
		!model_portfolio_id ||
		!paper_account_id ||
		!manual_account_id ||
		!paper_session_id ||
		!as_of_date ||
		data_version_ids.length === 0
	) {
		return undefined;
	}
	const valuation_snapshot_id = params.get("valuation_snapshot_id");
	return {
		strategy_id,
		model_portfolio_id,
		paper_account_id,
		manual_account_id,
		paper_session_id,
		as_of_date,
		phase,
		data_version_ids,
		...(valuation_snapshot_id ? { valuation_snapshot_id } : {}),
	};
}

export function UnifiedAccountsPage({
	activeTab,
	onTabChange,
	initialAccountId,
	initialSessionId,
	initialOnboarding,
	returnToReview,
	strategyOptions = [],
	availableDataVersionIds = [],
	instrumentOptions = [],
	isSearchingInstruments = false,
	onInstrumentSearchChange,
	incomingPlanDraft,
	onConsumeIncomingDraft,
}: UnifiedAccountsPageProps = {}) {
	const [internalTab, setInternalTab] = useState<UnifiedAccountTab>(activeTab ?? "manual");
	const [userSelectedTab, setUserSelectedTab] = useState(Boolean(activeTab));
	const [selectedManualAccountId, setSelectedManualAccountId] = useState<string | undefined>(
		(activeTab ?? "manual") === "manual" ? initialAccountId : undefined,
	);
	const [selectedPaperAccountId, setSelectedPaperAccountId] = useState<string | undefined>(
		activeTab === "paper" ? initialAccountId : undefined,
	);
	const [selectedPaperSessionId, setSelectedPaperSessionId] = useState<string | undefined>(initialSessionId);
	const autoLandedRef = useRef(false);

	const prevInitialRef = useRef<{
		readonly tab: UnifiedAccountTab | undefined;
		readonly accountId: string | undefined;
		readonly sessionId: string | undefined;
	}>({ tab: activeTab, accountId: initialAccountId, sessionId: initialSessionId });

	useEffect(() => {
		const prev = prevInitialRef.current;
		prevInitialRef.current = { tab: activeTab, accountId: initialAccountId, sessionId: initialSessionId };
		const targetTab = activeTab ?? internalTab;
		if (initialAccountId !== undefined && (initialAccountId !== prev.accountId || activeTab !== prev.tab)) {
			if (targetTab === "manual") {
				setSelectedManualAccountId(initialAccountId);
			} else if (targetTab === "paper") {
				setSelectedPaperAccountId(initialAccountId);
			}
		}
		if (initialSessionId !== undefined && initialSessionId !== prev.sessionId) {
			setSelectedPaperSessionId(initialSessionId);
		}
	}, [activeTab, initialAccountId, initialSessionId, internalTab]);

	const clockMode = useQueryClockStore((s) => s.mode);
	const clockAsOfDate = useQueryClockStore((s) => s.asOfDate);
	const clockPhase = useQueryClockStore((s) => s.phase);
	const effectiveAsOf = clockMode === "historical" && clockAsOfDate ? clockAsOfDate : shanghaiTodayIso();

	const manualAccountsQuery = useQuery(manualAccountsQueryOptions());
	const paperAccountsQuery = useQuery(paperAccountsQueryOptions());

	const realManualAccounts = useMemo(
		() => (manualAccountsQuery.data ?? []).filter((a) => !isConsolidatedManualAccountId(a.account_id)),
		[manualAccountsQuery.data],
	);
	const paperAccounts = paperAccountsQuery.data ?? [];

	// Auto-land on first non-empty account when URL didn't explicitly pin ?tab=
	useEffect(() => {
		if (autoLandedRef.current || activeTab !== undefined || userSelectedTab) return;
		if (manualAccountsQuery.isLoading || paperAccountsQuery.isLoading) return;
		autoLandedRef.current = true;
		const firstManual = realManualAccounts[0];
		const firstPaper = paperAccounts[0];
		if (firstManual) {
			setInternalTab("manual");
			if (!selectedManualAccountId) setSelectedManualAccountId(firstManual.account_id);
		} else if (firstPaper) {
			setInternalTab("paper");
			if (!selectedPaperAccountId) setSelectedPaperAccountId(firstPaper.account_id);
		}
	}, [
		activeTab,
		manualAccountsQuery.isLoading,
		paperAccounts,
		paperAccountsQuery.isLoading,
		realManualAccounts,
		selectedManualAccountId,
		selectedPaperAccountId,
		userSelectedTab,
	]);

	const currentTab = activeTab ?? internalTab;
	const activePaperId = selectedPaperAccountId || paperAccounts[0]?.account_id || "";
	const paperSessionsQuery = useQuery(paperSessionsQueryOptions(currentTab === "paper" ? activePaperId : ""));

	// Auto-select latest session (and account) when landing on a paper account without explicit selection
	useEffect(() => {
		if (currentTab !== "paper" || !activePaperId) return;
		if (!selectedPaperAccountId) {
			setSelectedPaperAccountId(activePaperId);
		}
		if (!selectedPaperSessionId) {
			const firstSession = paperSessionsQuery.data?.[0];
			if (firstSession) setSelectedPaperSessionId(firstSession.session_id);
		}
	}, [activePaperId, currentTab, paperSessionsQuery.data, selectedPaperAccountId, selectedPaperSessionId]);

	const activeManualId = selectedManualAccountId ?? "";
	const ledgerView = clockMode === "historical" ? "historical" : "working";
	const manualSummaryLedger = useQuery(
		manualLedgerQueryOptions(
			currentTab === "manual" ? activeManualId : "",
			effectiveAsOf,
			isConsolidatedManualAccountId(activeManualId),
			{ phase: clockPhase, historical: clockMode === "historical" },
		),
	);
	const paperSummaryLedger = useQuery(
		paperLedgerQueryOptions(currentTab === "paper" ? activePaperId : "", effectiveAsOf),
	);

	const activePerformanceAccountId =
		currentTab === "manual" ? activeManualId : currentTab === "paper" ? activePaperId : "";
	const performanceSummaryQuery = useQuery(
		accountPerformanceSummaryQueryOptions(
			activePerformanceAccountId,
			effectiveAsOf,
			clockPhase,
			currentTab === "manual" ? ledgerView : undefined,
		),
	);
	const manualReady = manualSummaryLedger.isSuccess && !manualSummaryLedger.isFetching;
	const currentRevision = manualReady ? manualSummaryLedger.data?.ledger_revision?.ledger_hash : undefined;
	const pendingCorporateActionsQuery = useQuery(
		pendingCorporateActionsQueryOptions(
			{
				accountId:
					currentTab === "manual" && clockMode !== "historical" && !isConsolidatedManualAccountId(activeManualId)
						? activeManualId
						: "",
				asOfDate: effectiveAsOf,
				phase: clockPhase,
				ledgerView,
			},
			manualSummaryLedger.data?.ledger_revision?.ledger_hash,
		),
	);
	const actionItems = pendingCorporateActionsQuery.data ?? [];
	const actionsMismatch =
		manualReady &&
		!pendingCorporateActionsQuery.isFetching &&
		actionItems.some(
			(item) => item.accountId !== activeManualId || !currentRevision || item.ledgerHash !== currentRevision,
		);
	const summary = performanceSummaryQuery.data;
	const mismatch =
		summary &&
		!performanceSummaryQuery.isFetching &&
		(summary.accountId !== activePerformanceAccountId ||
			(currentTab === "manual" && manualReady && (!currentRevision || summary.ledgerHash !== currentRevision)));
	const headerEquity =
		currentTab === "manual"
			? formatCnyFigure(!manualReady ? undefined : manualSummaryLedger.data?.snapshot.total_value)
			: currentTab === "paper"
				? formatCnyFigure(paperSummaryLedger.data?.snapshot.total_value)
				: `${realManualAccounts.length + paperAccounts.length} 账户`;

	const headerSubtext =
		currentTab === "manual"
			? manualReady && manualSummaryLedger.data
				? `${manualSummaryLedger.data.account.name} · 可用现金 ${formatCnyFigure(manualSummaryLedger.data.snapshot.cash.available)}`
				: `已建 ${realManualAccounts.length} 个实盘账本`
			: currentTab === "paper"
				? paperSummaryLedger.data
					? `${paperSummaryLedger.data.account.name} · 可用现金 ${formatCnyFigure(paperSummaryLedger.data.snapshot.cash.available)}`
					: `已建 ${paperAccounts.length} 个模拟账户`
				: "三账户 TWR 归一与目标权重漂移对比";

	const handleTabSelect = (next: UnifiedAccountTab) => {
		setUserSelectedTab(true);
		setInternalTab(next);
		onTabChange?.(next);
	};

	const exactComparisonIdentity = readUrlComparisonIdentity();

	return (
		<div data-testid="unified-accounts-page" className="flex h-full min-h-0 flex-col bg-(--surface-panel-base)">
			{returnToReview && (
				<div
					data-testid="accounts-return-to-review-banner"
					className="flex flex-wrap items-center justify-between gap-2 border-b border-(--brand-accent)/40 bg-(--surface-canvas) px-4 py-1.5 text-xs"
				>
					<span className="text-(--text-secondary)">
						核账跳转来源：深度复盘（{returnToReview.startDate ?? "默认区间"} ~ {returnToReview.endDate ?? "最新"}）
					</span>
					<Link
						to="/portfolio/review"
						search={{
							account_id: returnToReview.accountId,
							account_kind: returnToReview.accountKind,
							start_date: returnToReview.startDate,
							end_date: returnToReview.endDate,
							plan_id: returnToReview.planId,
						}}
						className="inline-flex items-center gap-1 font-medium text-(--brand-accent) underline underline-offset-2"
					>
						<DittoIcon name="arrow-left" size={12} />
						返回复盘驾驶舱
					</Link>
				</div>
			)}

			<header
				data-info-level="l1"
				data-info-unit="portfolio-accounts-header"
				className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-(--border-subtle) px-4 py-1.5"
			>
				<div className="flex flex-wrap items-baseline gap-3">
					<h1 className="ditto-page-title font-medium text-(--text-secondary)">三账户账本</h1>
					<p className="ditto-figure text-(--text-primary)" data-testid="accounts-hero-equity">
						{headerEquity}
					</p>
					<span className="text-xs text-(--text-secondary)">{headerSubtext}</span>
				</div>

				<div
					role="tablist"
					aria-label="三账户切换"
					className="inline-flex items-center rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-canvas) p-0.5"
				>
					{TAB_CONFIG.map((tab) => {
						const selected = currentTab === tab.id;
						return (
							<button
								key={tab.id}
								type="button"
								role="tab"
								aria-selected={selected}
								data-testid={`accounts-tab-${tab.id}`}
								onClick={() => handleTabSelect(tab.id)}
								className={`inline-flex h-7 items-center gap-1.5 rounded-(--radius-2) px-3 text-sm font-medium transition-colors focus-visible:outline-2 focus-visible:outline-(--border-focus) ${
									selected
										? "bg-(--surface-panel-base) text-(--text-primary) shadow-2xs"
										: "text-(--text-secondary) hover:text-(--text-primary)"
								}`}
							>
								<span className={`inline-block size-2 shrink-0 rounded-full ${tab.dotClass}`} aria-hidden="true" />
								<span>{tab.label}</span>
							</button>
						);
					})}
				</div>
			</header>

			{performanceSummaryQuery.isError || mismatch ? (
				<div role="alert" className="flex items-center gap-2 px-4 py-1 text-xs text-(--status-warn-fg)">
					业绩汇总未更新 · {mismatch ? "账本版本已变化，请重新核对" : describeApiError(performanceSummaryQuery.error)}
					<Button
						size="xs"
						variant="outline"
						disabled={performanceSummaryQuery.isFetching}
						onClick={() => {
							if (mismatch && currentTab === "manual") void manualSummaryLedger.refetch();
							void performanceSummaryQuery.refetch();
						}}
					>
						重试业绩汇总
					</Button>
				</div>
			) : (
				<AccountPerformanceStrip
					summary={
						performanceSummaryQuery.isFetching || (currentTab === "manual" && !manualReady) ? undefined : summary
					}
				/>
			)}

			<div role="tabpanel" aria-label={`${currentTab} 账户面板`} className="min-h-0 flex-1 overflow-y-auto">
				<Suspense fallback={<div className="p-6 text-center text-xs text-(--text-secondary)">正在加载账户工作区…</div>}>
					{currentTab === "model" &&
						(exactComparisonIdentity ? (
							<LazyPortfolioComparisonWorkspace identity={exactComparisonIdentity} />
						) : (
							<LazyHistoryComparisonPanel />
						))}
					{currentTab === "paper" && (
						<div className="flex h-full min-h-0 flex-col">
							<PaperAutoFollowStrip
								key={activePaperId || "paper-none"}
								accountId={activePaperId}
								strategyOptions={strategyOptions}
								asOfDate={effectiveAsOf}
							/>
							<LazyPaperAccountWorkspace
								accountId={selectedPaperAccountId || activePaperId || undefined}
								sessionId={selectedPaperSessionId}
								asOf={effectiveAsOf}
								strategyOptions={strategyOptions}
								onWorkspaceSelected={(accId, sessId) => {
									setSelectedPaperAccountId(accId);
									setSelectedPaperSessionId(sessId);
								}}
							/>
						</div>
					)}
					{currentTab === "manual" && (
						<div className="flex h-full min-h-0 flex-col">
							{clockMode !== "historical" && activeManualId && !isConsolidatedManualAccountId(activeManualId) && (
								<>
									{(pendingCorporateActionsQuery.isError || actionsMismatch) && (
										<div role="alert" className="flex items-center gap-2 px-4 py-1 text-xs text-(--status-warn-fg)">
											{actionsMismatch
												? "公司行动与账本版本不一致"
												: `公司行动未更新 · ${describeApiError(pendingCorporateActionsQuery.error)}`}
											<Button
												size="xs"
												variant="outline"
												disabled={pendingCorporateActionsQuery.isFetching}
												onClick={() => {
													if (actionsMismatch) void manualSummaryLedger.refetch();
													void pendingCorporateActionsQuery.refetch();
												}}
											>
												{actionsMismatch ? "重读账本和公司行动" : "重试公司行动"}
											</Button>
										</div>
									)}
									<PendingCorporateActionsCard
										key={`${activeManualId}:${effectiveAsOf}`}
										items={
											pendingCorporateActionsQuery.isError ||
											pendingCorporateActionsQuery.isFetching ||
											!currentRevision ||
											actionsMismatch
												? []
												: actionItems
										}
										asOfDate={effectiveAsOf}
									/>
								</>
							)}
							<LazyManualAccountWorkspace
								accountId={selectedManualAccountId}
								asOf={effectiveAsOf}
								initialOnboarding={initialOnboarding}
								onAccountSelected={(accId) => setSelectedManualAccountId(accId)}
								onSwitchAccount={() => setSelectedManualAccountId(undefined)}
								instrumentOptions={instrumentOptions}
								isSearchingInstruments={isSearchingInstruments}
								onInstrumentSearchChange={onInstrumentSearchChange}
								availableDataVersionIds={availableDataVersionIds}
								incomingPlanDraft={incomingPlanDraft}
								onConsumeIncomingDraft={onConsumeIncomingDraft}
							/>
						</div>
					)}
				</Suspense>
			</div>
		</div>
	);
}
