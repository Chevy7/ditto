import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate } from "@tanstack/react-router";
import { Dialog as DialogPrimitive } from "radix-ui";
import { useEffect, useMemo, useRef, useState } from "react";
import { ApiError } from "@/api/errors";
import { ChartCockpit } from "@/components/chart";
import { type DittoDslCompletionOption, DittoDslEditor } from "@/components/code";
import {
	BACKTEST_EXECUTION_STAGES,
	InstrumentAutocomplete,
	type InstrumentAutocompleteOption,
	StageProgressBar,
} from "@/components/data";
import { Button } from "@/components/ui/button";
import { IdentityText } from "@/components/ui/identity-text";
import { useQueryClockStore } from "@/features/shell";
import { useInstrumentSearchOptions } from "@/hooks/use-instrument-search";
import { shanghaiTodayIso } from "@/lib/format-market";
import { instrumentFallbackLabels } from "@/lib/instrument-label";
import { shortIdentity } from "@/lib/short-identity";
import {
	activateStrategyV3,
	archiveStrategyV3,
	cloneStrategyV3,
	deleteDraftStrategyV3,
	diffStrategyV3,
	type FastScreenResponse,
	getStrategyV3,
	runStrategyV3FastScreen,
	runStrategyV3FullBacktest,
	type StrategyFullBacktestResponse,
	type StrategySpecResponse,
	strategyV3Keys,
	type UpdateStrategyRequest,
	updateStrategyV3,
} from "../api/strategy-v3";
import { StrategyStudyDraftPanel } from "./strategy-study-draft-panel";

export interface StrategyStudioPaperAccountOption {
	readonly accountId: string;
	readonly accountName: string;
	readonly boundStrategyId?: string | null | undefined;
	readonly boundStrategyName?: string | null | undefined;
}

export interface StrategyStudioV3PageProps {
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
		if (!parsed || typeof parsed !== "object" || !parsed.draft || parsed.draft.strategy_id !== strategyId) {
			return null;
		}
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
	return {
		targetAccountId,
		boundStrategyId,
		boundStrategyName,
		detail: error.detail ?? error.message,
	};
}

const STUDIO_DSL_COMPLETIONS: readonly DittoDslCompletionOption[] = [
	{ kind: "operator", insertText: "cs_rank()", label: "cs_rank(x)", detail: "截面百分比排序", meta: "截面算子" },
	{ kind: "operator", insertText: "cs_zscore()", label: "cs_zscore(x)", detail: "截面标准化", meta: "截面算子" },
	{ kind: "operator", insertText: "ts_delay()", label: "ts_delay(x, d)", detail: "时序滞后 d 日", meta: "时序算子" },
	{ kind: "operator", insertText: "ts_mean()", label: "ts_mean(x, d)", detail: "滚动均值", meta: "时序算子" },
	{ kind: "operator", insertText: "ts_std()", label: "ts_std(x, d)", detail: "滚动波动率", meta: "时序算子" },
	{
		kind: "operator",
		insertText: "ts_pct_change()",
		label: "ts_pct_change(x, d)",
		detail: "d 日收益率",
		meta: "时序算子",
	},
	{ kind: "operator", insertText: "ts_slope()", label: "ts_slope(x, d)", detail: "滚动斜率", meta: "时序算子" },
	{ kind: "field", insertText: "eq.close", label: "eq.close", detail: "复权收盘价", meta: "个股日频" },
	{ kind: "field", insertText: "eq.amount", label: "eq.amount", detail: "成交额", meta: "个股日频" },
	{ kind: "field", insertText: "fin.roe_ttm", label: "fin.roe_ttm", detail: "ROE(TTM)", meta: "PIT 财报" },
	{ kind: "field", insertText: "etf.close", label: "etf.close", detail: "ETF 复权收盘", meta: "ETF 日频" },
	{ kind: "field", insertText: "macro.cn_10y", label: "macro.cn_10y", detail: "中国10Y国债收益率", meta: "宏观" },
];

const INPUT_CLASS =
	"w-full rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) px-2.5 py-1.5 font-data text-sm text-(--color-foreground) disabled:opacity-60 focus-visible:outline-2 focus-visible:outline-(--border-focus)";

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

export function StrategyStudioV3Page({
	strategyId,
	paperAccounts = [],
	onActivated,
	initialStudyId,
	initialMonth,
}: StrategyStudioV3PageProps) {
	const navigate = useNavigate();
	const queryClient = useQueryClient();
	const clockMode = useQueryClockStore((s) => s.mode);
	const clockAsOfDate = useQueryClockStore((s) => s.asOfDate);
	const isHistoricalReadOnly = clockMode === "historical";
	const anchorDate = clockMode === "historical" && clockAsOfDate ? clockAsOfDate : shanghaiTodayIso();

	const specQuery = useQuery({
		queryKey: strategyV3Keys.detail(strategyId),
		queryFn: () => getStrategyV3(strategyId),
	});

	const diffQuery = useQuery({
		queryKey: strategyV3Keys.diff(strategyId),
		queryFn: () => diffStrategyV3(strategyId),
		enabled: Boolean(specQuery.data),
	});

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

	// Dual-speed backtest state with AbortController cancellation & verified spec hash tracking
	const abortRef = useRef<AbortController | null>(null);
	const [runningKind, setRunningKind] = useState<"fast" | "full" | null>(null);
	const [stageIndex, setStageIndex] = useState(0);
	const [fastResult, setFastResult] = useState<FastScreenResponse | null>(null);
	const [fullResult, setFullResult] = useState<StrategyFullBacktestResponse | null>(null);
	const [screenSpecHash, setScreenSpecHash] = useState<string | null>(null);
	const [verifiedSpecHash, setVerifiedSpecHash] = useState<string | null>(null);
	const checkedStoredDraftRef = useRef<string | null>(null);

	useEffect(() => {
		if (clockMode === "historical" && clockAsOfDate && endDate > clockAsOfDate) {
			setEndDate(clockAsOfDate);
		}
	}, [clockAsOfDate, clockMode, endDate]);

	useEffect(() => {
		if (specQuery.data && (!dirty || draft?.strategy_id !== specQuery.data.strategy_id)) {
			setDraft(specQuery.data);
			setPaperPriceMode(specQuery.data.paper_price_mode);
			setDirty(false);
		}
	}, [dirty, draft?.strategy_id, specQuery.data]);

	// Detect persisted unsaved local draft once server spec loads for this strategyId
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

	// Reset backtest state & cancel in-flight requests whenever strategyId changes or on unmount.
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
		return () => {
			abortRef.current?.abort();
		};
	}, [strategyId]);

	const isDraft = draft?.state === "draft";
	const diffBlocks = useMemo(() => new Set((diffQuery.data?.diffs ?? []).map((d) => d.block)), [diffQuery.data?.diffs]);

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
		mutationFn: async (current: StrategySpecResponse) => updateStrategyV3(strategyId, buildUpdateBody(current)),
		onSuccess: (updated) => {
			clearStoredDraft(strategyId);
			setPendingStoredDraft(null);
			queryClient.setQueryData(strategyV3Keys.detail(strategyId), updated);
			setDraft(updated);
			setDirty(false);
			setFeedback({
				kind: "ok",
				text: `已保存草稿 v${updated.version}（spec_hash ${shortIdentity(updated.spec_hash)}）。`,
			});
			void queryClient.invalidateQueries({ queryKey: strategyV3Keys.diff(strategyId) });
			void queryClient.invalidateQueries({ queryKey: strategyV3Keys.list() });
		},
		onError: (err) => {
			setFeedback({ kind: "error", text: `保存草稿失败：${err instanceof Error ? err.message : String(err)}` });
		},
	});

	const activateMutation = useMutation({
		mutationFn: async (opts: { readonly confirmRebind?: boolean } = {}) => {
			if (isHistoricalReadOnly) {
				throw new Error("历史快照只读模式下已禁用策略激活");
			}
			// Persist unsaved edits first so activation never silently discards local changes.
			if (dirty && draft && isDraft) {
				const saved = await updateStrategyV3(strategyId, buildUpdateBody(draft));
				clearStoredDraft(strategyId);
				queryClient.setQueryData(strategyV3Keys.detail(strategyId), saved);
				setDraft(saved);
				setDirty(false);
			}
			const parsedCash = Number(dedicatedInitialCash);
			const validCash = Number.isFinite(parsedCash) && parsedCash > 0 ? parsedCash : 1_000_000;
			return activateStrategyV3(strategyId, {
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
			queryClient.setQueryData(strategyV3Keys.detail(strategyId), activated);
			setDraft(activated);
			setDirty(false);
			const bindingNote = activated.paper_binding
				? `已绑定模拟账户「${activated.paper_binding.account_name}」`
				: activated.auto_follow_paper
					? `Paper 自动跟跑（${activated.paper_price_mode}）`
					: "未绑定 Paper 模拟账户";
			setFeedback({
				kind: "ok",
				text: `策略已激活（Active）· ${bindingNote}；每晚 Wave 2 后自动生成次日信号。`,
			});
			void queryClient.invalidateQueries({ queryKey: strategyV3Keys.list() });
			void queryClient.invalidateQueries({ queryKey: strategyV3Keys.diff(strategyId) });
			onActivated?.();
		},
		onError: (err) => {
			const conflict = extractRebindConflict(err, targetPaperAccountId);
			if (conflict) {
				setRebindConflict(conflict);
				return;
			}
			setFeedback({ kind: "error", text: `激活失败：${err instanceof Error ? err.message : String(err)}` });
		},
	});

	const archiveMutation = useMutation({
		mutationFn: () => archiveStrategyV3(strategyId),
		onSuccess: (archived) => {
			clearStoredDraft(strategyId);
			queryClient.setQueryData(strategyV3Keys.detail(strategyId), archived);
			setDraft(archived);
			setDirty(false);
			setConfirmingArchive(false);
			setFeedback({ kind: "ok", text: "策略已归档（Archived），不再参与盘后信号生成。" });
			void queryClient.invalidateQueries({ queryKey: strategyV3Keys.list() });
			void queryClient.invalidateQueries({ queryKey: strategyV3Keys.diff(strategyId) });
		},
		onError: (err) => {
			setConfirmingArchive(false);
			setFeedback({ kind: "error", text: `归档失败：${err instanceof Error ? err.message : String(err)}` });
		},
	});

	const cloneMutation = useMutation({
		mutationFn: () => cloneStrategyV3(strategyId, {}),
		onSuccess: (cloned) => {
			setFeedback({ kind: "ok", text: `已克隆为新草稿 ${cloned.strategy_id}（v${cloned.version}）。` });
			void queryClient.invalidateQueries({ queryKey: strategyV3Keys.all });
			void navigate({ to: "/research/strategies/$id", params: { id: cloned.strategy_id } });
		},
		onError: (err) => {
			setFeedback({ kind: "error", text: `克隆失败：${err instanceof Error ? err.message : String(err)}` });
		},
	});

	const deleteDraftMutation = useMutation({
		mutationFn: () => deleteDraftStrategyV3(strategyId),
		onSuccess: () => {
			clearStoredDraft(strategyId);
			void queryClient.invalidateQueries({ queryKey: strategyV3Keys.all });
			setFeedback({ kind: "ok", text: `已永久删除草稿策略 ${strategyId}` });
			void navigate({ to: "/research/strategies" });
		},
		onError: (err) => {
			setFeedback({ kind: "error", text: `删除草稿失败：${err instanceof Error ? err.message : String(err)}` });
		},
	});
	const defensiveAssetId = draft?.regime.defensive_asset_instrument_id ?? null;
	const defensiveSelectedOption: InstrumentAutocompleteOption | null = defensiveAssetId
		? { instrumentId: defensiveAssetId, ...instrumentFallbackLabels(defensiveAssetId) }
		: null;
	const defensiveInstrumentSearch = useInstrumentSearchOptions(
		defensiveSelectedOption ? [defensiveSelectedOption] : [],
		isDraft,
	);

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
			// Auto-persist dirty draft before running backtest and sync TanStack cache so edited params NEVER revert.
			if (dirty && draft && isDraft) {
				const saved = await updateStrategyV3(strategyId, buildUpdateBody(draft));
				if (abortRef.current !== controller) return;
				clearStoredDraft(strategyId);
				queryClient.setQueryData(strategyV3Keys.detail(strategyId), saved);
				setDraft(saved);
				setDirty(false);
				activeSpec = saved;
			}
			const currentHash = activeSpec?.spec_hash ?? null;
			if (kind === "fast") {
				const res = await runStrategyV3FastScreen(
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
				const res = await runStrategyV3FullBacktest(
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
				setFeedback({ kind: "error", text: `回测执行失败：${err instanceof Error ? err.message : String(err)}` });
			}
		} finally {
			if (abortRef.current === controller) {
				setRunningKind(null);
			}
		}
	};

	const activeScreen = fullResult?.screen ?? fastResult;
	const isResultStale = useMemo(() => {
		if (!activeScreen || !draft) return false;
		if (dirty) return true;
		if (fullResult !== null) {
			return verifiedSpecHash !== null && verifiedSpecHash !== draft.spec_hash;
		}
		return screenSpecHash !== null && screenSpecHash !== draft.spec_hash;
	}, [activeScreen, dirty, draft, fullResult, screenSpecHash, verifiedSpecHash]);
	const activationBlocked =
		isHistoricalReadOnly ||
		isResultStale ||
		activateMutation.isPending ||
		(paperBindingMode === "bind_existing" && !targetPaperAccountId);
	const navBars = useMemo(
		() =>
			(activeScreen?.nav_series ?? []).map(([iso, nav]) => ({
				time: isoDateToUnix(iso),
				close: nav,
				volume: null,
			})),
		[activeScreen?.nav_series],
	);

	if (specQuery.isError) {
		return (
			<div role="alert" className="p-(--density-panel-padding) text-xs text-(--risk-critical-fg)">
				读取策略失败：{String(specQuery.error)}
			</div>
		);
	}

	if (specQuery.isLoading || !draft) {
		return (
			<div className="p-(--density-panel-padding) text-xs text-(--color-foreground-secondary)">
				正在加载 5 积木 Strategy Studio…
			</div>
		);
	}

	const blockCardClass = (blockName: string) =>
		`rounded-(--radius-md) border p-3 ${
			diffBlocks.has(blockName)
				? "border-(--brand-accent) bg-(--color-surface-1)"
				: "border-(--color-border-subtle) bg-(--color-surface-1)"
		}`;

	return (
		<div data-testid="strategy-studio-v3-page" className="grid gap-(--density-gutter) p-(--density-panel-padding)">
			{/* Top bar */}
			<header className="flex flex-wrap items-center justify-between gap-3 border-b border-(--color-border-subtle) pb-3">
				<div>
					<div className="flex flex-wrap items-center gap-2">
						<Link
							to="/research/strategies"
							className="text-xs text-(--color-foreground-secondary) hover:text-(--color-foreground)"
						>
							← 策略库
						</Link>
						<h1 className="text-lg font-semibold text-(--color-foreground)">{draft.name}</h1>
						<span
							data-testid="strategy-v3-state-pill"
							className={`rounded-(--radius-sm) border px-2 py-0.5 text-xs font-medium ${
								draft.state === "active"
									? "border-(--model-stable-fg)/40 bg-(--model-stable-bg) text-(--model-stable-fg)"
									: "border-(--color-border-subtle) bg-(--color-surface-strip) text-(--color-foreground)"
							}`}
						>
							{draft.state.toUpperCase()} · v{draft.version}
						</span>
						<span className="font-data text-xs text-(--color-foreground-secondary)">
							<IdentityText value={draft.spec_hash} />
						</span>
					</div>
					<p className="mt-0.5 text-xs text-(--color-foreground-secondary)">
						{draft.source_screener_id ? `源自选股器 ${draft.source_screener_id} · ` : ""}
						{draft.auto_follow_paper ? `Paper 自动跟跑已开启（${draft.paper_price_mode}）` : "Paper 自动跟跑未开启"}
					</p>
				</div>

				<div className="flex flex-wrap items-center gap-2">
					<input
						aria-label="回测开始日"
						type="date"
						value={startDate}
						onChange={(e) => setStartDate(e.currentTarget.value)}
						className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) px-2 py-1 font-data text-xs text-(--color-foreground)"
					/>
					<input
						aria-label="回测结束日"
						type="date"
						value={endDate}
						onChange={(e) => setEndDate(e.currentTarget.value)}
						className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) px-2 py-1 font-data text-xs text-(--color-foreground)"
					/>
					<Button
						size="sm"
						variant="secondary"
						disabled={runningKind !== null}
						onClick={() => void handleRunBacktest("fast")}
						data-testid="strategy-v3-fast-screen"
					>
						⚡ 3 秒极速初筛
					</Button>
					<Button
						size="sm"
						variant="secondary"
						disabled={runningKind !== null}
						onClick={() => void handleRunBacktest("full")}
						data-testid="strategy-v3-full-backtest"
					>
						🎯 20 秒写实终验
					</Button>
					{isDraft && (
						<>
							<Button
								size="sm"
								variant="secondary"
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
								className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) px-2 py-1 text-xs text-(--color-foreground)"
							>
								<option value="next_open">Paper: 次日开盘价</option>
								<option value="next_vwap">Paper: 次日 VWAP</option>
							</select>
							<select
								aria-label="Paper 绑定方式"
								value={paperBindingMode}
								onChange={(e) => setPaperBindingMode(e.currentTarget.value as PaperBindingMode)}
								className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) px-2 py-1 text-xs text-(--color-foreground)"
							>
								<option value="auto_create_dedicated">新建 1:1 专属模拟盘</option>
								<option value="bind_existing">绑定已有模拟账户</option>
								<option value="none">仅激活策略（不绑定 Paper）</option>
							</select>
							{paperBindingMode === "auto_create_dedicated" && (
								<label className="inline-flex items-center gap-1 text-xs text-(--color-foreground-secondary)">
									初始资金
									<input
										aria-label="专属模拟盘初始资金"
										type="number"
										step="10000"
										min="10000"
										value={dedicatedInitialCash}
										onChange={(e) => setDedicatedInitialCash(e.currentTarget.value)}
										className="w-24 rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) px-2 py-1 font-data text-xs text-(--color-foreground)"
									/>
								</label>
							)}
							{paperBindingMode === "bind_existing" && (
								<select
									aria-label="目标已有 Paper 账户"
									value={targetPaperAccountId}
									onChange={(e) => setTargetPaperAccountId(e.currentTarget.value)}
									className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) px-2 py-1 text-xs text-(--color-foreground)"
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
								size="sm"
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
							<div className="inline-flex items-center gap-1 rounded-(--radius-sm) border border-(--risk-critical-fg)/50 bg-(--risk-critical-bg) px-2 py-0.5 text-xs">
								<span className="text-(--risk-critical-fg)">确认归档？</span>
								<Button
									size="sm"
									variant="default"
									disabled={archiveMutation.isPending}
									onClick={() => archiveMutation.mutate()}
									data-testid="strategy-v3-archive-confirm"
								>
									确认归档
								</Button>
								<Button size="sm" variant="secondary" onClick={() => setConfirmingArchive(false)}>
									取消
								</Button>
							</div>
						) : (
							<Button
								size="sm"
								variant="secondary"
								disabled={archiveMutation.isPending}
								onClick={() => setConfirmingArchive(true)}
								data-testid="strategy-v3-archive"
							>
								归档
							</Button>
						))}
					<Button
						size="sm"
						variant="secondary"
						disabled={cloneMutation.isPending}
						onClick={() => cloneMutation.mutate()}
						data-testid="strategy-v3-clone"
					>
						克隆为新草稿
					</Button>
					{isDraft && draft.version === 1 && (
						<Button
							size="sm"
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

			{pendingStoredDraft && isDraft && (
				<div
					role="status"
					data-testid="strategy-v3-draft-restore-banner"
					className="flex flex-wrap items-center justify-between gap-2 rounded-(--radius-sm) border border-(--risk-medium-fg)/50 bg-(--risk-medium-bg) px-3 py-2 text-xs text-(--risk-medium-fg)"
				>
					<span>检测到本策略有未保存的本地编辑草稿，可一键恢复或丢弃。</span>
					<div className="flex items-center gap-2">
						<Button
							size="sm"
							variant="default"
							onClick={() => {
								setDraft(pendingStoredDraft.draft);
								setDirty(true);
								setPendingStoredDraft(null);
							}}
						>
							恢复未保存修改
						</Button>
						<Button
							size="sm"
							variant="secondary"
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
					className="grid gap-2 rounded-(--radius-md) border border-(--chart-combo-paper)/50 bg-(--color-surface-1) p-3 text-xs sm:grid-cols-3"
				>
					<div className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) p-2">
						<div className="font-semibold text-(--model-stable-fg)">1. 策略已激活</div>
						<div className="mt-0.5 text-(--color-foreground)">
							{draft.name} · v{draft.version}（Active）
						</div>
					</div>
					<div className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) p-2">
						<div className="font-semibold text-(--chart-combo-paper)">2. 已绑定模拟账户</div>
						<div className="mt-0.5 text-(--color-foreground)">
							{draft.paper_binding.account_name}
							{draft.paper_binding.account_created ? "（新建专属 1:1 账户）" : ""}
							{draft.paper_binding.initial_cash !== null && draft.paper_binding.initial_cash !== undefined
								? ` · 初始资金 ¥${Number(draft.paper_binding.initial_cash).toLocaleString("en-US")}`
								: ""}
							{draft.paper_binding.rebound_from_strategy_name
								? ` · 已从「${draft.paper_binding.rebound_from_strategy_name}」换绑`
								: ""}
						</div>
					</div>
					<div className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) p-2">
						<div className="font-semibold text-(--color-foreground)">3. 下次信号预期</div>
						<div className="mt-0.5 font-data text-(--color-foreground-secondary)">
							{draft.paper_binding.next_signal_date ?? "下个交易日 Wave 2 盘后"} · {draft.paper_binding.price_mode}
						</div>
					</div>
				</section>
			)}

			{runningKind !== null && (
				<StageProgressBar
					title={
						runningKind === "fast" ? "Track 1 向量化极速初筛" : "Track 2 写实事件终验（冲击成本 + Walk-Forward + 容量）"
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
					className={`rounded-(--radius-sm) border px-3 py-2 text-xs ${
						feedback.kind === "error"
							? "border-(--risk-critical-fg) bg-(--risk-critical-bg) text-(--risk-critical-fg)"
							: "border-(--color-border-subtle) bg-(--color-surface-strip) text-(--color-foreground)"
					}`}
				>
					{feedback.text}
				</div>
			)}

			{!isDraft && (
				<div className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) px-3 py-2 text-xs text-(--color-foreground-secondary)">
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

			{/* Parent-version automatic field diff highlight strip */}
			{diffQuery.data && diffQuery.data.diffs.length > 0 && (
				<section
					aria-label="相对父版本差异"
					data-testid="strategy-v3-parent-diff"
					className="rounded-(--radius-md) border border-(--brand-accent)/50 bg-(--color-surface-strip) p-3 text-xs"
				>
					<h2 className="font-semibold text-(--color-foreground)">
						相对父版本 v{diffQuery.data.parent_version} 共变更 {diffQuery.data.diffs.length} 项字段
					</h2>
					<ul className="mt-1.5 grid gap-1 sm:grid-cols-2">
						{diffQuery.data.diffs.map((item) => (
							<li key={`${item.block}.${item.path}`} className="font-data text-(--color-foreground-secondary)">
								<span className="text-(--color-foreground)">
									{item.block}.{item.path}
								</span>
								: {JSON.stringify(item.before)} → <strong>{JSON.stringify(item.after)}</strong>
							</li>
						))}
					</ul>
				</section>
			)}

			{/* 5-Block visual editor */}
			<div className="grid gap-3 lg:grid-cols-2">
				{/* Block 1 */}
				<section aria-label="Block 1 资产池与排雷" className={blockCardClass("universe")}>
					<div className="mb-2 flex items-center justify-between">
						<h2 className="text-sm font-semibold text-(--color-foreground)">1. Universe & Mask（资产池与排雷）</h2>
						{diffBlocks.has("universe") && (
							<span className="rounded-(--radius-sm) bg-(--brand-accent) px-1.5 py-0.5 text-xs text-(--brand-accent-fg)">
								较父版有改动
							</span>
						)}
					</div>
					<div className="grid gap-2 sm:grid-cols-3 text-xs">
						<label className="grid gap-1 text-(--color-foreground-secondary)">
							资产类别
							<select
								disabled={!isDraft}
								value={draft.universe.asset_class}
								onChange={(e) => {
									const assetClass = e.currentTarget.value as "stock" | "etf";
									patchDraft((p) => ({
										...p,
										universe: { ...p.universe, asset_class: assetClass },
									}));
								}}
								className={INPUT_CLASS}
							>
								<option value="stock">A 股</option>
								<option value="etf">ETF</option>
							</select>
						</label>
						<label className="grid gap-1 text-(--color-foreground-secondary)">
							最小上市天数
							<input
								disabled={!isDraft}
								type="number"
								value={draft.universe.min_listing_days}
								onChange={(e) => {
									const days = Number(e.currentTarget.value) || 0;
									patchDraft((p) => ({
										...p,
										universe: { ...p.universe, min_listing_days: days },
									}));
								}}
								className={INPUT_CLASS}
							/>
						</label>
						<label className="grid gap-1 text-(--color-foreground-secondary)">
							最小 20 日均成交额
							<input
								disabled={!isDraft}
								type="number"
								value={draft.universe.min_adv_20d}
								onChange={(e) => {
									const adv = Number(e.currentTarget.value) || 0;
									patchDraft((p) => ({
										...p,
										universe: { ...p.universe, min_adv_20d: adv },
									}));
								}}
								className={INPUT_CLASS}
							/>
						</label>
					</div>
					<div className="mt-2 flex flex-wrap gap-x-4 gap-y-1.5 text-xs text-(--color-foreground-secondary)">
						{(
							[
								["exclude_st", "排除 ST"],
								["exclude_suspended", "排除停牌"],
								["exclude_one_word_limit", "排除一字板"],
								["exclude_recent_unlock_30d", "30日解禁排雷"],
								["exclude_recent_holder_reduce_30d", "30日减持排雷"],
								["exclude_recent_earnings_loss_30d", "30日预亏排雷"],
							] as const
						).map(([key, label]) => (
							<label key={key} className="inline-flex items-center gap-1.5">
								<input
									type="checkbox"
									disabled={!isDraft}
									checked={draft.universe[key]}
									onChange={(e) => {
										const checked = e.currentTarget.checked;
										patchDraft((p) => ({
											...p,
											universe: { ...p.universe, [key]: checked },
										}));
									}}
								/>
								{label}
							</label>
						))}
					</div>
				</section>

				{/* Block 2 */}
				<section aria-label="Block 2 打分与排序" className={blockCardClass("alpha")}>
					<div className="mb-2 flex items-center justify-between">
						<h2 className="text-sm font-semibold text-(--color-foreground)">
							2. Alpha / Ranking（多因子打分与中性化）
						</h2>
						{diffBlocks.has("alpha") && (
							<span className="rounded-(--radius-sm) bg-(--brand-accent) px-1.5 py-0.5 text-xs text-(--brand-accent-fg)">
								较父版有改动
							</span>
						)}
					</div>
					<div className="grid gap-2 text-xs">
						<div className="grid gap-1 text-(--color-foreground-secondary)">
							<span>复合打分公式（DSL）</span>
							<DittoDslEditor
								id="strategy-v3-alpha-dsl"
								testId="strategy-v3-alpha-codemirror"
								ariaLabel="复合打分公式（DSL）"
								disabled={!isDraft}
								value={draft.alpha.composite_expression}
								completions={STUDIO_DSL_COMPLETIONS}
								minHeightPx={68}
								placeholderText="示例：cs_zscore(ts_pct_change(eq.close, 20)) + cs_rank(fin.roe_ttm)"
								onChange={(expr) => {
									patchDraft((p) => ({
										...p,
										alpha: {
											...p.alpha,
											composite_expression: expr,
											factors:
												p.alpha.factors.length === 1
													? p.alpha.factors.map((f) => ({ ...f, expression: expr }))
													: p.alpha.factors,
										},
									}));
								}}
							/>
						</div>
						<div className="grid gap-2 sm:grid-cols-3">
							<label className="grid gap-1 text-(--color-foreground-secondary)">
								合成方式
								<select
									disabled={!isDraft}
									value={draft.alpha.combine_method}
									onChange={(e) => {
										const method = e.currentTarget.value as StrategySpecResponse["alpha"]["combine_method"];
										patchDraft((p) => ({
											...p,
											alpha: {
												...p.alpha,
												combine_method: method,
											},
										}));
									}}
									className={INPUT_CLASS}
								>
									<option value="equal_weight">等权</option>
									<option value="ic_weighted">IC 加权</option>
									<option value="ic_ir_weighted">ICIR 加权</option>
								</select>
							</label>
							<label className="grid gap-1 text-(--color-foreground-secondary)">
								标准化
								<select
									disabled={!isDraft}
									value={draft.alpha.standardize}
									onChange={(e) => {
										const standardize = e.currentTarget.value as StrategySpecResponse["alpha"]["standardize"];
										patchDraft((p) => ({
											...p,
											alpha: {
												...p.alpha,
												standardize,
											},
										}));
									}}
									className={INPUT_CLASS}
								>
									<option value="zscore">Z-Score</option>
									<option value="rank">Rank 秩</option>
									<option value="none">不处理</option>
								</select>
							</label>
							<label className="grid gap-1 text-(--color-foreground-secondary)">
								Top-K 候选
								<input
									disabled={!isDraft}
									type="number"
									min={1}
									value={draft.alpha.top_k}
									onChange={(e) => {
										const topK = Math.max(1, Number(e.currentTarget.value) || 1);
										patchDraft((p) => ({
											...p,
											alpha: { ...p.alpha, top_k: topK },
										}));
									}}
									className={INPUT_CLASS}
								/>
							</label>
						</div>
						<div className="flex flex-wrap gap-4 text-(--color-foreground-secondary)">
							<label className="inline-flex items-center gap-1.5">
								<input
									type="checkbox"
									disabled={!isDraft}
									checked={draft.alpha.neutralize_industry}
									onChange={(e) => {
										const checked = e.currentTarget.checked;
										patchDraft((p) => ({
											...p,
											alpha: { ...p.alpha, neutralize_industry: checked },
										}));
									}}
								/>
								申万行业中性化
							</label>
							<label className="inline-flex items-center gap-1.5">
								<input
									type="checkbox"
									disabled={!isDraft}
									checked={draft.alpha.neutralize_size}
									onChange={(e) => {
										const checked = e.currentTarget.checked;
										patchDraft((p) => ({
											...p,
											alpha: { ...p.alpha, neutralize_size: checked },
										}));
									}}
								/>
								市值中性化
							</label>
						</div>
					</div>
				</section>

				{/* Block 3 */}
				<section aria-label="Block 3 宏观与择时滤网" className={blockCardClass("regime")}>
					<div className="mb-2 flex items-center justify-between">
						<h2 className="text-sm font-semibold text-(--color-foreground)">
							3. Regime & Exit Overlay（宏观滤网与止损）
						</h2>
						{diffBlocks.has("regime") && (
							<span className="rounded-(--radius-sm) bg-(--brand-accent) px-1.5 py-0.5 text-xs text-(--brand-accent-fg)">
								较父版有改动
							</span>
						)}
					</div>
					<div className="grid gap-2 sm:grid-cols-2 text-xs">
						<label className="grid gap-1 text-(--color-foreground-secondary)">
							宏观状态滤网
							<select
								disabled={!isDraft}
								value={draft.regime.macro_regime_filter}
								onChange={(e) => {
									const filterVal = e.currentTarget.value as StrategySpecResponse["regime"]["macro_regime_filter"];
									patchDraft((p) => ({
										...p,
										regime: {
											...p.regime,
											macro_regime_filter: filterVal,
										},
									}));
								}}
								className={INPUT_CLASS}
							>
								<option value="none">不启用</option>
								<option value="risk_on_only">仅 Risk-On 做多</option>
								<option value="defensive_cash">防御期切现金</option>
							</select>
						</label>
						<label className="grid gap-1 text-(--color-foreground-secondary)">
							市场宽度下限（%）
							<input
								disabled={!isDraft}
								type="number"
								placeholder="留空不限"
								value={
									draft.regime.breadth_min_ratio != null
										? Number((draft.regime.breadth_min_ratio * 100).toFixed(4))
										: ""
								}
								onChange={(e) => {
									const raw = e.currentTarget.value;
									patchDraft((p) => ({
										...p,
										regime: {
											...p.regime,
											breadth_min_ratio: raw === "" ? null : Number(raw) / 100,
										},
									}));
								}}
								className={INPUT_CLASS}
							/>
						</label>
						<label className="grid gap-1 text-(--color-foreground-secondary)">
							追踪止损模式
							<select
								disabled={!isDraft}
								data-testid="strategy-v3-trailing-stop-mode"
								value={draft.regime.trailing_stop_mode ?? "none"}
								onChange={(e) => {
									const mode = e.currentTarget.value as StrategySpecResponse["regime"]["trailing_stop_mode"];
									patchDraft((p) => ({
										...p,
										regime: {
											...p.regime,
											trailing_stop_mode: mode,
											...(mode === "none" ? { trailing_stop_value: null } : {}),
										},
									}));
								}}
								className={INPUT_CLASS}
							>
								<option value="none">无</option>
								<option value="hwm_pct">高水位追踪止损 HWM</option>
								<option value="atr_multiple">ATR 动态止损</option>
							</select>
						</label>
						<label className="grid gap-1 text-(--color-foreground-secondary)">
							追踪止损阈值（
							{draft.regime.trailing_stop_mode === "atr_multiple" ? "ATR_20 倍数，如 2.5" : "比例，如 0.1 = 10%"}
							）
							<input
								disabled={!isDraft || (draft.regime.trailing_stop_mode ?? "none") === "none"}
								data-testid="strategy-v3-trailing-stop-value"
								type="number"
								step={draft.regime.trailing_stop_mode === "atr_multiple" ? "0.1" : "0.01"}
								min={draft.regime.trailing_stop_mode === "atr_multiple" ? "0.1" : "0.01"}
								placeholder={
									draft.regime.trailing_stop_mode === "atr_multiple"
										? "如 2.5×ATR_20"
										: draft.regime.trailing_stop_mode === "hwm_pct"
											? "如 0.10 = 10% 回撤"
											: "启用追踪止损后填写"
								}
								value={draft.regime.trailing_stop_value ?? ""}
								onChange={(e) => {
									const raw = e.currentTarget.value;
									const parsed = Number(raw);
									patchDraft((p) => ({
										...p,
										regime: {
											...p.regime,
											trailing_stop_value: raw === "" || !Number.isFinite(parsed) || parsed <= 0 ? null : parsed,
										},
									}));
								}}
								className={INPUT_CLASS}
							/>
						</label>
						<label className="grid gap-1 text-(--color-foreground-secondary)">
							年化目标波动率 (Vol Targeting)
							<input
								disabled={!isDraft}
								data-testid="strategy-v3-target-vol-annual"
								type="number"
								step="0.01"
								min="0.01"
								placeholder="留空不控仓，如 0.15 = 15%"
								value={draft.regime.target_vol_annual ?? ""}
								onChange={(e) => {
									const raw = e.currentTarget.value;
									const parsed = Number(raw);
									patchDraft((p) => ({
										...p,
										regime: {
											...p.regime,
											target_vol_annual: raw === "" || !Number.isFinite(parsed) || parsed <= 0 ? null : parsed,
										},
									}));
								}}
								className={INPUT_CLASS}
							/>
						</label>
						<div className="min-w-48">
							<InstrumentAutocomplete
								label="防御替代资产（国债/短融/黄金 ETF，留空切现金）"
								placeholder="搜索 511010 / 黄金ETF / hjetf"
								disabled={!isDraft}
								options={defensiveInstrumentSearch.options}
								value={
									defensiveAssetId
										? (defensiveInstrumentSearch.options.find((o) => o.instrumentId === defensiveAssetId) ??
											defensiveSelectedOption)
										: null
								}
								isLoading={defensiveInstrumentSearch.isLoading}
								onQueryChange={defensiveInstrumentSearch.setQuery}
								onSelect={(opt) => {
									patchDraft((p) => ({
										...p,
										regime: {
											...p.regime,
											defensive_asset_instrument_id: opt ? opt.instrumentId : null,
										},
									}));
								}}
								testId="strategy-v3-defensive-asset-autocomplete"
							/>
						</div>
						<label className="grid gap-1 text-(--color-foreground-secondary)">
							移动止损（比例，如 0.1 = 10%）
							<input
								disabled={!isDraft}
								type="number"
								step="0.01"
								placeholder="留空不启"
								value={draft.regime.trailing_stop_rate ?? ""}
								onChange={(e) => {
									const raw = e.currentTarget.value;
									patchDraft((p) => ({
										...p,
										regime: {
											...p.regime,
											trailing_stop_rate: raw === "" ? null : Number(raw),
										},
									}));
								}}
								className={INPUT_CLASS}
							/>
						</label>
						<label className="flex items-center gap-2 self-end pb-1.5 text-(--color-foreground-secondary)">
							<input
								type="checkbox"
								disabled={!isDraft}
								checked={draft.regime.april_small_cap_empty}
								onChange={(e) => {
									const checked = e.currentTarget.checked;
									patchDraft((p) => ({
										...p,
										regime: { ...p.regime, april_small_cap_empty: checked },
									}));
								}}
							/>
							四月财报季小市值空仓规则
						</label>
					</div>
				</section>

				{/* Block 4 */}
				<section aria-label="Block 4 权重与 Buffer 缓冲换仓" className={blockCardClass("allocation")}>
					<div className="mb-2 flex items-center justify-between">
						<h2 className="text-sm font-semibold text-(--color-foreground)">
							4. Allocation & Buffer Rebalance（权重与缓冲换仓）
						</h2>
						{diffBlocks.has("allocation") && (
							<span className="rounded-(--radius-sm) bg-(--brand-accent) px-1.5 py-0.5 text-xs text-(--brand-accent-fg)">
								较父版有改动
							</span>
						)}
					</div>
					<div className="grid gap-2 sm:grid-cols-3 text-xs">
						<label className="grid gap-1 text-(--color-foreground-secondary)">
							配权算法
							<select
								disabled={!isDraft}
								value={draft.allocation.allocation_method}
								onChange={(e) => {
									const method = e.currentTarget.value as StrategySpecResponse["allocation"]["allocation_method"];
									patchDraft((p) => ({
										...p,
										allocation: {
											...p.allocation,
											allocation_method: method,
										},
									}));
								}}
								className={INPUT_CLASS}
							>
								<option value="equal_weight">等权 Equal Weight</option>
								<option value="inverse_vol">波动率倒数 Inverse Vol</option>
								<option value="risk_parity">风险平价 Risk Parity (ERC)</option>
								<option value="score_weight">得分加权</option>
								<option value="cvxpy_turnover_penalized">CVXPY 换手惩罚优化</option>
								<option value="cvxpy_cvar">CVXPY 尾部风险最小化 (CVaR)</option>
								<option value="cvxpy_risk_parity">CVXPY 凸风险平价 (ERC)</option>
							</select>
						</label>
						<label className="grid gap-1 text-(--color-foreground-secondary)">
							调仓周期
							<select
								disabled={!isDraft}
								value={draft.allocation.rebalance_freq}
								onChange={(e) => {
									const freq = e.currentTarget.value as StrategySpecResponse["allocation"]["rebalance_freq"];
									patchDraft((p) => ({
										...p,
										allocation: {
											...p.allocation,
											rebalance_freq: freq,
										},
									}));
								}}
								className={INPUT_CLASS}
							>
								<option value="daily">日度</option>
								<option value="weekly">周度</option>
								<option value="monthly">月度</option>
							</select>
						</label>
						<label className="grid gap-1 text-(--color-foreground-secondary)">
							单票权重上限
							<input
								disabled={!isDraft}
								type="number"
								step="0.05"
								value={draft.allocation.max_single_weight}
								onChange={(e) => {
									const maxW = Number(e.currentTarget.value) || 0.25;
									patchDraft((p) => ({
										...p,
										allocation: { ...p.allocation, max_single_weight: maxW },
									}));
								}}
								className={INPUT_CLASS}
							/>
						</label>
						<label className="grid gap-1 text-(--color-foreground-secondary)">
							Buffer 买入秩 K₁ (≤K₁ 买)
							<input
								aria-label="Buffer 买入秩 K1"
								disabled={!isDraft}
								type="number"
								min={1}
								value={draft.allocation.enter_rank}
								onChange={(e) => {
									const enterRank = Math.max(1, Number(e.currentTarget.value) || 1);
									patchDraft((p) => ({
										...p,
										allocation: { ...p.allocation, enter_rank: enterRank },
									}));
								}}
								className={INPUT_CLASS}
							/>
						</label>
						<label className="grid gap-1 text-(--color-foreground-secondary)">
							Buffer 卖出秩 K₂ (&gt;K₂ 卖)
							<input
								aria-label="Buffer 卖出秩 K2"
								disabled={!isDraft}
								type="number"
								min={1}
								value={draft.allocation.exit_rank}
								onChange={(e) => {
									const exitRank = Math.max(1, Number(e.currentTarget.value) || 1);
									patchDraft((p) => ({
										...p,
										allocation: { ...p.allocation, exit_rank: exitRank },
									}));
								}}
								className={INPUT_CLASS}
							/>
						</label>
						<label className="grid gap-1 text-(--color-foreground-secondary)">
							换手惩罚系数 λ (CVXPY)
							<input
								disabled={!isDraft}
								data-testid="strategy-v3-turnover-penalty-lambda"
								type="number"
								step="0.005"
								min="0"
								placeholder="留空默认，如 0.02"
								value={draft.allocation.turnover_penalty_lambda ?? ""}
								onChange={(e) => {
									const raw = e.currentTarget.value;
									const parsed = Number(raw);
									patchDraft((p) => ({
										...p,
										allocation: {
											...p.allocation,
											turnover_penalty_lambda: raw === "" || !Number.isFinite(parsed) || parsed < 0 ? null : parsed,
										},
									}));
								}}
								className={INPUT_CLASS}
							/>
						</label>
						<label className="grid gap-1 text-(--color-foreground-secondary)">
							申万一级行业集中度上限
							<input
								disabled={!isDraft}
								data-testid="strategy-v3-max-industry-weight"
								type="number"
								step="0.01"
								min="0.01"
								max="1"
								placeholder="留空不限，如 0.25 = 25%"
								value={draft.allocation.max_industry_weight ?? ""}
								onChange={(e) => {
									const raw = e.currentTarget.value;
									const parsed = Number(raw);
									patchDraft((p) => ({
										...p,
										allocation: {
											...p.allocation,
											max_industry_weight:
												raw === "" || !Number.isFinite(parsed) || parsed <= 0 || parsed > 1 ? null : parsed,
										},
									}));
								}}
								className={INPUT_CLASS}
							/>
						</label>
						<div className="self-end pb-1.5 text-(--color-foreground-secondary)">
							缓冲带 ({draft.allocation.enter_rank}, {draft.allocation.exit_rank}] 持仓保留降换手
						</div>
					</div>
				</section>

				{/* Block 5 */}
				<section aria-label="Block 5 执行假设" className={`${blockCardClass("execution")} lg:col-span-2`}>
					<div className="mb-2 flex items-center justify-between">
						<h2 className="text-sm font-semibold text-(--color-foreground)">
							5. Execution Assumptions（执行与冲击假设）
						</h2>
						{diffBlocks.has("execution") && (
							<span className="rounded-(--radius-sm) bg-(--brand-accent) px-1.5 py-0.5 text-xs text-(--brand-accent-fg)">
								较父版有改动
							</span>
						)}
					</div>
					<div className="grid gap-2 sm:grid-cols-4 lg:grid-cols-7 text-xs">
						<label className="grid gap-1 text-(--color-foreground-secondary)">
							成交价口径
							<select
								disabled={!isDraft}
								value={draft.execution.price_mode}
								onChange={(e) => {
									const priceMode = e.currentTarget.value as StrategySpecResponse["execution"]["price_mode"];
									patchDraft((p) => ({
										...p,
										execution: {
											...p.execution,
											price_mode: priceMode,
										},
									}));
								}}
								className={INPUT_CLASS}
							>
								<option value="next_open">次日开盘价 (next_open)</option>
								<option value="next_vwap">次日均价 (next_vwap)</option>
								<option value="close">当日收盘价 (close)</option>
							</select>
						</label>
						<label className="grid gap-1 text-(--color-foreground-secondary)">
							佣金费率
							<input
								disabled={!isDraft}
								type="number"
								step="0.0001"
								value={draft.execution.commission_rate}
								onChange={(e) => {
									const val = Number(e.currentTarget.value);
									const rate = Number.isFinite(val) && val >= 0 ? val : 0;
									patchDraft((p) => ({
										...p,
										execution: { ...p.execution, commission_rate: rate },
									}));
								}}
								className={INPUT_CLASS}
							/>
						</label>
						<label className="grid gap-1 text-(--color-foreground-secondary)">
							印花税率（卖出）
							<input
								disabled={!isDraft}
								type="number"
								step="0.0001"
								value={draft.execution.stamp_duty_rate}
								onChange={(e) => {
									const val = Number(e.currentTarget.value);
									const rate = Number.isFinite(val) && val >= 0 ? val : 0;
									patchDraft((p) => ({
										...p,
										execution: { ...p.execution, stamp_duty_rate: rate },
									}));
								}}
								className={INPUT_CLASS}
							/>
						</label>
						<label className="grid gap-1 text-(--color-foreground-secondary)">
							过户费率
							<input
								disabled={!isDraft}
								type="number"
								step="0.00001"
								value={draft.execution.transfer_fee_rate}
								onChange={(e) => {
									const val = Number(e.currentTarget.value);
									const rate = Number.isFinite(val) && val >= 0 ? val : 0;
									patchDraft((p) => ({
										...p,
										execution: { ...p.execution, transfer_fee_rate: rate },
									}));
								}}
								className={INPUT_CLASS}
							/>
						</label>
						<label className="grid gap-1 text-(--color-foreground-secondary)">
							基础滑点 (bps)
							<input
								disabled={!isDraft}
								type="number"
								step="0.5"
								value={draft.execution.base_slippage_bps}
								onChange={(e) => {
									const bps = Number(e.currentTarget.value) || 0;
									patchDraft((p) => ({
										...p,
										execution: { ...p.execution, base_slippage_bps: bps },
									}));
								}}
								className={INPUT_CLASS}
							/>
						</label>
						<label className="grid gap-1 text-(--color-foreground-secondary)">
							平方根冲击系数 Y
							<input
								disabled={!isDraft}
								type="number"
								step="0.05"
								value={draft.execution.impact_y}
								onChange={(e) => {
									const impactY = Number(e.currentTarget.value) || 0;
									patchDraft((p) => ({
										...p,
										execution: { ...p.execution, impact_y: impactY },
									}));
								}}
								className={INPUT_CLASS}
							/>
						</label>
						<label className="grid gap-1 text-(--color-foreground-secondary)">
							ADV 参与率上限
							<input
								disabled={!isDraft}
								type="number"
								step="0.01"
								value={draft.execution.max_adv_participation}
								onChange={(e) => {
									const cap = Number(e.currentTarget.value) || 0.05;
									patchDraft((p) => ({
										...p,
										execution: { ...p.execution, max_adv_participation: cap },
									}));
								}}
								className={INPUT_CLASS}
							/>
						</label>
					</div>
				</section>
			</div>

			{/* Inline Track 1 / Track 2 results */}
			{activeScreen && (
				<section
					aria-label="策略回测验证结果"
					data-testid="strategy-v3-backtest-results"
					className={`space-y-3 rounded-(--radius-md) border bg-(--color-surface-1) p-3 ${
						isResultStale ? "border-(--risk-medium-fg)" : "border-(--color-border-subtle)"
					}`}
				>
					<div className="flex flex-wrap items-center justify-between gap-2 border-b border-(--color-border-subtle) pb-2 text-xs">
						<div className="flex flex-wrap items-center gap-2">
							<span className="font-semibold text-(--color-foreground)">
								{fullResult
									? fullResult.engine_track === "track2"
										? "Track 2 写实事件终验结果"
										: "Track 1 初筛结果"
									: "Track 1 极速初筛结果"}
							</span>
							{fullResult && (
								<span data-testid="strategy-v3-track2-meta" className="font-data text-(--color-foreground-secondary)">
									成交 {fullResult.total_trades} 笔 · spec_hash {shortIdentity(fullResult.spec_hash)}
								</span>
							)}
							{isResultStale && (
								<span
									data-testid="strategy-v3-stale-badge"
									className="rounded-(--radius-sm) border border-(--risk-medium-fg)/50 bg-(--risk-medium-bg) px-2 py-0.5 font-medium text-(--risk-medium-fg)"
								>
									配置已变更 · 结果过期（请重新运行验证后再激活）
								</span>
							)}
						</div>
						{fullResult?.run_id && (
							<Link
								to="/research/backtests/$id"
								params={{ id: fullResult.run_id }}
								data-testid="strategy-v3-persisted-run-link"
								className="font-medium text-(--brand-accent) underline underline-offset-2"
							>
								打开持久化回测记录 →
							</Link>
						)}
					</div>

					<div className="grid gap-2 sm:grid-cols-3 lg:grid-cols-6 text-xs">
						{[
							["累计收益", `${(activeScreen.total_return_rate * 100).toFixed(2)}%`],
							["年化收益", `${(activeScreen.annual_return_rate * 100).toFixed(2)}%`],
							["Sharpe", activeScreen.sharpe.toFixed(2)],
							["最大回撤", `${(activeScreen.max_drawdown_rate * 100).toFixed(2)}%`],
							["总换手", `${activeScreen.total_turnover.toFixed(2)}x`],
						].map(([label, val]) => (
							<div
								key={label}
								className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) p-2"
							>
								<div className="text-(--color-foreground-secondary)">{label}</div>
								<div className="mt-0.5 font-data text-base font-semibold tabular-nums text-(--color-foreground)">
									{val}
								</div>
							</div>
						))}
						<div
							data-testid="strategy-v3-dsr-card"
							className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) p-2"
						>
							<div className="flex items-center justify-between gap-1 text-(--color-foreground-secondary)">
								<span>DSR 防过拟合门</span>
								<span
									data-testid="strategy-v3-dsr-badge"
									className={`rounded-xs px-1.5 py-0.5 text-xs font-medium ${
										activeScreen.dsr.is_statistically_significant
											? "bg-(--model-stable-bg) text-(--model-stable-fg)"
											: "bg-(--risk-medium-bg) text-(--risk-medium-fg)"
									}`}
								>
									{activeScreen.dsr.is_statistically_significant ? "统计显著" : "过拟合警惕"}
								</span>
							</div>
							<div className="mt-0.5 font-data text-base font-semibold tabular-nums text-(--color-foreground)">
								{(activeScreen.dsr.deflated_sharpe_prob * 100).toFixed(1)}%
								<span className="ml-1 text-xs font-normal text-(--color-foreground-secondary)">
									({activeScreen.dsr.n_trials} trials)
								</span>
							</div>
							<div className="mt-0.5 text-xs text-(--color-foreground-secondary)">
								{activeScreen.dsr.trial_note ??
									(activeScreen.dsr.trial_incremented ? "新参数假设 · 试验计数 +1" : "同参数复跑 · 计数不变")}
							</div>
						</div>
					</div>

					{fullResult?.rule_triggers && (
						<div
							data-testid="strategy-v3-rule-triggers"
							className="flex flex-wrap items-center gap-2 rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) px-2.5 py-2 font-data text-xs text-(--color-foreground-secondary)"
						>
							<span className="font-sans font-medium text-(--color-foreground)">5 积木与 A 股撮合规则触发计数：</span>
							<span>单票裁剪 {fullResult.rule_triggers.single_weight_cap_clips}</span>
							<span>· 宽度降仓 {fullResult.rule_triggers.breadth_de_risk_days} 天</span>
							<span>· 四月空仓 {fullResult.rule_triggers.april_empty_days} 天</span>
							<span>· 一字拦截 {fullResult.rule_triggers.one_word_limit_blocks}</span>
							<span>· 涨跌停拦截 {fullResult.rule_triggers.limit_blocks}</span>
							<span>· 停牌顺延 {fullResult.rule_triggers.suspension_deferrals}</span>
							<span>· 移动止损 {fullResult.rule_triggers.trailing_stop_exits}</span>
							<span>· 目标波动降仓 {fullResult.rule_triggers.vol_target_de_risk_days ?? 0} 天</span>
							<span>· ADV限流 {fullResult.rule_triggers.adv_capped_orders}</span>
						</div>
					)}

					{navBars.length >= 2 && (
						<ChartCockpit
							chartId={`strategy-v3-nav-${strategyId}`}
							rangeId={`strategy-v3-nav-${strategyId}`}
							ariaLabel={`${draft.name} 净值曲线`}
							series={[
								{
									id: "nav",
									label: "策略净值",
									color: "var(--chart-run-1)",
									bars: navBars,
									format: (v) => v.toFixed(4),
								},
							]}
							height={260}
							identity={{
								dataSourceName: `StrategyV3 ${draft.strategy_id}@v${draft.version}`,
								asOfIso: endDate,
								snapshotId: draft.spec_hash,
							}}
						/>
					)}

					{fullResult?.walk_forward && (
						<div data-testid="strategy-v3-wf-summary" className="text-xs text-(--color-foreground-secondary)">
							{fullResult.walk_forward.verification_status === "insufficient_window" ? (
								<span className="font-medium text-(--risk-medium-fg)">
									Walk-Forward：样本不足 · 未验证（已观测 {fullResult.walk_forward.observed_days ?? 0}{" "}
									个交易日，至少需要 {fullResult.walk_forward.required_min_days ?? 180} 个交易日方可滚动样本外检验）
								</span>
							) : (
								<>
									Walk-Forward OOS 均值 Sharpe{" "}
									<strong className="font-data text-(--color-foreground)">
										{fullResult.walk_forward.oos_sharpe_mean.toFixed(2)}
									</strong>{" "}
									· 样本外正收益折占比{" "}
									<strong className="font-data text-(--color-foreground)">
										{(fullResult.walk_forward.oos_positive_fold_ratio * 100).toFixed(0)}%
									</strong>
								</>
							)}
							{fullResult.capacity && (
								<>
									{" "}
									· 容量曲线{" "}
									{fullResult.capacity.points
										.map(
											(pt) => `${(pt.capital_cny / 10_000).toFixed(0)}万→${(pt.annual_return_rate * 100).toFixed(1)}%`,
										)
										.join(" / ")}
								</>
							)}
						</div>
					)}
				</section>
			)}

			{/* Explicit conflict confirmation dialog when rebinding an occupied Paper account */}
			<DialogPrimitive.Root open={rebindConflict !== null} onOpenChange={(open) => !open && setRebindConflict(null)}>
				{rebindConflict && (
					<DialogPrimitive.Portal>
						<DialogPrimitive.Overlay className="fixed inset-0 z-50 bg-(--surface-overlay)/80" />
						<DialogPrimitive.Content
							data-testid="strategy-v3-rebind-conflict-dialog"
							className="fixed top-[50%] left-[50%] z-50 w-full max-w-md -translate-x-1/2 -translate-y-1/2 rounded-(--radius-md) border border-(--risk-critical-fg) bg-(--color-surface-2) p-4 shadow-lg focus:outline-none"
						>
							<DialogPrimitive.Title className="text-sm font-semibold text-(--risk-critical-fg)">
								确认更换 Paper 模拟账户绑定
							</DialogPrimitive.Title>
							<p className="mt-2 text-xs leading-5 text-(--color-foreground)">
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
									variant="default"
									disabled={activateMutation.isPending}
									data-testid="strategy-v3-confirm-rebind"
									onClick={() => activateMutation.mutate({ confirmRebind: true })}
								>
									确认解除原策略并换绑
								</Button>
							</div>
						</DialogPrimitive.Content>
					</DialogPrimitive.Portal>
				)}
			</DialogPrimitive.Root>
		</div>
	);
}
