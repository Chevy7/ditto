import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { ChartCockpit, type CockpitBar } from "@/components/chart";
import { DittoTable, type DittoTableColumn } from "@/components/data";
import { DittoDateInput } from "@/components/ui/ditto-date-input";
import { IdentityText } from "@/components/ui/identity-text";
import { describeApiError } from "@/lib/api-error-text";
import type { ManualAccountHistory, ManualHistoryQueryIdentity, ManualLedgerRevision } from "../../api/manual-accounts";
import { accountHistoryQueryOptions } from "../queries/accounts-queries";
import { AccountComparisonEntry, type ComparisonFocusKind } from "./account-comparison-entry";
import { AccountHistoryRiskPanel } from "./account-history-risk-panel";

const INPUT_CLASS =
	"rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) px-2 py-1.5 font-data text-sm text-(--color-foreground) disabled:opacity-60";

const CLOSED_REASON_LABELS: Readonly<Record<string, string>> = {
	range_end: "区间结束",
	loss_to_zero: "亏损归零",
	full_withdrawal: "全额赎回",
	valuation_gap: "估值断口",
	negative_equity: "负净资产",
};

const QUALITY_LABELS: Readonly<Record<string, string>> = {
	timing_unknown: "资金流时点未知",
	cash_flow_valuation_missing: "盘中流缺估值",
	security_transfer_unsupported: "证券划转未支持",
	negative_equity_unsupported: "负净资产",
	valuation_gap: "估值断口",
	full_withdrawal_segment_end: "全额赎回",
	loss_to_zero_segment_end: "亏损归零",
	single_point_segment: "单点分段",
	price_missing: "缺价",
	stale_price: "停牌沿用",
	target_missing: "缺保存目标",
};

function formatMoney(value: string | null): string {
	if (value === null) return "—";
	const parsed = Number(value);
	if (!Number.isFinite(parsed)) return value;
	return new Intl.NumberFormat("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(parsed);
}

function formatPercent(value: string | null): string {
	if (value === null) return "—";
	const parsed = Number(value);
	if (!Number.isFinite(parsed)) return value;
	return `${(parsed * 100).toFixed(2)}%`;
}

function shiftDate(isoDate: string, days: number): string {
	const parsed = new Date(`${isoDate}T00:00:00Z`);
	if (Number.isNaN(parsed.getTime())) return isoDate;
	parsed.setUTCDate(parsed.getUTCDate() + days);
	return parsed.toISOString().slice(0, 10);
}

function firstSegmentCurve(history: Pick<ManualAccountHistory, "points" | "segments">): readonly CockpitBar[] {
	if (history.segments.length === 0) return [];
	const first = history.segments[0];
	if (first === undefined) return [];
	return history.points
		.filter(
			(point) =>
				point.segment_id === first.segment_id &&
				point.cumulative_return !== null &&
				point.on_date >= first.start_date &&
				point.on_date <= first.end_date,
		)
		.map((point) => ({
			time: Math.floor(Date.parse(`${point.on_date}T00:00:00Z`) / 1000),
			close: Number(point.cumulative_return) * 100,
			volume: null,
		}));
}

function accountSeriesColor(kind?: "manual" | "paper" | "model"): string {
	if (kind === "model") return "var(--chart-combo-model)";
	if (kind === "paper") return "var(--chart-combo-paper)";
	return "var(--chart-combo-manual)";
}

const FALLBACK_IDENTITY: ManualHistoryQueryIdentity = {
	start_date: "",
	end_date: "",
	knowledge_cutoff: "",
	publication_cutoff: "",
	data_version_ids: [],
	ledger_event_count: 0,
	ledger_hash: "",
};

/** 账户期间复盘入口的预填身份（票 778）：账户 + 可选会话 + 本次历史查询。 */
export type AccountReviewEntryContext = {
	readonly accountKind: "manual" | "paper" | "model";
	readonly accountId: string;
	readonly sessionId?: string | undefined;
};

/**
 * Shared read-only historical TWR panel for one exact ledger revision.
 *
 * The scope label distinguishes simulated (Paper) from real (Manual) results;
 * both variants render the same backend numbers without local re-computation.
 */
export function AccountHistoryPanel({
	scopeLabel,
	scopeNote,
	asOf,
	phase,
	ledgerRevision,
	queryKeyFor,
	fetchHistory,
	comparisonEntry,
	reviewContext,
	autoResolveContext = false,
	defaultDataVersionIds = [],
}: {
	readonly scopeLabel: string;
	readonly scopeNote: string;
	readonly asOf: string;
	readonly phase?: "PRE_OPEN" | "POST_CLOSE" | undefined;
	readonly ledgerRevision: ManualLedgerRevision;
	readonly queryKeyFor: (identity: ManualHistoryQueryIdentity) => readonly unknown[];
	readonly fetchHistory: (identity: ManualHistoryQueryIdentity) => Promise<ManualAccountHistory>;
	readonly comparisonEntry?:
		| {
				readonly kind: ComparisonFocusKind;
				readonly accountId?: string | undefined;
				readonly sessionId?: string | undefined;
		  }
		| undefined;
	/** 提供时在历史结果上渲染「复盘本期间」入口，携带账户+期间+result_id 预填。 */
	readonly reviewContext?: AccountReviewEntryContext | undefined;
	/** 允许服务端按账户与日期上下文自动解析规范数据版本与截止时点（Paper 默认开启，免手填版本 ID）。 */
	readonly autoResolveContext?: boolean | undefined;
	/** 从工作流注入的已发布规范数据版本 ID（Manual 账户自动填充，避免手工输入逗号分隔 ID）。 */
	readonly defaultDataVersionIds?: readonly string[] | undefined;
}) {
	const bound = phase === "PRE_OPEN" ? shiftDate(asOf, -1) : asOf;
	const [startDate, setStartDate] = useState(shiftDate(bound, -30));
	const [endDate, setEndDate] = useState(bound);
	// Mirror clock_to_shanghai_cutoff for the read-only label. The server resolves the clock from date and phase.
	const [cutoff, setCutoff] = useState(
		() => `${asOf}T${phase === "PRE_OPEN" ? "09:00:00" : phase === "POST_CLOSE" ? "20:30:00" : "23:59:59"}+08:00`,
	);
	const [versionsText, setVersionsText] = useState("");
	const [identity, setIdentity] = useState<ManualHistoryQueryIdentity | null>(null);

	const manualSnapshots = versionsText
		.split(/[,,，\s]+/)
		.map((value) => value.trim())
		.filter(Boolean);
	const effectiveSnapshots = manualSnapshots.length > 0 ? manualSnapshots : [...defaultDataVersionIds];
	const canSubmit =
		startDate !== "" &&
		endDate !== "" &&
		startDate <= endDate &&
		(!phase || endDate <= bound) &&
		ledgerRevision.event_count > 0 &&
		(autoResolveContext || (cutoff !== "" && effectiveSnapshots.length > 0));

	const historyQuery = useQuery(
		accountHistoryQueryOptions({
			identity,
			fallbackIdentity: FALLBACK_IDENTITY,
			queryKeyFor,
			fetchHistory,
		}),
	);

	return (
		<section
			aria-label="历史收益"
			className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-panel-base)"
		>
			<header className="border-b border-(--color-border-subtle) px-4 py-3">
				<div className="flex flex-wrap items-center gap-2">
					<h2 className="text-sm font-semibold text-(--color-foreground)">历史收益（资金流调整 TWR）</h2>
					<span className="rounded-full bg-(--color-surface-strip) px-2 py-0.5 text-xs text-(--color-foreground-secondary)">
						{scopeLabel}
					</span>
					{comparisonEntry && (
						<span className="ml-auto">
							<AccountComparisonEntry
								kind={comparisonEntry.kind}
								identity={{
									accountId: comparisonEntry.accountId,
									sessionId: comparisonEntry.sessionId,
								}}
							/>
						</span>
					)}
				</div>
				<p className="mt-1 text-xs text-(--color-foreground-tertiary)">{scopeNote}</p>
			</header>
			<div className="space-y-2.5 px-4 py-3">
				<div className="grid gap-2 sm:grid-cols-3">
					<div className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
						<span>开始日期</span>
						<DittoDateInput ariaLabel="历史开始日期" value={startDate} onChange={setStartDate} />
					</div>
					<div className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
						<span>结束日期</span>
						<DittoDateInput ariaLabel="历史结束日期" value={endDate} onChange={setEndDate} />
					</div>
					<div className="flex items-end">
						<button
							type="button"
							className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) px-3 py-1.5 text-xs font-medium text-(--color-foreground) disabled:opacity-50"
							disabled={!canSubmit}
							onClick={() => {
								if (!canSubmit) return;
								setIdentity({
									...(phase ? { phase, as_of_date: asOf } : {}),
									start_date: startDate,
									end_date: endDate,
									knowledge_cutoff: cutoff,
									publication_cutoff: cutoff,
									data_version_ids: effectiveSnapshots,
									ledger_event_count: ledgerRevision.event_count,
									ledger_hash: ledgerRevision.ledger_hash,
								});
							}}
						>
							查询历史
						</button>
					</div>
				</div>
				<details className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) px-3 py-2 text-xs text-(--color-foreground-secondary)">
					<summary className="cursor-pointer select-none font-medium text-(--color-foreground)">
						高级 PIT 快照参数（
						{autoResolveContext || defaultDataVersionIds.length > 0 ? "默认自动解析 · 可选覆盖" : "自定义快照覆盖"}）
					</summary>
					<div className="mt-2 grid gap-2 sm:grid-cols-2">
						<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
							知识/发布截止
							<input
								aria-label="知识截止"
								readOnly={Boolean(phase)}
								className={`${INPUT_CLASS} w-full`}
								value={cutoff}
								onChange={(event) => setCutoff(event.currentTarget.value)}
							/>
						</label>
						<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
							规范数据版本（逗号分隔，留空自动解析）
							<input
								aria-label="规范数据版本"
								className={`${INPUT_CLASS} w-full`}
								placeholder={
									defaultDataVersionIds.length > 0
										? `已自动解析 ${defaultDataVersionIds.length} 项最新快照`
										: "留空由服务端自动解析最新已发布快照"
								}
								value={versionsText}
								onChange={(event) => setVersionsText(event.currentTarget.value)}
							/>
						</label>
					</div>
				</details>
			</div>
			{identity === null && (
				<p className="px-4 pb-4 text-xs text-(--color-foreground-tertiary)">
					{autoResolveContext || defaultDataVersionIds.length > 0
						? "选择开始与结束日期后直接点击「查询历史」（系统自动解析最新规范数据版本与 PIT 截止时点）；外部资金流需要在录入时声明时点，否则该日收益留空。"
						: "填写区间与规范数据版本后查询；外部资金流需要在录入时声明时点，否则该日收益留空。"}
				</p>
			)}
			{historyQuery.isError && (
				<div
					role="alert"
					className="mx-4 mb-4 flex items-center justify-between rounded-(--radius-sm) border border-(--color-risk-critical-fg) px-3 py-2 text-xs"
				>
					<span>历史收益查询失败：{describeApiError(historyQuery.error)}</span>
					<button type="button" className="underline" onClick={() => void historyQuery.refetch()}>
						重试
					</button>
				</div>
			)}
			{historyQuery.data && <AccountHistoryResult history={historyQuery.data} reviewContext={reviewContext} />}
		</section>
	);
}

/**
 * Shared read-only rendering of one historical series: identity line,
 * segment cards, first-segment curve, risk block, and the per-date table.
 * Accepts any view with these fields, so MODEL target replays reuse it
 * unchanged.
 */
export function AccountHistoryResult({
	history,
	reviewContext,
}: {
	readonly history: Pick<
		ManualAccountHistory,
		| "data_version_ids"
		| "data_limitations"
		| "result_id"
		| "start_date"
		| "end_date"
		| "method"
		| "valuation_policy_version"
		| "points"
		| "segments"
		| "risk"
	>;
	/** 提供时在结果区渲染「复盘本期间」入口（票 778）：带账户+期间+result_id 预填。 */
	readonly reviewContext?: AccountReviewEntryContext | undefined;
}) {
	const curve = firstSegmentCurve(history);
	// 事后复盘入口：跳转 /portfolio/review 深度复盘驾驶舱，携带账户+期间+result_id 预填。
	const reviewHref = reviewContext
		? `/portfolio/review?account_kind=${encodeURIComponent(reviewContext.accountKind)}&account_id=${encodeURIComponent(
				reviewContext.accountId,
			)}${
				reviewContext.sessionId ? `&session_id=${encodeURIComponent(reviewContext.sessionId)}` : ""
			}&start_date=${encodeURIComponent(history.start_date)}&end_date=${encodeURIComponent(
				history.end_date,
			)}&evidence=${encodeURIComponent(history.result_id)}`
		: null;
	return (
		<div className="grid gap-4 border-t border-(--color-border-subtle) px-4 py-4">
			<p className="break-all font-data text-xs text-(--color-foreground-tertiary)">
				<IdentityText value={history.result_id} /> · {history.method} · {history.valuation_policy_version}
				<br />
				规范数据版本：
				{history.data_version_ids.map((version, index) => (
					<span key={version}>
						{index > 0 && "、"}
						<IdentityText value={version} />
					</span>
				))}
				{history.data_limitations.length > 0 && <span> · {history.data_limitations.join("；")}</span>}
			</p>
			{reviewHref && (
				<div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs">
					<a
						data-testid={`account-review-entry-${reviewContext?.accountKind}`}
						href={reviewHref}
						className="font-medium text-(--color-accent) underline underline-offset-2 focus-visible:outline-2 focus-visible:outline-offset-2"
					>
						复盘本期间（{history.start_date} ~ {history.end_date}）
					</a>
					<span className="text-(--color-foreground-tertiary)">事后保存判断/偏差/改进，引用本次重放身份为证据。</span>
				</div>
			)}
			<AccountHistoryRiskPanel risk={history.risk} />
			<div className="grid gap-2 md:grid-cols-2 xl:grid-cols-4">
				{history.segments.map((segment) => (
					<div
						key={segment.segment_id}
						className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) px-3 py-2"
					>
						<p className="text-xs text-(--color-foreground-tertiary)">
							分段 {segment.segment_id} · {segment.start_date} ~ {segment.end_date}
						</p>
						<p className="mt-1 font-data text-base font-semibold tabular-nums text-(--color-foreground)">
							{formatPercent(segment.linked_return)}
						</p>
						<p className="mt-1 text-xs text-(--color-foreground-secondary)">
							{CLOSED_REASON_LABELS[segment.closed_reason] ?? segment.closed_reason}
						</p>
					</div>
				))}
				{history.segments.length === 0 && (
					<p className="text-xs text-(--color-foreground-tertiary)">区间内无可估值时点。</p>
				)}
			</div>
			{curve.length >= 2 ? (
				<section aria-label="首段累计收益曲线">
					<p className="mb-1 text-xs text-(--color-foreground-secondary)">首段累计收益（%）</p>
					<ChartCockpit
						chartId={`account-history-${history.result_id}`}
						rangeId={`account-history-${history.result_id}`}
						ariaLabel="首段累计收益曲线"
						series={[
							{
								id: "cumulative_return",
								label: "累计收益 (%)",
								color: accountSeriesColor(reviewContext?.accountKind),
								bars: curve,
								format: (v) => `${v >= 0 ? "+" : ""}${v.toFixed(2)}%`,
							},
						]}
						height={200}
						identity={{
							dataSourceName: `${history.method} · ${history.valuation_policy_version}`,
							asOfIso: history.end_date,
							snapshotId: history.data_version_ids.join(","),
						}}
					/>
				</section>
			) : (
				<p className="text-xs text-(--color-foreground-tertiary)">
					首段缺少可链接收益点（断口、单点或资金流时点未知），仅显示资产。
				</p>
			)}
			<DittoTable
				tableId="portfolio-account-history"
				caption="账户历史每日收益"
				tableAriaLabel="账户历史每日收益"
				rows={history.points}
				columns={
					[
						{
							id: "on_date",
							header: "日期",
							sticky: true,
							alwaysVisible: true,
							sortable: true,
							sortKey: "on_date",
							render: (p) => <span className="font-data">{p.on_date}</span>,
						},
						{
							id: "total_value",
							header: "总资产",
							numeric: true,
							sortable: true,
							accessor: (p) => Number(p.total_value),
							render: (p) => formatMoney(p.total_value),
						},
						{
							id: "cash",
							header: "现金",
							numeric: true,
							accessor: (p) => Number(p.cash),
							render: (p) => formatMoney(p.cash),
						},
						{
							id: "external_flow",
							header: "外部流",
							numeric: true,
							accessor: (p) => Number(p.external_flow),
							render: (p) => formatMoney(p.external_flow),
						},
						{
							id: "period_return",
							header: "当日收益",
							numeric: true,
							render: (p) => formatPercent(p.period_return),
						},
						{
							id: "cumulative_return",
							header: "累计收益",
							numeric: true,
							render: (p) => formatPercent(p.cumulative_return),
						},
						{
							id: "segment_id",
							header: "分段",
							sortKey: "segment_id",
							render: (p) => <span className="font-data">{p.segment_id ?? "—"}</span>,
						},
						{
							id: "price_time",
							header: "价格时间",
							render: (p) => (
								<span className="font-data text-(--color-foreground-secondary)">
									{p.price_time ?? "—"}
									{p.stale ? "（停牌沿用）" : ""}
								</span>
							),
						},
						{
							id: "quality",
							header: "标记",
							render: (p) => (
								<>
									{p.quality.map((mark) => (
										<span
											key={`${mark.code}:${mark.detail}`}
											title={mark.detail}
											className="mr-1 rounded-full bg-(--color-risk-warning-bg) px-2 py-0.5 text-xs text-(--color-risk-warning-fg)"
										>
											{QUALITY_LABELS[mark.code] ?? mark.code}
										</span>
									))}
								</>
							),
						},
					] satisfies readonly DittoTableColumn<(typeof history.points)[number]>[]
				}
				getRowKey={(p) => p.on_date}
				showPresetBar={false}
			/>
		</div>
	);
}
