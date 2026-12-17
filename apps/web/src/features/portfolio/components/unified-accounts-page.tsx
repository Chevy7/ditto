import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { lazy, Suspense, useEffect, useState } from "react";
import type { InstrumentAutocompleteOption } from "@/components/data";
import { Button } from "@/components/ui/button";
import { useQueryClockStore } from "@/features/shell";
import { shanghaiTodayIso } from "@/lib/format-market";
import {
	configurePaperAutoFollow,
	fetchActiveStrategyPortfoliosForPaper,
	fetchPaperAccounts,
	fetchPaperAutoFollow,
	runPaperAutoFollow,
} from "../api/paper-accounts";
import type { PortfolioComparisonIdentity } from "../api/portfolio-comparison";
import { tradingKeys } from "../api/query-keys";
import type { IncomingManualPlanDraft } from "../lib/manual-drafts.store";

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
	readonly subtitle: string;
	readonly dotClass: string;
	readonly activeBorderClass: string;
}[] = [
	{
		id: "model",
		label: "Model 目标组合",
		subtitle: "策略目标权重与三账本对比",
		dotClass: "bg-(--chart-combo-model)",
		activeBorderClass: "border-(--chart-combo-model) bg-(--color-interaction-active-bg)",
	},
	{
		id: "paper",
		label: "Paper 模拟账户",
		subtitle: "Wave 2 盘后机械自动跟跑与对账",
		dotClass: "bg-(--chart-combo-paper)",
		activeBorderClass: "border-(--chart-combo-paper) bg-(--color-interaction-active-bg)",
	},
	{
		id: "manual",
		label: "Manual 实盘账本",
		subtitle: "不可变单事件溯源 · 1R · 标签 · 轻快照",
		dotClass: "bg-(--chart-combo-manual)",
		activeBorderClass: "border-(--chart-combo-manual) bg-(--color-interaction-active-bg)",
	},
];

const INPUT_CLASS =
	"rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) px-2 py-1 font-data text-xs text-(--color-foreground) focus-visible:outline-2 focus-visible:outline-(--border-focus)";

function PaperAutoFollowCard({
	accountId,
	strategyOptions,
	asOfDate,
}: {
	readonly accountId: string;
	readonly strategyOptions: readonly { readonly strategyId: string; readonly name: string }[];
	readonly asOfDate: string;
}) {
	const queryClient = useQueryClient();
	const autoFollowQuery = useQuery({
		queryKey: ["paper-auto-follow", accountId],
		queryFn: () => fetchPaperAutoFollow(accountId),
		enabled: Boolean(accountId),
	});
	const portfoliosQuery = useQuery({
		queryKey: ["paper-strategy-portfolios-active"],
		queryFn: fetchActiveStrategyPortfoliosForPaper,
		staleTime: 60_000,
	});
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
		onError: (err) => setStatusNote(`配置失败：${err instanceof Error ? err.message : String(err)}`),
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
		onError: (err) => setStatusNote(`触发跟跑失败：${err instanceof Error ? err.message : String(err)}`),
	});

	if (!accountId) return null;

	const savedAutoFollowEnabled = lastSavedAutoFollow ?? Boolean(autoFollowQuery.data?.auto_follow);

	return (
		<section
			aria-label="Paper Wave 2 自动跟跑设置"
			data-testid="paper-auto-follow-panel"
			className="mx-4 mt-3 rounded-(--radius-md) border border-(--chart-combo-paper)/40 bg-(--color-surface-1) p-3 text-xs"
		>
			<div className="flex flex-wrap items-center justify-between gap-2">
				<div className="flex items-center gap-2">
					<span className="inline-block h-2.5 w-2.5 rounded-full bg-(--chart-combo-paper)" aria-hidden="true" />
					<h2 className="font-semibold text-(--color-foreground)">Wave 2 盘后机械自动跟跑（Paper）</h2>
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
						<option value="next_open">次日开盘价 (next_open)</option>
						<option value="next_vwap">次日均价 (next_vwap)</option>
					</select>
					<label className="inline-flex items-center gap-1 text-(--color-foreground-secondary)">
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
							className={`${INPUT_CLASS} w-16`}
						/>
					</label>
					<label className="inline-flex items-center gap-1.5 text-(--color-foreground)">
						<input
							type="checkbox"
							checked={enabled}
							onChange={(e) => {
								setEnabled(e.currentTarget.checked);
								setDirty(true);
							}}
							data-testid="paper-auto-follow-toggle"
						/>
						开启自动跟跑
					</label>
					<Button
						size="sm"
						variant="secondary"
						disabled={!strategyId || saveMutation.isPending || autoFollowQuery.isLoading}
						onClick={() => saveMutation.mutate()}
					>
						保存绑定
					</Button>
					<Button
						size="sm"
						variant="default"
						disabled={!savedAutoFollowEnabled || dirty || runMutation.isPending}
						onClick={() => runMutation.mutate()}
					>
						立即按日跟跑
					</Button>
				</div>
			</div>
			{statusNote && (
				<p role="status" className="mt-2 text-xs text-(--color-foreground-secondary)">
					{statusNote}
				</p>
			)}
		</section>
	);
}

/**
 * Unified three-account workspace (/portfolio/accounts):
 * Zero-refresh Model (mineral blue) / Paper (slate purple) / Manual (warm amber) switcher.
 */
function readUrlComparisonIdentity(): PortfolioComparisonIdentity | undefined {
	if (typeof window === "undefined") return undefined;
	const params = new URLSearchParams(window.location.search);
	if (params.get("mode") !== "comparison") return undefined;
	const strategy_id = params.get("strategy_id");
	const model_portfolio_id = params.get("model_portfolio_id");
	const paper_account_id = params.get("paper_account_id");
	const manual_account_id = params.get("manual_account_id");
	const paper_session_id = params.get("paper_session_id");
	const as_of = params.get("as_of");
	const knowledge_cutoff = params.get("knowledge_cutoff");
	const publication_cutoff = params.get("publication_cutoff");
	const data_version_ids = params.getAll("data_version_ids").filter(Boolean);
	if (
		!strategy_id ||
		!model_portfolio_id ||
		!paper_account_id ||
		!manual_account_id ||
		!paper_session_id ||
		!as_of ||
		!knowledge_cutoff ||
		!publication_cutoff ||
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
		as_of,
		knowledge_cutoff,
		publication_cutoff,
		data_version_ids,
		...(valuation_snapshot_id ? { valuation_snapshot_id } : {}),
	};
}

export function UnifiedAccountsPage({
	activeTab,
	onTabChange,
	initialAccountId,
	initialSessionId,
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
	const [selectedManualAccountId, setSelectedManualAccountId] = useState<string | undefined>(
		(activeTab ?? "manual") === "manual" ? initialAccountId : undefined,
	);
	const [selectedPaperAccountId, setSelectedPaperAccountId] = useState<string | undefined>(
		activeTab === "paper" ? initialAccountId : undefined,
	);
	const [selectedPaperSessionId, setSelectedPaperSessionId] = useState<string | undefined>(initialSessionId);

	useEffect(() => {
		if ((activeTab ?? internalTab) === "manual" && initialAccountId !== undefined) {
			setSelectedManualAccountId(initialAccountId);
		} else if ((activeTab ?? internalTab) === "paper" && initialAccountId !== undefined) {
			setSelectedPaperAccountId(initialAccountId);
		}
		if (initialSessionId !== undefined) {
			setSelectedPaperSessionId(initialSessionId);
		}
	}, [activeTab, initialAccountId, initialSessionId, internalTab]);

	const clockMode = useQueryClockStore((s) => s.mode);
	const clockAsOfDate = useQueryClockStore((s) => s.asOfDate);
	const effectiveAsOf = clockMode === "historical" && clockAsOfDate ? clockAsOfDate : shanghaiTodayIso();

	const paperAccountsQuery = useQuery({
		queryKey: tradingKeys.paperAccounts(),
		queryFn: fetchPaperAccounts,
	});

	const currentTab = activeTab ?? internalTab;
	const handleTabSelect = (next: UnifiedAccountTab) => {
		setInternalTab(next);
		onTabChange?.(next);
	};

	const activePaperId = selectedPaperAccountId || paperAccountsQuery.data?.[0]?.account_id || "";
	const exactComparisonIdentity = readUrlComparisonIdentity();

	return (
		<div data-testid="unified-accounts-page" className="grid gap-(--density-gutter) p-(--density-panel-padding)">
			{returnToReview && (
				<div
					data-testid="accounts-return-to-review-banner"
					className="flex flex-wrap items-center justify-between gap-2 rounded-(--radius-sm) border border-(--brand-accent)/50 bg-(--color-surface-strip) px-3 py-2 text-xs"
				>
					<span className="text-(--color-foreground-secondary)">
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
						className="font-medium text-(--color-accent) underline underline-offset-2 focus-visible:outline-2 focus-visible:outline-(--border-focus)"
					>
						← 返回复盘驾驶舱（恢复原账户与周期）
					</Link>
				</div>
			)}
			<header
				data-info-level="l1"
				data-info-unit="portfolio-accounts-header"
				className="hairline-band flex flex-wrap items-center justify-between gap-3 pb-3"
			>
				<div>
					<h1 className="text-lg font-semibold text-(--color-foreground)">三账户统一工作台 · Model / Paper / Manual</h1>
					<p className="mt-0.5 text-xs text-(--color-foreground-secondary)">
						零刷新切换策略目标（Model）、模拟跟跑（Paper）与手工实盘（Manual）三类账本。
					</p>
				</div>
				<div role="tablist" aria-label="三账户切换" className="flex flex-wrap items-center gap-2">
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
								className={`flex items-center gap-2 rounded-(--radius-sm) border px-3 py-1.5 text-left transition-colors focus-visible:outline-2 focus-visible:outline-(--border-focus) ${
									selected
										? `${tab.activeBorderClass} text-(--color-foreground)`
										: "border-(--color-border-subtle) bg-(--color-surface-1) text-(--color-foreground-secondary) hover:bg-(--color-interaction-hover-subtle-bg)"
								}`}
							>
								<span className={`inline-block h-2.5 w-2.5 shrink-0 rounded-full ${tab.dotClass}`} aria-hidden="true" />
								<span>
									<span className="block text-xs font-semibold">{tab.label}</span>
									<span className="block text-xs text-(--color-foreground-secondary)">{tab.subtitle}</span>
								</span>
							</button>
						);
					})}
				</div>
			</header>

			<div role="tabpanel" aria-label={`${currentTab} 账户面板`}>
				<Suspense
					fallback={
						<div className="rounded-(--radius-4) border border-(--border-subtle) bg-(--surface-panel-base) p-4 text-center text-xs text-(--text-secondary)">
							正在加载账户工作区…
						</div>
					}
				>
					{currentTab === "model" &&
						(exactComparisonIdentity ? (
							<LazyPortfolioComparisonWorkspace identity={exactComparisonIdentity} />
						) : (
							<LazyHistoryComparisonPanel />
						))}
					{currentTab === "paper" && (
						<div className="space-y-3">
							<PaperAutoFollowCard
								key={activePaperId || "paper-none"}
								accountId={activePaperId}
								strategyOptions={strategyOptions}
								asOfDate={effectiveAsOf}
							/>
							<LazyPaperAccountWorkspace
								accountId={selectedPaperAccountId}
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
						<LazyManualAccountWorkspace
							accountId={selectedManualAccountId}
							asOf={effectiveAsOf}
							onAccountSelected={(accId) => setSelectedManualAccountId(accId)}
							onSwitchAccount={() => setSelectedManualAccountId(undefined)}
							instrumentOptions={instrumentOptions}
							isSearchingInstruments={isSearchingInstruments}
							onInstrumentSearchChange={onInstrumentSearchChange}
							availableDataVersionIds={availableDataVersionIds}
							incomingPlanDraft={incomingPlanDraft}
							onConsumeIncomingDraft={onConsumeIncomingDraft}
						/>
					)}
				</Suspense>
			</div>
		</div>
	);
}
