import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";
import { ApiError } from "@/api/errors";
import type { PageAction } from "@/api/operation-result";
import type { InstrumentAutocompleteOption } from "@/components/data";
import { LoadingSkeleton } from "@/components/data/skeleton/loading-skeleton";
import { WorkspaceSplitLayout } from "@/components/layout/workspace-split-layout";
import { Button } from "@/components/ui/button";
import { Menu, MenuContent, MenuItem, MenuTrigger } from "@/components/ui/menu";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { refreshManualAccount, useSignalPlansProgress } from "@/entities/account";
import { useInstrumentLabels, useLiveQuotes } from "@/entities/instrument";
import { useQueryClockStore } from "@/features/shell";
import { describeApiError } from "@/lib/api-error-text";
import { ActionDiagnostic } from "@/lib/error-boundary";
import {
	CONSOLIDATED_MANUAL_ACCOUNT_ID,
	correctManualAccountEvent,
	isConsolidatedManualAccountId,
	type ManualAccountEvent,
	type ManualAccountLedger,
	type ManualEventRequest,
	matchesEvent,
	postedEvent,
	recordManualAccountEvent,
	renameManualAccount,
	reverseManualAccountEvent,
} from "../../api/manual-accounts";
import { type ManualPostingOutcome, usePostingFeedback } from "../hooks/use-posting-feedback";
import { manualCostEquation, type PositionPricing } from "../model/account-trust-view-model";
import {
	consolidatedManualRiskQueryOptions,
	manualLedgerQueryOptions,
	manualReversalPreviewQueryOptions,
} from "../queries/accounts-queries";
import type { IncomingManualPlanDraft } from "../stores/manual-drafts-store";
import { AccountIdentityStrip } from "./account-identity-strip";
import { ManualAccountEntry } from "./manual-account-entry";
import { ManualAccountEventComposer } from "./manual-account-event-composer";
import {
	buildLedgerChangeExplanation,
	type LedgerChangeExplanation,
	LedgerChangeExplanationStrip,
	LedgerPanel,
} from "./manual-account-ledger-panel";
import { ConsolidatedIndustryExposure, PositionsTable, SnapshotSummary } from "./manual-account-positions-table";
import { ManualCashFlowPanel } from "./manual-cash-flow-panel";
import { ManualHistoryPanel } from "./manual-history-panel";
import { ManualSnapshotReconcilePanel } from "./manual-snapshot-reconcile-panel";
import { ManualStatementImportPanel } from "./manual-statement-import-panel";

const INPUT_CLASS =
	"h-7 rounded-(--radius-xs) border border-(--border-subtle) bg-(--surface-panel-base) px-2 font-data text-xs text-(--text-primary) disabled:opacity-60";

interface ReversalDraft {
	readonly target: ManualAccountEvent;
	readonly reason: string;
	readonly revision: string;
	readonly key: string;
}

interface ExplanationState {
	readonly accountId: string;
	readonly value: LedgerChangeExplanation;
}

function errorMessage(error: unknown): string {
	if (error instanceof ApiError) return error.detail ?? describeApiError(error);
	return describeApiError(error);
}

function localIsoDate(): string {
	const now = new Date();
	const local = new Date(now.getTime() - now.getTimezoneOffset() * 60_000);
	return local.toISOString().slice(0, 10);
}

function newReversalIdempotencyKey(): string {
	return `manual-reversal:${crypto.randomUUID()}`;
}

interface WorkspaceProps {
	readonly pricedSnapshot?:
		| { readonly snapshot: ManualAccountLedger["snapshot"]; readonly pricing: PositionPricing }
		| undefined;
	readonly accountId?: string | undefined;
	readonly asOf?: string | undefined;
	readonly initialOnboarding?: boolean | undefined;
	readonly onAccountSelected?: ((accountId: string) => void) | undefined;
	readonly onSwitchAccount?: (() => void) | undefined;
	readonly instrumentOptions?: readonly InstrumentAutocompleteOption[] | undefined;
	readonly isSearchingInstruments?: boolean | undefined;
	readonly onRetryInstrumentSearch?: (() => void) | undefined;
	readonly onInstrumentSearchChange?: ((query: string) => void) | undefined;
	readonly availableDataVersionIds?: readonly string[] | undefined;
	readonly incomingPlanDraft?: IncomingManualPlanDraft | undefined;
	readonly onConsumeIncomingDraft?: (() => void) | undefined;
}

export function ManualAccountWorkspace(props: WorkspaceProps) {
	const mode = useQueryClockStore((state) => state.mode);
	const phase = useQueryClockStore((state) => state.phase);
	const [openImportFor, setOpenImportFor] = useState<string>();
	return (
		<AccountSession
			key={JSON.stringify([props.accountId, props.asOf, mode, phase])}
			{...props}
			initialImport={Boolean(props.accountId && props.accountId === openImportFor)}
			onOpenImport={setOpenImportFor}
		/>
	);
}

function AccountSession({
	pricedSnapshot,
	initialImport,
	onOpenImport,
	accountId,
	asOf,
	initialOnboarding,
	onAccountSelected,
	onSwitchAccount,
	instrumentOptions = [],
	isSearchingInstruments = false,
	onRetryInstrumentSearch,
	onInstrumentSearchChange,
	availableDataVersionIds = [],
	incomingPlanDraft,
	onConsumeIncomingDraft,
}: WorkspaceProps & { readonly initialImport: boolean; readonly onOpenImport: (id?: string) => void }) {
	const effectiveAsOf = asOf ?? localIsoDate();
	const isConsolidated = isConsolidatedManualAccountId(accountId);
	const queryClient = useQueryClient();
	const { message, beginPosting, showReceipt, showPostingFailure, setMessage } = usePostingFeedback();
	const [renamingAccount, setRenamingAccount] = useState(false);
	const [renameDraft, setRenameDraft] = useState("");
	const [renameBusy, setRenameBusy] = useState(false);
	const [explanation, setExplanation] = useState<ExplanationState>();
	const [correctionTarget, setCorrectionTarget] = useState<{ target: ManualAccountEvent; revision: string }>();
	const [reversalDraft, setReversalDraft] = useState<ReversalDraft>();
	const [importDrawerOpen, setImportDrawerOpen] = useState(initialImport);
	useEffect(() => {
		if (initialImport) onOpenImport();
	}, [initialImport, onOpenImport]);
	const [reconcileDrawerOpen, setReconcileDrawerOpen] = useState(false);

	const activeExplanation = explanation?.accountId === accountId ? explanation?.value : undefined;
	const activeCorrectionTarget =
		correctionTarget?.target.account_id === accountId ? correctionTarget?.target : undefined;
	const activeReversalDraft = reversalDraft?.target.account_id === accountId ? reversalDraft : undefined;
	const clockMode = useQueryClockStore((state) => state.mode);
	const clockAsOfDate = useQueryClockStore((state) => state.asOfDate);

	const readOnly = isConsolidated || clockMode === "historical";
	// 实时账本包含当日已登记流水，历史盘前只读前一日截止的流水和计划。
	const clockPhase = useQueryClockStore((state) => state.phase);
	useEffect(() => {
		if (!readOnly) return;
		setReversalDraft(undefined);
		setCorrectionTarget(undefined);
		setImportDrawerOpen(false);
		setReconcileDrawerOpen(false);
		setRenamingAccount(false);
	}, [readOnly]);
	const ledgerOptions = manualLedgerQueryOptions(accountId ?? "", effectiveAsOf, isConsolidated, {
		phase: clockPhase,
		historical: clockMode === "historical",
	});
	const ledgerQuery = useQuery(ledgerOptions);
	const consolidatedRiskQuery = useQuery(
		consolidatedManualRiskQueryOptions(effectiveAsOf, CONSOLIDATED_MANUAL_ACCOUNT_ID, isConsolidated, clockPhase),
	);

	const positionInstrumentIds = useMemo(
		() => (ledgerQuery.data?.snapshot.positions ?? []).map((p) => p.instrument_id),
		[ledgerQuery.data?.snapshot.positions],
	);
	const liveQuotes = useLiveQuotes({
		instrumentIds: positionInstrumentIds,
		clockMode,
		asOfDate: clockAsOfDate,
		enabled: Boolean(accountId),
	});
	const historical = clockMode === "historical";
	const ledgerHash =
		historical && ledgerQuery.data?.snapshot.account_id === accountId
			? ledgerQuery.data?.snapshot.ledger_hash
			: undefined;
	const { byInstrumentId: planByInstrumentId, query: planQuery } = useSignalPlansProgress({
		accountId: isConsolidated ? undefined : accountId,
		enabled:
			Boolean(accountId) &&
			!isConsolidated &&
			(!historical || (!!ledgerHash && ledgerQuery.isSuccess && !ledgerQuery.isFetching)),
		valuation: { asOfDate: effectiveAsOf, phase: clockPhase, historical, ledgerHash },
	});
	const reversalPreviewQuery = useQuery(
		manualReversalPreviewQueryOptions({
			accountId,
			phase: clockPhase,
			revision: activeReversalDraft?.revision,
			reversesEventId: readOnly ? undefined : activeReversalDraft?.target.event_id,
			asOf: effectiveAsOf,
			isConsolidated,
		}),
	);

	const preview = reversalPreviewQuery.data;
	const verifiedPreview =
		activeReversalDraft &&
		reversalPreviewQuery.isSuccess &&
		!reversalPreviewQuery.isFetching &&
		preview?.account_id === accountId &&
		preview?.reverses_event_id === activeReversalDraft.target.event_id &&
		preview.as_of === effectiveAsOf &&
		preview.ledger_hash === activeReversalDraft.revision &&
		preview.ledger_hash === ledgerQuery.data?.ledger_revision.ledger_hash
			? preview
			: null;

	const labelIds = useMemo(
		() => [
			...positionInstrumentIds,
			...(ledgerQuery.data?.events ?? []).flatMap((event) =>
				event.instrument_id == null ? [] : [event.instrument_id],
			),
			...(verifiedPreview?.position_deltas ?? []).map((delta) => delta.instrument_id),
		],
		[positionInstrumentIds, ledgerQuery.data?.events, verifiedPreview?.position_deltas],
	);
	const labels = useInstrumentLabels(labelIds);

	const refresh = async () => {
		if (accountId) {
			await refreshManualAccount(queryClient, accountId);
		}
	};
	const recordMutation = useMutation({
		networkMode: "always",
		retry: false,
		mutationFn: ({ body, action }: { body: ManualEventRequest; action: PageAction }) =>
			recordManualAccountEvent(accountId ?? "", body, action),
	});
	const correctionMutation = useMutation({
		networkMode: "always",
		retry: false,
		mutationFn: ({
			action,
			targetId,
			body,
			revision,
		}: {
			readonly targetId: string;
			readonly action: PageAction;
			readonly body: ManualEventRequest;
			readonly revision: string;
		}) =>
			correctManualAccountEvent(
				accountId ?? "",
				{
					corrects_event_id: targetId,
					replacement: body,
					expected_ledger_hash: revision,
				},
				action,
			),
	});
	const reversalMutation = useMutation({
		networkMode: "always",
		retry: false,
		mutationFn: ({
			action,
			targetId,
			reason,
			revision,
			key,
		}: {
			readonly targetId: string;
			readonly action: PageAction;
			readonly reason: string;
			readonly revision: string;
			readonly key: string;
		}) =>
			reverseManualAccountEvent(
				accountId ?? "",
				{
					actor: "local-user",
					idempotency_key: key,
					expected_ledger_hash: revision,
					note: reason,
					reverses_event_id: targetId,
					settlement_date: effectiveAsOf,
					trade_date: effectiveAsOf,
				},
				action,
			),
	});
	const busy =
		ledgerQuery.isError || recordMutation.isPending || correctionMutation.isPending || reversalMutation.isPending;

	const feedback = !isConsolidated && message && (
		<div role="status" className="border-l-2 border-(--brand-accent) bg-(--surface-canvas) px-3 py-2 text-xs">
			<span>{message.text}</span>
			{message.postedId && <span className="ml-2 break-all">入账凭证 · {message.postedId}</span>}
			{message.failure && <ActionDiagnostic operation="posting" error={message.failure.error} />}
		</div>
	);
	if (!accountId)
		return (
			<ManualAccountEntry
				readOnly={readOnly}
				asOf={effectiveAsOf}
				initialOnboarding={initialOnboarding}
				onAccountSelected={(createdId, openStatementImport) => {
					if (openStatementImport) {
						onOpenImport(createdId);
					}
					onAccountSelected?.(createdId);
				}}
			/>
		);
	if (ledgerQuery.isLoading) {
		return (
			<div className="p-6">
				<LoadingSkeleton variant="panel" rows={8} />
			</div>
		);
	}
	const ledgerFailure =
		ledgerQuery.isError || !ledgerQuery.data ? (
			<div className="min-h-full bg-(--surface-panel-base)">
				<AccountIdentityStrip kind="manual" accountId={accountId} />
				{feedback}
				<div
					role="alert"
					className="m-4 flex flex-wrap items-center justify-between gap-3 border-l-2 border-(--status-danger-fg) pl-3 py-2 text-xs"
				>
					<span>
						MANUAL 账本加载失败：{errorMessage(ledgerQuery.error)}
						{ledgerQuery.data && !readOnly ? " 原输入已保留，重新核对账本后才能提交。" : ""}
					</span>
					<ActionDiagnostic operation="account" error={ledgerQuery.error} />
					<div className="flex gap-2">
						<Button type="button" size="xs" variant="outline" onClick={() => void ledgerQuery.refetch()}>
							重试
						</Button>
						{onSwitchAccount && (
							<Button type="button" size="xs" variant="outline" onClick={onSwitchAccount}>
								返回选择账户
							</Button>
						)}
					</div>
				</div>
			</div>
		) : null;
	if (!ledgerQuery.data) return ledgerFailure;
	const { account, events, snapshot } = ledgerQuery.data;

	async function handlePostFailure(action: PageAction, error: unknown) {
		const result = showPostingFailure(action, error);
		if (result === "unknown" || (error instanceof ApiError && error.status === 409)) await refresh();
		return result;
	}

	function recordExplanation(
		action: "correction" | "reversal",
		targetEventId: string,
		before: ManualAccountLedger | undefined,
		status: "created" | "replayed",
	): void {
		if (status !== "created" || !before || !accountId) {
			setExplanation(undefined);
			return;
		}
		const fresh = queryClient.getQueryState<ManualAccountLedger>(ledgerOptions.queryKey);
		const after = fresh?.status === "success" ? fresh.data : undefined;
		setExplanation(
			after ? { accountId, value: buildLedgerChangeExplanation(action, targetEventId, before, after) } : undefined,
		);
	}

	async function submitEvent(body: ManualEventRequest): Promise<ManualPostingOutcome> {
		if (readOnly || !accountId || busy || useQueryClockStore.getState().mode === "historical") return "rejected";
		const before = ledgerQuery.data;
		const correction = activeCorrectionTarget;
		const action = beginPosting(body.idempotency_key);
		try {
			if (correction && correctionTarget) {
				const receipt = await correctionMutation.mutateAsync({
					action,
					targetId: correction.event_id,
					body,
					revision: correctionTarget.revision,
				});
				const event = postedEvent(accountId, receipt, body.idempotency_key);
				if (
					event.event_type !== "correction" ||
					event.corrects_event_id !== correction.event_id ||
					event.replacement_event_type !== body.event_type
				)
					throw new Error("更正回执与原请求不符");

				setCorrectionTarget(undefined);
				showReceipt(
					action,
					receipt.status,
					receipt.status === "replayed"
						? "更正事件已重放（未重复入账）；原记录保持不变"
						: "更正事件已追加；原记录保持不变",
					event.event_id,
				);
				await refresh();
				recordExplanation("correction", correction.event_id, before, receipt.status);
			} else {
				const existing = before?.events.find((e) => matchesEvent(accountId, e, body));
				const receipt = existing
					? { account, event: existing, status: "replayed" as const }
					: await recordMutation.mutateAsync({ body, action });
				const event = postedEvent(accountId, receipt, body.idempotency_key);

				showReceipt(
					action,
					receipt.status,
					receipt.status === "replayed" ? "事件已重放（未重复入账）；原记录保持不变" : "事件已追加；原记录保持不变",
					event.event_id,
				);
				await refresh();
				setExplanation(undefined);
			}
			return "confirmed";
		} catch (error) {
			return handlePostFailure(action, error);
		}
	}

	async function reverse(): Promise<void> {
		if (!accountId || readOnly) return;
		const draft = activeReversalDraft;
		if (!draft?.reason.trim() || verifiedPreview?.can_reverse !== true || busy) return;
		const before = ledgerQuery.data;
		const action = beginPosting(draft.key);
		try {
			if (useQueryClockStore.getState().mode === "historical") return;
			const receipt = await reversalMutation.mutateAsync({
				action,
				targetId: draft.target.event_id,
				revision: verifiedPreview.ledger_hash,
				reason: draft.reason.trim(),
				key: draft.key,
			});
			const event = postedEvent(accountId, receipt, draft.key);

			setReversalDraft(undefined);
			showReceipt(
				action,
				receipt.status,
				receipt.status === "replayed"
					? "冲正事件已重放（未重复入账）；原记录仍可审计"
					: "冲正事件已追加；原记录仍可审计",
				event.event_id,
			);
			await refresh();
			recordExplanation("reversal", draft.target.event_id, before, receipt.status);
		} catch (error) {
			await handlePostFailure(action, error);
		}
	}

	async function handleRenameAccount(): Promise<void> {
		if (readOnly) return;
		if (!accountId || !renameDraft.trim()) return;
		setRenameBusy(true);
		try {
			await renameManualAccount(accountId, renameDraft.trim());
			setRenamingAccount(false);
			setMessage(`账户名称已更新为「${renameDraft.trim()}」（不可变流水保持不变）`);
			await refresh();
		} catch (error) {
			setMessage(errorMessage(error));
		} finally {
			setRenameBusy(false);
		}
	}

	const leftPane = (
		<div className="flex flex-col gap-1.5 px-4 py-1.5 text-sm">
			<div className="flex min-w-0 flex-nowrap items-center justify-between gap-2 whitespace-nowrap">
				<AccountIdentityStrip kind="manual" accountId={account.account_id} accountName={account.name} />
				<div className="flex shrink-0 flex-nowrap items-center gap-1.5">
					{!readOnly && renamingAccount && (
						<>
							<input
								aria-label="新账户名称"
								data-testid="manual-rename-account-input"
								type="text"
								value={renameDraft}
								onChange={(e) => setRenameDraft(e.currentTarget.value)}
								className={INPUT_CLASS}
							/>
							<Button
								type="button"
								size="xs"
								data-testid="manual-rename-account-save"
								disabled={!renameDraft.trim() || renameBusy}
								onClick={() => void handleRenameAccount()}
							>
								{renameBusy ? "保存中…" : "保存名称"}
							</Button>
							<Button
								type="button"
								size="xs"
								variant="outline"
								onClick={() => {
									setRenamingAccount(false);
									setRenameDraft(account.name);
								}}
							>
								取消
							</Button>
						</>
					)}
					{!isConsolidated && onAccountSelected && (
						<Button
							type="button"
							variant="secondary"
							size="xs"
							data-testid="switch-to-all-manual-btn"
							onClick={() => onAccountSelected(CONSOLIDATED_MANUAL_ACCOUNT_ID)}
						>
							合并视图
						</Button>
					)}
					{onSwitchAccount && (
						<Button
							type="button"
							variant="outline"
							size="xs"
							aria-label={`切换账户（当前 ${account.name}）`}
							onClick={onSwitchAccount}
						>
							切换账户
						</Button>
					)}
					{!readOnly && !renamingAccount && (
						<Menu>
							<MenuTrigger
								data-testid="manual-account-actions-menu"
								className="inline-flex h-6 items-center rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-panel-base) px-2 text-xs text-(--text-secondary) hover:bg-(--interaction-hover-subtle-bg) hover:text-(--text-primary) focus-visible:outline-2 focus-visible:outline-(--border-focus)"
							>
								更多
							</MenuTrigger>
							<MenuContent align="end">
								<MenuItem
									data-testid="manual-rename-account-btn"
									onClick={() => {
										setRenameDraft(account.name);
										setRenamingAccount(true);
									}}
								>
									重命名账户
								</MenuItem>
								<MenuItem data-testid="open-manual-reconcile-drawer" onClick={() => setReconcileDrawerOpen(true)}>
									券商快照对账
								</MenuItem>
								<MenuItem data-testid="open-manual-statement-import-drawer" onClick={() => setImportDrawerOpen(true)}>
									交割单导入
								</MenuItem>
							</MenuContent>
						</Menu>
					)}
				</div>
			</div>

			{isConsolidated && (
				<div
					data-testid="manual-consolidated-readonly-banner"
					className="border-l-2 border-(--chart-combo-manual) bg-(--surface-canvas) px-3 py-1.5 text-sm"
				>
					<p className="font-semibold text-(--text-primary)">全部实盘合并 (ALL_MANUAL) · 虚拟只读聚合视图</p>
					<p className="mt-0.5 text-(--text-secondary)">
						已汇总全部活跃 Manual 实盘账户的总净资产、现金占比、合并持仓与申万一级行业集中度；写操作请切换至具体单账户。
					</p>
				</div>
			)}

			{!snapshot.valuation_complete && (
				<div
					role="alert"
					data-testid="manual-valuation-incomplete-banner"
					className="border-l-2 border-(--status-warn-fg) bg-(--status-warn-bg) px-3 py-1 text-sm font-tabular text-(--status-warn-fg)"
				>
					<strong>{manualCostEquation(snapshot) ?? "持仓成本合计待核"}</strong> · 账本未按行情估值，七项期末优先用收盘价
				</div>
			)}

			<SnapshotSummary
				snapshot={snapshot}
				showCashRatio={isConsolidated}
				testId={isConsolidated ? "manual-consolidated-summary" : undefined}
			/>

			{isConsolidated && consolidatedRiskQuery.data && (
				<ConsolidatedIndustryExposure risk={consolidatedRiskQuery.data} />
			)}

			{feedback}
			{!isConsolidated && activeExplanation && <LedgerChangeExplanationStrip explanation={activeExplanation} />}

			{historical && !isConsolidated && (!ledgerHash || planQuery.isError) && (
				<p role="status" className="text-sm text-(--text-secondary)">
					无法核对历史计划与账本，已隐藏持仓旁的计划进度。
				</p>
			)}
			<PositionsTable
				historicalCutoff={historical ? `${effectiveAsOf} ${clockPhase === "PRE_OPEN" ? "盘前" : "盘后"}` : null}
				pricing={pricedSnapshot?.snapshot === snapshot ? pricedSnapshot.pricing : undefined}
				labels={labels}
				snapshot={snapshot}
				liveQuotes={liveQuotes.quoteByInstrumentId}
				liveQuotesActive={liveQuotes.isActive}
				liveQuotesFetching={liveQuotes.isLiveFetching}
				planByInstrumentId={planByInstrumentId}
			/>

			<ManualHistoryPanel
				key={JSON.stringify([
					account.account_id,
					effectiveAsOf,
					clockPhase,
					ledgerQuery.data.ledger_revision.ledger_hash,
				])}
				phase={clockPhase}
				accountId={account.account_id}
				asOf={effectiveAsOf}
				ledgerRevision={ledgerQuery.data.ledger_revision}
				defaultDataVersionIds={availableDataVersionIds}
				consolidatedManual={isConsolidated}
			/>

			<ManualCashFlowPanel
				decomposition={ledgerQuery.data.cash_flow}
				realizedPnl={snapshot.realized_pnl}
				unrealizedPnl={snapshot.valuation_complete ? snapshot.unrealized_pnl : null}
			/>

			<LedgerPanel
				labels={labels}
				events={events}
				snapshotEventCount={snapshot.event_count}
				ledgerHash={snapshot.ledger_hash}
				valuationComplete={snapshot.valuation_complete}
				busy={busy}
				readOnly={readOnly}
				historical={clockMode === "historical"}
				reversalTarget={readOnly ? undefined : activeReversalDraft?.target}
				reversalReason={activeReversalDraft?.reason ?? ""}
				reversalPreview={readOnly ? null : verifiedPreview}
				onRetryPreview={() =>
					void ledgerQuery.refetch().then((result) => {
						if (!result.isSuccess || !activeReversalDraft) return;
						const revision = result.data.ledger_revision.ledger_hash;
						if (revision !== activeReversalDraft.revision) {
							setReversalDraft(undefined);
							setMessage("账本已更新，请重新选择要冲正的流水");
						} else void reversalPreviewQuery.refetch();
					})
				}
				reversalPreviewLoading={readOnly ? false : reversalPreviewQuery.isFetching}
				onConfirmReversal={reverse}
				onReversalReasonChange={(value) =>
					setReversalDraft((current) =>
						current ? { ...current, reason: value, key: newReversalIdempotencyKey() } : current,
					)
				}
				onStartReversal={(event) =>
					setReversalDraft({
						target: event,
						revision: ledgerQuery.data.ledger_revision.ledger_hash,
						reason: "",
						key: newReversalIdempotencyKey(),
					})
				}
				onCancelReversal={() => setReversalDraft(undefined)}
				onStartCorrection={(event) => {
					setReversalDraft(undefined);
					setCorrectionTarget({ target: event, revision: ledgerQuery.data.ledger_revision.ledger_hash });
				}}
			/>
		</div>
	);

	return (
		<>
			<WorkspaceSplitLayout
				className="min-h-0 flex-1"
				rightWidth="348px"
				left={ledgerFailure ?? leftPane}
				right={
					!isConsolidated ? (
						<div className="flex flex-col gap-3 bg-(--surface-canvas) p-4">
							<ManualAccountEventComposer
								key={`${account.account_id}:${activeCorrectionTarget?.event_id ?? "new-event"}:${effectiveAsOf}`}
								accountId={account.account_id}
								asOf={effectiveAsOf}
								busy={busy}
								isHistoricalReadOnly={clockMode === "historical"}
								positions={ledgerQuery.isError ? [] : snapshot.positions}
								instrumentOptions={instrumentOptions}
								isSearchingInstruments={isSearchingInstruments}
								onRetryInstrumentSearch={onRetryInstrumentSearch}
								onInstrumentSearchChange={onInstrumentSearchChange}
								correctionTarget={activeCorrectionTarget}
								incomingPlanDraft={incomingPlanDraft}
								onConsumeIncomingDraft={onConsumeIncomingDraft}
								onSubmit={submitEvent}
								onCancelCorrection={() => setCorrectionTarget(undefined)}
							/>
							{!readOnly && !ledgerQuery.isError && (
								<div className="flex items-center gap-2 border-t border-(--border-subtle) pt-3">
									<Button
										type="button"
										size="xs"
										variant="outline"
										className="flex-1"
										onClick={() => setReconcileDrawerOpen(true)}
									>
										券商快照对账
									</Button>
									<Button
										type="button"
										size="xs"
										variant="outline"
										className="flex-1"
										onClick={() => setImportDrawerOpen(true)}
									>
										导入券商交割单
									</Button>
								</div>
							)}
						</div>
					) : undefined
				}
			/>

			{!readOnly && !ledgerQuery.isError && (
				<>
					<Sheet open={importDrawerOpen} onOpenChange={setImportDrawerOpen}>
						<SheetContent className="w-full max-w-2xl overflow-y-auto p-5">
							<SheetHeader>
								<SheetTitle>券商交割单导入</SheetTitle>
								<SheetDescription>支持五大券商与 Ditto 交割单文件预检、去重指纹校验与幂等入账。</SheetDescription>
							</SheetHeader>
							<div className="mt-4">
								<ManualStatementImportPanel
									key={account.account_id}
									accountId={account.account_id}
									events={events}
									onImported={refresh}
								/>
							</div>
						</SheetContent>
					</Sheet>

					<Sheet open={reconcileDrawerOpen} onOpenChange={setReconcileDrawerOpen}>
						<SheetContent className="w-full max-w-2xl overflow-y-auto p-5">
							<SheetHeader>
								<SheetTitle>券商持仓与资金快照对账</SheetTitle>
								<SheetDescription>对比券商实际资金/持仓快照与本地账本差异，并一键生成幂等调账草稿。</SheetDescription>
							</SheetHeader>
							<div className="mt-4">
								<ManualSnapshotReconcilePanel
									key={`reconcile-${account.account_id}`}
									accountId={account.account_id}
									asOf={effectiveAsOf}
									currentCash={snapshot.cash.total}
									onReconciled={refresh}
								/>
							</div>
						</SheetContent>
					</Sheet>
				</>
			)}
		</>
	);
}
