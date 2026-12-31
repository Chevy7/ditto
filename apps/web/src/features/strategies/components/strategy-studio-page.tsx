import { Dialog as BaseDialog } from "@base-ui/react/dialog";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate } from "@tanstack/react-router";
import { type ReactNode, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ApiError, diagnosticRequestId, isRejectedWrite } from "@/api/errors";
import { LotDiscretizationStrip } from "@/components/data";
import { Button } from "@/components/ui/button";
import { DittoDateInput } from "@/components/ui/ditto-date-input";
import { DittoIcon } from "@/components/ui/ditto-icon";
import { IdentityText } from "@/components/ui/identity-text";
import { paperTargetWrite, usePaperBindingWriter } from "@/entities/account";
import { useQueryClockStore } from "@/features/shell";
import { describeApiError } from "@/lib/api-error-text";
import { ActionDiagnostic } from "@/lib/error-boundary";
import { shortIdentity } from "@/lib/short-identity";
import {
	type ActivateStrategyInput,
	activateStrategy,
	activationAccount,
	archiveStrategy,
	cloneStrategy,
	deleteDraftStrategy,
	draftRevision,
	matchesActivationReceipt,
	matchesArchiveReceipt,
	runStrategyFastScreen,
	type StrategySpecResponse,
	strategyKeys,
	type UpdateStrategyRequest,
	updateStrategy,
} from "../api/strategy";
import { paperFollowView, priceRule, STRATEGY_STATE_NAMES } from "../model/strategy-identity";
import {
	draftWriteMessage,
	matchesSavedDraft,
	type PendingDraft,
	pendingDraft,
	sameDraft,
	trimFormula,
} from "../model/studio-draft";
import {
	bindStudioResult,
	bindValidationResult,
	matchesStudioInputs,
	type StudioResult,
	type StudioValidationInputs,
	type StudioValidationResult,
	type StudioWindow,
	studioValidationInputs,
} from "../model/studio-result";
import {
	strategyDetailQueryOptions,
	strategyDiffQueryOptions,
	strategyPromotionPrecheckQueryOptions,
} from "../queries/strategy-queries";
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

type PersistedValidation = StudioValidationInputs & { readonly key: string };
export interface StrategyStudioPageProps {
	readonly validation: {
		readonly initial: PersistedValidation | null;
		readonly blocked: boolean;
		readonly notice: ReactNode;
		readonly start: (input: StudioValidationInputs) => string | null;
		readonly completion: {
			readonly request: PersistedValidation;
			readonly report: StudioValidationResult;
		} | null;
	};
	readonly strategyId: string;
	readonly paperAccounts?: readonly StrategyStudioPaperAccountOption[] | undefined;
	readonly onActivated?: (() => void) | undefined;
	readonly initialStudyId?: string | undefined;
	readonly initialMonth?: string | undefined;
}

type PaperBindingMode = "auto_create_dedicated" | "bind_existing" | "none";

interface Activation {
	readonly strategyId: string;
	readonly revision: number;
	readonly context: string;
	readonly body: ActivateStrategyInput;
}

interface RebindConflictState {
	readonly original: Activation;
	readonly targetAccountId: string;
	readonly boundStrategyId: string;
	readonly boundStrategyName: string;
}

const DRAFT_STORAGE_PREFIX = "ditto:strategy-v3-draft:";

interface StoredStrategyDraft {
	readonly savedAt: string;
	readonly baseVersion: number;
	readonly baseSpecHash: string;
	readonly draft: StrategySpecResponse;
}

function localDraft(draft: StrategySpecResponse): StoredStrategyDraft {
	return { savedAt: new Date().toISOString(), baseVersion: draft.version, baseSpecHash: draft.spec_hash, draft };
}

function readStoredDraft(strategyId: string, base: StrategySpecResponse): PendingDraft | null {
	if (typeof window === "undefined") return null;
	try {
		const raw = window.sessionStorage.getItem(`${DRAFT_STORAGE_PREFIX}${strategyId}`);
		if (!raw) return null;
		return pendingDraft(JSON.parse(raw), base);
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

function extractRebindConflict(error: unknown, original: Activation): RebindConflictState | null {
	if (!(error instanceof ApiError) || error.status !== 409 || error.errorCode !== "PAPER_ACCOUNT_BOUND_CONFLICT")
		return null;
	const details = error.details;
	const targetAccountId = details?.["target_paper_account_id"];
	const boundStrategyId = details?.["bound_strategy_id"];
	const boundStrategyName = details?.["bound_strategy_name"];
	if (
		typeof targetAccountId !== "string" ||
		!targetAccountId.trim() ||
		typeof boundStrategyId !== "string" ||
		!boundStrategyId.trim() ||
		boundStrategyId === original.strategyId ||
		targetAccountId !== activationAccount(original)
	)
		return null;
	return {
		original,
		targetAccountId,
		boundStrategyId,
		boundStrategyName:
			typeof boundStrategyName === "string" && boundStrategyName.trim() ? boundStrategyName : boundStrategyId,
	};
}

function isoDateOffset(anchorIso: string, deltaDays: number): string {
	const d = new Date(`${anchorIso}T00:00:00Z`);
	if (Number.isNaN(d.getTime())) return anchorIso;
	d.setUTCDate(d.getUTCDate() + deltaDays);
	return d.toISOString().slice(0, 10);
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
		// Paper preferences have their own controls. Saving blocks must not
		// overwrite a preference changed independently in the library.
		...draftRevision(current),
	};
}

export function StrategyStudioPage({
	validation,
	strategyId,
	paperAccounts = [],
	onActivated,
	initialStudyId,
	initialMonth,
}: StrategyStudioPageProps) {
	const navigate = useNavigate();
	const queryClient = useQueryClient();
	const clockMode = useQueryClockStore((s) => s.mode);
	const clockAsOfDate = useQueryClockStore((s) => (s.mode === "historical" ? s.asOfDate : s.liveDate));
	const clockPhase = useQueryClockStore((s) => (s.mode === "historical" ? s.phase : s.livePhase));
	const isHistoricalReadOnly = clockMode === "historical";
	const anchorDate = clockAsOfDate ?? "";

	const bindingWriter = usePaperBindingWriter(strategyId);
	const specQuery = useQuery(strategyDetailQueryOptions(strategyId));
	const diffQuery = useQuery(strategyDiffQueryOptions(strategyId, Boolean(specQuery.data)));

	const [draft, setDraft] = useState<StrategySpecResponse | null>(null);
	const [dirty, setDirty] = useState(false);
	const [pendingStoredDraft, setPendingStoredDraft] = useState<PendingDraft | null>(null);
	const [confirmingArchive, setConfirmingArchive] = useState(false);
	const initial =
		validation.initial?.asOfDate === anchorDate && validation.initial.phase === clockPhase ? validation.initial : null;
	const [explicitStart, setStartDate] = useState<string | null>(initial?.startDate ?? null);
	const [explicitEnd, setEndDate] = useState<string | null>(initial?.endDate ?? null);
	const [startReady, setStartReady] = useState(true);
	const [endReady, setEndReady] = useState(true);
	const startDate = explicitStart ?? (anchorDate ? isoDateOffset(anchorDate, -365) : "");
	const endDate = explicitEnd ?? anchorDate;
	const [paperPriceMode, setPaperPriceMode] = useState<"next_open" | "next_vwap">("next_open");
	const [paperBindingMode, setPaperBindingMode] = useState<PaperBindingMode>("auto_create_dedicated");
	const [targetPaperAccountId, setTargetPaperAccountId] = useState("");
	const [dedicatedInitialCash, setDedicatedInitialCash] = useState("1000000");
	const [rebindConflict, setRebindConflict] = useState<RebindConflictState | null>(null);
	const [feedback, setFeedback] = useState<{ readonly kind: "ok" | "error" | "result"; readonly text: string } | null>(
		null,
	);

	const abortRef = useRef<AbortController | null>(null);
	const [runningKind, setRunningKind] = useState<"fast" | "full" | null>(null);
	const followKey = useRef(initial?.key ?? null);
	const [selection, setSelection] = useState<StudioResult | null>(null);
	const [initialCash, setInitialCash] = useState(() => String(initial?.initialCash ?? 1000000));
	const request: StudioWindow = {
		start_date: startDate,
		end_date: endDate,
		initial_cash: Number(initialCash),
		phase: clockPhase,
		as_of_date: anchorDate,
	};
	const invalidRequest =
		specQuery.isError ||
		!clockAsOfDate ||
		!startReady ||
		!endReady ||
		!startDate ||
		!endDate ||
		startDate > endDate ||
		!Number.isFinite(request.initial_cash) ||
		request.initial_cash <= 0;
	const resetCalculation = useCallback(() => {
		followKey.current = null;
		abortRef.current?.abort();
		abortRef.current = null;
		setRunningKind(null);
		setFeedback(null);
	}, []);
	const editRevision = useRef(0);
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
		void strategyId;
		abortRef.current?.abort();
		abortRef.current = null;
		checkedStoredDraftRef.current = null;
		setRunningKind(null);
		setSelection(null);
		setFeedback(null);
		setConfirmingArchive(false);
		setRebindConflict(null);
		setPendingStoredDraft(null);
		return () => {
			editRevision.current++;
			abortRef.current?.abort();
		};
	}, [strategyId]);

	// A cached strategy can already be present on mount. Check it after resetting the editor.
	useEffect(() => {
		if (!specQuery.data || checkedStoredDraftRef.current === strategyId) return;
		checkedStoredDraftRef.current = strategyId;
		setPendingStoredDraft(readStoredDraft(strategyId, specQuery.data));
	}, [specQuery.data, strategyId]);

	// A reply belongs to its submitted context, including while auto-saving.
	const context = JSON.stringify([clockMode, clockAsOfDate, clockPhase, startDate, endDate, initialCash]);
	const priorContext = useRef(context);
	useEffect(() => {
		if (context !== priorContext.current) {
			priorContext.current = context;
			setRebindConflict(null);
			resetCalculation();
		}
	}, [context, resetCalculation]);

	const isDraft = draft?.state === "draft";
	const diffBlocks = useMemo(() => new Set((diffQuery.data?.diffs ?? []).map((d) => d.block)), [diffQuery.data?.diffs]);

	const precheckNavParam = useMemo(() => {
		if (paperBindingMode === "bind_existing") return undefined;
		const parsed = Number(dedicatedInitialCash);
		return Number.isFinite(parsed) && parsed > 0 ? parsed : undefined;
	}, [dedicatedInitialCash, paperBindingMode]);

	const promotionPrecheckQuery = useQuery(
		strategyPromotionPrecheckQueryOptions({
			strategyId,
			specHash: draft?.spec_hash ?? "",
			anchorDate,
			clockPhase,
			...(paperBindingMode === "bind_existing" && targetPaperAccountId ? { accountId: targetPaperAccountId } : {}),
			...(precheckNavParam !== undefined ? { accountNavCny: precheckNavParam } : {}),
			enabled: isDraft && !!clockAsOfDate,
		}),
	);

	const patchDraft = (updater: (prev: StrategySpecResponse) => StrategySpecResponse) => {
		if (activationLocked) return;
		editRevision.current++;
		resetCalculation();
		setDraft((prev) => {
			if (!prev) return prev;
			const next = updater(prev);
			writeStoredDraft(strategyId, localDraft(next));
			return next;
		});
		setDirty(true);
		setPendingStoredDraft(null);
	};

	const saveMutation = useMutation({
		scope: { id: `strategy-draft-${strategyId}` },
		mutationFn: async (current: StrategySpecResponse) => {
			const base = queryClient.getQueryData<StrategySpecResponse>(strategyKeys.detail(current.strategy_id));
			if (!base || !sameDraft(base, current)) throw new Error("策略已变化，请核对后再保存。");
			const updated = await updateStrategy(current.strategy_id, buildUpdateBody(current));
			if (!matchesSavedDraft(base, current, updated))
				throw new Error("草稿回执与提交的策略版本或内容不符，已保留本地修改。");
			return updated;
		},
		onError: (error) => {
			if (!isRejectedWrite(error) || (error instanceof ApiError && error.status === 409))
				void queryClient.invalidateQueries({ queryKey: strategyKeys.all });
		},
	});

	const saveDraft = async (current: StrategySpecResponse) => {
		if (!trimFormula(current.alpha.composite_expression)) {
			setFeedback({ kind: "error", text: "请填写复合打分公式。留空会自动生成新公式，请核对后再保存。" });
			return null;
		}
		const revision = editRevision.current;
		let updated: StrategySpecResponse;
		try {
			updated = await saveMutation.mutateAsync(current);
		} catch (error) {
			if (bindingWriter.ownsEditor() && editRevision.current === revision)
				setFeedback({ kind: "error", text: draftWriteMessage(error) });
			return null;
		}
		const id = current.strategy_id;
		const key = strategyKeys.detail(id);
		const observed = queryClient.getQueryData<StrategySpecResponse>(key);
		void queryClient.invalidateQueries({ queryKey: strategyKeys.list() });
		if (!bindingWriter.ownsEditor() || !observed || (!sameDraft(observed, current) && !sameDraft(observed, updated))) {
			void queryClient.invalidateQueries({ queryKey: key });
			return null;
		}
		void queryClient.cancelQueries({ queryKey: key, exact: true });
		queryClient.setQueryData(key, updated);
		void queryClient.invalidateQueries({ queryKey: strategyKeys.diff(id) });
		void queryClient.invalidateQueries({ queryKey: [...key, "promotion-precheck"] });
		if (revision !== editRevision.current) {
			// A local edit made during this save is based on the content we
			// just persisted. Keep it dirty and advance only its base hash.
			setDraft((prev) => {
				if (!prev || !sameDraft(prev, current)) return prev;
				const next = { ...prev, spec_hash: updated.spec_hash, updated_at: updated.updated_at };
				writeStoredDraft(id, localDraft(next));
				return next;
			});
			return null;
		}
		clearStoredDraft(id);
		setPendingStoredDraft(null);
		setDraft(updated);
		setDirty(false);
		return updated;
	};

	const handleSave = async (current: StrategySpecResponse) => {
		const updated = await saveDraft(current);
		if (updated)
			setFeedback({
				kind: "ok",
				text: `已保存草稿 v${updated.version}（版本标识 ${shortIdentity(updated.spec_hash)}）。`,
			});
	};

	const activateMutation = useMutation({
		...paperTargetWrite,
		mutationFn: async ({ intent, save }: { intent: Activation; save?: StrategySpecResponse }) => {
			const updated = save ? await saveDraft(save) : null;
			if (save && !updated) return { notSubmitted: true };
			if (editRevision.current !== intent.revision || priorContext.current !== intent.context)
				throw new Error("策略或回测条件已变化，请核对后再激活。");
			const original = updated
				? {
						...intent,
						body: { ...intent.body, strategy_version: updated.version, expected_spec_hash: updated.spec_hash },
					}
				: intent;
			try {
				const activated = await activateStrategy(original.strategyId, original.body);
				return matchesActivationReceipt(original, activated) ? { activated } : { uncertain: true };
			} catch (err) {
				const conflict = extractRebindConflict(err, original);
				if (conflict) return { conflict };
				if (isRejectedWrite(err)) throw err;
				return { uncertain: true, requestId: diagnosticRequestId(err) };
			}
		},
		onSuccess: ({ activated, conflict, requestId, notSubmitted }, { intent }) => {
			if (notSubmitted) return;
			const current =
				intent.revision === editRevision.current &&
				intent.strategyId === strategyId &&
				intent.context === priorContext.current;
			const present = bindingWriter.refresh(current && activated ? strategyKeys.detail(strategyId) : undefined);
			if (!current || !present) return;
			if (conflict) {
				setRebindConflict(conflict);
				return;
			}
			setRebindConflict(null);
			if (!activated) {
				setFeedback({
					kind: "error",
					text: `激活结果待核对。正在重新读取策略，请核对当前版本和 Paper 账户后再操作。${requestId ? ` 请求 ID ${requestId}` : ""}`,
				});
				return;
			}
			queryClient.setQueryData(strategyKeys.detail(strategyId), activated);
			setDraft(activated);
			setDirty(false);
			const { binding } = paperFollowView(activated);
			const bindingNote = binding?.autoFollow ? `已绑定模拟账户「${binding.accountName}」` : "未绑定 Paper 模拟账户";
			setFeedback({
				kind: "ok",
				text: `策略已激活 · ${bindingNote}。${binding?.autoFollow ? "盘后第二波完成后自动生成下一交易日信号。" : ""}`,
			});
			void queryClient.invalidateQueries({ queryKey: strategyKeys.diff(strategyId) });
			onActivated?.();
		},
		onError: (err, { intent }) => {
			if (intent.revision !== editRevision.current || intent.strategyId !== strategyId) return;
			setRebindConflict(null);
			setFeedback({ kind: "error", text: `激活失败：${describeApiError(err)}` });
		},
	});

	const archiveMutation = useMutation({
		...paperTargetWrite,
		mutationFn: async () => {
			const original = specQuery.data;
			if (!original || original.strategy_id !== strategyId) throw new Error("请先重新读取当前策略");
			const archived = await archiveStrategy(strategyId);
			if (!matchesArchiveReceipt(original, archived)) {
				throw new Error("归档回执与当前策略不符");
			}
			return archived;
		},
		onSuccess: (archived) => {
			if (!bindingWriter.refresh(strategyKeys.detail(strategyId))) return;
			queryClient.setQueryData(strategyKeys.detail(strategyId), archived);
			setDraft(archived);
			setDirty(false);
			setConfirmingArchive(false);
			setFeedback({ kind: "ok", text: "策略已归档（Archived），不再参与盘后信号生成。" });
			void queryClient.invalidateQueries({ queryKey: strategyKeys.diff(strategyId) });
		},
		onError: (err) => {
			if (!bindingWriter.refresh()) return;
			setConfirmingArchive(false);
			const requestId = diagnosticRequestId(err);
			const rejected = isRejectedWrite(err);
			setFeedback({
				kind: "error",
				text: rejected
					? `归档失败：${describeApiError(err)}`
					: `归档结果待核对。正在重新读取策略，请核对当前版本和跟跑状态。${requestId ? ` 请求 ID ${requestId}` : ""}`,
			});
		},
	});

	const cloneMutation = useMutation({
		mutationFn: () => cloneStrategy(strategyId, {}),
		onSuccess: (cloned) => {
			setFeedback({ kind: "ok", text: `已克隆为新草稿 ${cloned.name}（v${cloned.version}）。` });
			void queryClient.invalidateQueries({ queryKey: strategyKeys.all });
			void navigate({ to: "/research/strategies/$id", params: { id: cloned.strategy_id } });
		},
		onError: (err) => setFeedback({ kind: "error", text: `克隆失败：${describeApiError(err)}` }),
	});

	const deleteDraftMutation = useMutation({
		mutationFn: () => deleteDraftStrategy(strategyId),
		onSuccess: () => {
			void queryClient.invalidateQueries({ queryKey: strategyKeys.all });
			if (!bindingWriter.ownsEditor()) return;
			setFeedback({ kind: "ok", text: `已永久删除草稿策略 ${draft?.name ?? strategyId}` });
			void navigate({ to: "/research/strategies" });
		},
		onError: (err) => setFeedback({ kind: "error", text: `删除草稿失败：${describeApiError(err)}` }),
	});

	// Only the selected intent may populate the panel. The run link remains
	// available independently when the editor or clock has since changed.
	const completion = validation.completion;
	useEffect(() => {
		if (!completion || !draft || dirty || followKey.current !== completion.request.key) return;
		followKey.current = null;
		const { request: submitted, report } = completion;
		try {
			const result = bindValidationResult(draft, submitted, report);
			setSelection(result);
			setFeedback({ kind: "result", text: result.feedback });
		} catch (cause) {
			setFeedback({ kind: "error", text: describeApiError(cause) });
		}
	}, [completion, dirty, draft]);

	const handleRunBacktest = async (kind: "fast" | "full") => {
		if (invalidRequest || !draft || draft.strategy_id !== strategyId || saveMutation.isPending) return;
		setSelection(null);
		abortRef.current?.abort();
		const controller = new AbortController();
		abortRef.current = controller;
		setRunningKind(kind);
		followKey.current = null;
		setFeedback(null);

		try {
			let activeSpec = draft;
			if (dirty && isDraft) {
				const saved = await saveDraft(draft);
				if (!saved || abortRef.current !== controller || controller.signal.aborted) return;
				activeSpec = saved;
			}
			if (kind === "full") {
				followKey.current = validation.start(studioValidationInputs(activeSpec, request));
				return;
			}
			const body = { ...request, strategy_version: activeSpec.version, expected_spec_hash: activeSpec.spec_hash };
			const response = await runStrategyFastScreen(strategyId, { ...body, record_trial: true }, controller.signal);
			if (abortRef.current !== controller || controller.signal.aborted) return;
			const latest = queryClient.getQueryData<StrategySpecResponse>(strategyKeys.detail(strategyId));
			if (
				!latest ||
				latest.strategy_id !== activeSpec.strategy_id ||
				latest.version !== activeSpec.version ||
				latest.spec_hash !== activeSpec.spec_hash
			) {
				setFeedback({ kind: "error", text: "计算期间策略版本已更新，请核对当前草稿后重新计算。" });
				return;
			}
			const selected = bindStudioResult(activeSpec, request, response);
			setSelection(selected);
			setFeedback({ kind: "result", text: selected.feedback });
		} catch (err) {
			if (abortRef.current !== controller) return;
			if (controller.signal.aborted) {
				setFeedback({ kind: "ok", text: "已停止等待回测结果，后台状态尚未确认。" });
			} else {
				const confirmed = err instanceof ApiError && [400, 403, 404, 409, 422].includes(err.status);
				const outcome = confirmed ? "回测请求未通过" : "请求结果待核实，请先核对草稿和试验记录";
				setFeedback({ kind: "error", text: `${outcome} · ${describeApiError(err)}` });
			}
		} finally {
			if (abortRef.current === controller) setRunningKind(null);
		}
	};

	const selected = selection?.inputs.strategyId === strategyId ? selection : null;
	const isResultStale = !!selected && (dirty || !draft || !matchesStudioInputs(selected.inputs, draft, request));
	const changedUnderEditor = dirty && draft && specQuery.data && !sameDraft(draft, specQuery.data);
	const local = pendingStoredDraft ?? (changedUnderEditor && draft ? { draft, editable: null } : null);
	const checkingBase = specQuery.isError || specQuery.isFetching || !specQuery.data;
	const canRestore =
		local?.editable && !checkingBase && specQuery.data && sameDraft(local.editable, specQuery.data)
			? local.editable
			: null;
	const activationLocked = bindingWriter.pending || rebindConflict !== null || !!local || deleteDraftMutation.isPending;
	const archiveHint = dirty || pendingStoredDraft ? "请先处理未保存的草稿" : undefined;
	const archiveBlocked =
		dirty ||
		!!pendingStoredDraft ||
		checkingBase ||
		draft?.strategy_id !== strategyId ||
		runningKind !== null ||
		saveMutation.isPending ||
		deleteDraftMutation.isPending ||
		archiveMutation.isPending;
	const activationBlocked =
		specQuery.isError ||
		isHistoricalReadOnly ||
		!!pendingStoredDraft ||
		archiveMutation.isPending ||
		deleteDraftMutation.isPending ||
		draft?.strategy_id !== strategyId ||
		!clockAsOfDate ||
		saveMutation.isPending ||
		runningKind !== null ||
		isResultStale ||
		activateMutation.isPending ||
		(paperBindingMode === "bind_existing" && !targetPaperAccountId);
	const activate = () => {
		if (activationBlocked || activationLocked || !draft || !isDraft) return;
		const parsed = Number(dedicatedInitialCash);
		if (paperBindingMode === "auto_create_dedicated" && (!Number.isFinite(parsed) || parsed <= 0)) {
			setFeedback({ kind: "error", text: "请核对专属模拟盘初始资金，金额须大于零。" });
			return;
		}
		const body: ActivateStrategyInput = {
			strategy_version: draft.version,
			expected_spec_hash: draft.spec_hash,
			auto_follow_paper: paperBindingMode !== "none",
			paper_price_mode: paperPriceMode,
			paper_binding_mode: paperBindingMode,
			...(paperBindingMode === "bind_existing" ? { target_paper_account_id: targetPaperAccountId } : {}),
			initial_cash: paperBindingMode === "auto_create_dedicated" ? parsed : 1_000_000,
			confirm_rebind: false,
		};
		activateMutation.mutate({
			intent: { strategyId, revision: editRevision.current, context, body },
			...(dirty ? { save: draft } : {}),
		});
	};
	const bindingIsCurrent = (conflict: RebindConflictState) =>
		!activationBlocked &&
		!dirty &&
		conflict.original.strategyId === strategyId &&
		conflict.original.context === context &&
		conflict.original.revision === editRevision.current &&
		conflict.original.body.strategy_version === draft?.version &&
		conflict.original.body.expected_spec_hash === draft?.spec_hash &&
		(conflict.original.body.paper_binding_mode !== "bind_existing" ||
			targetPaperAccountId === conflict.targetAccountId);
	const readId = diagnosticRequestId(specQuery.error);
	const readFailure = specQuery.isError ? (
		<div className="flex flex-wrap items-center gap-2 border-l-2 border-(--status-danger-fg) p-(--density-panel-padding) text-sm text-(--status-danger-fg)">
			<span role="alert">
				{specQuery.error instanceof ApiError && specQuery.error.status === 404
					? "策略不存在 (404)。请返回策略库核对。"
					: "读取策略失败。请重新读取后再提交。"}
				{specQuery.data && " 当前内容尚未核实，已暂停提交和计算。"}
				{readId && " 请求 ID " + readId}
			</span>
			<Button size="xs" variant="outline" disabled={specQuery.isFetching} onClick={() => void specQuery.refetch()}>
				重新读取策略
			</Button>
			{!specQuery.data && (
				<Link to="/research/strategies" className="underline underline-offset-2">
					返回策略库
				</Link>
			)}
			<ActionDiagnostic operation="strategy" error={specQuery.error} />
		</div>
	) : null;
	if (readFailure && (!specQuery.data || !draft || draft.strategy_id !== strategyId)) return readFailure;
	if (specQuery.isLoading || !draft || draft.strategy_id !== strategyId) {
		return (
			<div className="p-(--density-panel-padding) text-xs text-(--text-secondary)">
				正在加载 5 积木 Strategy Studio…
			</div>
		);
	}

	const { binding, label: followLabel } = paperFollowView(draft);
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
						<h1 className="ditto-page-title font-semibold text-(--text-primary)">{draft.name}</h1>
						<span
							data-testid="strategy-v3-state-pill"
							className={`rounded-(--radius-xs) border px-1.5 py-0.5 text-xs font-medium ${
								draft.state === "active"
									? "border-(--model-stable-fg)/40 bg-(--model-stable-bg) text-(--model-stable-fg)"
									: "border-(--border-subtle) bg-(--surface-canvas) text-(--text-primary)"
							}`}
						>
							{STRATEGY_STATE_NAMES[draft.state]} · v{draft.version}
						</span>
						<span className="font-data text-xs text-(--text-tertiary)">
							<IdentityText value={draft.spec_hash} label="版本标识" />
						</span>
					</div>
					<p className="mt-0.5 text-sm text-(--text-secondary)">
						{draft.source_screener_id ? `源自选股器 ${draft.source_screener_id} · ` : ""}
						Paper 自动跟跑{followLabel}
					</p>
				</div>

				<fieldset
					disabled={specQuery.isError || activationLocked}
					className="flex min-w-0 flex-wrap items-center gap-1.5"
				>
					<DittoDateInput
						ariaLabel="回测开始日"
						value={startDate}
						onChange={setStartDate}
						onDraftReadyChange={setStartReady}
					/>
					<DittoDateInput
						ariaLabel="回测结束日"
						value={endDate}
						onChange={setEndDate}
						onDraftReadyChange={setEndReady}
					/>
					<label className="flex items-center gap-1 text-xs text-(--text-secondary)">
						回测本金
						<input
							aria-label="回测初始资金"
							className="w-24 rounded-(--radius-xs) border border-(--border-subtle) bg-transparent px-2 py-1 font-data"
							type="number"
							min="0.01"
							step="any"
							value={initialCash}
							onChange={(e) => setInitialCash(e.target.value)}
						/>
						元
					</label>
					{invalidRequest && (
						<span role="alert" className="text-xs text-(--status-danger-fg)">
							{clockAsOfDate
								? "请核对起止日期和回测本金，本金须大于零。"
								: "业务时钟尚未就绪。核验日期和时相后可计算。"}
						</span>
					)}
					<Button
						size="xs"
						variant="secondary"
						disabled={runningKind !== null || invalidRequest || saveMutation.isPending || activateMutation.isPending}
						onClick={() => void handleRunBacktest("fast")}
						data-testid="strategy-v3-fast-screen"
					>
						极速初筛
					</Button>
					<Button
						size="xs"
						variant="secondary"
						disabled={
							validation.blocked ||
							runningKind !== null ||
							invalidRequest ||
							saveMutation.isPending ||
							activateMutation.isPending
						}
						onClick={() => void handleRunBacktest("full")}
						data-testid="strategy-v3-full-backtest"
					>
						写实终验
					</Button>
					{isDraft && (
						<>
							<Button
								size="xs"
								variant="outline"
								disabled={
									specQuery.isError ||
									!dirty ||
									saveMutation.isPending ||
									activateMutation.isPending ||
									runningKind !== null
								}
								onClick={() => void handleSave(draft)}
								data-testid="strategy-v3-save"
							>
								{saveMutation.isPending ? "保存中…" : "保存草稿"}
							</Button>
							<select
								aria-label="Paper 跟跑撮合价"
								value={paperPriceMode}
								onChange={(e) => setPaperPriceMode(e.currentTarget.value as "next_open" | "next_vwap")}
								className="h-7 rounded-(--radius-xs) border border-(--border-subtle) bg-(--surface-canvas) px-1.5 text-sm"
							>
								<option value="next_open">Paper: 次日开盘价</option>
								<option value="next_vwap">Paper: 次日 VWAP</option>
							</select>
							<select
								aria-label="Paper 绑定方式"
								value={paperBindingMode}
								onChange={(e) => setPaperBindingMode(e.currentTarget.value as PaperBindingMode)}
								className="h-7 rounded-(--radius-xs) border border-(--border-subtle) bg-(--surface-canvas) px-1.5 text-sm"
							>
								<option value="auto_create_dedicated">新建 1:1 专属模拟盘</option>
								<option value="bind_existing">绑定已有模拟账户</option>
								<option value="none">仅激活策略（不绑定 Paper）</option>
							</select>
							{paperBindingMode === "auto_create_dedicated" && (
								<label className="inline-flex items-center gap-1 text-sm text-(--text-secondary)">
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
									className="h-7 rounded-(--radius-xs) border border-(--border-subtle) bg-(--surface-canvas) px-1.5 text-sm"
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
								onClick={activate}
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
									disabled={archiveBlocked}
									title={archiveHint}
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
								disabled={archiveBlocked}
								title={archiveHint}
								onClick={() => setConfirmingArchive(true)}
								data-testid="strategy-v3-archive"
							>
								归档
							</Button>
						))}
					<Button
						size="xs"
						variant="outline"
						disabled={cloneMutation.isPending || archiveBlocked}
						title={archiveHint}
						onClick={() => cloneMutation.mutate()}
						data-testid="strategy-v3-clone"
					>
						克隆为新草稿
					</Button>
					{isDraft && draft.version === 1 && (
						<Button
							size="xs"
							variant="destructive"
							disabled={archiveBlocked}
							title={archiveHint}
							onClick={() => deleteDraftMutation.mutate()}
							data-testid="strategy-v3-delete-draft"
						>
							{deleteDraftMutation.isPending ? "删除中…" : "删除草稿"}
						</Button>
					)}
				</fieldset>
				{(validation.notice || runningKind !== null) && (
					<div className="max-h-[20vh] w-full overflow-y-auto">
						{validation.notice}
						{runningKind !== null && (
							<div role="status" className="flex items-center gap-2 px-3 py-1.5 text-sm">
								{runningKind === "fast" ? "正在准备并等待 Track 1 初筛" : "正在准备 Track 2 终验"}
								<Button size="xs" variant="outline" onClick={() => abortRef.current?.abort()}>
									停止等待
								</Button>
							</div>
						)}
					</div>
				)}
			</header>
			{readFailure}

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
				{local && (
					<div
						role="status"
						data-testid="strategy-v3-draft-restore-banner"
						className="flex flex-wrap items-center justify-between gap-2 border-l-2 border-(--status-warn-fg) bg-(--status-warn-bg) px-3 py-2 text-xs text-(--status-warn-fg)"
					>
						{checkingBase ? (
							<span>{specQuery.isError ? "重新读取策略后才能核对本地草稿。" : "正在核对本地草稿的版本…"}</span>
						) : canRestore ? (
							<span>检测到本策略有未保存的本地编辑草稿，可一键恢复或丢弃。</span>
						) : (
							<div>
								<p>本地稿与当前版本不一致。已保留原稿，请先复制需要的内容，再决定是否丢弃。</p>
								<textarea
									aria-label="保留的本地草稿"
									readOnly
									value={JSON.stringify(local.draft, null, 2)}
									className="w-full font-data"
								/>
							</div>
						)}
						<div className="flex items-center gap-2">
							{canRestore && (
								<Button
									size="xs"
									onClick={() => {
										resetCalculation();
										editRevision.current++;
										setDraft(canRestore);
										setDirty(true);
										setPendingStoredDraft(null);
									}}
								>
									恢复未保存修改
								</Button>
							)}
							<Button
								size="xs"
								variant="outline"
								disabled={checkingBase}
								onClick={() => {
									if (!specQuery.data) return;
									resetCalculation();
									editRevision.current++;
									setDirty(false);
									setDraft(specQuery.data);
									clearStoredDraft(strategyId);
									setPendingStoredDraft(null);
								}}
							>
								丢弃本地草稿
							</Button>
						</div>
					</div>
				)}

				{binding?.autoFollow === false && (
					<p className="text-sm text-(--text-secondary)">模拟账户「{binding.accountName}」已停止接收信号。</p>
				)}
				{binding?.autoFollow === true && (
					<section
						aria-label="策略激活与模拟账户绑定回执"
						data-testid="strategy-v3-activation-readback"
						className="grid gap-3 border-y border-(--chart-combo-paper)/50 py-2.5 text-sm sm:grid-cols-3"
					>
						<div>
							<div className="font-semibold text-(--model-stable-fg)">1. 策略已激活</div>
							<div className="mt-0.5 text-(--text-primary)">
								{draft.name} · v{draft.version}（已激活）
							</div>
						</div>
						<div>
							<div className="font-semibold text-(--chart-combo-paper)">2. 已绑定模拟账户</div>
							<div className="mt-0.5 text-(--text-primary)">
								{binding.accountName}
								{binding.accountCreated ? "（新建专属 1:1 账户）" : ""}
								{binding.initialCash != null ? ` · 初始资金 ¥${binding.initialCash.toLocaleString("en-US")}` : ""}
								{binding.reboundFromStrategyName ? ` · 已从「${binding.reboundFromStrategyName}」换绑` : ""}
							</div>
						</div>
						<div>
							<div className="font-semibold text-(--text-primary)">3. 下次信号预期</div>
							<div className="mt-0.5 font-data text-(--text-secondary)">
								{binding.nextSignalDate ?? "下个交易日第二波盘后"} · {priceRule(binding.priceMode)}
							</div>
						</div>
					</section>
				)}

				{feedback && (feedback.kind !== "result" || (selected && !isResultStale)) && (
					<div
						role={feedback.kind === "error" ? "alert" : "status"}
						data-testid="strategy-v3-feedback"
						className={`border-l-2 pl-3 py-1.5 text-sm ${
							feedback.kind === "error"
								? "border-(--status-danger-fg) text-(--status-danger-fg)"
								: "border-(--brand-accent) text-(--text-primary)"
						}`}
					>
						{feedback.text}
					</div>
				)}

				{!isDraft && (
					<div className="border-l-2 border-(--border-strong) pl-3 py-1 text-sm text-(--text-secondary)">
						当前版本处于 <strong>{STRATEGY_STATE_NAMES[draft.state]}</strong> 冻结态，5
						积木配置为只读；如需迭代参数请点击右上角「克隆为新草稿」。
					</div>
				)}

				<fieldset disabled={specQuery.isError} className="contents">
					<StrategyStudyDraftPanel
						strategy={draft}
						edited={dirty}
						startDate={startDate}
						endDate={endDate}
						anchorDate={anchorDate}
						onApplyDates={
							activationLocked || runningKind !== null || !startReady || !endReady
								? null
								: (start, end) => {
										setStartDate(start);
										setEndDate(end);
									}
						}
						initialStudyId={initialStudyId}
						initialMonth={initialMonth}
					/>
				</fieldset>

				{diffQuery.data && diffQuery.data.diffs.length > 0 && (
					<section
						aria-label="相对父版本差异"
						data-testid="strategy-v3-parent-diff"
						className="border-l-2 border-(--brand-accent) pl-3 py-1 text-sm"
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

				<fieldset disabled={activationLocked} className="grid min-w-0 gap-(--density-gutter) lg:grid-cols-2">
					<StrategyStudioAlphaBlocks
						draft={draft}
						isDraft={isDraft && !activationLocked}
						diffBlocks={diffBlocks}
						patchDraft={patchDraft}
					/>
					<StrategyStudioExecutionBlocks
						draft={draft}
						isDraft={isDraft}
						diffBlocks={diffBlocks}
						patchDraft={patchDraft}
					/>
				</fieldset>

				{selected && <StrategyStudioResultsPanel selection={selected} isResultStale={isResultStale} />}
			</div>

			<BaseDialog.Root
				open={rebindConflict !== null}
				onOpenChange={(open) => !open && !activateMutation.isPending && setRebindConflict(null)}
			>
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
							{rebindConflict.original.body.expected_bound_strategy_id && (
								<p role="alert" className="mt-2 break-all text-sm text-(--status-danger-fg)">
									绑定已变更。上次核对的是 {rebindConflict.original.body.expected_bound_strategy_id}
									，请重新核对当前策略编号。
								</p>
							)}
							<p className="mt-2 break-all text-sm leading-5 text-(--text-primary)">
								模拟账户 <strong className="font-data">{rebindConflict.targetAccountId}</strong> 当前正在自动跟跑策略{" "}
								<strong>「{rebindConflict.boundStrategyName}」</strong>（编号{" "}
								<strong className="font-data">{rebindConflict.boundStrategyId}</strong>）
								。继续绑定将会解除原策略的自动跟跑并切换为当前策略「
								{draft.name}」。
							</p>
							<div className="mt-4 flex items-center justify-end gap-2">
								<Button
									size="sm"
									disabled={activateMutation.isPending}
									variant="secondary"
									onClick={() => setRebindConflict(null)}
								>
									取消，保留原绑定
								</Button>
								<Button
									size="sm"
									disabled={!bindingIsCurrent(rebindConflict)}
									key={rebindConflict.boundStrategyId}
									data-testid="strategy-v3-confirm-rebind"
									onClick={() => {
										if (!bindingIsCurrent(rebindConflict)) return;
										const { original, boundStrategyId } = rebindConflict;
										activateMutation.mutate({
											intent: {
												...original,
												body: { ...original.body, confirm_rebind: true, expected_bound_strategy_id: boundStrategyId },
											},
										});
									}}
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
