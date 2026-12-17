import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { ApiError } from "@/api/errors";
import type { LiveQuoteItemResponse } from "@/api/intraday";
import { formatPlanProgressShort, type SignalPlanDetailResponse } from "@/api/signal-plans";
import { DittoTable, type DittoTableColumn, type InstrumentAutocompleteOption } from "@/components/data";
import { LoadingSkeleton } from "@/components/data/skeleton/loading-skeleton";
import { Button } from "@/components/ui/button";
import { IdentityText } from "@/components/ui/identity-text";
import { useQueryClockStore } from "@/features/shell";
import { useLiveQuotes } from "@/hooks/use-live-quotes";
import { useSignalPlansProgress } from "@/hooks/use-signal-plans-progress";
import {
	CONSOLIDATED_MANUAL_ACCOUNT_ID,
	correctManualAccountEvent,
	createManualAccount,
	fetchManualAccountLedger,
	fetchManualAccounts,
	isConsolidatedManualAccountId,
	type ManualAccountEvent,
	type ManualAccountLedger,
	type ManualEventBody,
	previewManualReversal,
	type ReversalPreviewResponse,
	recordManualAccountEvent,
	renameManualAccount,
	reverseManualAccountEvent,
} from "../api/manual-accounts";
import { tradingKeys } from "../api/query-keys";
import { fetchPortfolioRiskOverview, riskV2Keys } from "../api/risk-v2";
import type { IncomingManualPlanDraft } from "../lib/manual-drafts.store";
import { AccountIdentityStrip } from "./account-identity-strip";
import { ManualAccountEventComposer } from "./manual-account-event-composer";
import { ManualCashFlowPanel } from "./manual-cash-flow-panel";
import { ManualHistoryPanel } from "./manual-history-panel";
import { ManualSnapshotReconcilePanel } from "./manual-snapshot-reconcile-panel";
import { ManualStatementImportPanel } from "./manual-statement-import-panel";

const INPUT_CLASS =
	"rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) px-2 py-1.5 font-data text-sm text-(--color-foreground) disabled:opacity-60";

const EVENT_LABELS: Readonly<Record<string, string>> = {
	opening_cash: "期初现金",
	opening_position: "期初持仓",
	buy: "买入",
	sell: "卖出",
	deposit: "资金存入",
	withdrawal: "资金取出",
	fee: "费用",
	tax: "税费",
	interest: "利息",
	dividend: "分红",
	transfer_in: "证券转入",
	transfer_out: "证券转出",
	split: "拆分",
	merge: "合并",
	other_corporate_action: "其他公司行动",
	reversal: "冲正",
	correction: "更正",
};

function formatMoney(value: string): string {
	const parsed = Number(value);
	if (!Number.isFinite(parsed)) return value;
	return new Intl.NumberFormat("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(parsed);
}

/** 持仓股数：整数千分位；分数股保留原有小数（禁止科学计数法直显，票 770 视觉门）。 */
function formatQuantity(value: string): string {
	const parsed = Number(value);
	if (!Number.isFinite(parsed)) return value;
	return new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 6 }).format(parsed);
}

/** 带符号差值（呈现两次服务端读数之差，非前端重算金融规则，票 773）。 */
function formatSignedDelta(value: number): string {
	const formatted = new Intl.NumberFormat("zh-CN", {
		minimumFractionDigits: 2,
		maximumFractionDigits: 2,
	}).format(Math.abs(value));
	return `${value < 0 ? "-" : "+"}${formatted}`;
}

/** 冲正幂等键：绑定冲正草稿（对话框+原因），与录入/更正草稿同一生命周期规则（票 773）。 */
function newReversalIdempotencyKey(): string {
	return `manual-reversal:${crypto.randomUUID()}`;
}

/** 资金构成分解的金额桶（与 ManualCashFlowPanel 行标签同源，票 773）。 */
type MoneyBucketKey =
	| "opening_cash"
	| "external_inflows"
	| "external_outflows"
	| "fees"
	| "taxes"
	| "interest"
	| "dividends"
	| "trade_net_cash";

type CountBucketKey = "security_transfer_count" | "corporate_action_count";

const MONEY_BUCKETS: readonly { readonly key: MoneyBucketKey; readonly label: string }[] = [
	{ key: "opening_cash", label: "期初现金" },
	{ key: "external_inflows", label: "外部资金流入（存入）" },
	{ key: "external_outflows", label: "外部资金流出（取出）" },
	{ key: "fees", label: "独立费用事件" },
	{ key: "taxes", label: "独立税费事件" },
	{ key: "interest", label: "利息" },
	{ key: "dividends", label: "分红" },
	{ key: "trade_net_cash", label: "交易净现金流（买入-卖出）" },
];

const COUNT_BUCKETS: readonly { readonly key: CountBucketKey; readonly label: string }[] = [
	{ key: "security_transfer_count", label: "证券过户" },
	{ key: "corporate_action_count", label: "公司行动" },
];

interface BucketChange {
	readonly label: string;
	readonly before: string;
	readonly after: string;
	readonly delta: number;
}

interface CountChange {
	readonly label: string;
	readonly before: number;
	readonly after: number;
}

/**
 * 更正/冲正后的账本变化说明（票 773）：全部字段来自提交前与刷新后两次服务端
 * 账本读数的逐字段对比，前端只呈现差值，不重算任何金融规则。
 */
interface LedgerChangeExplanation {
	readonly action: "correction" | "reversal";
	readonly targetEventId: string;
	readonly eventCountBefore: number;
	readonly eventCountAfter: number;
	readonly ledgerHashChanged: boolean;
	readonly bucketChanges: readonly BucketChange[];
	readonly countChanges: readonly CountChange[];
	readonly cashBefore: string;
	readonly cashAfter: string;
}

function buildLedgerChangeExplanation(
	action: "correction" | "reversal",
	targetEventId: string,
	before: ManualAccountLedger,
	after: ManualAccountLedger,
): LedgerChangeExplanation {
	const bucketChanges = MONEY_BUCKETS.flatMap(({ key, label }) => {
		const beforeValue = Number(before.cash_flow[key]);
		const afterValue = Number(after.cash_flow[key]);
		if (!Number.isFinite(beforeValue) || !Number.isFinite(afterValue)) return [];
		if (beforeValue === afterValue) return [];
		return [
			{
				label,
				before: before.cash_flow[key],
				after: after.cash_flow[key],
				delta: afterValue - beforeValue,
			},
		];
	});
	const countChanges = COUNT_BUCKETS.flatMap(({ key, label }) => {
		if (before.cash_flow[key] === after.cash_flow[key]) return [];
		return [{ label, before: before.cash_flow[key], after: after.cash_flow[key] }];
	});
	return {
		action,
		targetEventId,
		eventCountBefore: before.ledger_revision.event_count,
		eventCountAfter: after.ledger_revision.event_count,
		ledgerHashChanged: before.ledger_revision.ledger_hash !== after.ledger_revision.ledger_hash,
		bucketChanges,
		countChanges,
		cashBefore: before.snapshot.cash.available,
		cashAfter: after.snapshot.cash.available,
	};
}

/** 冲正草稿：目标 + 原因 + 幂等键一体；改原因即新草稿换新键（票 773，沿票 770 草稿绑定键）。 */
interface ReversalDraft {
	readonly target: ManualAccountEvent;
	readonly reason: string;
	readonly key: string;
}

/** 解释条与其所属账户绑定：切换账户后旧账户的解释不再生效（票 773）。 */
interface ExplanationState {
	readonly accountId: string;
	readonly value: LedgerChangeExplanation;
}

function LedgerChangeExplanationStrip({ explanation }: { readonly explanation: LedgerChangeExplanation }) {
	const actionLabel = explanation.action === "correction" ? "更正" : "冲正";
	return (
		<section
			aria-label={`本次${actionLabel}影响`}
			className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) px-3 py-2 text-xs text-(--color-foreground-secondary)"
		>
			<p className="font-medium text-(--color-foreground)">本次{actionLabel}影响（服务端两次账本读数对比）</p>
			<p className="mt-1">
				已{actionLabel}事件 <span className="font-data">{explanation.targetEventId}</span>
				；原事件保留可审计，账本按重放结果重建。
			</p>
			<p className="mt-1 font-data tabular-nums">
				账本事件 {explanation.eventCountBefore} → {explanation.eventCountAfter}
				{explanation.ledgerHashChanged ? "；账本哈希已更新" : ""}
			</p>
			{explanation.bucketChanges.map((change) => (
				<p key={change.label} className="mt-1 font-data tabular-nums">
					{change.label} {formatMoney(change.before)} → {formatMoney(change.after)}（{formatSignedDelta(change.delta)}）
				</p>
			))}
			{explanation.countChanges.map((change) => (
				<p key={change.label} className="mt-1 font-data tabular-nums">
					{change.label} {change.before} → {change.after} 笔
				</p>
			))}
			<p className="mt-1 font-data tabular-nums">
				账面现金 {formatMoney(explanation.cashBefore)} → {formatMoney(explanation.cashAfter)}
			</p>
			<p className="mt-1 text-xs text-(--color-foreground-tertiary)">
				余额、成本与收益以重建后的快照与资金构成分解为准；本条只对比两次服务端读数，不在前端重算金融规则。
			</p>
		</section>
	);
}

function errorMessage(error: unknown): string {
	if (error instanceof ApiError) return error.detail ?? error.message;
	return error instanceof Error ? error.message : "账户操作失败";
}

function localIsoDate(): string {
	const now = new Date();
	const local = new Date(now.getTime() - now.getTimezoneOffset() * 60_000);
	return local.toISOString().slice(0, 10);
}

/** 系统身份与业务名称分离：正常路径由系统生成，用户不手填内部 ID（票 769）。 */
function nextManualAccountId(): string {
	return `manual-${crypto.randomUUID()}`;
}

function ManualAccountSelector({
	onAccountSelected,
}: {
	readonly onAccountSelected?: ((accountId: string) => void) | undefined;
}) {
	const accountsQuery = useQuery({
		queryKey: tradingKeys.manualAccounts(),
		queryFn: () => fetchManualAccounts(),
	});
	const realAccounts = useMemo(
		() => (accountsQuery.data ?? []).filter((account) => !isConsolidatedManualAccountId(account.account_id)),
		[accountsQuery.data],
	);
	return (
		<section
			aria-label="选择 MANUAL 账户"
			className="rounded-(--radius-lg) border border-(--color-border-subtle) bg-(--color-surface-panel-base) p-5"
		>
			<h1 className="text-sm font-semibold text-(--color-foreground)">选择我的 MANUAL 账户</h1>
			<p className="mt-1 text-xs text-(--color-foreground-tertiary)">
				离开或刷新后从这里找回已有账户；账户事实始终从服务端账本重建。
			</p>
			{accountsQuery.isLoading && (
				<div className="mt-4">
					<LoadingSkeleton variant="table" rows={3} />
				</div>
			)}
			{accountsQuery.isError && (
				<div
					role="alert"
					className="mt-4 flex items-center justify-between rounded-(--radius-sm) border border-(--color-risk-critical-fg) px-3 py-2 text-xs"
				>
					<span>MANUAL 账户列表加载失败：{errorMessage(accountsQuery.error)}</span>
					<Button type="button" variant="outline" size="sm" onClick={() => void accountsQuery.refetch()}>
						重试
					</Button>
				</div>
			)}
			{accountsQuery.data && realAccounts.length === 0 && (
				<p className="mt-4 rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) px-3 py-4 text-xs text-(--color-foreground-secondary)">
					还没有 MANUAL 账户；可在下方创建第一个。
				</p>
			)}
			{accountsQuery.data && realAccounts.length > 0 && (
				<ul className="mt-4 divide-y divide-(--color-border-subtle)">
					<li className="flex items-center justify-between gap-3 rounded-(--radius-sm) bg-(--color-surface-strip) px-3 py-2.5">
						<div className="min-w-0">
							<div className="flex flex-wrap items-center gap-2">
								<p className="truncate text-sm font-semibold text-(--color-foreground)">全部实盘合并 (ALL_MANUAL)</p>
								<span className="rounded-(--radius-sm) border border-(--chart-combo-manual)/50 px-1.5 py-0.5 text-xs font-medium text-(--chart-combo-manual)">
									只读聚合 · {realAccounts.length} 个实盘账户
								</span>
							</div>
							<p className="mt-0.5 truncate text-xs text-(--color-foreground-tertiary)">
								汇总全部活跃 Manual 账户总净资产、现金占比、合并持仓与申万行业集中度（禁止写操作）
							</p>
						</div>
						<Button
							type="button"
							variant="secondary"
							size="sm"
							data-testid="open-all-manual-consolidated"
							aria-label="打开全部实盘合并 (ALL_MANUAL)"
							onClick={() => onAccountSelected?.(CONSOLIDATED_MANUAL_ACCOUNT_ID)}
						>
							查看合并总览
						</Button>
					</li>
					{realAccounts.map((account) => (
						<li key={account.account_id} className="flex items-center justify-between gap-3 py-2.5">
							<div className="min-w-0">
								<p className="truncate text-sm font-medium text-(--color-foreground)">{account.account_name}</p>
								<p className="mt-0.5 truncate font-data text-xs text-(--color-foreground-tertiary)">
									{account.account_id} · 开户 {account.opened_at.slice(0, 10)} · {account.currency}
								</p>
							</div>
							<Button
								type="button"
								variant="outline"
								size="sm"
								aria-label={`打开 ${account.account_name}`}
								onClick={() => onAccountSelected?.(account.account_id)}
							>
								打开
							</Button>
						</li>
					))}
				</ul>
			)}
		</section>
	);
}

function CreateAccountForm({
	asOf,
	onAccountSelected,
}: {
	readonly asOf: string;
	readonly onAccountSelected?: ((accountId: string) => void) | undefined;
}) {
	const queryClient = useQueryClient();
	// 身份在表单挂载时生成一次；中途失败重试复用同一身份与幂等键，
	// 服务端精确重放，不会重复建账（票 769）。
	const [accountId] = useState(nextManualAccountId);
	const [name, setName] = useState("");
	const [openedAt, setOpenedAt] = useState(asOf);
	const [openingCash, setOpeningCash] = useState("");
	const [status, setStatus] = useState<string | null>(null);
	const [busy, setBusy] = useState(false);
	// 身份定义（名称/开户日期）一旦在服务端落账即不可变：中途失败后
	// 锁定这两个字段，防止改后重试撞不可变身份 409 而卡死（票 769 正确性轴）。
	const [identityCommitted, setIdentityCommitted] = useState(false);

	async function create(): Promise<void> {
		if (!name.trim() || !openedAt) return;
		const cashText = openingCash.trim();
		const cash = cashText === "" ? 0 : Number(cashText);
		if (cashText !== "" && (!Number.isFinite(cash) || cash < 0)) {
			setStatus("期初现金需为非负数字");
			return;
		}
		setBusy(true);
		setStatus(null);
		try {
			await createManualAccount({
				account_id: accountId,
				currency: "CNY",
				name: name.trim(),
				opened_at: `${openedAt}T00:00:00+08:00`,
			});
			setIdentityCommitted(true);
			if (cash > 0) {
				await recordManualAccountEvent(accountId, {
					actor: "local-user",
					attachment_refs: [],
					event_type: "opening_cash",
					external_reference: null,
					fees: "0",
					gross_amount: cashText,
					idempotency_key: `${accountId}:opening-cash:v1`,
					instrument_id: null,
					net_cash: null,
					note: "账户创建时录入的期初现金",
					price: "0",
					quantity: "0",
					settlement_date: openedAt,
					tax: "0",
					trade_date: openedAt,
				});
			}
			// 切换账户回选择器时立即能看到新账户（60s staleTime 内旧列表不含它）。
			void queryClient.invalidateQueries({ queryKey: tradingKeys.manualAccounts() });
			setStatus(cash > 0 ? "账户已创建，期初现金已写入不可变账本" : "账户已创建");
			onAccountSelected?.(accountId);
		} catch (error) {
			setStatus(errorMessage(error));
		} finally {
			setBusy(false);
		}
	}

	return (
		<section className="rounded-(--radius-lg) border border-(--color-border-subtle) bg-(--color-surface-panel-base) p-5">
			<p className="text-xs font-semibold tracking-[0.16em] text-(--color-status-healthy-fg)">MANUAL ACCOUNT</p>
			<h2 className="mt-2 text-xl font-semibold text-(--color-foreground)">创建我的实际账户记录</h2>
			<p className="mt-2 max-w-2xl text-sm leading-6 text-(--color-foreground-secondary)">
				这里只保存你确认的实际账户事实。Ditto 不连接券商，不会把 Manual 记录当成 Paper 成交，也不会替你下单。
			</p>
			<div className="mt-5 grid gap-3 sm:grid-cols-2">
				<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
					账户名称
					<input
						aria-label="账户名称"
						className={INPUT_CLASS}
						value={name}
						disabled={identityCommitted}
						onChange={(event) => setName(event.currentTarget.value)}
					/>
				</label>
				<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
					开户日期{identityCommitted ? "（身份已落账，不可再改）" : ""}
					<input
						aria-label="开户日期"
						type="date"
						className={INPUT_CLASS}
						value={openedAt}
						disabled={identityCommitted}
						onChange={(event) => setOpenedAt(event.currentTarget.value)}
					/>
				</label>
				<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
					期初现金
					<input
						aria-label="期初现金"
						inputMode="decimal"
						className={INPUT_CLASS}
						value={openingCash}
						onChange={(event) => setOpeningCash(event.currentTarget.value)}
					/>
				</label>
				<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
					系统身份（自动生成，无需填写）
					<input
						aria-label="系统身份（自动生成，无需填写）"
						readOnly
						title={accountId}
						className={`${INPUT_CLASS} text-ellipsis text-(--color-foreground-tertiary)`}
						value={accountId}
					/>
				</label>
			</div>
			<div className="mt-5 flex items-center gap-3">
				<Button type="button" disabled={busy || !name.trim() || !openedAt} onClick={() => void create()}>
					{busy ? "创建并入账中…" : "创建 MANUAL 账户并入账"}
				</Button>
				{status && (
					<span role="status" className="text-xs text-(--color-foreground-secondary)">
						{status}
					</span>
				)}
			</div>
			<p className="mt-3 text-xs text-(--color-foreground-tertiary)">
				期初现金即刻写入不可变账本；期初持仓进入账户后以“期初持仓”事件逐只录入。创建或期初写入中途失败时，
				重试会复用同一系统身份与幂等键精确重放，不会重复建账。
			</p>
		</section>
	);
}

function WorkspaceEntry({
	asOf,
	onAccountSelected,
}: {
	readonly asOf: string;
	readonly onAccountSelected?: ((accountId: string) => void) | undefined;
}) {
	return (
		<div className="min-h-full bg-(--color-surface-canvas)">
			<AccountIdentityStrip kind="manual" />
			<div className="mx-auto grid max-w-5xl gap-6 p-6 lg:grid-cols-[1fr_22rem]">
				<div className="grid content-start gap-6">
					<ManualAccountSelector onAccountSelected={onAccountSelected} />
					<CreateAccountForm asOf={asOf} onAccountSelected={onAccountSelected} />
				</div>
				<aside className="rounded-(--radius-lg) border border-(--color-border-subtle) bg-(--color-surface-strip) p-5">
					<h2 className="text-sm font-semibold text-(--color-foreground)">边界确认</h2>
					<ul className="mt-3 space-y-3 text-xs leading-5 text-(--color-foreground-secondary)">
						<li>账户类型创建后不可转换。</li>
						<li>期初持仓可在创建后以“期初持仓”事件逐只录入。</li>
						<li>已提交事件不可覆盖，只能追加更正或冲正。</li>
						<li>备注和附件引用默认不出站到云模型。</li>
					</ul>
				</aside>
			</div>
		</div>
	);
}

function SnapshotSummary({
	snapshot,
	showCashRatio = false,
	testId,
}: {
	readonly snapshot: ManualAccountLedger["snapshot"];
	readonly showCashRatio?: boolean | undefined;
	readonly testId?: string | undefined;
}) {
	const totalVal = Number(snapshot.total_value);
	const cashVal = Number(snapshot.cash.available);
	const cashRatioText =
		Number.isFinite(totalVal) && totalVal > 0 && Number.isFinite(cashVal)
			? `${((cashVal / totalVal) * 100).toFixed(1)}%`
			: "—";
	const metrics = showCashRatio
		? ([
				["合并总权益", formatMoney(snapshot.total_value)],
				["合并可用现金", formatMoney(snapshot.cash.available)],
				["现金占比", cashRatioText],
				["已实现 PnL", formatMoney(snapshot.realized_pnl)],
				["未实现 PnL", formatMoney(snapshot.unrealized_pnl)],
				["累计费用", formatMoney(snapshot.total_fees)],
			] as const)
		: ([
				["总资产", formatMoney(snapshot.total_value)],
				["可用现金", formatMoney(snapshot.cash.available)],
				["已实现 PnL", formatMoney(snapshot.realized_pnl)],
				["未实现 PnL", formatMoney(snapshot.unrealized_pnl)],
				["累计费用", formatMoney(snapshot.total_fees)],
			] as const);
	return (
		<section
			aria-label="账户快照"
			data-testid={testId}
			className={
				showCashRatio ? "grid gap-2 sm:grid-cols-2 xl:grid-cols-6" : "grid gap-2 sm:grid-cols-2 xl:grid-cols-5"
			}
		>
			{metrics.map(([label, value]) => (
				<div
					key={label}
					className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-panel-base) px-3 py-2.5"
				>
					<p className="text-xs text-(--color-foreground-tertiary)">{label}</p>
					<p className="mt-1 text-right font-data text-base font-semibold tabular-nums text-(--color-foreground)">
						{value}
					</p>
				</div>
			))}
		</section>
	);
}

function PositionsTable({
	snapshot,
	liveQuotes,
	liveQuotesActive,
	liveQuotesFetching,
	planByInstrumentId,
}: {
	readonly snapshot: ManualAccountLedger["snapshot"];
	readonly liveQuotes: ReadonlyMap<number, LiveQuoteItemResponse>;
	readonly liveQuotesActive: boolean;
	readonly liveQuotesFetching: boolean;
	readonly planByInstrumentId: ReadonlyMap<number, SignalPlanDetailResponse>;
}) {
	return (
		<section className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-panel-base)">
			<header className="flex flex-wrap items-center justify-between gap-2 border-b border-(--color-border-subtle) px-4 py-3">
				<div className="flex items-center gap-2">
					<h2 className="text-sm font-semibold text-(--color-foreground)">持仓</h2>
					{liveQuotesActive && (
						<span
							data-testid="accounts-live-reference-badge"
							className="rounded-(--radius-2) bg-(--brand-accent-subtle) px-1.5 py-0.5 text-xs font-medium text-(--brand-accent-stamp-fg)"
						>
							盘中实时参考{liveQuotesFetching ? " · 刷新中" : ""}
						</span>
					)}
				</div>
				<span className="font-data text-xs text-(--color-foreground-tertiary)">{snapshot.positions.length} 只</span>
			</header>
			<DittoTable
				tableId="manual-account-positions"
				caption="手工账户持仓"
				tableAriaLabel="手工账户持仓"
				rows={snapshot.positions}
				columns={
					[
						{
							id: "instrument_id",
							header: "Instrument ID",
							sticky: true,
							alwaysVisible: true,
							sortable: true,
							sortKey: "instrument_id",
							render: (p) => {
								const plan = planByInstrumentId.get(p.instrument_id);
								return (
									<div className="flex flex-col gap-0.5">
										<span className="font-data font-semibold">{p.instrument_id}</span>
										{plan && (
											<span
												data-testid={`manual-position-plan-progress-${p.instrument_id}`}
												className="font-data text-xs text-(--brand-accent)"
											>
												{formatPlanProgressShort(plan.progress)}
											</span>
										)}
									</div>
								);
							},
						},
						{
							id: "quantity",
							header: "数量 / 可用",
							numeric: true,
							accessor: (p) => Number(p.quantity),
							render: (p) => `${formatQuantity(p.quantity)} / ${formatQuantity(p.available_quantity)}`,
						},
						{
							id: "cost",
							header: "成本 / 估值",
							numeric: true,
							render: (p) => {
								const live = liveQuotesActive ? liveQuotes.get(p.instrument_id) : undefined;
								return (
									<div className="flex flex-col items-end">
										<span>
											{p.average_cost} / {p.last_price}
										</span>
										{live && (
											<span
												data-testid={`manual-position-live-${p.instrument_id}`}
												className="font-data text-xs text-(--brand-accent)"
											>
												实时 {live.last_price.toFixed(2)}
											</span>
										)}
									</div>
								);
							},
						},
						{
							id: "market_value",
							header: "市值",
							numeric: true,
							sortable: true,
							accessor: (p) => Number(p.market_value),
							render: (p) => formatMoney(p.market_value),
						},
						{
							id: "pnl",
							header: "已实现 / 未实现",
							numeric: true,
							render: (p) => `${formatMoney(p.realized_pnl)} / ${formatMoney(p.unrealized_pnl)}`,
						},
						{
							id: "fees",
							header: "费用",
							numeric: true,
							accessor: (p) => Number(p.total_fees),
							render: (p) => formatMoney(p.total_fees),
						},
					] satisfies readonly DittoTableColumn<(typeof snapshot.positions)[number]>[]
				}
				getRowKey={(p) => String(p.instrument_id)}
				showPresetBar={false}
				emptyMessage="暂无持仓；可录入期初持仓、买入或证券转入。"
			/>
		</section>
	);
}

function LedgerPanel({
	events,
	snapshotEventCount,
	ledgerHash,
	valuationComplete,
	busy,
	readOnly = false,
	reversalTarget,
	reversalReason,
	reversalPreview,
	reversalPreviewLoading,
	onConfirmReversal,
	onReversalReasonChange,
	onStartReversal,
	onCancelReversal,
	onStartCorrection,
}: {
	readonly events: readonly ManualAccountEvent[];
	readonly snapshotEventCount: number;
	readonly ledgerHash: string;
	readonly valuationComplete: boolean;
	readonly busy: boolean;
	readonly readOnly?: boolean | undefined;
	readonly reversalTarget?: ManualAccountEvent | undefined;
	/** 冲正原因提升到工作面：与目标、幂等键构成同一份草稿（票 773）。 */
	readonly reversalReason: string;
	readonly reversalPreview?: ReversalPreviewResponse | null | undefined;
	readonly reversalPreviewLoading?: boolean | undefined;
	readonly onConfirmReversal: () => Promise<void> | void;
	readonly onReversalReasonChange: (value: string) => void;
	readonly onStartReversal: (event: ManualAccountEvent) => void;
	readonly onCancelReversal: () => void;
	readonly onStartCorrection: (event: ManualAccountEvent) => void;
}) {
	const { reversedIds, correctedIds, correctingByTarget } = useMemo(() => {
		const reversed = new Set<string>();
		const corrected = new Set<string>();
		// 更正链（票 local-004）：指向同一原事件的更正事件按实际流水列出，供再冲正守卫展示。
		const corrections = new Map<string, ManualAccountEvent[]>();
		for (const event of events) {
			if (event.reverses_event_id) {
				reversed.add(event.reverses_event_id);
			}
		}
		for (const event of events) {
			// 更正事件自身被冲正即死亡（服务端一等支持直连冲正更正）：其更正效果
			// 惰性、原事件按原始载荷复活（镜像 resolve_control_state 存亡，票 local-004 审查轴）。
			if (event.corrects_event_id && !reversed.has(event.event_id)) {
				corrected.add(event.corrects_event_id);
				const chain = corrections.get(event.corrects_event_id);
				if (chain) chain.push(event);
				else corrections.set(event.corrects_event_id, [event]);
			}
		}
		return { reversedIds: reversed, correctedIds: corrected, correctingByTarget: corrections };
	}, [events]);
	// 再冲正确认条的守卫数据：目标是已更正原事件时，展示将一并废止的更正链（票 local-004）。
	const reversalCorrections = reversalTarget ? (correctingByTarget.get(reversalTarget.event_id) ?? []) : [];
	return (
		<section className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-panel-base)">
			<header className="border-b border-(--color-border-subtle) px-4 py-3">
				<div className="flex items-center justify-between gap-3">
					<h2 className="text-sm font-semibold text-(--color-foreground)">流水与数据完整性</h2>
					<span
						className={`rounded-full px-2 py-0.5 text-xs ${events.length === snapshotEventCount && valuationComplete ? "bg-(--color-status-healthy-bg) text-(--color-status-healthy-fg)" : "bg-(--color-risk-warning-bg) text-(--color-risk-warning-fg)"}`}
					>
						{events.length === snapshotEventCount && valuationComplete ? "重建完整" : "需要核对"}
					</span>
				</div>
				<p className="mt-1 break-all font-data text-xs text-(--color-foreground-tertiary)">
					<IdentityText value={ledgerHash} />
				</p>
				<p className="mt-1 text-xs text-(--color-foreground-tertiary)">
					{readOnly ? "全部实盘合并只读审计流水；更正或冲正须切换至具体单账户" : "不可直接编辑；冲正和更正会追加新事件"}
				</p>
			</header>
			{!readOnly && reversalTarget && (
				<div className="border-b border-(--color-border-subtle) bg-(--color-risk-warning-bg) p-3">
					<p className="text-xs font-medium text-(--color-risk-warning-fg)">冲正 {reversalTarget.event_id}</p>
					{reversalPreviewLoading && (
						<p className="mt-1.5 text-xs text-(--color-foreground-secondary)">正在演算冲正前后现金与持仓影响…</p>
					)}
					{reversalPreview && (
						<div
							data-testid="manual-reversal-preview"
							className="mt-2 rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) p-2 text-xs"
						>
							<p className="font-medium text-(--color-foreground)">
								冲正前后现金对比：¥{formatMoney(String(reversalPreview.before_cash_available))} → ¥
								{formatMoney(String(reversalPreview.after_cash_available))}（
								{formatSignedDelta(Number(reversalPreview.cash_delta))} CNY）
							</p>
							{reversalPreview.position_deltas.length > 0 && (
								<ul className="mt-1 space-y-0.5 font-data text-(--color-foreground-secondary)">
									{reversalPreview.position_deltas.map((delta) => (
										<li key={delta.instrument_id}>
											#{delta.instrument_id}: {formatQuantity(String(delta.before_quantity))} →{" "}
											{formatQuantity(String(delta.after_quantity))}（Δ
											{formatQuantity(String(delta.delta_quantity))}）
										</li>
									))}
								</ul>
							)}
							{!reversalPreview.can_reverse && (
								<p role="alert" className="mt-1 font-medium text-(--risk-critical-fg)">
									不可冲正：{reversalPreview.reason ?? "冲正会导致负现金或持仓越界"}
								</p>
							)}
						</div>
					)}
					{reversalCorrections.length > 0 && (
						<div className="mt-2 text-xs text-(--color-risk-warning-fg)">
							{/* 再冲正守卫（票 local-004）：目标是已更正原事件时，先看清将一并废止的更正链与影响。 */}
							<p>本次影响：冲正将使原事件与其更正一并退出重建，原文保留可审计。</p>
							<p className="mt-1 font-data">
								将一并废止的更正：{reversalCorrections.map((correction) => `更正 ${correction.event_id}`).join("、")}
							</p>
						</div>
					)}
					<textarea
						aria-label="冲正原因"
						className={`${INPUT_CLASS} mt-2 min-h-16 w-full resize-y font-sans`}
						value={reversalReason}
						disabled={busy}
						onChange={(event) => onReversalReasonChange(event.currentTarget.value)}
					/>
					<div className="mt-2 flex justify-end gap-2">
						<Button type="button" variant="outline" size="sm" disabled={busy} onClick={onCancelReversal}>
							取消
						</Button>
						<Button
							type="button"
							size="sm"
							disabled={busy || !reversalReason.trim() || reversalPreview?.can_reverse === false}
							onClick={() => void onConfirmReversal()}
						>
							确认追加冲正
						</Button>
					</div>
					<p className="mt-2 text-xs text-(--color-risk-warning-fg)">
						同一冲正草稿重试复用同一幂等键，服务端精确重放不重复入账；修改原因视为新草稿（票 773）。
					</p>
				</div>
			)}
			<div className="max-h-[520px] overflow-y-auto">
				{events.map((event) => {
					const isBusinessEvent = !["reversal", "correction"].includes(event.event_type);
					const reversed = reversedIds.has(event.event_id);
					const corrected = correctedIds.has(event.event_id);
					// 入口拆分（票 local-004）：未被控制=更正+冲正；已更正未冲正=仅冲正
					//（服务端允许 kill chain 撤销整条更正链，但拒绝二次更正）；已冲正=无入口（死亡事件）。
					const canCorrect = !readOnly && isBusinessEvent && !reversed && !corrected;
					const canReverse = !readOnly && isBusinessEvent && !reversed;
					return (
						<article key={event.event_id} className="border-b border-(--color-border-subtle) px-4 py-3 last:border-b-0">
							<div className="flex items-start justify-between gap-3">
								<div>
									<div className="flex flex-wrap items-center gap-2">
										<span className="text-xs font-semibold text-(--color-foreground)">
											{EVENT_LABELS[event.event_type] ?? event.event_type}
										</span>
										<span className="font-data text-xs text-(--color-foreground-tertiary)">{event.event_id}</span>
									</div>
									<p className="mt-1 text-xs text-(--color-foreground-secondary)">{event.note || "无备注"}</p>
									<p className="mt-1 font-data text-xs text-(--color-foreground-tertiary)">
										{event.trade_date}
										{event.executed_at ? ` ${event.executed_at}` : ""} · 净现金 {formatMoney(event.net_cash)} · 数量{" "}
										{formatQuantity(event.quantity)} · 费用 {formatMoney(event.fees)}
									</p>
									{/* 追溯链可见：控制事件指向原事件，原事件标注生效状态（票 773）。 */}
									{event.corrects_event_id && (
										<p className="mt-1 font-data text-xs text-(--color-foreground-tertiary)">
											更正自 {event.corrects_event_id}
										</p>
									)}
									{event.reverses_event_id && (
										<p className="mt-1 font-data text-xs text-(--color-foreground-tertiary)">
											冲正 {event.reverses_event_id}
										</p>
									)}
									{reversed && (
										<p className="mt-1 text-xs text-(--color-foreground-tertiary)">
											已冲正：不再参与重建，原文保留可审计
										</p>
									)}
									{!reversed && corrected && (
										<p className="mt-1 text-xs text-(--color-foreground-tertiary)">
											已更正：按更正事件重建，原文保留可审计
										</p>
									)}
									{!reversed && corrected && (
										<p className="mt-1 text-xs text-(--color-foreground-tertiary)">
											可再冲正：冲正原事件将一并废止其更正，用于撤销错误更正
										</p>
									)}
									{event.attachment_refs.length > 0 && (
										<p className="mt-1 text-xs text-(--color-foreground-tertiary)">
											附件：{event.attachment_refs.join("、")}
										</p>
									)}
								</div>
								{(canCorrect || canReverse) && (
									<div className="flex shrink-0 gap-1">
										{canCorrect && (
											<Button
												type="button"
												variant="ghost"
												size="sm"
												aria-label={`更正 ${event.event_id}`}
												onClick={() => onStartCorrection(event)}
											>
												更正
											</Button>
										)}
										{canReverse && (
											<Button
												type="button"
												variant="ghost"
												size="sm"
												aria-label={`冲正 ${event.event_id}`}
												onClick={() => onStartReversal(event)}
											>
												冲正
											</Button>
										)}
									</div>
								)}
							</div>
							<p className="mt-2 break-all font-data text-xs text-(--color-foreground-tertiary)">
								<IdentityText value={event.event_hash} />
							</p>
						</article>
					);
				})}
				{events.length === 0 && (
					<p className="p-6 text-center text-xs text-(--color-foreground-tertiary)">尚无账户事件</p>
				)}
			</div>
		</section>
	);
}

export function ManualAccountWorkspace({
	accountId,
	asOf,
	onAccountSelected,
	onSwitchAccount,
	instrumentOptions = [],
	isSearchingInstruments = false,
	onInstrumentSearchChange,
	availableDataVersionIds = [],
	incomingPlanDraft,
	onConsumeIncomingDraft,
}: {
	readonly accountId?: string | undefined;
	readonly asOf?: string | undefined;
	readonly onAccountSelected?: ((accountId: string) => void) | undefined;
	/** 回到账户选择入口；离开后凭选择器找回（票 769）。 */
	readonly onSwitchAccount?: (() => void) | undefined;
	readonly instrumentOptions?: readonly InstrumentAutocompleteOption[] | undefined;
	readonly isSearchingInstruments?: boolean | undefined;
	readonly onInstrumentSearchChange?: ((query: string) => void) | undefined;
	readonly availableDataVersionIds?: readonly string[] | undefined;
	readonly incomingPlanDraft?: IncomingManualPlanDraft | undefined;
	readonly onConsumeIncomingDraft?: (() => void) | undefined;
}) {
	const effectiveAsOf = asOf ?? localIsoDate();
	const isConsolidated = isConsolidatedManualAccountId(accountId);
	const queryClient = useQueryClient();
	const [message, setMessage] = useState<string | null>(null);
	const [renamingAccount, setRenamingAccount] = useState(false);
	const [renameDraft, setRenameDraft] = useState("");
	const [renameBusy, setRenameBusy] = useState(false);
	const [explanation, setExplanation] = useState<ExplanationState>();
	const [correctionTarget, setCorrectionTarget] = useState<ManualAccountEvent>();
	const [reversalDraft, setReversalDraft] = useState<ReversalDraft>();
	// 切换账户后旧账户的解释条/草稿不再成立：按 account_id 失效（票 773）。
	const activeExplanation = explanation?.accountId === accountId ? explanation?.value : undefined;
	const activeCorrectionTarget = correctionTarget?.account_id === accountId ? correctionTarget : undefined;
	const activeReversalDraft = reversalDraft?.target.account_id === accountId ? reversalDraft : undefined;
	const clockMode = useQueryClockStore((state) => state.mode);
	const clockAsOfDate = useQueryClockStore((state) => state.asOfDate);
	const ledgerQuery = useQuery({
		queryKey: tradingKeys.manualLedger(accountId ?? "unselected", effectiveAsOf),
		queryFn: () =>
			fetchManualAccountLedger(accountId ?? "", effectiveAsOf, undefined, { consolidatedManual: isConsolidated }),
		enabled: Boolean(accountId),
	});
	const consolidatedRiskQuery = useQuery({
		queryKey: riskV2Keys.overview(effectiveAsOf, CONSOLIDATED_MANUAL_ACCOUNT_ID, true),
		queryFn: () =>
			fetchPortfolioRiskOverview({
				asOfDate: effectiveAsOf,
				accountId: CONSOLIDATED_MANUAL_ACCOUNT_ID,
				consolidatedManual: true,
			}),
		enabled: isConsolidated,
		retry: false,
	});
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
	const { byInstrumentId: planByInstrumentId } = useSignalPlansProgress({
		accountId: isConsolidated ? undefined : accountId,
		enabled: Boolean(accountId) && !isConsolidated,
	});
	const reversalPreviewQuery = useQuery({
		queryKey: ["manual-reversal-preview", accountId, activeReversalDraft?.target.event_id, effectiveAsOf],
		queryFn: () => previewManualReversal(accountId ?? "", activeReversalDraft?.target.event_id ?? "", effectiveAsOf),
		enabled: !isConsolidated && Boolean(accountId && activeReversalDraft?.target.event_id),
		retry: false,
	});
	const refresh = async () => {
		if (accountId)
			await queryClient.invalidateQueries({ queryKey: tradingKeys.manualLedger(accountId, effectiveAsOf) });
	};
	const recordMutation = useMutation({
		mutationFn: (body: ManualEventBody) => recordManualAccountEvent(accountId ?? "", body),
	});
	const correctionMutation = useMutation({
		mutationFn: ({ targetId, body }: { readonly targetId: string; readonly body: ManualEventBody }) =>
			correctManualAccountEvent(accountId ?? "", { corrects_event_id: targetId, replacement: body }),
	});
	const reversalMutation = useMutation({
		mutationFn: ({
			targetId,
			reason,
			key,
		}: {
			readonly targetId: string;
			readonly reason: string;
			readonly key: string;
		}) =>
			// 幂等键随草稿传入而非每次尝试现铸：同一冲正草稿重试=同键=服务端
			// 精确重放，响应丢失后重试不会重复冲正（票 773）。
			reverseManualAccountEvent(accountId ?? "", {
				actor: "local-user",
				idempotency_key: key,
				note: reason,
				reverses_event_id: targetId,
				settlement_date: effectiveAsOf,
				trade_date: effectiveAsOf,
			}),
	});
	const busy = recordMutation.isPending || correctionMutation.isPending || reversalMutation.isPending;

	if (!accountId) return <WorkspaceEntry asOf={effectiveAsOf} onAccountSelected={onAccountSelected} />;
	if (ledgerQuery.isLoading)
		return (
			<div className="p-6">
				<LoadingSkeleton variant="panel" rows={8} />
			</div>
		);
	if (ledgerQuery.isError || !ledgerQuery.data) {
		return (
			<div className="min-h-full bg-(--color-surface-canvas)">
				<AccountIdentityStrip kind="manual" accountId={accountId} />
				<div
					role="alert"
					className="m-6 flex flex-wrap items-center justify-between gap-3 rounded-(--radius-md) border border-(--color-risk-critical-fg) p-4 text-sm"
				>
					<span>MANUAL 账本加载失败：{errorMessage(ledgerQuery.error)}</span>
					<div className="flex gap-2">
						<Button type="button" variant="outline" onClick={() => void ledgerQuery.refetch()}>
							重试
						</Button>
						{onSwitchAccount && (
							<Button type="button" variant="outline" onClick={onSwitchAccount}>
								返回选择账户
							</Button>
						)}
					</div>
				</div>
			</div>
		);
	}

	const { account, events, snapshot } = ledgerQuery.data;
	/** 更正/冲正成功后，用提交前与刷新后两次服务端读数生成解释条（票 773）。 */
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
		const after = queryClient.getQueryData<ManualAccountLedger>(tradingKeys.manualLedger(accountId, effectiveAsOf));
		setExplanation(
			after ? { accountId, value: buildLedgerChangeExplanation(action, targetEventId, before, after) } : undefined,
		);
	}

	async function submitEvent(body: ManualEventBody): Promise<void> {
		// 提交时刻强制服务端重读作为 before（票 773 correctness）：缓存读数会把
		// 并发写入者的变化误归因到本次更正/冲正；本地重读把窗口缩到毫秒级。
		let before = ledgerQuery.data;
		const correction = activeCorrectionTarget;
		if (correction && accountId) {
			before = await queryClient.fetchQuery({
				queryKey: tradingKeys.manualLedger(accountId, effectiveAsOf),
				queryFn: () => fetchManualAccountLedger(accountId, effectiveAsOf),
				staleTime: 0,
			});
		}
		try {
			if (correction) {
				const receipt = await correctionMutation.mutateAsync({ targetId: correction.event_id, body });
				setCorrectionTarget(undefined);
				setMessage(
					receipt.status === "replayed"
						? "更正事件已重放（未重复入账）；原记录保持不变"
						: "更正事件已追加；原记录保持不变",
				);
				await refresh();
				recordExplanation("correction", correction.event_id, before, receipt.status);
			} else {
				const receipt = await recordMutation.mutateAsync(body);
				setMessage(
					receipt.status === "replayed" ? "事件已重放（未重复入账）；原记录保持不变" : "事件已追加；原记录保持不变",
				);
				await refresh();
				setExplanation(undefined);
			}
		} catch (error) {
			setMessage(errorMessage(error));
			// 失败也可能发生在服务端已落账之后（响应丢失）：重读账本，
			// 让已入账事件立即可见，避免编辑后重试造成不可见双记。
			await refresh();
		}
	}

	async function reverse(): Promise<void> {
		const draft = activeReversalDraft;
		if (!draft) return;
		// 同 submitEvent：提交时刻强制服务端重读作为 before（票 773 correctness）。
		let before = ledgerQuery.data;
		if (accountId) {
			before = await queryClient.fetchQuery({
				queryKey: tradingKeys.manualLedger(accountId, effectiveAsOf),
				queryFn: () => fetchManualAccountLedger(accountId, effectiveAsOf),
				staleTime: 0,
			});
		}
		try {
			const receipt = await reversalMutation.mutateAsync({
				targetId: draft.target.event_id,
				reason: draft.reason.trim(),
				key: draft.key,
			});
			setReversalDraft(undefined);
			setMessage(
				receipt.status === "replayed"
					? "冲正事件已重放（未重复入账）；原记录仍可审计"
					: "冲正事件已追加；原记录仍可审计",
			);
			await refresh();
			recordExplanation("reversal", draft.target.event_id, before, receipt.status);
		} catch (error) {
			setMessage(errorMessage(error));
			await refresh();
		}
	}

	async function handleRenameAccount(): Promise<void> {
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

	return (
		<div className="min-h-full bg-(--color-surface-canvas)">
			<AccountIdentityStrip kind="manual" accountId={account.account_id} accountName={account.name} />
			{(!isConsolidated || onSwitchAccount) && (
				<div className="flex flex-wrap items-center justify-end gap-2 px-4 pt-3">
					{!isConsolidated && (
						<div className="inline-flex items-center gap-1.5">
							{renamingAccount ? (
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
										size="sm"
										data-testid="manual-rename-account-save"
										disabled={!renameDraft.trim() || renameBusy}
										onClick={() => void handleRenameAccount()}
									>
										{renameBusy ? "保存中…" : "保存名称"}
									</Button>
									<Button
										type="button"
										size="sm"
										variant="outline"
										onClick={() => {
											setRenamingAccount(false);
											setRenameDraft(account.name);
										}}
									>
										取消
									</Button>
								</>
							) : (
								<Button
									type="button"
									variant="outline"
									size="sm"
									data-testid="manual-rename-account-btn"
									onClick={() => {
										setRenameDraft(account.name);
										setRenamingAccount(true);
									}}
								>
									重命名账户
								</Button>
							)}
						</div>
					)}
					{!isConsolidated && onAccountSelected && (
						<Button
							type="button"
							variant="secondary"
							size="sm"
							data-testid="switch-to-all-manual-btn"
							onClick={() => onAccountSelected(CONSOLIDATED_MANUAL_ACCOUNT_ID)}
						>
							全部实盘合并 (ALL_MANUAL)
						</Button>
					)}
					{onSwitchAccount && (
						<Button
							type="button"
							variant="outline"
							size="sm"
							aria-label={`切换账户（当前 ${account.name}）`}
							onClick={onSwitchAccount}
						>
							切换账户
						</Button>
					)}
				</div>
			)}
			<div className="grid gap-4 p-4">
				{isConsolidated && (
					<div
						data-testid="manual-consolidated-readonly-banner"
						className="rounded-(--radius-md) border border-(--chart-combo-manual)/50 bg-(--color-surface-strip) px-4 py-3 text-xs"
					>
						<p className="font-semibold text-(--color-foreground)">全部实盘合并 (ALL_MANUAL) · 虚拟只读聚合视图</p>
						<p className="mt-1 text-(--color-foreground-secondary)">
							已汇总全部活跃 Manual
							实盘账户的总净资产、现金占比、合并持仓与申万一级行业集中度；任何录单、出入金、冲正、更正或交割单导入均已强制隐藏，请切换至具体单账户操作。
						</p>
					</div>
				)}
				<SnapshotSummary
					snapshot={snapshot}
					showCashRatio={isConsolidated}
					testId={isConsolidated ? "manual-consolidated-summary" : undefined}
				/>
				{isConsolidated && consolidatedRiskQuery.data && (
					<section
						aria-label="合并申万一级行业集中度"
						data-testid="manual-consolidated-industry-exposure"
						className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-panel-base) p-4 space-y-2.5 text-xs"
					>
						<div className="flex flex-wrap items-baseline justify-between gap-2 border-b border-(--color-border-subtle) pb-2">
							<h2 className="text-sm font-semibold text-(--color-foreground)">合并申万一级行业集中度</h2>
							<span className="font-data tabular-nums text-(--color-foreground-secondary)">
								Top-1 {consolidatedRiskQuery.data.top1_weight_pct.toFixed(1)}% · Top-5{" "}
								{consolidatedRiskQuery.data.top5_weight_pct.toFixed(1)}% · HHI{" "}
								{consolidatedRiskQuery.data.hhi.toFixed(3)}
							</span>
						</div>
						{consolidatedRiskQuery.data.industry_exposures.length === 0 ? (
							<p className="text-(--color-foreground-secondary)">当前合并持仓暂无行业暴露。</p>
						) : (
							<div className="space-y-2">
								{consolidatedRiskQuery.data.industry_exposures.map((item) => {
									const pct = Math.max(0, Math.min(100, item.weight_pct));
									return (
										<div key={item.label} className="space-y-1">
											<div className="flex items-center justify-between gap-2">
												<span className="font-medium text-(--color-foreground)">
													{item.label}（{item.position_count} 只）
												</span>
												<span className="font-data tabular-nums text-(--color-foreground-secondary)">
													{item.weight_pct.toFixed(1)}% · ¥
													{new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 0 }).format(item.market_value)}
												</span>
											</div>
											<svg
												viewBox="0 0 100 6"
												preserveAspectRatio="none"
												className="h-1.5 w-full rounded-xs"
												aria-hidden="true"
											>
												<rect x={0} y={0} width={100} height={6} fill="var(--risk-gauge-track)" />
												<rect x={0} y={0} width={pct} height={6} fill="var(--chart-combo-manual)" />
											</svg>
										</div>
									);
								})}
							</div>
						)}
					</section>
				)}
				<ManualCashFlowPanel
					decomposition={ledgerQuery.data.cash_flow}
					realizedPnl={snapshot.realized_pnl}
					unrealizedPnl={snapshot.unrealized_pnl}
				/>
				{!isConsolidated && message && (
					<div
						role="status"
						className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) px-3 py-2 text-xs text-(--color-foreground-secondary)"
					>
						{message}
					</div>
				)}
				{!isConsolidated && activeExplanation && <LedgerChangeExplanationStrip explanation={activeExplanation} />}
				<ManualHistoryPanel
					accountId={account.account_id}
					asOf={effectiveAsOf}
					ledgerRevision={ledgerQuery.data.ledger_revision}
					defaultDataVersionIds={availableDataVersionIds}
					consolidatedManual={isConsolidated}
				/>
				<div className="grid min-h-0 gap-4 xl:grid-cols-[minmax(0,1.55fr)_minmax(320px,0.75fr)]">
					<div className="grid content-start gap-4">
						{!isConsolidated && (
							<>
								<ManualAccountEventComposer
									key={`${account.account_id}:${activeCorrectionTarget?.event_id ?? "new-event"}`}
									accountId={account.account_id}
									asOf={effectiveAsOf}
									busy={busy}
									positions={snapshot.positions}
									instrumentOptions={instrumentOptions}
									isSearchingInstruments={isSearchingInstruments}
									onInstrumentSearchChange={onInstrumentSearchChange}
									correctionTarget={activeCorrectionTarget}
									incomingPlanDraft={incomingPlanDraft}
									onConsumeIncomingDraft={onConsumeIncomingDraft}
									onSubmit={submitEvent}
									onCancelCorrection={() => setCorrectionTarget(undefined)}
								/>
								{/* 对账单流水导入（Stage A3A：.xlsx/.xls 五大券商 + Ditto 可插拔预览与幂等入账）。 */}
								<ManualStatementImportPanel
									key={account.account_id}
									accountId={account.account_id}
									events={events}
									onImported={refresh}
								/>
								{/* 券商持仓与资金快照差异对账 + 一键调账草稿（Stage A3A / local-199）。 */}
								<ManualSnapshotReconcilePanel
									key={`reconcile-${account.account_id}`}
									accountId={account.account_id}
									asOf={effectiveAsOf}
									currentCash={snapshot.cash.total}
									onReconciled={refresh}
								/>
							</>
						)}
						<PositionsTable
							snapshot={snapshot}
							liveQuotes={liveQuotes.quoteByInstrumentId}
							liveQuotesActive={liveQuotes.isActive}
							liveQuotesFetching={liveQuotes.isLiveFetching}
							planByInstrumentId={planByInstrumentId}
						/>
					</div>
					<LedgerPanel
						events={events}
						snapshotEventCount={snapshot.event_count}
						ledgerHash={snapshot.ledger_hash}
						valuationComplete={snapshot.valuation_complete}
						busy={busy}
						readOnly={isConsolidated}
						reversalTarget={isConsolidated ? undefined : activeReversalDraft?.target}
						reversalReason={activeReversalDraft?.reason ?? ""}
						reversalPreview={isConsolidated ? null : (reversalPreviewQuery.data ?? null)}
						reversalPreviewLoading={isConsolidated ? false : reversalPreviewQuery.isLoading}
						onConfirmReversal={reverse}
						onReversalReasonChange={(value) =>
							// 原因是冲正载荷的一部分：改原因即新草稿换新键，
							// 避免同键不同载荷撞服务端 payload 冲突（票 773，沿票 770）。
							setReversalDraft((current) =>
								current ? { ...current, reason: value, key: newReversalIdempotencyKey() } : current,
							)
						}
						onStartReversal={(event) =>
							// 每次打开冲正对话框=新草稿=新键；同对话框重试复用同键（票 773）。
							setReversalDraft({ target: event, reason: "", key: newReversalIdempotencyKey() })
						}
						onCancelReversal={() => setReversalDraft(undefined)}
						onStartCorrection={(event) => {
							setReversalDraft(undefined);
							setCorrectionTarget(event);
						}}
					/>
				</div>
			</div>
		</div>
	);
}
