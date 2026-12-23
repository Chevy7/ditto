import { Dialog as BaseDialog } from "@base-ui/react/dialog";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate } from "@tanstack/react-router";
import { useEffect, useMemo, useRef, useState } from "react";
import { ApiError } from "@/api/errors";
import { BACKTEST_EXECUTION_STAGES, LotDiscretizationStrip, StageProgressBar } from "@/components/data";
import { Button } from "@/components/ui/button";
import { DittoDateInput } from "@/components/ui/ditto-date-input";
import { DittoIcon } from "@/components/ui/ditto-icon";
import { IdentityText } from "@/components/ui/identity-text";
import { useQueryClockStore } from "@/features/shell";
import { describeApiError } from "@/lib/api-error-text";
import { shanghaiTodayIso } from "@/lib/format-market";
import { shortIdentity } from "@/lib/short-identity";
import {
	activateStrategy,
	adaptStrategyPromotionPrecheck,
	archiveStrategy,
	cloneStrategy,
	deleteDraftStrategy,
	type FastScreenResponse,
	fetchStrategyPromotionPrecheck,
	runStrategyFastScreen,
	runStrategyFullBacktest,
	type StrategyFullBacktestResponse,
	type StrategySpecResponse,
	strategyKeys,
	type UpdateStrategyRequest,
	updateStrategy,
} from "../api/strategy";
import { strategyDetailQueryOptions, strategyDiffQueryOptions } from "../queries/strategy-queries";
import { StrategyStudioAlphaBlocks } from "./strategy-studio-blocks-alpha";
import { StrategyStudioExecutionBlocks } from "./strategy-studio-blocks-execution";
import { StrategyStudioResultsPanel } from "./strategy-studio-results-panel";
import { StrategyStudyDraftPanel } from "./strategy-study-draft-panel";

export interface StrategyStudioPaperAccountOption {
	readonly accountId: string;
	readonly accountName: string;
	readonly boundStrategyId?: string | null | undefined;
	readonly boundStrategyName?: string | null | undefined;
}

export interface StrategyStudioPageProps {
	readonly strategyId: string;
	readonly paperAccounts?: readonly StrategyStudioPaperAccountOption[] | undefined;
	readonly onActivated?: (() => void) | undefined;
	readonly initialStudyId?: string | undefined;
	readonly initialMonth?: string | undefined;
}

type PaperBindingMode = "auto_create_dedicated" | "bind_existing" | "none";

interface RebindConflictState {
	readonly targetAccountId: string;
	readonly boundStrategyId: string;
	readonly boundStrategyName: string;
	readonly detail: string;
}

const DRAFT_STORAGE_PREFIX = "ditto:strategy-v3-draft:";

interface StoredStrategyDraft {
	readonly savedAt: string;
	readonly baseVersion: number;
	readonly baseSpecHash: string;
	readonly draft: StrategySpecResponse;
}

function readStoredDraft(strategyId: string): StoredStrategyDraft | null {
	if (typeof window === "undefined") return null;
	try {
		const raw = window.sessionStorage.getItem(`${DRAFT_STORAGE_PREFIX}${strategyId}`);
		if (!raw) return null;
		const parsed = JSON.parse(raw) as StoredStrategyDraft;
		if (!parsed || typeof parsed !== "object" || !parsed.draft || parsed.draft.strategy_id !== strategyId) return null;
		return parsed;
	} catch {
		return null;
	}
}

function writeStoredDraft(strategyId: string, payload: StoredStrategyDraft): void {
	if (typeof window === "undefined") return;
	try {
		window.sessionStorage.setItem(`${DRAFT_STORAGE_PREFIX}${strategyId}`, JSON.stringify(payload));
	} catch {
		// Ignore quota errors in private browsing.
	}
}

function clearStoredDraft(strategyId: string): void {
	if (typeof window === "undefined") return;
	try {
		window.sessionStorage.removeItem(`${DRAFT_STORAGE_PREFIX}${strategyId}`);
	} catch {
		// Ignore storage errors.
	}
}

function extractRebindConflict(error: unknown, fallbackAccountId: string): RebindConflictState | null {
	if (!(error instanceof ApiError)) return null;
	if (error.status !== 409 || error.errorCode !== "PAPER_ACCOUNT_BOUND_CONFLICT") return null;
	const payload = error.payload as { readonly details?: Record<string, unknown> } | null;
	const details = payload && typeof payload === "object" ? payload.details : undefined;
	const targetAccountId =
		typeof details?.["target_paper_account_id"] === "string" ? details["target_paper_account_id"] : fallbackAccountId;
	const boundStrategyId = typeof details?.["bound_strategy_id"] === "string" ? details["bound_strategy_id"] : "unknown";
	const boundStrategyName =
		typeof details?.["bound_strategy_name"] === "string" ? details["bound_strategy_name"] : boundStrategyId;
	return { targetAccountId, boundStrategyId, boundStrategyName, detail: error.detail ?? error.message };
}

function isoDateOffset(anchorIso: string, deltaDays: number): string {
	const d = new Date(`${anchorIso}T00:00:00Z`);
	if (Number.isNaN(d.getTime())) return anchorIso;
	d.setUTCDate(d.getUTCDate() + deltaDays);
	return d.toISOString().slice(0, 10);
}

function isoDateToUnix(iso: string): number {
	return Math.floor(Date.parse(`${iso}T00:00:00Z`) / 1000);
}

function buildUpdateBody(current: StrategySpecResponse): UpdateStrategyRequest {
	return {
		name: current.name,
		description: current.description,
		universe: {
			...current.universe,
			instrument_ids: current.universe.instrument_ids ? [...current.universe.instrument_ids] : null,
			allowed_boards: current.universe.allowed_boards ? [...current.universe.allowed_boards] : null,
		},
		alpha: {
			...current.alpha,
			factors: current.alpha.factors.map((f) => ({ ...f })),
			filter_rules: current.alpha.filter_rules ? current.alpha.filter_rules.map((r) => ({ ...r })) : null,
		},
		regime: { ...current.regime },
		allocation: { ...current.allocation },
		execution: { ...current.execution },
		auto_follow_paper: current.auto_follow_paper,
		paper_price_mode: current.paper_price_mode,
	};
}

export function StrategyStudioPage({
	strategyId,
	paperAccounts = [],
	onActivated,
	initialStudyId,
	initialMonth,
}: StrategyStudioPageProps) {
	const navigate = useNavigate();
	const queryClient = useQueryClient();
	const clockMode = useQueryClockStore((s) => s.mode);
	const clockAsOfDate = useQueryClockStore((s) => s.asOfDate);
	const clockPhase = useQueryClockStore((s) => s.phase);
	const isHistoricalReadOnly = clockMode === "historical";
	const anchorDate = clockMode === "historical" && clockAsOfDate ? clockAsOfDate : shanghaiTodayIso();

	const specQuery = useQuery(strategyDetailQueryOptions(strategyId));
	const diffQuery = useQuery(strategyDiffQueryOptions(strategyId, Boolean(specQuery.data)));

	const [draft, setDraft] = useState<StrategySpecResponse | null>(null);
	const [dirty, setDirty] = useState(false);
	const [pendingStoredDraft, setPendingStoredDraft] = useState<StoredStrategyDraft | null>(null);
	const [confirmingArchive, setConfirmingArchive] = useState(false);
	const [startDate, setStartDate] = useState(() => isoDateOffset(anchorDate, -365));
	const [endDate, setEndDate] = useState(() => anchorDate);
	const [paperPriceMode, setPaperPriceMode] = useState<"next_open" | "next_vwap">("next_open");
	const [paperBindingMode, setPaperBindingMode] = useState<PaperBindingMode>("auto_create_dedicated");
	const [targetPaperAccountId, setTargetPaperAccountId] = useState("");
	const [dedicatedInitialCash, setDedicatedInitialCash] = useState("1000000");
	const [rebindConflict, setRebindConflict] = useState<RebindConflictState | null>(null);
	const [feedback, setFeedback] = useState<{ readonly kind: "ok" | "error"; readonly text: string } | null>(null);

	const abortRef = useRef<AbortController | null>(null);
	const [runningKind, setRunningKind] = useState<"fast" | "full" | null>(null);
	const [stageIndex, setStageIndex] = useState(0);
	const [fastResult, setFastResult] = useState<FastScreenResponse | null>(null);
	const [fullResult, setFullResult] = useState<StrategyFullBacktestResponse | null>(null);
	const [screenSpecHash, setScreenSpecHash] = useState<string | null>(null);
	const [verifiedSpecHash, setVerifiedSpecHash] = useState<string | null>(null);
	const checkedStoredDraftRef = useRef<string | null>(null);

	useEffect(() => {
		if (clockMode === "historical" && clockAsOfDate && endDate > clockAsOfDate) setEndDate(clockAsOfDate);
	}, [clockAsOfDate, clockMode, endDate]);

	useEffect(() => {
		if (specQuery.data && (!dirty || draft?.strategy_id !== specQuery.data.strategy_id)) {
			setDraft(specQuery.data);
			setPaperPriceMode(specQuery.data.paper_price_mode);
			setDirty(false);
		}
	}, [dirty, draft?.strategy_id, specQuery.data]);

	useEffect(() => {
		if (!specQuery.data || checkedStoredDraftRef.current === strategyId) return;
		checkedStoredDraftRef.current = strategyId;
		if (specQuery.data.state !== "draft") {
			clearStoredDraft(strategyId);
			setPendingStoredDraft(null);
			return;
		}
		const stored = readStoredDraft(strategyId);
		if (stored && JSON.stringify(buildUpdateBody(stored.draft)) !== JSON.stringify(buildUpdateBody(specQuery.data))) {
			setPendingStoredDraft(stored);
		} else {
			setPendingStoredDraft(null);
		}
	}, [specQuery.data, strategyId]);

	useEffect(() => {
		void strategyId;
		abortRef.current?.abort();
		abortRef.current = null;
		checkedStoredDraftRef.current = null;
		setRunningKind(null);
		setFastResult(null);
		setFullResult(null);
		setScreenSpecHash(null);
		setVerifiedSpecHash(null);
		setConfirmingArchive(false);
		setRebindConflict(null);
		setPendingStoredDraft(null);
		return () => abortRef.current?.abort();
	}, [strategyId]);

	const isDraft = draft?.state === "draft";
	const diffBlocks = useMemo(() => new Set((diffQuery.data?.diffs ?? []).map((d) => d.block)), [diffQuery.data?.diffs]);

	const precheckNavParam = useMemo(() => {
		if (paperBindingMode === "bind_existing") return undefined;
		const parsed = Number(dedicatedInitialCash);
		return Number.isFinite(parsed) && parsed > 0 ? parsed : undefined;
	}, [dedicatedInitialCash, paperBindingMode]);

	const promotionPrecheckQuery = useQuery({
		queryKey: [
			...strategyKeys.detail(strategyId),
			"promotion-precheck",
			draft?.spec_hash ?? "",
			anchorDate,
			clockPhase,
			paperBindingMode === "bind_existing" ? targetPaperAccountId : "",
			precheckNavParam ?? "",
		] as const,
		queryFn: ({ signal }) =>
			fetchStrategyPromotionPrecheck(
				strategyId,
				{
					asOfDate: anchorDate,
					phase: clockPhase,
					...(paperBindingMode === "bind_existing" && targetPaperAccountId ? { accountId: targetPaperAccountId } : {}),
					...(precheckNavParam !== undefined ? { accountNavCny: precheckNavParam } : {}),
				},
				signal,
			),
		select: adaptStrategyPromotionPrecheck,
		enabled: Boolean(isDraft),
		staleTime: 60_000,
		retry: false,
	});

	const patchDraft = (updater: (prev: StrategySpecResponse) => StrategySpecResponse) => {
		setDraft((prev) => {
			if (!prev) return prev;
			const next = updater(prev);
			writeStoredDraft(strategyId, {
				savedAt: new Date().toISOString(),
				baseVersion: prev.version,
				baseSpecHash: prev.spec_hash,
				draft: next,
			});
			return next;
		});
		setDirty(true);
		setPendingStoredDraft(null);
	};

	const saveMutation = useMutation({
		mutationFn: async (current: StrategySpecResponse) => updateStrategy(strategyId, buildUpdateBody(current)),
		onSuccess: (updated) => {
			clearStoredDraft(strategyId);
			setPendingStoredDraft(null);
			queryClient.setQueryData(strategyKeys.detail(strategyId), updated);
			setDraft(updated);
			setDirty(false);
			setFeedback({
				kind: "ok",
				text: `已保存草稿 v${updated.version}（spec_hash ${shortIdentity(updated.spec_hash)}）。`,
			});
			void queryClient.invalidateQueries({ queryKey: strategyKeys.diff(strategyId) });
			void queryClient.invalidateQueries({ queryKey: [...strategyKeys.detail(strategyId), "promotion-precheck"] });
			void queryClient.invalidateQueries({ queryKey: strategyKeys.list() });
		},
		onError: (err) => setFeedback({ kind: "error", text: `保存草稿失败：${describeApiError(err)}` }),
	});

	const activateMutation = useMutation({
		mutationFn: async (opts: { readonly confirmRebind?: boolean } = {}) => {
			if (isHistoricalReadOnly) throw new Error("历史快照只读模式下已禁用策略激活");
			if (dirty && draft && isDraft) {
				const saved = await updateStrategy(strategyId, buildUpdateBody(draft));
				clearStoredDraft(strategyId);
				queryClient.setQueryData(strategyKeys.detail(strategyId), saved);
				setDraft(saved);
				setDirty(false);
			}
			const parsedCash = Number(dedicatedInitialCash);
			const validCash = Number.isFinite(parsedCash) && parsedCash > 0 ? parsedCash : 1_000_000;
			return activateStrategy(strategyId, {
				auto_follow_paper: paperBindingMode !== "none",
				paper_price_mode: paperPriceMode,
				paper_binding_mode: paperBindingMode,
				...(paperBindingMode === "bind_existing" && targetPaperAccountId
					? { target_paper_account_id: targetPaperAccountId }
					: {}),
				initial_cash: validCash,
				confirm_rebind: Boolean(opts.confirmRebind),
			});
		},
		onSuccess: (activated) => {
			clearStoredDraft(strategyId);
			setRebindConflict(null);
			queryClient.setQueryData(strategyKeys.detail(strategyId), activated);
			setDraft(activated);
			setDirty(false);
			const bindingNote = activated.paper_binding
				? `已绑定模拟账户「${activated.paper_binding.account_name}」`
				: activated.auto_follow_paper
					? `Paper 自动跟跑（${activated.paper_price_mode}）`
					: "未绑定 Paper 模拟账户";
			setFeedback({ kind: "ok", text: `策略已激活（Active）· ${bindingNote}；每晚 Wave 2 后自动生成次日信号。` });
			void queryClient.invalidateQueries({ queryKey: strategyKeys.list() });
			void queryClient.invalidateQueries({ queryKey: strategyKeys.diff(strategyId) });
			onActivated?.();
		},
		onError: (err) => {
			const conflict = extractRebindConflict(err, targetPaperAccountId);
			if (conflict) {
				setRebindConflict(conflict);
				return;
			}
			setFeedback({ kind: "error", text: `激活失败：${describeApiError(err)}` });
		},
	});

	const archiveMutation = useMutation({
		mutationFn: () => archiveStrategy(strategyId),
		onSuccess: (archived) => {
			clearStoredDraft(strategyId);
			queryClient.setQueryData(strategyKeys.detail(strategyId), archived);
			setDraft(archived);
			setDirty(false);
			setConfirmingArchive(false);
			setFeedback({ kind: "ok", text: "策略已归档（Archived），不再参与盘后信号生成。" });
			void queryClient.invalidateQueries({ queryKey: strategyKeys.list() });
			void queryClient.invalidateQueries({ queryKey: strategyKeys.diff(strategyId) });
		},
		onError: (err) => {
			setConfirmingArchive(false);
			setFeedback({ kind: "error", text: `归档失败：${describeApiError(err)}` });
		},
	});

	const cloneMutation = useMutation({
		mutationFn: () => cloneStrategy(strategyId, {}),
		onSuccess: (cloned) => {
			setFeedback({ kind: "ok", text: `已克隆为新草稿 ${cloned.strategy_id}（v${cloned.version}）。` });
			void queryClient.invalidateQueries({ queryKey: strategyKeys.all });
			void navigate({ to: "/research/strategies/$id", params: { id: cloned.strategy_id } });
		},
		onError: (err) => setFeedback({ kind: "error", text: `克隆失败：${describeApiError(err)}` }),
	});

	const deleteDraftMutation = useMutation({
		mutationFn: () => deleteDraftStrategy(strategyId),
		onSuccess: () => {
			clearStoredDraft(strategyId);
			void queryClient.invalidateQueries({ queryKey: strategyKeys.all });
			setFeedback({ kind: "ok", text: `已永久删除草稿策略 ${strategyId}` });
			void navigate({ to: "/research/strategies" });
		},
		onError: (err) => setFeedback({ kind: "error", text: `删除草稿失败：${describeApiError(err)}` }),
	});

	const handleRunBacktest = async (kind: "fast" | "full") => {
		abortRef.current?.abort();
		const controller = new AbortController();
		abortRef.current = controller;
		setRunningKind(kind);
		setStageIndex(1);
		setFeedback(null);

		const pitAsOf = clockMode === "historical" && clockAsOfDate ? clockAsOfDate : null;
		const effectiveEndDate = pitAsOf && endDate > pitAsOf ? pitAsOf : endDate;

		try {
			let activeSpec = draft;
			if (dirty && draft && isDraft) {
				const saved = await updateStrategy(strategyId, buildUpdateBody(draft));
				if (abortRef.current !== controller) return;
				clearStoredDraft(strategyId);
				queryClient.setQueryData(strategyKeys.detail(strategyId), saved);
				setDraft(saved);
				setDirty(false);
				activeSpec = saved;
			}
			const currentHash = activeSpec?.spec_hash ?? null;
			if (kind === "fast") {
				const res = await runStrategyFastScreen(
					strategyId,
					{
						start_date: startDate,
						end_date: effectiveEndDate,
						as_of_date: pitAsOf,
						initial_cash: 1_000_000,
						record_trial: true,
					},
					controller.signal,
				);
				if (abortRef.current !== controller) return;
				setFastResult(res);
				setScreenSpecHash(currentHash);
				setStageIndex(BACKTEST_EXECUTION_STAGES.length - 1);
				setFeedback({
					kind: "ok",
					text: `极速初筛完成（${res.elapsed_ms.toFixed(0)}ms）：年化 ${(res.annual_return_rate * 100).toFixed(2)}% · Sharpe ${res.sharpe.toFixed(2)} · 回撤 ${(res.max_drawdown_rate * 100).toFixed(2)}%。`,
				});
			} else {
				const res = await runStrategyFullBacktest(
					strategyId,
					{
						start_date: startDate,
						end_date: effectiveEndDate,
						as_of_date: pitAsOf,
						initial_cash: 1_000_000,
						include_walk_forward: true,
						include_capacity_curve: true,
						capital_tiers: [500_000, 2_000_000, 10_000_000],
					},
					controller.signal,
				);
				if (abortRef.current !== controller) return;
				setFullResult(res);
				setFastResult(res.screen);
				const resolvedVerifiedHash = res.verified_spec_hash ?? res.spec_hash ?? currentHash;
				setVerifiedSpecHash(resolvedVerifiedHash);
				setScreenSpecHash(resolvedVerifiedHash);
				setStageIndex(BACKTEST_EXECUTION_STAGES.length - 1);
				setFeedback({
					kind: "ok",
					text: `Track 2 写实终验完成（成交 ${res.total_trades} 笔）：年化 ${(res.screen.annual_return_rate * 100).toFixed(2)}% · Sharpe ${res.screen.sharpe.toFixed(2)} · DSR 显著概率 ${(res.screen.dsr.deflated_sharpe_prob * 100).toFixed(1)}%。`,
				});
			}
		} catch (err) {
			if (abortRef.current !== controller) return;
			if (controller.signal.aborted) {
				setFeedback({ kind: "ok", text: "已取消正在运行的回测任务。" });
			} else {
				setFeedback({ kind: "error", text: `回测执行失败：${describeApiError(err)}` });
			}
		} finally {
			if (abortRef.current === controller) setRunningKind(null);
		}
	};

	const activeScreen = fullResult?.screen ?? fastResult;
	const isResultStale = useMemo(() => {
		if (!activeScreen || !draft) return false;
		if (dirty) return true;
		if (fullResult !== null) return verifiedSpecHash !== null && verifiedSpecHash !== draft.spec_hash;
		return screenSpecHash !== null && screenSpecHash !== draft.spec_hash;
	}, [activeScreen, dirty, draft, fullResult, screenSpecHash, verifiedSpecHash]);
	const activationBlocked =
		isHistoricalReadOnly ||
		isResultStale ||
		activateMutation.isPending ||
		(paperBindingMode === "bind_existing" && !targetPaperAccountId);
	const navBars = useMemo(
		() =>
			(activeScreen?.nav_series ?? []).map(([iso, nav]) => ({ time: isoDateToUnix(iso), close: nav, volume: null })),
		[activeScreen?.nav_series],
	);

	if (specQuery.isError) {
		return (
			<div role="alert" className="p-(--density-panel-padding) text-xs text-(--status-danger-fg)">
				读取策略失败：{describeApiError(specQuery.error)}
			</div>
		);
	}
	if (specQuery.isLoading || !draft) {
		return (
			<div className="p-(--density-panel-padding) text-xs text-(--text-secondary)">
				正在加载 5 积木 Strategy Studio…
			</div>
		);
	}

	return (
		<div data-testid="strategy-studio-v3-page" className="flex h-full min-h-0 flex-col bg-(--surface-panel-base)">
			<header className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-(--border-subtle) px-4 py-2.5">
				<div>
					<div className="flex flex-wrap items-center gap-2">
						<Link
							to="/research/strategies"
							className="inline-flex items-center gap-1 text-xs text-(--text-secondary) hover:text-(--text-primary)"
						>
							<DittoIcon name="arrow-left" size={12} />
							策略库
						</Link>
						<h1 className="text-base font-semibold text-(--text-primary)">{draft.name}</h1>
						<span
							data-testid="strategy-v3-state-pill"
							className={`rounded-(--radius-xs) border px-1.5 py-0.5 text-xs font-medium ${
								draft.state === "active"
									? "border-(--model-stable-fg)/40 bg-(--model-stable-bg) text-(--model-stable-fg)"
									: "border-(--border-subtle) bg-(--surface-canvas) text-(--text-primary)"
							}`}
						>
							{draft.state.toUpperCase()} · v{draft.version}
						</span>
						<span className="font-data text-xs text-(--text-tertiary)">
							<IdentityText value={draft.spec_hash} />
						</span>
					</div>
					<p className="mt-0.5 text-xs text-(--text-secondary)">
						{draft.source_screener_id ? `源自选股器 ${draft.source_screener_id} · ` : ""}
						{draft.auto_follow_paper ? `Paper 自动跟跑已开启（${draft.paper_price_mode}）` : "Paper 自动跟跑未开启"}
					</p>
				</div>

				<div className="flex flex-wrap items-center gap-1.5">
					<DittoDateInput ariaLabel="回测开始日" value={startDate} onChange={setStartDate} />
					<DittoDateInput ariaLabel="回测结束日" value={endDate} onChange={setEndDate} />
					<Button
						size="xs"
						variant="secondary"
						disabled={runningKind !== null}
						onClick={() => void handleRunBacktest("fast")}
						data-testid="strategy-v3-fast-screen"
					>
						3 秒极速初筛
					</Button>
					<Button
						size="xs"
						variant="secondary"
						disabled={runningKind !== null}
						onClick={() => void handleRunBacktest("full")}
						data-testid="strategy-v3-full-backtest"
					>
						20 秒写实终验
					</Button>
					{isDraft && (
						<>
							<Button
								size="xs"
								variant="outline"
								disabled={!dirty || saveMutation.isPending}
								onClick={() => saveMutation.mutate(draft)}
								data-testid="strategy-v3-save"
							>
								{saveMutation.isPending ? "保存中…" : "保存草稿"}
							</Button>
							<select
								aria-label="Paper 跟跑撮合价"
								value={paperPriceMode}
								onChange={(e) => setPaperPriceMode(e.currentTarget.value as "next_open" | "next_vwap")}
								className="h-7 rounded-(--radius-xs) border border-(--border-subtle) bg-(--surface-canvas) px-1.5 text-xs"
							>
								<option value="next_open">Paper: 次日开盘价</option>
								<option value="next_vwap">Paper: 次日 VWAP</option>
							</select>
							<select
								aria-label="Paper 绑定方式"
								value={paperBindingMode}
								onChange={(e) => setPaperBindingMode(e.currentTarget.value as PaperBindingMode)}
								className="h-7 rounded-(--radius-xs) border border-(--border-subtle) bg-(--surface-canvas) px-1.5 text-xs"
							>
								<option value="auto_create_dedicated">新建 1:1 专属模拟盘</option>
								<option value="bind_existing">绑定已有模拟账户</option>
								<option value="none">仅激活策略（不绑定 Paper）</option>
							</select>
							{paperBindingMode === "auto_create_dedicated" && (
								<label className="inline-flex items-center gap-1 text-xs text-(--text-secondary)">
									初始资金
									<input
										aria-label="专属模拟盘初始资金"
										type="number"
										step="10000"
										min="10000"
										value={dedicatedInitialCash}
										onChange={(e) => setDedicatedInitialCash(e.currentTarget.value)}
										className="h-7 w-24 rounded-(--radius-xs) border border-(--border-subtle) bg-(--surface-canvas) px-1.5 font-data text-xs"
									/>
								</label>
							)}
							{paperBindingMode === "bind_existing" && (
								<select
									aria-label="目标已有 Paper 账户"
									value={targetPaperAccountId}
									onChange={(e) => setTargetPaperAccountId(e.currentTarget.value)}
									className="h-7 rounded-(--radius-xs) border border-(--border-subtle) bg-(--surface-canvas) px-1.5 text-xs"
								>
									<option value="">选择已有 Paper 账户</option>
									{paperAccounts.map((acc) => (
										<option key={acc.accountId} value={acc.accountId}>
											{acc.accountName}
											{acc.boundStrategyName ? `（当前绑定：${acc.boundStrategyName}）` : "（空闲）"}
										</option>
									))}
								</select>
							)}
							<Button
								size="xs"
								variant="default"
								disabled={activationBlocked}
								title={
									isHistoricalReadOnly
										? "历史快照只读模式下已禁用激活"
										: isResultStale
											? "配置已变更，请先重跑终验后再激活"
											: undefined
								}
								onClick={() => activateMutation.mutate({ confirmRebind: false })}
								data-testid="strategy-v3-activate"
							>
								{isHistoricalReadOnly
									? "历史只读 · 禁激活"
									: isResultStale
										? "请重验后激活"
										: "一键激活并开启 Paper 自动跟跑"}
							</Button>
						</>
					)}
					{draft.state !== "archived" &&
						(confirmingArchive ? (
							<div className="inline-flex items-center gap-1 border-l-2 border-(--status-danger-fg) pl-2 text-xs">
								<span className="text-(--status-danger-fg)">确认归档？</span>
								<Button
									size="xs"
									variant="default"
									disabled={archiveMutation.isPending}
									onClick={() => archiveMutation.mutate()}
									data-testid="strategy-v3-archive-confirm"
								>
									确认归档
								</Button>
								<Button size="xs" variant="outline" onClick={() => setConfirmingArchive(false)}>
									取消
								</Button>
							</div>
						) : (
							<Button
								size="xs"
								variant="outline"
								disabled={archiveMutation.isPending}
								onClick={() => setConfirmingArchive(true)}
								data-testid="strategy-v3-archive"
							>
								归档
							</Button>
						))}
					<Button
						size="xs"
						variant="outline"
						disabled={cloneMutation.isPending}
						onClick={() => cloneMutation.mutate()}
						data-testid="strategy-v3-clone"
					>
						克隆为新草稿
					</Button>
					{isDraft && draft.version === 1 && (
						<Button
							size="xs"
							variant="destructive"
							disabled={deleteDraftMutation.isPending}
							onClick={() => deleteDraftMutation.mutate()}
							data-testid="strategy-v3-delete-draft"
						>
							{deleteDraftMutation.isPending ? "删除中…" : "删除草稿"}
						</Button>
					)}
				</div>
			</header>

			<div className="min-h-0 flex-1 space-y-4 overflow-y-auto p-(--density-panel-padding)">
				{isDraft && (
					<div className="-mx-(--density-panel-padding) -mt-(--density-panel-padding)">
						<LotDiscretizationStrip
							diagnostics={promotionPrecheckQuery.data ?? null}
							testId="strategy-promotion-lot-diagnostics"
							label="晋升预检 · 整手离散化诊断"
						/>
					</div>
				)}
				{pendingStoredDraft && isDraft && (
					<div
						role="status"
						data-testid="strategy-v3-draft-restore-banner"
						className="flex flex-wrap items-center justify-between gap-2 border-l-2 border-(--status-warn-fg) bg-(--status-warn-bg) px-3 py-2 text-xs text-(--status-warn-fg)"
					>
						<span>检测到本策略有未保存的本地编辑草稿，可一键恢复或丢弃。</span>
						<div className="flex items-center gap-2">
							<Button
								size="xs"
								onClick={() => {
									setDraft(pendingStoredDraft.draft);
									setDirty(true);
									setPendingStoredDraft(null);
								}}
							>
								恢复未保存修改
							</Button>
							<Button
								size="xs"
								variant="outline"
								onClick={() => {
									clearStoredDraft(strategyId);
									setPendingStoredDraft(null);
								}}
							>
								丢弃本地草稿
							</Button>
						</div>
					</div>
				)}

				{draft.state === "active" && draft.paper_binding && (
					<section
						aria-label="策略激活与模拟账户绑定回执"
						data-testid="strategy-v3-activation-readback"
						className="grid gap-3 border-y border-(--chart-combo-paper)/50 py-2.5 text-xs sm:grid-cols-3"
					>
						<div>
							<div className="font-semibold text-(--model-stable-fg)">1. 策略已激活</div>
							<div className="mt-0.5 text-(--text-primary)">
								{draft.name} · v{draft.version}（Active）
							</div>
						</div>
						<div>
							<div className="font-semibold text-(--chart-combo-paper)">2. 已绑定模拟账户</div>
							<div className="mt-0.5 text-(--text-primary)">
								{draft.paper_binding.account_name}
								{draft.paper_binding.account_created ? "（新建专属 1:1 账户）" : ""}
								{draft.paper_binding.initial_cash != null
									? ` · 初始资金 ¥${Number(draft.paper_binding.initial_cash).toLocaleString("en-US")}`
									: ""}
								{draft.paper_binding.rebound_from_strategy_name
									? ` · 已从「${draft.paper_binding.rebound_from_strategy_name}」换绑`
									: ""}
							</div>
						</div>
						<div>
							<div className="font-semibold text-(--text-primary)">3. 下次信号预期</div>
							<div className="mt-0.5 font-data text-(--text-secondary)">
								{draft.paper_binding.next_signal_date ?? "下个交易日 Wave 2 盘后"} · {draft.paper_binding.price_mode}
							</div>
						</div>
					</section>
				)}

				{runningKind !== null && (
					<StageProgressBar
						title={
							runningKind === "fast"
								? "Track 1 向量化极速初筛"
								: "Track 2 写实事件终验（冲击成本 + Walk-Forward + 容量）"
						}
						stages={BACKTEST_EXECUTION_STAGES}
						currentStage={BACKTEST_EXECUTION_STAGES[stageIndex]?.id ?? "loading_data"}
						progressPct={Math.round(((stageIndex + 1) / BACKTEST_EXECUTION_STAGES.length) * 100)}
						cancellable
						onCancel={() => abortRef.current?.abort()}
					/>
				)}

				{feedback && (
					<div
						role={feedback.kind === "error" ? "alert" : "status"}
						data-testid="strategy-v3-feedback"
						className={`border-l-2 pl-3 py-1.5 text-xs ${
							feedback.kind === "error"
								? "border-(--status-danger-fg) text-(--status-danger-fg)"
								: "border-(--brand-accent) text-(--text-primary)"
						}`}
					>
						{feedback.text}
					</div>
				)}

				{!isDraft && (
					<div className="border-l-2 border-(--border-strong) pl-3 py-1 text-xs text-(--text-secondary)">
						当前版本处于 <strong>{draft.state.toUpperCase()}</strong> 冻结态，5
						积木配置为只读；如需迭代参数请点击右上角「克隆为新草稿」。
					</div>
				)}

				<StrategyStudyDraftPanel
					strategyName={draft.name}
					formula={draft.alpha.composite_expression ?? draft.alpha.factors[0]?.expression ?? ""}
					startDate={startDate}
					endDate={endDate}
					initialStudyId={initialStudyId}
					initialMonth={initialMonth}
				/>

				{diffQuery.data && diffQuery.data.diffs.length > 0 && (
					<section
						aria-label="相对父版本差异"
						data-testid="strategy-v3-parent-diff"
						className="border-l-2 border-(--brand-accent) pl-3 py-1 text-xs"
					>
						<h2 className="font-semibold text-(--text-primary)">
							相对父版本 v{diffQuery.data.parent_version} 共变更 {diffQuery.data.diffs.length} 项字段
						</h2>
						<ul className="mt-1 grid gap-1 sm:grid-cols-2">
							{diffQuery.data.diffs.map((item) => (
								<li key={`${item.block}.${item.path}`} className="font-data text-(--text-secondary)">
									<span className="text-(--text-primary)">
										{item.block}.{item.path}
									</span>
									: {JSON.stringify(item.before)} → <strong>{JSON.stringify(item.after)}</strong>
								</li>
							))}
						</ul>
					</section>
				)}

				<div className="grid gap-(--density-gutter) lg:grid-cols-2">
					<StrategyStudioAlphaBlocks draft={draft} isDraft={isDraft} diffBlocks={diffBlocks} patchDraft={patchDraft} />
					<StrategyStudioExecutionBlocks
						draft={draft}
						isDraft={isDraft}
						diffBlocks={diffBlocks}
						patchDraft={patchDraft}
					/>
				</div>

				{activeScreen && (
					<StrategyStudioResultsPanel
						strategyId={strategyId}
						draft={draft}
						endDate={endDate}
						activeScreen={activeScreen}
						fullResult={fullResult}
						isResultStale={isResultStale}
						navBars={navBars}
					/>
				)}
			</div>

			<BaseDialog.Root open={rebindConflict !== null} onOpenChange={(open) => !open && setRebindConflict(null)}>
				{rebindConflict && (
					<BaseDialog.Portal>
						<BaseDialog.Backdrop className="fixed inset-0 z-50 bg-(--surface-overlay)/80" />
						<BaseDialog.Popup
							data-testid="strategy-v3-rebind-conflict-dialog"
							className="fixed top-[50%] left-[50%] z-50 w-full max-w-md -translate-x-1/2 -translate-y-1/2 rounded-(--radius-md) border border-(--status-danger-fg) bg-(--surface-panel-base) p-(--density-panel-padding) shadow-lg focus:outline-none"
						>
							<BaseDialog.Title className="text-sm font-semibold text-(--status-danger-fg)">
								确认更换 Paper 模拟账户绑定
							</BaseDialog.Title>
							<p className="mt-2 text-xs leading-5 text-(--text-primary)">
								模拟账户 <strong className="font-data">{rebindConflict.targetAccountId}</strong> 当前正在自动跟跑策略{" "}
								<strong>「{rebindConflict.boundStrategyName}」</strong>
								。继续绑定将会解除原策略的自动跟跑并切换为当前策略「
								{draft.name}」。
							</p>
							<div className="mt-4 flex items-center justify-end gap-2">
								<Button size="sm" variant="secondary" onClick={() => setRebindConflict(null)}>
									取消，保留原绑定
								</Button>
								<Button
									size="sm"
									disabled={activateMutation.isPending}
									data-testid="strategy-v3-confirm-rebind"
									onClick={() => activateMutation.mutate({ confirmRebind: true })}
								>
									确认解除原策略并换绑
								</Button>
							</div>
						</BaseDialog.Popup>
					</BaseDialog.Portal>
				)}
			</BaseDialog.Root>
		</div>
	);
}
