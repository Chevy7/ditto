import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";
import { ApiError } from "@/api/errors";
import { LoadingSkeleton } from "@/components/data/skeleton/loading-skeleton";
import { WorkspaceSplitLayout } from "@/components/layout/workspace-split-layout";
import { Button } from "@/components/ui/button";
import { useLiveQuotes } from "@/entities/instrument";
import { useQueryClockStore } from "@/features/shell";
import { describeApiError } from "@/lib/api-error-text";
import {
	fetchPaperAccountHistory,
	operatePaperOrder,
	pausePaperSession,
	reconcilePaperSession,
	recoverPaperSession,
} from "../../api/paper-accounts";
import { tradingKeys } from "../../api/query-keys";
import { paperLedgerQueryOptions, paperSessionQueryOptions } from "../queries/accounts-queries";
import { AccountHistoryPanel } from "./account-history-panel";
import { AccountIdentityStrip } from "./account-identity-strip";
import { PaperOnboarding, type PaperStrategyOption } from "./paper-account-onboarding";
import {
	PaperDriftAttribution,
	PaperExecutionList,
	PaperFillInspector,
	PaperHoldingsSection,
	PaperSessionHealth,
} from "./paper-execution-inspector";
import { type OrderDraftPrefill, PaperOrderComposer, PaperSignalSuggestionPanel } from "./paper-order-composer";
import { type PaperRefusalEvidence, SessionTriagePanel } from "./session-triage-panel";

export type { PaperStrategyOption };

function localIsoDate(): string {
	const now = new Date();
	const local = new Date(now.getTime() - now.getTimezoneOffset() * 60_000);
	return local.toISOString().slice(0, 10);
}

function requestKey(prefix: string): string {
	return `${prefix}:${crypto.randomUUID()}`;
}

function errorMessage(error: unknown): string {
	if (error instanceof ApiError) return error.detail ?? describeApiError(error);
	if (error instanceof TypeError) {
		return "提交请求未收到响应（网络错误）；同一草稿重试会按幂等键重放，不会重复写入。";
	}
	return describeApiError(error);
}

function refusalMessage(error: unknown): string {
	if (error instanceof ApiError) {
		const code = error.errorCode ? `［${error.errorCode}］` : "";
		return `${code}${error.detail ?? error.message}`;
	}
	return errorMessage(error);
}

export function PaperAccountWorkspace({
	accountId,
	sessionId,
	asOf,
	strategyOptions = [],
	onWorkspaceSelected,
}: {
	readonly accountId?: string | undefined;
	readonly sessionId?: string | undefined;
	readonly asOf?: string | undefined;
	readonly strategyOptions?: readonly PaperStrategyOption[] | undefined;
	readonly onWorkspaceSelected?: ((accountId: string, sessionId: string) => void) | undefined;
}) {
	const effectiveAsOf = asOf ?? localIsoDate();
	const queryClient = useQueryClient();
	const clockMode = useQueryClockStore((state) => state.mode);
	const clockAsOfDate = useQueryClockStore((state) => state.asOfDate);
	const [selectedExecutionId, setSelectedExecutionId] = useState<string>();
	const [message, setMessage] = useState<{ kind: "info" | "error"; text: string } | null>(null);
	const [draftPrefill, setDraftPrefill] = useState<OrderDraftPrefill | null>(null);
	// biome-ignore lint/correctness/useExhaustiveDependencies: sessionId is the reset trigger
	useEffect(() => {
		setDraftPrefill(null);
	}, [sessionId]);
	const [refusal, setRefusal] = useState<PaperRefusalEvidence | null>(null);

	const info = (text: string) => setMessage({ kind: "info", text });
	const failure = (error: unknown) => setMessage({ kind: "error", text: errorMessage(error) });
	const failureMessage = (text: string) => setMessage({ kind: "error", text });

	const sessionQuery = useQuery(paperSessionQueryOptions(sessionId ?? ""));
	const ledgerQuery = useQuery(paperLedgerQueryOptions(accountId ?? "", effectiveAsOf));

	const positionInstrumentIds = useMemo(
		() => (ledgerQuery.data?.snapshot.positions ?? []).map((p) => p.instrument_id),
		[ledgerQuery.data?.snapshot.positions],
	);
	const liveQuotes = useLiveQuotes({
		instrumentIds: positionInstrumentIds,
		clockMode,
		asOfDate: clockAsOfDate,
		enabled: Boolean(accountId && sessionId),
	});

	const operateMutation = useMutation({
		mutationFn: (body: Parameters<typeof operatePaperOrder>[1]) => operatePaperOrder(sessionId ?? "", body),
	});
	const pauseMutation = useMutation({
		mutationFn: () =>
			pausePaperSession(sessionId ?? "", {
				idempotency_key: requestKey("paper-pause"),
				reason: "operator pause from Paper workspace",
			}),
	});
	const reconcileMutation = useMutation({
		mutationFn: () => reconcilePaperSession(sessionId ?? "", { idempotency_key: requestKey("paper-eod") }),
	});
	const recoverMutation = useMutation({
		mutationFn: () => recoverPaperSession(sessionId ?? "", { idempotency_key: requestKey("paper-recover") }),
	});
	const busy =
		operateMutation.isPending || pauseMutation.isPending || reconcileMutation.isPending || recoverMutation.isPending;

	if (!accountId || !sessionId) {
		return (
			<PaperOnboarding
				asOf={effectiveAsOf}
				strategyOptions={strategyOptions}
				onWorkspaceSelected={onWorkspaceSelected}
			/>
		);
	}
	const selectedAccountId = accountId;
	const selectedSessionId = sessionId;

	async function refresh(): Promise<void> {
		await Promise.all([
			queryClient.invalidateQueries({ queryKey: tradingKeys.paperSession(selectedSessionId) }),
			queryClient.invalidateQueries({ queryKey: tradingKeys.paperLedger(selectedAccountId, effectiveAsOf) }),
		]);
	}

	async function operate(body: Parameters<typeof operatePaperOrder>[1]): Promise<void> {
		setRefusal(null);
		try {
			const receipt = await operateMutation.mutateAsync(body);
			setSelectedExecutionId(receipt.execution_id);
			info(
				receipt.status === "replayed"
					? `模拟订单已重放（未重复写入）：${receipt.fill ? `${receipt.fill.quantity} @ ${receipt.fill.fill_price}` : (receipt.reason ?? receipt.reality_status)}`
					: receipt.fill
						? `模拟成交已持久化：${receipt.fill.quantity} @ ${receipt.fill.fill_price}`
						: `订单未成交：${receipt.reason ?? receipt.reality_status}`,
			);
			await refresh();
		} catch (error) {
			if (error instanceof ApiError && error.status < 500) {
				failureMessage(`服务端拒绝：${refusalMessage(error)}`);
				setRefusal({
					sessionId: selectedSessionId,
					orderId: body.order_id,
					code: error.errorCode ?? `HTTP ${error.status}`,
					detail: error.detail ?? error.message,
				});
			} else {
				failure(error);
			}
			throw error;
		}
	}

	async function pause(): Promise<void> {
		try {
			await pauseMutation.mutateAsync();
			info("会话已暂停；新订单将 fail closed，恢复账本缺口仍可执行");
			await refresh();
		} catch (error) {
			failure(error);
		}
	}

	async function reconcile(): Promise<void> {
		try {
			const receipt = await reconcileMutation.mutateAsync();
			setMessage(
				receipt.balanced
					? { kind: "info", text: `日终对账通过：${receipt.ledger_fill_count}/${receipt.fill_count} 笔成交已入账` }
					: { kind: "error", text: `日终对账失败：${receipt.ledger_fill_count}/${receipt.fill_count}，需要先恢复` },
			);
			await refresh();
		} catch (error) {
			failure(error);
		}
	}

	async function recover(): Promise<void> {
		try {
			const receipt = await recoverMutation.mutateAsync();
			info(`恢复检查完成：${receipt.recovered_execution_count} 条执行记录已核验`);
			await refresh();
		} catch (error) {
			failure(error);
		}
	}

	if (sessionQuery.isLoading || ledgerQuery.isLoading) {
		return (
			<div className="p-6">
				<LoadingSkeleton variant="panel" rows={9} />
			</div>
		);
	}
	if (sessionQuery.isError || ledgerQuery.isError || !sessionQuery.data || !ledgerQuery.data) {
		return (
			<div className="min-h-full bg-(--surface-panel-base)">
				<AccountIdentityStrip kind="paper" accountId={accountId} />
				<div role="alert" className="m-4 border-l-2 border-(--status-danger-fg) pl-3 py-2 text-xs">
					<p>PAPER 会话加载失败，未使用原型或旧账本替代。</p>
					<p className="mt-1 text-(--text-secondary)">{errorMessage(sessionQuery.error ?? ledgerQuery.error)}</p>
					<Button
						className="mt-2"
						type="button"
						size="xs"
						variant="outline"
						onClick={() => void Promise.all([sessionQuery.refetch(), ledgerQuery.refetch()])}
					>
						重试
					</Button>
				</div>
			</div>
		);
	}

	const session = sessionQuery.data;
	const ledger = ledgerQuery.data;
	const governedEtf = session.session.strategy_id.startsWith("etf-allocation:");
	const strategyHandoff = !governedEtf && session.session.strategy_id.startsWith("strategy:");
	const selectedExecution =
		session.executions.find((item) => item.execution_id === selectedExecutionId) ?? session.executions[0];

	return (
		<WorkspaceSplitLayout
			className="min-h-0 flex-1"
			rightWidth="380px"
			left={
				<div className="flex flex-col gap-4 p-4">
					<div className="flex flex-wrap items-center justify-between gap-2">
						<AccountIdentityStrip
							kind="paper"
							accountId={ledger.account.account_id}
							accountName={ledger.account.name}
						/>
						<div className="flex flex-wrap items-center gap-1.5">
							<span className="sr-only">会话控制</span>
							<Button type="button" size="xs" variant="outline" disabled={busy} onClick={() => void reconcile()}>
								日终对账
							</Button>
							<Button type="button" size="xs" variant="outline" disabled={busy} onClick={() => void recover()}>
								恢复账本缺口
							</Button>
							<Button
								type="button"
								size="xs"
								variant="outline"
								disabled={busy || session.session.status !== "running"}
								onClick={() => void pause()}
							>
								暂停会话
							</Button>
						</div>
					</div>

					<PaperSessionHealth data={session} governedEtf={governedEtf} strategyHandoff={strategyHandoff} />

					{message && (
						<div
							role={message.kind === "error" ? "alert" : "status"}
							className={`border-l-2 pl-3 py-1.5 text-xs ${
								message.kind === "error"
									? "border-(--status-danger-fg) bg-(--status-danger-bg) text-(--status-danger-fg)"
									: "border-(--brand-accent) bg-(--surface-canvas) text-(--text-secondary)"
							}`}
						>
							{message.text}
						</div>
					)}

					<SessionTriagePanel
						executions={session.executions}
						reconciliation={session.latest_reconciliation}
						refusal={refusal !== null && refusal.sessionId === selectedSessionId ? refusal : null}
						sessionStatus={session.session.status}
						governedEtf={governedEtf}
					/>

					<AccountHistoryPanel
						scopeLabel="模拟成交（Paper）"
						scopeNote={`只读重放：模拟账本修订 ${ledger.snapshot.event_count} 条事件；会话 ${selectedSessionId} 已绑定账户，不读取实盘账本${governedEtf ? "" : "；全部为模拟撮合产物，未经行情核验"}`}
						asOf={session.session.trade_date}
						autoResolveContext
						ledgerRevision={{
							event_count: ledger.snapshot.event_count,
							ledger_hash: ledger.snapshot.ledger_hash,
						}}
						queryKeyFor={(identity) => tradingKeys.paperHistory(ledger.account.account_id, selectedSessionId, identity)}
						fetchHistory={(identity) =>
							fetchPaperAccountHistory(ledger.account.account_id, {
								...identity,
								session_id: selectedSessionId,
							})
						}
						comparisonEntry={{
							kind: "paper",
							accountId: ledger.account.account_id,
							sessionId: selectedSessionId,
						}}
						reviewContext={{
							accountKind: "paper",
							accountId: ledger.account.account_id,
							sessionId: selectedSessionId,
						}}
					/>

					<PaperHoldingsSection
						ledger={ledger}
						liveQuotesActive={liveQuotes.isActive}
						liveQuotesFetching={liveQuotes.isLiveFetching}
						quoteByInstrumentId={liveQuotes.quoteByInstrumentId}
					/>

					<PaperDriftAttribution executions={session.executions} />
					<PaperFillInspector execution={selectedExecution} />
				</div>
			}
			right={
				<div className="flex flex-col gap-4 bg-(--surface-canvas) p-4">
					{strategyHandoff ? (
						<PaperSignalSuggestionPanel
							key={selectedSessionId}
							sessionId={selectedSessionId}
							tradeDate={session.session.trade_date}
							busy={busy || session.session.status !== "running"}
							onConfirm={(row) => {
								const price = row.reference_price ?? null;
								setDraftPrefill({
									instrumentId: String(row.instrument_id),
									side: row.direction === "sell" ? "sell" : "buy",
									quantity: String(row.rounded_quantity ?? ""),
									close: price !== null ? String(price) : "",
									prevClose: price !== null ? String(price) : "",
									sourceSnapshotId: `paper-ui:${session.session.trade_date}:${row.instrument_id}`,
									draftKeySeed: `signal:${row.intent_id}`,
								});
							}}
						/>
					) : null}
					<PaperOrderComposer
						key={`composer-${selectedSessionId}`}
						tradeDate={session.session.trade_date}
						busy={busy || session.session.status !== "running"}
						governedEtf={governedEtf}
						prefill={draftPrefill}
						onSubmit={operate}
					/>
					<PaperExecutionList
						executions={session.executions}
						governedEtf={governedEtf}
						selectedId={selectedExecution?.execution_id}
						onSelect={setSelectedExecutionId}
					/>
				</div>
			}
		/>
	);
}
