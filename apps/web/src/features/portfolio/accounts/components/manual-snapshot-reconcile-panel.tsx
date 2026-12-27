import { useState } from "react";
import { DittoTable, type DittoTableColumn } from "@/components/data";
import { Button } from "@/components/ui/button";
import {
	type AccountSnapshotReconciliationResponse,
	type ManualEventRequest,
	type PositionReconciliationDiffResponse,
	type ReconciliationAdjustmentDraftResponse,
	reconcileManualAccountSnapshot,
	recordManualAccountEvent,
} from "../../api/manual-accounts";

const INPUT_CLASS =
	"rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) px-2 py-1.5 font-data text-xs text-(--color-foreground) disabled:opacity-60 focus-visible:outline-2 focus-visible:outline-(--border-focus)";

const STATUS_BADGE: Readonly<
	Record<PositionReconciliationDiffResponse["status"], { readonly label: string; readonly cls: string }>
> = {
	matched: { label: "一致", cls: "text-(--status-ok-fg)" },
	qty_mismatch: { label: "股数差异", cls: "text-(--status-warn-fg) font-semibold" },
	missing_in_ditto: { label: "Ditto 漏记", cls: "text-(--status-danger-fg) font-semibold" },
	extra_in_ditto: { label: "Ditto 多记", cls: "text-(--status-danger-fg) font-semibold" },
	unresolved_symbol: { label: "未识别代码", cls: "text-(--status-warn-fg)" },
};

function fmtMoney(val: string | number): string {
	const num = Number(val);
	if (!Number.isFinite(num)) return String(val);
	return new Intl.NumberFormat("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(num);
}

/**
 * Broker holdings & cash snapshot reconciliation panel (Stage A3A / local-199).
 * Paste broker holdings table + broker cash -> diff vs Ditto event-sourced ledger
 * -> one-click commit idempotent adjustment / missing-dividend drafts.
 */
export function ManualSnapshotReconcilePanel({
	accountId,
	asOf,
	currentCash,
	onReconciled,
}: {
	readonly accountId: string;
	readonly asOf: string;
	readonly currentCash: string;
	readonly onReconciled: () => Promise<void> | void;
}) {
	const [brokerCash, setBrokerCash] = useState(currentCash);
	const [snapshotText, setSnapshotText] = useState("");
	const [result, setResult] = useState<AccountSnapshotReconciliationResponse | null>(null);
	const [busy, setBusy] = useState(false);
	const [committingDraftId, setCommittingDraftId] = useState<string | null>(null);
	const [committedDraftIds, setCommittedDraftIds] = useState<readonly string[]>([]);
	const [feedback, setFeedback] = useState<string | null>(null);
	const [error, setError] = useState<string | null>(null);

	async function runReconcile(): Promise<void> {
		setBusy(true);
		setResult(null);
		setError(null);
		setFeedback(null);
		try {
			const cashNum = Number(brokerCash);
			if (!brokerCash.trim() || !Number.isFinite(cashNum) || cashNum < 0) {
				setError("请填写有效的券商总现金金额（非负数）。");
				return;
			}
			const report = await reconcileManualAccountSnapshot(accountId, {
				as_of_date: asOf,
				phase: "POST_CLOSE",
				broker_cash: brokerCash.trim() || "0",
				broker_positions: [],
				snapshot_text: snapshotText.trim() || null,
			});
			if (report.account_id !== accountId || report.as_of !== asOf || !report.ledger_hash)
				throw new Error("对账单与当前账本或日期不匹配，请重新核对");
			setResult(report);
			setCommittedDraftIds([]);
		} catch (cause) {
			setError(cause instanceof Error ? cause.message : "快照对账失败");
		} finally {
			setBusy(false);
		}
	}

	async function commitDraft(draft: ReconciliationAdjustmentDraftResponse): Promise<void> {
		if (!result || busy || committingDraftId !== null || committedDraftIds.length > 0) return;
		setCommittingDraftId(draft.draft_id);
		setError(null);
		setFeedback(null);
		try {
			const body: ManualEventRequest = {
				actor: "local-user",
				expected_ledger_hash: result.ledger_hash,
				attachment_refs: [],
				event_type: draft.event_type,
				external_reference: draft.draft_id,
				fees: "0",
				flow_position: draft.flow_position ?? null,
				gross_amount: String(draft.gross_amount),
				idempotency_key: draft.idempotency_key,
				instrument_id: draft.instrument_id ?? null,
				net_cash: null,
				note: draft.note,
				price: String(draft.price),
				quantity: String(draft.quantity),
				settlement_date: draft.settlement_date,
				tax: "0",
				trade_date: draft.trade_date,
			};
			const receipt = await recordManualAccountEvent(accountId, body);
			setCommittedDraftIds((prev) => [...prev, draft.draft_id]);
			setFeedback(`已幂等入账调账事件 · ${receipt.event?.event_id}。如需继续，请重新对账。`);
			await onReconciled();
		} catch (cause) {
			setError(cause instanceof Error ? cause.message : "入账调账草稿失败");
		} finally {
			setCommittingDraftId(null);
		}
	}

	return (
		<section
			aria-label="券商持仓与资金快照差异对账"
			data-testid="manual-snapshot-reconcile-panel"
			className="hairline-band rounded-(--radius-card) border border-(--border-subtle) bg-(--surface-panel-base)"
		>
			<header className="flex flex-wrap items-center justify-between gap-2 border-b border-(--border-subtle) px-4 py-3">
				<div>
					<h2 className="text-sm font-semibold text-(--text-primary)">券商持仓与资金快照差异对账</h2>
					<p className="mt-0.5 text-xs text-(--text-tertiary)">
						粘贴券商当前持仓明细（Tab/CSV，含证券代码与股数）及总现金，与 Ditto 账本比对差异并生成一键调账草稿。
					</p>
				</div>
				<span className="font-data text-xs text-(--text-tertiary)">对账基准日 {asOf}</span>
			</header>

			<div className="grid gap-3 p-4 text-xs">
				<div className="grid gap-3 sm:grid-cols-[220px_minmax(0,1fr)]">
					<label className="flex flex-col gap-1 text-(--text-secondary)">
						券商总现金（CNY）
						<input
							aria-label="券商总现金"
							data-testid="reconcile-broker-cash-input"
							type="text"
							inputMode="decimal"
							value={brokerCash}
							disabled={busy || committingDraftId !== null}
							onChange={(e) => {
								setResult(null);
								setBrokerCash(e.currentTarget.value);
							}}
							className={INPUT_CLASS}
						/>
						<span className="font-data text-(--text-tertiary)">Ditto 账面现金：¥{fmtMoney(currentCash)}</span>
					</label>

					<label className="flex flex-col gap-1 text-(--text-secondary)">
						粘贴券商持仓快照（支持同花顺 / 东财 / 华泰持仓表直接复制，或「代码,股数,成本价」）
						<textarea
							aria-label="券商持仓快照文本"
							data-testid="reconcile-snapshot-textarea"
							rows={3}
							placeholder={"证券代码\t证券名称\t股票余额\t成本价\n600519.SH\t贵州茅台\t200\t1720.00"}
							value={snapshotText}
							disabled={busy || committingDraftId !== null}
							onChange={(e) => {
								setResult(null);
								setSnapshotText(e.currentTarget.value);
							}}
							className={`${INPUT_CLASS} min-h-20 resize-y font-data`}
						/>
					</label>
				</div>

				<div className="flex flex-wrap items-center gap-3">
					<Button
						type="button"
						size="sm"
						data-testid="reconcile-run-btn"
						disabled={busy || committingDraftId !== null}
						onClick={() => void runReconcile()}
					>
						{busy ? "比对中…" : "比对券商快照差异"}
					</Button>
					{feedback && (
						<span role="status" data-testid="reconcile-feedback" className="text-(--status-ok-fg)">
							{feedback}
						</span>
					)}
					{error && (
						<span role="alert" className="text-(--status-danger-fg)">
							{error}
						</span>
					)}
				</div>

				{result && (
					<div data-testid="reconcile-report" className="space-y-3 border-t border-(--border-subtle) pt-3">
						<div className="flex flex-wrap items-center justify-between gap-2 rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-strip) px-3 py-2 font-data tabular-nums">
							<span
								className={
									result.reconciled ? "font-semibold text-(--status-ok-fg)" : "font-semibold text-(--status-warn-fg)"
								}
							>
								{result.reconciled
									? "✓ 持仓与现金完全一致"
									: `发现差异：${result.mismatch_count} 只持仓差异 / 现金差 ${fmtMoney(result.cash_delta)} 元`}
							</span>
							<span className="text-(--text-secondary)">
								Ditto 现金 ¥{fmtMoney(result.ditto_cash_total)} vs 券商 ¥{fmtMoney(result.broker_cash)}（Δ{" "}
								{Number(result.cash_delta) > 0 ? "+" : ""}
								{fmtMoney(result.cash_delta)}）
							</span>
						</div>

						{result.warnings.length > 0 && (
							<ul className="list-inside list-disc text-(--status-warn-fg)">
								{result.warnings.map((w) => (
									<li key={w}>{w}</li>
								))}
							</ul>
						)}

						{result.position_diffs.length > 0 && (
							<DittoTable<PositionReconciliationDiffResponse>
								tableId="manual-snapshot-reconcile-diffs"
								caption="券商持仓与 Ditto 账本逐股对比"
								tableAriaLabel="券商持仓与 Ditto 账本逐股对比"
								rows={result.position_diffs}
								columns={
									[
										{
											id: "symbol",
											header: "标的",
											sticky: true,
											alwaysVisible: true,
											render: (row) => (
												<span className="font-data font-medium text-(--text-primary)">
													{row.symbol} {row.name !== row.symbol ? row.name : ""}
												</span>
											),
										},
										{
											id: "status",
											header: "对账状态",
											alwaysVisible: true,
											render: (row) => {
												const badge = STATUS_BADGE[row.status];
												return <span className={badge.cls}>{badge.label}</span>;
											},
										},
										{
											id: "ditto_qty",
											header: "Ditto 股数",
											numeric: true,
											render: (row) => String(row.ditto_quantity),
										},
										{
											id: "broker_qty",
											header: "券商股数",
											numeric: true,
											render: (row) => String(row.broker_quantity),
										},
										{
											id: "delta_qty",
											header: "股数差 (券商−Ditto)",
											numeric: true,
											render: (row) => {
												const num = Number(row.delta_quantity);
												return (
													<span
														className={num === 0 ? "text-(--text-tertiary)" : "font-semibold text-(--status-warn-fg)"}
													>
														{num > 0 ? `+${row.delta_quantity}` : String(row.delta_quantity)}
													</span>
												);
											},
										},
									] satisfies readonly DittoTableColumn<PositionReconciliationDiffResponse>[]
								}
								getRowKey={(row) => `${row.symbol}-${row.instrument_id ?? "u"}`}
								showPresetBar={false}
							/>
						)}

						{result.adjustment_drafts.length > 0 && (
							<div data-testid="reconcile-adjustment-drafts" className="space-y-2">
								<p className="font-semibold text-(--text-primary)">
									一键调账 / 漏记分红草稿（{result.adjustment_drafts.length} 条，按需确认入账）
								</p>
								<ul className="space-y-1.5">
									{result.adjustment_drafts.map((draft) => {
										const committed = committedDraftIds.includes(draft.draft_id);
										const hasCommittedCashDraft = result.adjustment_drafts.some(
											(item) => item.category === "cash" && committedDraftIds.includes(item.draft_id),
										);
										const supersededByCashDraft = !committed && draft.category === "cash" && hasCommittedCashDraft;
										return (
											<li
												key={draft.draft_id}
												className="flex flex-wrap items-center justify-between gap-2 rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-canvas) px-3 py-2"
											>
												<div className="min-w-0 space-y-0.5">
													<p className="font-medium text-(--text-primary)">
														[{draft.event_type}] {draft.note}
													</p>
													<p className="text-(--text-tertiary)">{draft.reason}</p>
												</div>
												<Button
													type="button"
													size="xs"
													variant={committed || supersededByCashDraft ? "outline" : "default"}
													data-testid={`reconcile-commit-draft-${draft.draft_id}`}
													disabled={busy || committedDraftIds.length > 0 || committingDraftId !== null}
													onClick={() => void commitDraft(draft)}
												>
													{committed
														? "已入账"
														: supersededByCashDraft
															? "已由同组现金草稿覆盖"
															: committingDraftId === draft.draft_id
																? "入账中…"
																: "一键入账调账草稿"}
												</Button>
											</li>
										);
									})}
								</ul>
							</div>
						)}
					</div>
				)}
			</div>
		</section>
	);
}
