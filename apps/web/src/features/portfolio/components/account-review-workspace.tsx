import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { IdentityText } from "@/components/ui/identity-text";
import {
	type AccountPeriodReviewSummary,
	fetchAccountReview,
	listAccountReviews,
	recordAccountReview,
} from "../api/account-reviews";

/**
 * 事后复盘工作面（票 778）：针对某账户某已结束期间，结合证据身份保存
 * 判断/偏差/改进，并可重开原期间与证据；从复盘可进入既有研究/策略验证
 * 入口或复用 #743 同一对象与入口创建次日计划，回程返回原复盘。
 *
 * 职责边界：/portfolio/review 是事前信号复核（信号批量复核）；本页只做
 * 事后复盘——期间已结束，结论 append-only 冻结，历史不被当前数据覆盖。
 */

const REVIEWS_KEY = ["account-period-reviews"] as const;
// 列表读取的显式请求量：返回条数达到该值时如实披露可能存在截断。
const REVIEWS_LIMIT = 20;

const ACCOUNT_KINDS = ["manual", "paper", "model"] as const;

const KIND_LABELS: Readonly<Record<string, string>> = {
	manual: "实盘记录（Manual）",
	paper: "模拟成交（Paper）",
	model: "模型目标（Model）",
};

const INPUT_CLASS =
	"rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) px-2 py-1.5 font-data text-sm text-(--color-foreground) disabled:opacity-60";
const TEXTAREA_CLASS = `${INPUT_CLASS} w-full resize-y font-sans`;

export type AccountReviewPrefill = {
	readonly id?: string | undefined;
	readonly accountKind?: string | undefined;
	readonly accountId?: string | undefined;
	readonly sessionId?: string | undefined;
	readonly startDate?: string | undefined;
	readonly endDate?: string | undefined;
	readonly evidence?: string | undefined;
};

function isIsoDate(value: string): boolean {
	return /^\d{4}-\d{2}-\d{2}$/u.test(value);
}

function splitEvidence(text: string): string[] {
	return text
		.split(/[,,，\s]+/)
		.map((value) => value.trim())
		.filter(Boolean);
}

function kindLabel(kind: string): string {
	return KIND_LABELS[kind] ?? kind;
}

/** 复盘的既有后续入口：研究/策略验证（回测比较视图）与次日计划（#743 同一对象）。 */
function ReviewFollowUpLinks({
	reviewId,
	evidenceIds,
}: {
	readonly reviewId: string;
	readonly evidenceIds: readonly string[];
}) {
	const judgmentEvidence = evidenceIds.find((id) => id.startsWith("research-judgment:sha256:"));
	const planHref = judgmentEvidence
		? `/markets/watchlist?fromReview=${encodeURIComponent(reviewId)}&judgment=${encodeURIComponent(judgmentEvidence)}`
		: `/markets/watchlist?fromReview=${encodeURIComponent(reviewId)}`;
	return (
		<div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs">
			<a
				data-testid="review-enter-research"
				href={`/research/backtests?fromReview=${encodeURIComponent(reviewId)}`}
				className="font-medium text-(--color-accent) underline underline-offset-2 focus-visible:outline-2 focus-visible:outline-offset-2"
			>
				进入研究验证（携带本期间与证据）
			</a>
			<a
				data-testid="review-create-plan"
				href={planHref}
				className="font-medium text-(--color-accent) underline underline-offset-2 focus-visible:outline-2 focus-visible:outline-offset-2"
			>
				创建次日计划（保存后返回本复盘）
			</a>
		</div>
	);
}

function EvidenceIdentityList({ evidenceIds }: { readonly evidenceIds: readonly string[] }) {
	return (
		<ul data-testid="review-evidence-list" className="grid gap-1">
			{evidenceIds.map((evidenceId) => (
				<li key={evidenceId} className="break-all font-mono text-xs text-(--color-foreground-secondary)">
					<IdentityText value={evidenceId} />
				</li>
			))}
		</ul>
	);
}

/** 重开一条已保存复盘：只读展示原期间、证据身份与三段文本。 */
function ReopenedReview({ reviewId }: { readonly reviewId: string }) {
	const review = useQuery({
		queryKey: ["account-period-review", reviewId],
		queryFn: () => fetchAccountReview(reviewId),
		retry: false,
	});
	if (review.isLoading) {
		return (
			<section
				aria-label="重开复盘"
				className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-panel-base) p-4 text-sm text-(--color-foreground-tertiary)"
			>
				正在按复盘身份读取原期间与证据…
			</section>
		);
	}
	if (review.isError) {
		return (
			<section
				aria-label="重开复盘"
				role="alert"
				className="m-4 flex flex-wrap items-center justify-between gap-3 rounded-(--radius-md) border border-(--color-risk-critical-fg) p-4 text-sm"
			>
				<span>复盘读取失败：{String(review.error)}</span>
				<button type="button" className="underline" onClick={() => void review.refetch()}>
					重试
				</button>
			</section>
		);
	}
	const data = review.data;
	if (!data) return null;
	return (
		<section
			aria-label="重开复盘"
			data-testid="account-review-reopened"
			className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-panel-base) p-4"
		>
			<header className="flex flex-wrap items-center gap-2 border-b border-(--color-border-subtle) pb-2">
				<h2 className="text-sm font-semibold text-(--color-foreground)">已保存复盘（原期间与证据冻结）</h2>
				<span className="rounded-full bg-(--color-surface-strip) px-2 py-0.5 text-xs text-(--color-foreground-secondary)">
					{kindLabel(data.accountKind)}
				</span>
			</header>
			<p className="mt-2 break-all font-mono text-xs text-(--color-foreground-tertiary)">
				<IdentityText value={data.reviewId} />
			</p>
			<p className="mt-1 text-xs text-(--color-foreground-secondary)">
				账户 <span className="font-mono">{data.accountId}</span>
				{data.sessionId !== null ? (
					<span>
						{" "}
						· 会话 <span className="font-mono">{data.sessionId}</span>
					</span>
				) : null}{" "}
				· 期间 {data.startDate} ~ {data.endDate} · 记录于 {data.createdAt}
			</p>
			<div className="mt-3 grid gap-2">
				<div>
					<p className="text-[11px] text-(--color-foreground-tertiary)">
						引用证据（{data.evidenceIds.length} 条，按身份现读，不复制内容）
					</p>
					<EvidenceIdentityList evidenceIds={data.evidenceIds} />
				</div>
				<dl className="grid gap-2 text-xs leading-5">
					<div>
						<dt className="font-medium text-(--color-foreground)">判断</dt>
						<dd className="mt-0.5 text-(--color-foreground-secondary)">{data.judgment}</dd>
					</div>
					<div>
						<dt className="font-medium text-(--color-foreground)">偏差</dt>
						<dd className="mt-0.5 text-(--color-foreground-secondary)">{data.deviation}</dd>
					</div>
					<div>
						<dt className="font-medium text-(--color-foreground)">改进</dt>
						<dd className="mt-0.5 text-(--color-foreground-secondary)">{data.improvement}</dd>
					</div>
				</dl>
			</div>
			<div className="mt-3 border-t border-(--color-border-subtle) pt-3">
				<ReviewFollowUpLinks reviewId={data.reviewId} evidenceIds={data.evidenceIds} />
			</div>
		</section>
	);
}

function SavedReviewEntry({ summary }: { readonly summary: AccountPeriodReviewSummary }) {
	return (
		<li data-testid="account-review-entry" className="rounded border border-(--color-border-subtle) p-2 text-xs">
			<p className="break-all font-mono text-(--color-foreground-tertiary)">
				<IdentityText value={summary.reviewId} />
			</p>
			<p className="mt-1 text-(--color-foreground-secondary)">{summary.judgment}</p>
			<p className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-(--color-foreground-tertiary)">
				<span>
					{kindLabel(summary.accountKind)} · <span className="font-mono">{summary.accountId}</span>
					{summary.sessionId !== null ? ` · 会话 ${summary.sessionId}` : ""} · {summary.startDate} ~ {summary.endDate}
				</span>
				<span>{summary.evidenceCount} 条证据</span>
				<a
					href={`/portfolio/reviews?id=${encodeURIComponent(summary.reviewId)}`}
					className="font-medium text-(--color-accent) underline underline-offset-2 focus-visible:outline-2 focus-visible:outline-offset-2"
				>
					重开本复盘
				</a>
			</p>
		</li>
	);
}

/** 新建复盘表单：账户期间身份 + 证据身份 + 判断/偏差/改进三段文本。 */
function NewReviewForm({ prefill }: { readonly prefill: AccountReviewPrefill }) {
	const queryClient = useQueryClient();
	const [accountKind, setAccountKind] = useState<string>(
		prefill.accountKind !== undefined && (ACCOUNT_KINDS as readonly string[]).includes(prefill.accountKind)
			? prefill.accountKind
			: "manual",
	);
	const [accountId, setAccountId] = useState(prefill.accountId ?? "");
	const [sessionId, setSessionId] = useState(prefill.sessionId ?? "");
	const [startDate, setStartDate] = useState(prefill.startDate ?? "");
	const [endDate, setEndDate] = useState(prefill.endDate ?? "");
	const [evidenceText, setEvidenceText] = useState(prefill.evidence ?? "");
	const [judgment, setJudgment] = useState("");
	const [deviation, setDeviation] = useState("");
	const [improvement, setImprovement] = useState("");

	const evidenceIds = splitEvidence(evidenceText);
	const save = useMutation({
		mutationFn: () =>
			recordAccountReview({
				accountKind,
				accountId: accountId.trim(),
				startDate,
				endDate,
				judgment: judgment.trim(),
				deviation: deviation.trim(),
				improvement: improvement.trim(),
				evidenceIds,
				// 空 session 视为无会话身份；仅 paper 复盘携带（切换账户类型后
				// 隐藏字段的残留值不提交，避免注定被拒的载荷）。
				...(accountKind === "paper" && sessionId.trim() !== "" ? { sessionId: sessionId.trim() } : {}),
			}),
		onSuccess: () => {
			void queryClient.invalidateQueries({ queryKey: REVIEWS_KEY });
		},
	});
	const canSave =
		accountId.trim().length > 0 &&
		isIsoDate(startDate) &&
		isIsoDate(endDate) &&
		startDate <= endDate &&
		evidenceIds.length > 0 &&
		new Set(evidenceIds).size === evidenceIds.length &&
		judgment.trim().length > 0 &&
		deviation.trim().length > 0 &&
		improvement.trim().length > 0 &&
		!save.isPending;
	return (
		<section
			aria-label="新建复盘"
			className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-panel-base) p-4"
		>
			<h2 className="text-sm font-semibold text-(--color-foreground)">复盘本期间</h2>
			<p className="mt-1 text-xs text-(--color-foreground-tertiary)">
				保存针对该账户该期间的判断、偏差与改进；记录绑定原期间与证据身份，append-only 保存，重开不随当前数据改写。
			</p>
			<div className="mt-3 grid gap-2 sm:grid-cols-2 xl:grid-cols-3">
				<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
					账户类型
					<select
						aria-label="复盘账户类型"
						data-testid="review-account-kind"
						className={INPUT_CLASS}
						value={accountKind}
						onChange={(event) => setAccountKind(event.target.value)}
					>
						{ACCOUNT_KINDS.map((kind) => (
							<option key={kind} value={kind}>
								{kindLabel(kind)}
							</option>
						))}
					</select>
				</label>
				<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
					账户身份
					<input
						aria-label="复盘账户身份"
						data-testid="review-account-id"
						className={INPUT_CLASS}
						value={accountId}
						onChange={(event) => setAccountId(event.target.value)}
						placeholder="manual-/paper- 账户 id 或模型 strategy id"
					/>
				</label>
				{accountKind === "paper" ? (
					<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
						Paper 会话（可选）
						<input
							aria-label="复盘 Paper 会话"
							className={INPUT_CLASS}
							value={sessionId}
							onChange={(event) => setSessionId(event.target.value)}
							placeholder="仅 Paper 复盘可携带会话身份"
						/>
					</label>
				) : null}
				<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
					期间开始日期
					<input
						aria-label="复盘期间开始日期"
						type="date"
						data-testid="review-start-date"
						className={INPUT_CLASS}
						value={startDate}
						onChange={(event) => setStartDate(event.target.value)}
					/>
				</label>
				<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
					期间结束日期
					<input
						aria-label="复盘期间结束日期"
						type="date"
						data-testid="review-end-date"
						className={INPUT_CLASS}
						value={endDate}
						onChange={(event) => setEndDate(event.target.value)}
					/>
				</label>
				<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary) sm:col-span-2 xl:col-span-3">
					引用证据身份（逗号或空白分隔；历史 result_id / 回测 run_id / 研究判断 judgment_id）
					<input
						aria-label="复盘引用证据身份"
						data-testid="review-evidence"
						className={`${INPUT_CLASS} w-full`}
						value={evidenceText}
						onChange={(event) => setEvidenceText(event.target.value)}
						placeholder="paper-history:sha256:…"
					/>
				</label>
			</div>
			<div className="mt-3 grid gap-2">
				<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
					判断
					<textarea
						aria-label="复盘判断"
						data-testid="review-judgment"
						rows={2}
						className={TEXTAREA_CLASS}
						value={judgment}
						onChange={(event) => setJudgment(event.target.value)}
						placeholder="这段期间的结论：哪些判断被证据支持"
					/>
				</label>
				<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
					偏差
					<textarea
						aria-label="复盘偏差"
						data-testid="review-deviation"
						rows={2}
						className={TEXTAREA_CLASS}
						value={deviation}
						onChange={(event) => setDeviation(event.target.value)}
						placeholder="实际与预期的偏差：缺口、误判、执行差异"
					/>
				</label>
				<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
					改进
					<textarea
						aria-label="复盘改进"
						data-testid="review-improvement"
						rows={2}
						className={TEXTAREA_CLASS}
						value={improvement}
						onChange={(event) => setImprovement(event.target.value)}
						placeholder="下个期间要改变什么、先验证什么"
					/>
				</label>
			</div>
			<div className="mt-3 flex flex-wrap items-center gap-3">
				<button
					type="button"
					data-testid="review-save"
					disabled={!canSave}
					onClick={() => save.mutate()}
					className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) px-3 py-1.5 text-xs font-medium text-(--color-foreground) hover:bg-(--color-interaction-hover-subtle-bg) focus-visible:outline-2 focus-visible:outline-offset-2 disabled:cursor-not-allowed disabled:opacity-50"
				>
					{save.isPending ? "保存中…" : "保存复盘"}
				</button>
				{save.isError && (
					<p role="alert" className="text-xs text-(--color-risk-warning-fg)">
						保存失败：{String(save.error)}；草稿已保留，可重试。
					</p>
				)}
				{save.isSuccess && (
					<p className="break-all text-xs text-(--color-foreground-secondary)">
						已保存{" "}
						<span className="font-mono">
							<IdentityText value={save.data.reviewId} />
						</span>
						<a
							href={`/portfolio/reviews?id=${encodeURIComponent(save.data.reviewId)}`}
							className="ml-2 font-medium text-(--color-accent) underline underline-offset-2 focus-visible:outline-2 focus-visible:outline-offset-2"
						>
							重开本复盘
						</a>
					</p>
				)}
			</div>
		</section>
	);
}

export function AccountReviewWorkspace({ prefill = {} }: { readonly prefill?: AccountReviewPrefill }) {
	const reviews = useQuery({
		queryKey: REVIEWS_KEY,
		queryFn: () => listAccountReviews(REVIEWS_LIMIT),
	});
	return (
		<div className="min-h-full bg-(--color-surface-canvas)">
			<div className="mx-auto grid max-w-5xl gap-4 p-6">
				<header>
					<h1 className="text-sm font-semibold text-(--color-foreground)">事后复盘（账户期间）</h1>
					<p className="mt-1 text-xs leading-5 text-(--color-foreground-tertiary)">
						针对已结束的账户期间保存判断、偏差与改进，并引用证据身份；保存后可重开原期间与证据。 事前的信号复核入口在{" "}
						<a href="/portfolio/review" className="text-(--color-accent) underline underline-offset-2">
							信号复核
						</a>
						，两者职责分开。
					</p>
				</header>
				{prefill.id !== undefined && prefill.id.trim() !== "" ? (
					<ReopenedReview reviewId={prefill.id.trim()} />
				) : (
					<NewReviewForm prefill={prefill} />
				)}
				<section
					aria-label="已保存复盘"
					className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-panel-base) p-4"
				>
					<h2 className="text-sm font-semibold text-(--color-foreground)">已保存复盘</h2>
					{reviews.isError && (
						<button type="button" className="mt-2 text-xs underline" onClick={() => void reviews.refetch()}>
							复盘列表读取失败，重试
						</button>
					)}
					{!reviews.isError && (reviews.data ?? []).length === 0 && (
						<p className="mt-2 text-xs text-(--color-foreground-tertiary)">还没有保存过的复盘。</p>
					)}
					{!reviews.isError && (reviews.data ?? []).length >= REVIEWS_LIMIT && (
						<p className="mt-2 text-xs text-(--color-foreground-tertiary)">仅显示最近 {REVIEWS_LIMIT} 条</p>
					)}
					<ul className="mt-2 grid gap-2">
						{(reviews.data ?? []).map((item) => (
							<SavedReviewEntry key={item.reviewId} summary={item} />
						))}
					</ul>
				</section>
			</div>
		</div>
	);
}
