import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { lazy, Suspense, useEffect, useMemo, useRef, useState } from "react";
import { isRejectedWrite } from "@/api/errors";
import type { InstrumentAutocompleteOption } from "@/components/data";
import { Button } from "@/components/ui/button";
import { DittoCheckbox } from "@/components/ui/ditto-checkbox";
import { DittoIcon } from "@/components/ui/ditto-icon";
import { ledgerDay, paperBindingKeys, usePaperBindingWriter } from "@/entities/account";
import { useQueryClockStore } from "@/features/shell";
import { describeApiError } from "@/lib/api-error-text";
import { shanghaiTodayIso } from "@/lib/format-market";
import { isConsolidatedManualAccountId } from "../../api/manual-accounts";
import {
	configurePaperAutoFollow,
	paperSlippageLimit,
	portfolioTarget,
	runPaperAutoFollow,
	validPaperSlippage,
} from "../../api/paper-accounts";
import type { PortfolioComparisonIdentity } from "../../api/portfolio-comparison";
import { tradingKeys } from "../../api/query-keys";
import { useManualAccountChoice } from "../hooks/use-manual-account-choice";
import { manualEndingBalance } from "../model/account-trust-view-model";
import {
	bindingMatches,
	bindingReference,
	bindingView,
	type StrategyDirectory,
	targetView,
} from "../model/paper-binding-view";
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
import { AccountDirectoryProblem } from "./account-directory-problem";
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
	readonly strategyDirectory?: StrategyDirectory | undefined;
	readonly followOptions?: UnifiedAccountsPageProps["strategyOptions"];
	readonly strategyOptions?:
		| readonly { readonly strategyId: string; readonly name: string; readonly version?: number | undefined }[]
		| undefined;
	readonly availableDataVersionIds?: readonly string[] | undefined;
	readonly instrumentOptions?: readonly InstrumentAutocompleteOption[] | undefined;
	readonly isSearchingInstruments?: boolean | undefined;
	readonly onRetryInstrumentSearch?: (() => void) | undefined;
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
	strategyDirectory,
	asOfDate,
}: {
	readonly accountId: string;
	readonly strategyDirectory: StrategyDirectory;
	readonly strategyOptions: readonly {
		readonly strategyId: string;
		readonly name: string;
		readonly version?: number | undefined;
	}[];
	readonly asOfDate: string;
}) {
	const queryClient = useQueryClient();
	const bindingWriter = usePaperBindingWriter(accountId);
	const autoFollowQuery = useQuery(paperAutoFollowQueryOptions(accountId));
	const portfoliosQuery = useQuery(activeStrategyPortfoliosForPaperQueryOptions());
	const portfolioOptions = portfoliosQuery.data ?? [];

	const [strategyId, setStrategyId] = useState("");
	const [enabled, setEnabled] = useState(false);
	const [priceMode, setPriceMode] = useState<"next_open" | "next_vwap">("next_open");
	const [slippageBps, setSlippageBps] = useState("2");
	const [dirty, setDirty] = useState(false);
	const [statusNote, setStatusNote] = useState<string | null>(null);

	const fallbackStrategyId = strategyOptions[0]?.strategyId ?? "";
	const savedBinding = useMemo(
		() => (autoFollowQuery.data ? bindingView(autoFollowQuery.data) : null),
		[autoFollowQuery.data],
	);
	const selection = targetView(strategyId, strategyOptions, strategyDirectory, {
		items: portfolioOptions,
		ready: portfoliosQuery.isSuccess && !portfoliosQuery.isFetching,
	});

	useEffect(() => {
		if (!savedBinding || dirty) return;
		setStrategyId(savedBinding.target ?? fallbackStrategyId);
		setEnabled(savedBinding.enabled);
		setPriceMode(savedBinding.priceMode);
		setSlippageBps(String(savedBinding.slippage));
	}, [savedBinding, dirty, fallbackStrategyId]);

	const parsedSlippage = Number(slippageBps);
	const validSlippage = slippageBps.trim() !== "" && validPaperSlippage(parsedSlippage);
	const saveMutation = useMutation({
		...bindingWriter.writes,
		onMutate: bindingWriter.overlaps,
		mutationFn: () => {
			if (!validSlippage) throw new Error(`滑点应为 0 至 ${paperSlippageLimit} bps`);
			if (!selection.available) throw new Error("请核对绑定目标");
			return configurePaperAutoFollow(accountId, {
				...selection.target,
				auto_follow: enabled,
				price_mode: priceMode,
				slippage_bps: parsedSlippage,
			});
		},
		onSuccess: (saved, _, alreadyWriting) => {
			const key = paperBindingKeys.settings(accountId);
			// A prior write may commit last, yet reply first. Only a fresh read
			// can confirm the persisted value when saves overlapped.
			const concurrent = alreadyWriting || bindingWriter.overlaps();
			if (!bindingWriter.refresh(concurrent ? undefined : key)) return;
			setDirty(false);
			if (!concurrent) queryClient.setQueryData(key, saved);
			setStatusNote(null);
		},
		onError: (err) => {
			if (!bindingWriter.refresh()) return;
			setStatusNote(
				isRejectedWrite(err)
					? `配置未保存：${describeApiError(err)}。请先核对当前绑定。`
					: `Paper 自动跟跑配置回执待核，已请求重读。保留本次输入，未自动重发。${bindingReference(err)}`,
			);
		},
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

	const bindingReady = autoFollowQuery.isSuccess && !autoFollowQuery.isFetching;
	const savedAutoFollowEnabled =
		bindingReady && selection.available && savedBinding?.enabled && savedBinding.target === strategyId;
	const busy = saveMutation.isPending || runMutation.isPending;
	const savedNote =
		saveMutation.isSuccess && bindingReady && savedBinding && !dirty
			? bindingMatches(saveMutation.data, savedBinding)
				? `已保存 Paper 自动跟跑配置 · ${savedBinding.label}`
				: `跟跑设置已变化，当前绑定 · ${savedBinding.label}`
			: null;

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
						disabled={busy}
						data-testid="paper-auto-follow-target-select"
						value={strategyId}
						onChange={(e) => {
							setStrategyId(e.currentTarget.value);
							setDirty(true);
						}}
						className={INPUT_CLASS}
					>
						<option value="">选择 Active 策略或策略组合</option>
						{selection.unlisted && (
							<option value={strategyId} disabled>
								{selection.unlisted}
							</option>
						)}
						{strategyOptions.length > 0 && (
							<optgroup label="单策略">
								{strategyOptions.map((opt) => (
									<option key={opt.strategyId} value={opt.strategyId}>
										{opt.name}
										{opt.version !== undefined ? ` · v${opt.version}` : ""} ({opt.strategyId})
									</option>
								))}
							</optgroup>
						)}
						{portfolioOptions.length > 0 && (
							<optgroup label="多策略组合（净头寸）">
								{portfolioOptions.map((p) => (
									<option key={`portfolio:${p.portfolioId}`} value={portfolioTarget(p.portfolioId)}>
										组合 · {p.name} ({p.portfolioId})
									</option>
								))}
							</optgroup>
						)}
					</select>
					<select
						aria-label="模拟成交价口径"
						disabled={busy}
						value={priceMode}
						onChange={(e) => {
							const value = e.currentTarget.value;
							if (value !== "next_open" && value !== "next_vwap") return;
							setPriceMode(value);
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
							aria-invalid={!validSlippage}
							min={0}
							max={paperSlippageLimit}
							disabled={busy}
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
						disabled={busy}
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
						disabled={!selection.available || !validSlippage || busy || !bindingReady || bindingWriter.targetsPending}
						title={bindingWriter.targetsPending ? "跟跑目标正在更新，请稍候" : undefined}
						onClick={() => saveMutation.mutate()}
					>
						保存绑定
					</Button>
					<Button
						size="xs"
						variant="default"
						disabled={!savedAutoFollowEnabled || dirty || busy || bindingWriter.pending}
						onClick={() => runMutation.mutate()}
					>
						立即按日跟跑
					</Button>
				</div>
			</div>
			{!validSlippage && <p role="alert">请输入 0 至 {paperSlippageLimit} bps 的滑点，0 表示无滑点。</p>}
			{saveMutation.isError && bindingReady && savedBinding && (
				<p className="mt-1.5 text-xs text-(--text-secondary)">当前绑定 · {savedBinding.label}</p>
			)}
			{strategyDirectory === "loading" && <p role="status">正在核对策略目录</p>}
			{typeof strategyDirectory === "object" && (
				<div role="alert">
					策略目录未核实。{bindingReference(strategyDirectory.error)}
					<Button size="xs" variant="outline" onClick={strategyDirectory.retry}>
						重读策略目录
					</Button>
				</div>
			)}
			{portfoliosQuery.isError && (
				<div role="alert">
					组合目录未核实。{bindingReference(portfoliosQuery.error)}
					<Button
						size="xs"
						variant="outline"
						disabled={portfoliosQuery.isFetching}
						onClick={() => void portfoliosQuery.refetch()}
					>
						重读组合目录
					</Button>
				</div>
			)}
			{autoFollowQuery.isError && (
				<div role="alert" className="mt-1.5 text-xs">
					跟跑绑定未核实，暂缓保存和跟跑。{bindingReference(autoFollowQuery.error)}
					<Button
						size="xs"
						variant="outline"
						disabled={autoFollowQuery.isFetching}
						onClick={() => void autoFollowQuery.refetch()}
					>
						重读绑定
					</Button>
				</div>
			)}
			{(statusNote || savedNote) && (
				<p role="status" className="mt-1.5 text-xs text-(--text-secondary)">
					{statusNote ?? savedNote}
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
	followOptions = strategyOptions,
	strategyDirectory = "ready",
	availableDataVersionIds = [],
	instrumentOptions = [],
	isSearchingInstruments = false,
	onRetryInstrumentSearch,
	onInstrumentSearchChange,
	incomingPlanDraft,
	onConsumeIncomingDraft,
}: UnifiedAccountsPageProps = {}) {
	const [internalTab, setInternalTab] = useState<UnifiedAccountTab>(activeTab ?? "manual");
	const [userSelectedTab, setUserSelectedTab] = useState(Boolean(activeTab));
	const [selectedManualAccountId, setSelectedManualAccountId] = useManualAccountChoice(
		(activeTab ?? "manual") === "manual" ? initialAccountId : undefined,
		(activeTab ?? internalTab) === "manual",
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
	}, [activeTab, initialAccountId, initialSessionId, internalTab, setSelectedManualAccountId]);

	const clockMode = useQueryClockStore((s) => s.mode);
	const clockAsOfDate = useQueryClockStore((s) => s.asOfDate);
	const clockLiveDate = useQueryClockStore((s) => s.liveDate);
	const clockPhase = useQueryClockStore((s) => s.phase);
	const effectiveAsOf =
		clockMode === "historical" && clockAsOfDate ? clockAsOfDate : (clockLiveDate ?? shanghaiTodayIso());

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
		if (manualAccountsQuery.isError || paperAccountsQuery.isError) {
			autoLandedRef.current = true;
			return;
		}
		if (!manualAccountsQuery.isSuccess || !paperAccountsQuery.isSuccess) return;
		autoLandedRef.current = true;
		const firstManual = realManualAccounts[0];
		const firstPaper = paperAccounts[0];
		if (firstManual) {
			setInternalTab("manual");
			if (selectedManualAccountId === undefined && realManualAccounts.length === 1)
				setSelectedManualAccountId(firstManual.account_id);
		} else if (firstPaper) {
			setInternalTab("paper");
			if (!selectedPaperAccountId) setSelectedPaperAccountId(firstPaper.account_id);
		}
	}, [
		activeTab,
		manualAccountsQuery.isSuccess,
		manualAccountsQuery.isError,
		paperAccounts,
		paperAccountsQuery.isSuccess,
		paperAccountsQuery.isError,
		realManualAccounts,
		selectedManualAccountId,
		selectedPaperAccountId,
		setSelectedManualAccountId,
		userSelectedTab,
	]);

	const currentTab = activeTab ?? internalTab;
	const activePaperId =
		selectedPaperAccountId || (paperAccountsQuery.isSuccess ? paperAccounts[0]?.account_id : undefined) || "";
	const paperSessionsQuery = useQuery(paperSessionsQueryOptions(currentTab === "paper" ? activePaperId : ""));

	// Auto-select latest session (and account) when landing on a paper account without explicit selection
	useEffect(() => {
		if (currentTab !== "paper" || !activePaperId || !paperAccountsQuery.isSuccess || !paperSessionsQuery.isSuccess)
			return;
		if (!selectedPaperAccountId) {
			setSelectedPaperAccountId(activePaperId);
		}
		if (!selectedPaperSessionId) {
			const firstSession = paperSessionsQuery.data?.[0];
			if (firstSession) setSelectedPaperSessionId(firstSession.session_id);
		}
	}, [
		activePaperId,
		currentTab,
		paperAccountsQuery.isSuccess,
		paperSessionsQuery.isSuccess,
		paperSessionsQuery.data,
		selectedPaperAccountId,
		selectedPaperSessionId,
	]);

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
	const manualSnapshot = currentTab === "manual" && manualReady ? manualSummaryLedger.data?.snapshot : undefined;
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
	const summary =
		performanceSummaryQuery.isSuccess && !performanceSummaryQuery.isFetching && (currentTab !== "manual" || manualReady)
			? performanceSummaryQuery.data
			: undefined;
	const marketDay = ledgerDay(effectiveAsOf, clockPhase === "PRE_OPEN");
	const mismatch =
		summary &&
		(summary.accountId !== activePerformanceAccountId ||
			summary.accountKind !== currentTab ||
			(manualSnapshot &&
				(!currentRevision ||
					summary.ledgerHash !== currentRevision ||
					!summary.endingLedgerHash ||
					summary.endingLedgerHash !== manualSnapshot.ledger_hash ||
					manualSummaryLedger.data?.account.account_id !== activeManualId ||
					manualSummaryLedger.data.account.kind !== "manual" ||
					manualSnapshot.account_id !== activeManualId ||
					manualSnapshot.account_kind !== "manual" ||
					manualSnapshot.as_of !== (ledgerView === "historical" ? marketDay : effectiveAsOf) ||
					summary.endDate !== manualSnapshot.as_of ||
					summary.valuationEndDate !== marketDay ||
					(summary.conservation && summary.conservation.endingAsOf !== summary.endDate))));
	const ending =
		!mismatch && manualSnapshot ? manualEndingBalance(manualSnapshot, summary, realManualAccounts.length) : null;
	const headerEquity =
		currentTab === "manual"
			? manualSnapshot && !manualSnapshot.valuation_complete
				? `可用现金 ${formatCnyFigure(manualSnapshot.cash.available)}`
				: formatCnyFigure(manualSnapshot?.total_value)
			: currentTab === "paper"
				? formatCnyFigure(paperSummaryLedger.data?.snapshot.total_value)
				: manualAccountsQuery.isSuccess && paperAccountsQuery.isSuccess
					? `${realManualAccounts.length + paperAccounts.length} 账户`
					: "总户数待核实";

	const headerSubtext =
		currentTab === "manual"
			? manualReady && manualSummaryLedger.data
				? manualSummaryLedger.data.account.name
				: manualAccountsQuery.isSuccess
					? `已建 ${realManualAccounts.length} 个实盘账本`
					: "实盘户数待核实"
			: currentTab === "paper"
				? paperSummaryLedger.data
					? `${paperSummaryLedger.data.account.name} · 可用现金 ${formatCnyFigure(paperSummaryLedger.data.snapshot.cash.available)}`
					: paperAccountsQuery.isSuccess
						? `已建 ${paperAccounts.length} 个模拟账户`
						: "模拟户数待核实"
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
				<div className="flex flex-wrap items-center gap-3">
					<h1 className="ditto-page-title font-medium text-(--text-secondary)">三账户账本</h1>
					{ending && manualSnapshot ? (
						<p className="flex flex-wrap items-center gap-x-2 text-sm font-tabular" data-testid="accounts-hero-equity">
							七项期末净值 <strong className="ditto-figure">{ending.equity}</strong>{" "}
							<span>
								= 可用现金 {ending.cash} + {ending.pricing ? "持仓估值" : "倒算差额"} {ending.difference}
								<span className="block text-xs text-(--text-secondary)">
									账本截至 {manualSnapshot.as_of} · {ending.pricing?.basis ?? "持仓取价待核"}
								</span>
							</span>
						</p>
					) : (
						<p className="ditto-figure text-(--text-primary)" data-testid="accounts-hero-equity">
							{headerEquity}
							{manualSnapshot && (
								<span className="ml-2 text-sm text-(--text-secondary)">
									账本截至 {manualSnapshot.as_of}
									{!manualSnapshot.valuation_complete && (
										<strong className="text-(--status-warn-fg)"> · 持仓按成本占位 · 未按行情估值</strong>
									)}
								</span>
							)}
						</p>
					)}
					<span className="text-xs text-(--text-secondary)">
						{headerSubtext}
						{!ending &&
							manualSnapshot?.valuation_complete &&
							` · 可用现金 ${formatCnyFigure(manualSnapshot.cash.available)}`}
						{manualSnapshot && (
							<>
								{" "}
								· {ledgerView === "historical" ? "历史只读" : "工作账本"}{" "}
								{effectiveAsOf !== manualSnapshot.as_of && effectiveAsOf} {clockPhase === "PRE_OPEN" ? "盘前" : "盘后"}
							</>
						)}
					</span>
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
			{manualAccountsQuery.isError && (currentTab !== "manual" || selectedManualAccountId) && (
				<AccountDirectoryProblem
					name="实盘"
					error={manualAccountsQuery.error}
					pending={manualAccountsQuery.isFetching}
					retry={() => void manualAccountsQuery.refetch()}
				/>
			)}
			{paperAccountsQuery.isError && (currentTab !== "paper" || (activePaperId && selectedPaperSessionId)) && (
				<AccountDirectoryProblem
					name="模拟"
					error={paperAccountsQuery.error}
					pending={paperAccountsQuery.isFetching}
					retry={() => void paperAccountsQuery.refetch()}
				/>
			)}
			{currentTab === "paper" && paperSessionsQuery.isError && (
				<AccountDirectoryProblem
					name="会话"
					error={paperSessionsQuery.error}
					pending={paperSessionsQuery.isFetching}
					retry={() => void paperSessionsQuery.refetch()}
				/>
			)}

			{performanceSummaryQuery.isError || mismatch ? (
				<div role="alert" className="flex items-center gap-2 px-4 py-1 text-xs text-(--status-warn-fg)">
					业绩汇总未更新 ·{" "}
					{mismatch ? "账户、日期或账本版本不一致，请重新核对" : describeApiError(performanceSummaryQuery.error)}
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
				<AccountPerformanceStrip summary={summary} />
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
								strategyOptions={followOptions}
								strategyDirectory={strategyDirectory}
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
								pricedSnapshot={
									manualSnapshot && ending?.pricing ? { snapshot: manualSnapshot, pricing: ending.pricing } : undefined
								}
								accountId={selectedManualAccountId ?? undefined}
								asOf={effectiveAsOf}
								initialOnboarding={initialOnboarding}
								onAccountSelected={(accId) => setSelectedManualAccountId(accId)}
								onSwitchAccount={() => setSelectedManualAccountId(null)}
								instrumentOptions={instrumentOptions}
								isSearchingInstruments={isSearchingInstruments}
								onRetryInstrumentSearch={onRetryInstrumentSearch}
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
