import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { Fragment, useEffect, useMemo, useRef, useState } from "react";
import { ApiError } from "@/api/errors";
import { LoadingSkeleton } from "@/components/data/skeleton/loading-skeleton";
import { Button } from "@/components/ui/button";
import { IdentityText } from "@/components/ui/identity-text";
import {
	createPaperAccount,
	createPaperSession,
	fetchPaperAccountHistory,
	fetchPaperAccountLedger,
	fetchPaperAccounts,
	fetchPaperSession,
	fetchPaperSessions,
	fetchPaperSignalSuggestions,
	operatePaperOrder,
	type PaperExecutionReceipt,
	type PaperSessionRead,
	type PaperSignalSuggestion,
	pausePaperSession,
	reconcilePaperSession,
	recoverPaperSession,
} from "../api/paper-accounts";
import { tradingKeys } from "../api/query-keys";
import {
	authorizeStrategyPaper,
	fetchStrategyHandoffOptions,
	fetchStrategyVersionOptions,
	handoffStrategyPaper,
	type StrategyVersionOption,
	strategyVersionEligible,
} from "../api/strategy-paper";
import { AccountHistoryPanel } from "./account-history-panel";
import { AccountIdentityStrip } from "./account-identity-strip";
import { type PaperRefusalEvidence, SessionTriagePanel } from "./session-triage-panel";

const INPUT_CLASS =
	"rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) px-2 py-1.5 font-data text-sm text-(--color-foreground) disabled:opacity-60";

function localIsoDate(): string {
	const now = new Date();
	const local = new Date(now.getTime() - now.getTimezoneOffset() * 60_000);
	return local.toISOString().slice(0, 10);
}

function nextCalendarDate(value: string): string {
	const date = new Date(`${value}T12:00:00Z`);
	date.setUTCDate(date.getUTCDate() + 1);
	return date.toISOString().slice(0, 10);
}

function requestKey(prefix: string): string {
	return `${prefix}:${crypto.randomUUID()}`;
}

function errorMessage(error: unknown): string {
	if (error instanceof ApiError) return error.detail ?? error.message;
	// 网络层失败（fetch TypeError）给可行动的解释：同草稿重试按幂等键重放，不会重复写入。
	if (error instanceof TypeError) {
		return "提交请求未收到响应（网络错误）；同一草稿重试会按幂等键重放，不会重复写入。";
	}
	return error instanceof Error ? error.message : "Paper 操作失败";
}

// 拒绝证据不吞错：结构化 error_code 与服务端 detail 一并呈现（票 775）。
function refusalMessage(error: unknown): string {
	if (error instanceof ApiError) {
		const code = error.errorCode ? `［${error.errorCode}］` : "";
		return `${code}${error.detail ?? error.message}`;
	}
	return errorMessage(error);
}

const VERSION_STATE_LABEL: Record<string, string> = {
	draft: "草稿",
	review: "审查中",
	published: "已发布",
	deprecated: "已弃用",
};

const REVIEW_OUTCOME_LABEL: Record<string, string> = {
	pending: "待审查",
	approved: "审查通过",
	rejected: "审查驳回",
};

function versionBadge(version: StrategyVersionOption): string {
	const state = VERSION_STATE_LABEL[version.state] ?? version.state;
	const outcome = REVIEW_OUTCOME_LABEL[version.reviewOutcome] ?? version.reviewOutcome;
	return `${state} · ${outcome}`;
}

function formatMoney(value: string | number): string {
	const parsed = Number(value);
	if (!Number.isFinite(parsed)) return String(value);
	return new Intl.NumberFormat("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(parsed);
}

type OnboardingProps = {
	readonly asOf: string;
	readonly onWorkspaceSelected?: ((accountId: string, sessionId: string) => void) | undefined;
};

type StrategyPaperRetry = {
	readonly scope: string;
	readonly sessionId: string;
	readonly key: string;
	authorizationId?: string;
	handoffKey?: string;
};

type StrategyPaperResult = {
	readonly authorizationId: string;
	readonly accountId: string;
	readonly sessionId: string;
	readonly sessionStrategyId: string;
	readonly replayed: boolean;
};

function StrategyHandoffOnboarding({ asOf, onWorkspaceSelected }: OnboardingProps) {
	const [strategyId, setStrategyId] = useState("");
	const [version, setVersion] = useState<number | null>(null);
	const [accountId, setAccountId] = useState("");
	const [tradeDate, setTradeDate] = useState(asOf);
	const [actor, setActor] = useState("");
	const [reason, setReason] = useState("");
	const [busy, setBusy] = useState(false);
	const [message, setMessage] = useState<{ kind: "info" | "error"; text: string } | null>(null);
	const [result, setResult] = useState<StrategyPaperResult | null>(null);
	const retry = useRef<StrategyPaperRetry | null>(null);
	const strategies = useQuery({
		queryKey: ["strategy-paper-options"],
		queryFn: fetchStrategyHandoffOptions,
	});
	const versions = useQuery({
		queryKey: ["strategy-paper-versions", strategyId],
		queryFn: () => fetchStrategyVersionOptions(strategyId),
		enabled: Boolean(strategyId),
	});
	const paperAccounts = useQuery({
		queryKey: tradingKeys.paperAccounts(),
		queryFn: fetchPaperAccounts,
	});
	const selectedVersion = versions.data?.find((item) => item.version === version) ?? null;
	const eligible = selectedVersion !== null && strategyVersionEligible(selectedVersion);
	// 重试身份域与服务端授权 claim 域一致：(策略, 版本, 账户, 交易日)——不含授权人/
	// 理由（票 775 对抗轴 F2：授权成功后改动这两项曾把已建会话变得不可达）。
	const scope = JSON.stringify([strategyId, version, accountId, tradeDate]);
	const authorizationId = retry.current?.scope === scope ? retry.current.authorizationId : undefined;

	async function authorize(): Promise<void> {
		if (!strategyId || version === null || !accountId || !actor.trim() || !reason.trim() || !tradeDate) return;
		setBusy(true);
		setMessage(null);
		try {
			if (retry.current?.scope !== scope) {
				retry.current = {
					scope,
					sessionId: `strategy-session-${crypto.randomUUID()}`,
					key: crypto.randomUUID(),
				};
			}
			const id = await authorizeStrategyPaper(strategyId, version, retry.current.key, {
				actor: actor.trim(),
				reason: reason.trim(),
				account_id: accountId,
				session_id: retry.current.sessionId,
				intended_trade_date: tradeDate,
			});
			retry.current.authorizationId = id;
			setMessage({ kind: "info", text: `已授权，授权工件 ${id}` });
		} catch (error) {
			setMessage({ kind: "error", text: refusalMessage(error) });
		} finally {
			setBusy(false);
		}
	}

	async function handoff(): Promise<void> {
		const pending = retry.current;
		if (!pending?.authorizationId || pending.scope !== scope) {
			setMessage({ kind: "error", text: "请先完成当前版本的 Paper 授权" });
			return;
		}
		setBusy(true);
		setMessage(null);
		try {
			pending.handoffKey ??= crypto.randomUUID();
			const session = await handoffStrategyPaper(strategyId, version ?? 0, pending.handoffKey, {
				authorization_id: pending.authorizationId,
				account_id: accountId,
				session_id: pending.sessionId,
				intended_trade_date: tradeDate,
			});
			const sessionStrategyId = `strategy:${strategyId}:v${version}`;
			setResult({
				authorizationId: pending.authorizationId,
				accountId: session.accountId,
				sessionId: session.sessionId,
				sessionStrategyId,
				replayed: session.status === "replayed",
			});
			setMessage({
				kind: "info",
				text: session.status === "replayed" ? "Paper 会话已重放（未重复创建）" : "策略 Paper 会话已创建并启动",
			});
		} catch (error) {
			setMessage({ kind: "error", text: refusalMessage(error) });
		} finally {
			setBusy(false);
		}
	}

	const accountOptions = paperAccounts.data ?? [];
	const canAuthorize =
		Boolean(strategyId && version !== null && eligible && accountId && actor.trim() && reason.trim() && tradeDate) &&
		!busy &&
		!result;

	return (
		<section className="rounded-(--radius-lg) border border-(--color-border-subtle) bg-(--color-surface-panel-base) p-5">
			<p className="font-data text-xs font-semibold tracking-[0.16em] text-(--color-foreground-tertiary)">
				STRATEGY HANDOFF
			</p>
			<h2 className="mt-2 text-lg font-semibold text-(--color-foreground)">策略交接会话</h2>
			<p className="mt-2 max-w-2xl text-sm leading-6 text-(--color-foreground-secondary)">
				只有已发布（published 且审查通过）的不可变策略版本可以交接。研究审查与回测成功不构成授权；
				需要独立的授权人与理由，并按意图交易日创建受管会话。
			</p>
			{strategies.isError && (
				<button
					type="button"
					className="mt-3 text-xs text-(--color-risk-critical-fg)"
					onClick={() => void strategies.refetch()}
				>
					策略列表读取失败，重试
				</button>
			)}
			<div className="mt-4 grid gap-3 sm:grid-cols-2">
				<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
					策略
					<select
						aria-label="交接策略"
						className={INPUT_CLASS}
						value={strategyId}
						onChange={(event) => {
							setStrategyId(event.target.value);
							setVersion(null);
							setResult(null);
						}}
					>
						<option value="">选择策略</option>
						{(strategies.data ?? []).map((strategy) => (
							<option key={strategy.strategyId} value={strategy.strategyId}>
								{strategy.strategyId} · {strategy.name}
							</option>
						))}
					</select>
				</label>
				<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
					版本（状态 · 审查结果）
					<select
						aria-label="交接版本"
						className={INPUT_CLASS}
						value={version === null ? "" : String(version)}
						disabled={!strategyId}
						onChange={(event) => {
							setVersion(event.target.value === "" ? null : Number(event.target.value));
							setResult(null);
						}}
					>
						<option value="">选择版本</option>
						{(versions.data ?? []).map((item) => (
							<option key={item.version} value={item.version} disabled={!strategyVersionEligible(item)}>
								v{item.version} · {versionBadge(item)}
								{strategyVersionEligible(item) ? "" : " · 未发布不可交接"}
							</option>
						))}
					</select>
				</label>
				<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
					Paper 账户（须已存在）
					<select
						aria-label="交接 Paper 账户"
						className={INPUT_CLASS}
						value={accountId}
						onChange={(event) => setAccountId(event.target.value)}
					>
						<option value="">选择账户</option>
						{accountOptions.map((account) => (
							<option key={account.account_id} value={account.account_id}>
								{account.account_id} · {account.account_name}
							</option>
						))}
					</select>
				</label>
				<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
					意图交易日
					<input
						aria-label="交接意图交易日"
						type="date"
						className={INPUT_CLASS}
						value={tradeDate}
						onChange={(event) => setTradeDate(event.currentTarget.value)}
					/>
				</label>
				<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
					授权人
					<input
						aria-label="策略 Paper 授权人"
						className={INPUT_CLASS}
						value={actor}
						disabled={Boolean(authorizationId)}
						onChange={(event) => setActor(event.currentTarget.value)}
					/>
				</label>
				<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
					授权理由
					<input
						aria-label="策略 Paper 授权理由"
						className={INPUT_CLASS}
						value={reason}
						disabled={Boolean(authorizationId)}
						onChange={(event) => setReason(event.currentTarget.value)}
					/>
				</label>
			</div>
			{authorizationId && (
				<p className="mt-3 text-xs leading-5 text-(--color-foreground-tertiary)">
					授权工件已创建，授权人与理由已随工件固化不可更改；如需更换请改变策略/版本/账户/交易日。
				</p>
			)}
			{versions.data && versions.data.length > 0 && !versions.data.some(strategyVersionEligible) && (
				<p className="mt-3 text-xs leading-5 text-(--color-risk-warning-fg)">
					该策略没有可交接的已发布版本：draft/review/deprecated 或审查未通过的版本均不能进入 Paper。
				</p>
			)}
			{selectedVersion && !eligible && (
				<p className="mt-3 text-xs leading-5 text-(--color-risk-warning-fg)">
					所选版本 v{selectedVersion.version}（{versionBadge(selectedVersion)}）未发布，不能交接； 请在策略治理面完成
					submit→approve→publish 后再试。
				</p>
			)}
			<div className="mt-5 flex flex-wrap items-center gap-3">
				<Button type="button" variant="outline" disabled={!canAuthorize} onClick={() => void authorize()}>
					{busy ? "授权中…" : "授权此版本进入 Paper"}
				</Button>
				<Button type="button" disabled={busy || !authorizationId || Boolean(result)} onClick={() => void handoff()}>
					{busy ? "交接中…" : "创建策略 Paper 会话"}
				</Button>
				{message && (
					<span
						role={message.kind === "error" ? "alert" : "status"}
						className={
							message.kind === "error"
								? "text-xs text-(--color-risk-critical-fg)"
								: "text-xs text-(--color-foreground-secondary)"
						}
					>
						{message.text}
					</span>
				)}
			</div>
			{result && (
				<div className="mt-4 rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) p-3 text-xs leading-6 text-(--color-foreground-secondary)">
					<p>
						授权工件：<span className="break-all font-data">{result.authorizationId}</span>
					</p>
					<p>
						会话身份：<span className="break-all font-data">{result.sessionStrategyId}</span>
					</p>
					<p>
						账户 / 会话：<span className="font-data">{result.accountId}</span> /{" "}
						<span className="font-data">{result.sessionId}</span>
						{result.replayed ? "（幂等重放）" : ""}
					</p>
					<Button
						className="mt-2"
						type="button"
						size="sm"
						onClick={() => onWorkspaceSelected?.(result.accountId, result.sessionId)}
					>
						进入 Paper 工作台
					</Button>
				</div>
			)}
		</section>
	);
}

function ManualOnboarding({ asOf, onWorkspaceSelected }: OnboardingProps) {
	const [accountId, setAccountId] = useState("");
	const [accountName, setAccountName] = useState("");
	const [sessionId, setSessionId] = useState("");
	const [strategyId, setStrategyId] = useState("");
	const [initialCash, setInitialCash] = useState("");
	const [tradeDate, setTradeDate] = useState(asOf);
	const [message, setMessage] = useState<string | null>(null);
	const [busy, setBusy] = useState(false);

	const ready = [accountId, accountName, sessionId, strategyId, initialCash, tradeDate].every((value) => value.trim());

	async function create(): Promise<void> {
		if (!ready) return;
		setBusy(true);
		setMessage(null);
		try {
			const normalizedAccount = accountId.trim();
			const normalizedSession = sessionId.trim();
			await createPaperAccount({
				account_id: normalizedAccount,
				currency: "CNY",
				idempotency_key: `${normalizedAccount}:create:v1`,
				initial_cash: initialCash,
				name: accountName.trim(),
				opened_at: `${tradeDate}T09:00:00+08:00`,
				trade_date: tradeDate,
			});
			await createPaperSession({
				account_id: normalizedAccount,
				idempotency_key: `${normalizedSession}:create:v1`,
				session_id: normalizedSession,
				start_immediately: true,
				strategy_id: strategyId.trim(),
				trade_date: tradeDate,
			});
			setMessage("PAPER 账户已隔离创建，会话已启动");
			onWorkspaceSelected?.(normalizedAccount, normalizedSession);
		} catch (error) {
			setMessage(errorMessage(error));
		} finally {
			setBusy(false);
		}
	}

	return (
		<div className="grid gap-5 lg:grid-cols-[minmax(0,1.35fr)_minmax(300px,0.65fr)]">
			<section className="rounded-(--radius-lg) border border-(--color-border-subtle) bg-(--color-surface-panel-base) p-5">
				<p className="font-data text-xs font-semibold tracking-[0.16em] text-(--color-risk-warning-fg)">
					PAPER SESSION
				</p>
				<h1 className="mt-2 text-xl font-semibold text-(--color-foreground)">创建隔离的模拟账户</h1>
				<p className="mt-2 max-w-2xl text-sm leading-6 text-(--color-foreground-secondary)">
					账户只接收 Ditto 模拟撮合产生的事实。订单、成交假设、行情快照和账本事件都保留独立哈希，不连接券商。
				</p>
				<div className="mt-5 grid gap-3 sm:grid-cols-2">
					{[
						["Paper 账户 ID", accountId, setAccountId],
						["Paper 账户名称", accountName, setAccountName],
						["Paper 会话 ID", sessionId, setSessionId],
						["策略 ID", strategyId, setStrategyId],
					].map(([label, value, setter]) => (
						<label key={label as string} className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
							{label as string}
							<input
								aria-label={label as string}
								className={INPUT_CLASS}
								value={value as string}
								onChange={(event) => (setter as (next: string) => void)(event.currentTarget.value)}
							/>
						</label>
					))}
					<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
						交易日
						<input
							aria-label="交易日"
							type="date"
							className={INPUT_CLASS}
							value={tradeDate}
							onChange={(event) => setTradeDate(event.currentTarget.value)}
						/>
					</label>
					<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
						期初现金
						<input
							aria-label="期初现金"
							inputMode="decimal"
							className={INPUT_CLASS}
							value={initialCash}
							onChange={(event) => setInitialCash(event.currentTarget.value)}
						/>
					</label>
				</div>
				<div className="mt-5 flex flex-wrap items-center gap-3">
					<Button type="button" disabled={busy || !ready} onClick={() => void create()}>
						{busy ? "创建并启动中…" : "创建 PAPER 账户并启动会话"}
					</Button>
					{message && (
						<span role="status" className="text-xs text-(--color-foreground-secondary)">
							{message}
						</span>
					)}
				</div>
			</section>
			<aside className="rounded-(--radius-lg) border border-(--color-border-subtle) bg-(--color-surface-strip) p-5">
				<h2 className="text-sm font-semibold text-(--color-foreground)">运行边界</h2>
				<ol className="mt-3 space-y-3 text-xs leading-5 text-(--color-foreground-secondary)">
					<li>1. 每个会话固定一个账户、策略和交易日。</li>
					<li>2. 行情可见性、手数、T+1、涨跌停和停牌规则 fail closed。</li>
					<li>3. 执行先持久化，再写账本；中断后由恢复入口补齐。</li>
					<li>4. 日终必须核对成交与账本数量和哈希。</li>
				</ol>
			</aside>
		</div>
	);
}

const SESSION_STATUS_LABEL: Record<string, string> = {
	created: "已创建",
	running: "运行中",
	paused: "已暂停",
};

// 重启找回：重启/刷新后按账户→会话目录回到既有工作台，不靠手填内部 ID（票 776）。
// 与 Manual 账户选择器同构；全部读数来自服务端目录端点。
function SessionResumeCard({
	onWorkspaceSelected,
}: {
	readonly onWorkspaceSelected?: ((accountId: string, sessionId: string) => void) | undefined;
}) {
	const [expandedAccountId, setExpandedAccountId] = useState<string | null>(null);
	const accountsQuery = useQuery({
		queryKey: tradingKeys.paperAccounts(),
		queryFn: fetchPaperAccounts,
	});
	const sessionsQuery = useQuery({
		queryKey: tradingKeys.paperSessions(expandedAccountId ?? "unselected"),
		queryFn: () => fetchPaperSessions(expandedAccountId ?? ""),
		enabled: expandedAccountId !== null,
	});
	const accounts = accountsQuery.data ?? [];
	return (
		<section
			aria-label="找回已有 Paper 会话"
			className="rounded-(--radius-lg) border border-(--color-border-subtle) bg-(--color-surface-panel-base) p-5"
		>
			<p className="font-data text-xs font-semibold tracking-[0.16em] text-(--color-foreground-tertiary)">
				SESSION RESUME
			</p>
			<h2 className="mt-2 text-sm font-semibold text-(--color-foreground)">重启后找回已有会话</h2>
			<p className="mt-1 text-xs leading-5 text-(--color-foreground-tertiary)">
				离开或刷新后，从账户目录找回既有会话并回到工作台；账户与会话事实始终从服务端读取。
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
					<span>PAPER 账户目录读取失败：{errorMessage(accountsQuery.error)}</span>
					<Button type="button" variant="outline" size="sm" onClick={() => void accountsQuery.refetch()}>
						重试
					</Button>
				</div>
			)}
			{accountsQuery.data && accounts.length === 0 && (
				<p className="mt-4 rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) px-3 py-4 text-xs text-(--color-foreground-secondary)">
					还没有 PAPER 账户；可在下方创建第一个，之后重启也能从这里找回。
				</p>
			)}
			{accounts.length > 0 && (
				<ul className="mt-4 divide-y divide-(--color-border-subtle)">
					{accounts.map((account) => {
						const expanded = expandedAccountId === account.account_id;
						return (
							<Fragment key={account.account_id}>
								<li className="flex items-center justify-between gap-3 py-2.5">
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
										aria-expanded={expanded}
										aria-label={`查看会话 ${account.account_id}`}
										onClick={() => setExpandedAccountId(expanded ? null : account.account_id)}
									>
										{expanded ? "收起" : "查看会话"}
									</Button>
								</li>
								{expanded && (
									<li className="bg-(--color-surface-strip) px-3 py-2">
										{sessionsQuery.isLoading && <LoadingSkeleton variant="table" rows={2} />}
										{sessionsQuery.isError && (
											<p role="alert" className="py-2 text-xs text-(--color-risk-critical-fg)">
												会话目录读取失败：{errorMessage(sessionsQuery.error)}
											</p>
										)}
										{sessionsQuery.data && sessionsQuery.data.length === 0 && (
											<p className="py-2 text-xs text-(--color-foreground-tertiary)">
												该账户暂无会话；可从上方入口创建。
											</p>
										)}
										{sessionsQuery.data && sessionsQuery.data.length > 0 && (
											<ul className="divide-y divide-(--color-border-subtle)">
												{sessionsQuery.data.map((session) => (
													<li key={session.session_id} className="flex items-center justify-between gap-3 py-2">
														<div className="min-w-0">
															<p className="truncate font-data text-xs text-(--color-foreground)">
																{session.session_id}
															</p>
															<p className="mt-0.5 truncate text-[11px] text-(--color-foreground-tertiary)">
																{session.trade_date} · {SESSION_STATUS_LABEL[session.status] ?? session.status} ·{" "}
																{session.strategy_id}
															</p>
														</div>
														<Button
															type="button"
															size="sm"
															aria-label={`进入 ${session.session_id}`}
															onClick={() => onWorkspaceSelected?.(account.account_id, session.session_id)}
														>
															进入工作台
														</Button>
													</li>
												))}
											</ul>
										)}
									</li>
								)}
							</Fragment>
						);
					})}
				</ul>
			)}
		</section>
	);
}

function PaperOnboarding({ asOf, onWorkspaceSelected }: OnboardingProps) {
	const [mode, setMode] = useState<"manual" | "strategy">("manual");
	return (
		<div className="min-h-full bg-(--color-surface-canvas)">
			<AccountIdentityStrip kind="paper" />
			<div className="mx-auto max-w-6xl p-6">
				<SessionResumeCard onWorkspaceSelected={onWorkspaceSelected} />
				<div
					role="tablist"
					aria-label="Paper 会话模式"
					className="mt-5 inline-flex gap-1 rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-strip) p-1"
				>
					{(
						[
							["manual", "人工条件模拟会话"],
							["strategy", "策略交接会话"],
						] as const
					).map(([value, label]) => (
						<button
							key={value}
							type="button"
							role="tab"
							aria-selected={mode === value}
							className={`rounded-(--radius-sm) px-3 py-1.5 text-xs font-medium ${mode === value ? "bg-(--color-surface-panel-base) text-(--color-foreground)" : "text-(--color-foreground-secondary)"}`}
							onClick={() => setMode(value)}
						>
							{label}
						</button>
					))}
				</div>
				<div className="mt-5">
					{mode === "manual" ? (
						<ManualOnboarding asOf={asOf} onWorkspaceSelected={onWorkspaceSelected} />
					) : (
						<StrategyHandoffOnboarding asOf={asOf} onWorkspaceSelected={onWorkspaceSelected} />
					)}
				</div>
			</div>
		</div>
	);
}

function Metric({
	label,
	value,
	detail,
}: {
	readonly label: string;
	readonly value: string;
	readonly detail?: ReactNode;
}) {
	return (
		<div className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-panel-base) px-3 py-2.5">
			<p className="text-[11px] text-(--color-foreground-tertiary)">{label}</p>
			<p className="mt-1 font-data text-base font-semibold tabular-nums text-(--color-foreground)">{value}</p>
			{detail && <p className="mt-1 text-xs text-(--color-foreground-tertiary)">{detail}</p>}
		</div>
	);
}

function SessionHealth({
	data,
	governedEtf,
	strategyHandoff,
}: {
	readonly data: PaperSessionRead;
	readonly governedEtf: boolean;
	readonly strategyHandoff: boolean;
}) {
	const reconciliation = data.latest_reconciliation;
	const filled = data.executions.filter((execution) => execution.fill).length;
	return (
		<section className="grid gap-2 sm:grid-cols-2 xl:grid-cols-4">
			<Metric label="会话状态" value={data.session.status.toUpperCase()} detail={`revision ${data.session.revision}`} />
			<Metric label="订单 / 成交" value={`${data.executions.length} / ${filled}`} detail={data.session.trade_date} />
			<Metric
				label="日终对账"
				value={reconciliation ? (reconciliation.balanced ? "日终已平衡" : "日终不平衡") : "尚未执行"}
				detail={reconciliation?.checksum ? <IdentityText value={reconciliation.checksum} /> : "需要显式运行"}
			/>
			<Metric label="策略" value={data.session.strategy_id} detail={data.session.session_id} />
			{/* 会话健康只呈现如实的策略身份与运行状态，不声称任何未验证的资格（票 774）。
			    ETF 受管会话的人工/行情来源声明按会话身份区分，不做工作台级全称断言。
			    策略交接会话（strategy: 前缀）保留人工条件模拟语义：其订单仍是人工给定输入（票 775）。 */}
			<p className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) px-3 py-2 text-xs leading-5 text-(--color-foreground-secondary) sm:col-span-2 xl:col-span-4">
				{governedEtf
					? "本会话由 ETF 配置交接链创建，执行由受管复核以行情快照写入；人工条件模拟订单对其 fail-closed。"
					: strategyHandoff
						? "本会话由策略交接链创建并绑定已发布策略版本；订单仍为人工条件模拟，成交与账本读数未经行情核验。"
						: "全部订单为人工条件模拟，成交与账本读数是模拟撮合产物，未经行情核验。"}
			</p>
		</section>
	);
}

/** 信号建议确认后填入订单草稿的字段（票 local-006）：确认≠执行，提交仍走人工条件。 */
type OrderDraftPrefill = {
	readonly instrumentId: string;
	readonly side: "buy" | "sell";
	readonly quantity: string;
	readonly close: string;
	readonly prevClose: string;
	readonly sourceSnapshotId: string;
	readonly draftKeySeed: string;
};

/** 人工条件模拟订单的回执行情来源（票 local-005）：操作者给定，非行情源。 */
const OPERATOR_SNAPSHOT_SOURCE = "operator-snapshot";

/** 逐单血统以回执 market_source 事实为准；会话前缀推断不用于订单血统标注。 */
function isOperatorGivenSource(marketSource: string): boolean {
	return marketSource === OPERATOR_SNAPSHOT_SOURCE;
}

function OrderComposer({
	tradeDate,
	busy,
	governedEtf,
	prefill,
	onSubmit,
}: {
	readonly tradeDate: string;
	readonly busy: boolean;
	readonly governedEtf: boolean;
	readonly prefill: OrderDraftPrefill | null;
	readonly onSubmit: (body: Parameters<typeof operatePaperOrder>[1]) => Promise<void>;
}) {
	const [assetClass, setAssetClass] = useState<"stock" | "etf">("stock");
	const [instrumentId, setInstrumentId] = useState("600519");
	const [exchange, setExchange] = useState<"XSHG" | "XSHE">("XSHG");
	const [side, setSide] = useState<"buy" | "sell">("buy");
	const [orderType, setOrderType] = useState<"market" | "limit">("market");
	const [quantity, setQuantity] = useState("100");
	const [limitPrice, setLimitPrice] = useState("");
	const [close, setClose] = useState("10.00");
	const [prevClose, setPrevClose] = useState("9.90");
	const [settlementDate, setSettlementDate] = useState(() => nextCalendarDate(tradeDate));
	const [sourceSnapshotId, setSourceSnapshotId] = useState(`paper-ui:${tradeDate}:600519`);
	// 幂等键草稿绑定：同一份未修改草稿的重复提交或响应丢失后的重试复用同一
	// 订单号与幂等键，服务端按既有回执精确重放，不重复写入；修改任一字段或
	// 成功提交后视为新草稿换新键，避免同键不同载荷撞服务端 payload 冲突（票 774）。
	const [draftKey, setDraftKey] = useState<string>(() => crypto.randomUUID());
	const rekeyDraft = () => setDraftKey(crypto.randomUUID());
	// 已成功提交过的信号种子键：键已被服务端消费，再确认同一建议时换新变体，
	// 避免同键携带不同载荷撞服务端 409（票 774 幂等语义，local-006 对抗轴）。
	const consumedSeeds = useRef<ReadonlySet<string>>(new Set());
	// 每次确认都产生新 prefill 对象：应用后换新草稿键（票 774 草稿语义）。确认的
	// 建议以 intent_id 作为草稿键种子——提交后的订单号/幂等键即携带信号证据身份，
	// 可从账本回溯策略版本+信号日（票 local-006 AC1）；未提交草稿的重复确认/重试按
	// 同键精确重放，人工改字段后照常换键。
	useEffect(() => {
		if (prefill === null) return;
		setInstrumentId(prefill.instrumentId);
		setSide(prefill.side);
		setQuantity(prefill.quantity);
		setClose(prefill.close);
		setPrevClose(prefill.prevClose);
		setSourceSnapshotId(prefill.sourceSnapshotId);
		setDraftKey(
			consumedSeeds.current.has(prefill.draftKeySeed)
				? `${prefill.draftKeySeed}:${crypto.randomUUID()}`
				: prefill.draftKeySeed,
		);
	}, [prefill]);

	async function submit(): Promise<void> {
		const instrument = Number(instrumentId);
		const price = Number(close);
		const previous = Number(prevClose);
		const decisionAt = `${tradeDate}T15:00:00+08:00`;
		try {
			await onSubmit({
				assumption: { assumption_id: "paper-default-v1", reference_price_field: "close", slippage_bps: 1, version: 1 },
				decision_at: decisionAt,
				execution_at: decisionAt,
				idempotency_key: `paper-operate:${draftKey}`,
				instrument_id: instrument,
				market: {
					amount: price * 1_000_000,
					avg_volume_20d: 1_000_000,
					close: price,
					dataset_id: assetClass === "stock" ? "stock_daily" : "etf_daily",
					high: price,
					is_suspended: false,
					limit_down: Number((previous * 0.9).toFixed(2)),
					limit_up: Number((previous * 1.1).toFixed(2)),
					low: price,
					observed_at: decisionAt,
					open: price,
					prev_close: previous,
					publication_cutoff: decisionAt,
					source: OPERATOR_SNAPSHOT_SOURCE,
					source_snapshot_id: sourceSnapshotId,
					volume: 1_000_000,
				},
				order_id: `paper-order:${draftKey}`,
				order_type: orderType,
				price: orderType === "limit" ? Number(limitPrice) : null,
				quantity: Number(quantity),
				rules: {
					asset_class: assetClass,
					board_segment: assetClass === "stock" ? "main" : "fund",
					commission_rate: 0.0003,
					currency: "CNY",
					exchange,
					lifecycle_state: "listed",
					lot_size: 100,
					min_order_quantity: 1,
					min_commission: 5,
					multiplier: 1,
					price_limit_pct: 0.1,
					settlement_cycle: 1,
					stamp_duty_rate: assetClass === "stock" ? 0.0005 : 0,
					tick_size: 0.01,
					transfer_fee_rate: 0.00001,
				},
				settlement_date: settlementDate,
				side,
				trade_date: tradeDate,
			});
			// 成功后启用新草稿：下一次提交是新的模拟意图，而不是重放。
			// 信号种子键被消费登记：再确认同一建议时不再复用该键。
			if (draftKey.startsWith("signal:")) {
				consumedSeeds.current = new Set([...consumedSeeds.current, draftKey]);
			}
			rekeyDraft();
		} catch {
			// 失败（含响应丢失）保持当前草稿键：重试按同一幂等键精确重放（票 774）。
		}
	}

	return (
		<section className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-panel-base)">
			<header className="border-b border-(--color-border-subtle) px-4 py-3">
				<div className="flex items-center gap-2">
					<h2 className="text-sm font-semibold text-(--color-foreground)">模拟订单</h2>
					{governedEtf ? (
						<span className="rounded-full border border-(--color-border-subtle) px-2 py-0.5 text-xs text-(--color-foreground-secondary)">
							ETF 受管交接
						</span>
					) : (
						<span className="rounded-full border border-(--color-risk-warning-fg) px-2 py-0.5 text-xs text-(--color-risk-warning-fg)">
							人工条件模拟
						</span>
					)}
				</div>
				<p className="mt-1 text-xs leading-5 text-(--color-foreground-tertiary)">
					{governedEtf
						? "本会话由 ETF 配置交接链创建，人工条件模拟订单被服务端拒绝（fail-closed）；请回 ETF 配置复盘执行。"
						: "收盘价、昨收、涨跌停、费用规则与行情快照 ID 全部由人工给定，作为撮合的确定输入；Ditto 不读取行情源，成交与账本是模拟撮合产物，未经行情核验。"}
				</p>
				<p className="mt-1 text-xs text-(--color-foreground-tertiary)">
					现金与持仓由账本投影推导，撮合结果可能成交、推迟或拒绝。
				</p>
			</header>
			<div className="grid gap-3 p-4 sm:grid-cols-2">
				<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
					资产类型
					<select
						aria-label="Paper 资产类型"
						className={INPUT_CLASS}
						value={assetClass}
						onChange={(event) => {
							const next = event.currentTarget.value as "stock" | "etf";
							setAssetClass(next);
							if (next === "etf" && instrumentId === "600519") {
								setInstrumentId("510300");
								setSourceSnapshotId(`paper-ui:${tradeDate}:510300`);
							}
							rekeyDraft();
						}}
					>
						<option value="stock">A 股个股</option>
						<option value="etf">ETF</option>
					</select>
				</label>
				<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
					Instrument ID
					<input
						aria-label="Paper Instrument ID"
						className={INPUT_CLASS}
						value={instrumentId}
						onChange={(event) => {
							setInstrumentId(event.currentTarget.value);
							rekeyDraft();
						}}
					/>
				</label>
				<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
					交易所
					<select
						aria-label="Paper 交易所"
						className={INPUT_CLASS}
						value={exchange}
						onChange={(event) => {
							setExchange(event.currentTarget.value as "XSHG" | "XSHE");
							rekeyDraft();
						}}
					>
						<option value="XSHG">上海 XSHG</option>
						<option value="XSHE">深圳 XSHE</option>
					</select>
				</label>
				<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
					方向
					<select
						aria-label="Paper 方向"
						className={INPUT_CLASS}
						value={side}
						onChange={(event) => {
							setSide(event.currentTarget.value as "buy" | "sell");
							rekeyDraft();
						}}
					>
						<option value="buy">买入</option>
						<option value="sell">卖出</option>
					</select>
				</label>
				<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
					订单类型
					<select
						aria-label="Paper 订单类型"
						className={INPUT_CLASS}
						value={orderType}
						onChange={(event) => {
							setOrderType(event.currentTarget.value as "market" | "limit");
							rekeyDraft();
						}}
					>
						<option value="market">市价</option>
						<option value="limit">限价</option>
					</select>
				</label>
				<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
					数量
					<input
						aria-label="Paper 数量"
						className={INPUT_CLASS}
						value={quantity}
						onChange={(event) => {
							setQuantity(event.currentTarget.value);
							rekeyDraft();
						}}
					/>
				</label>
				{orderType === "limit" && (
					<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
						限价
						<input
							aria-label="Paper 限价"
							className={INPUT_CLASS}
							value={limitPrice}
							onChange={(event) => {
								setLimitPrice(event.currentTarget.value);
								rekeyDraft();
							}}
						/>
					</label>
				)}
				<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
					收盘 / 参考价
					<input
						aria-label="Paper 收盘价"
						className={INPUT_CLASS}
						value={close}
						onChange={(event) => {
							setClose(event.currentTarget.value);
							rekeyDraft();
						}}
					/>
				</label>
				<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
					昨收
					<input
						aria-label="Paper 昨收"
						className={INPUT_CLASS}
						value={prevClose}
						onChange={(event) => {
							setPrevClose(event.currentTarget.value);
							rekeyDraft();
						}}
					/>
				</label>
				<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
					交收日
					<input
						aria-label="Paper 交收日"
						type="date"
						className={INPUT_CLASS}
						value={settlementDate}
						onChange={(event) => {
							setSettlementDate(event.currentTarget.value);
							rekeyDraft();
						}}
					/>
				</label>
				<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary) sm:col-span-2">
					行情快照 ID（人工给定）
					<input
						aria-label="Paper 行情快照 ID"
						className={INPUT_CLASS}
						value={sourceSnapshotId}
						onChange={(event) => {
							setSourceSnapshotId(event.currentTarget.value);
							rekeyDraft();
						}}
					/>
				</label>
			</div>
			<footer className="flex items-center justify-between border-t border-(--color-border-subtle) px-4 py-3">
				<span className="text-xs text-(--color-foreground-tertiary)">
					{assetClass === "stock" ? "A 股个股 · 卖出收印花税" : "ETF · 免印花税"} · 100 股一手 · T+1 · 默认 1 bps 滑点
				</span>
				<Button
					type="button"
					disabled={busy || governedEtf || !instrumentId || !quantity || !close || !prevClose}
					onClick={() => void submit()}
				>
					提交模拟订单
				</Button>
			</footer>
			{governedEtf ? null : (
				<p className="border-t border-(--color-border-subtle) px-4 py-2 text-[11px] leading-5 text-(--color-foreground-tertiary)">
					同一草稿重复提交或响应丢失后重试会复用同一订单号与幂等键，服务端按既有回执精确重放，不重复写入；修改任一字段或成功提交后启用新草稿。
				</p>
			)}
		</section>
	);
}

/** 交接会话的信号建议面板（票 local-006）：回放信号→建议列表→逐笔确认填入草稿。 */
function SignalSuggestionPanel({
	sessionId,
	tradeDate,
	busy,
	onConfirm,
}: {
	readonly sessionId: string;
	readonly tradeDate: string;
	readonly busy: boolean;
	readonly onConfirm: (suggestion: PaperSignalSuggestion) => void;
}) {
	const [signalDate, setSignalDate] = useState(tradeDate);
	const dateValid = /^\d{4}-\d{2}-\d{2}$/.test(signalDate);
	const suggestionsQuery = useQuery({
		queryKey: tradingKeys.paperSignalSuggestions(sessionId, signalDate),
		queryFn: () => fetchPaperSignalSuggestions(sessionId, signalDate),
		enabled: Boolean(sessionId) && dateValid,
	});
	const data = suggestionsQuery.data;
	return (
		<section className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-panel-base)">
			<header className="border-b border-(--color-border-subtle) px-4 py-3">
				<div className="flex items-center gap-2">
					<h2 className="text-sm font-semibold text-(--color-foreground)">信号建议</h2>
					<span className="rounded-full border border-(--color-border-subtle) px-2 py-0.5 text-xs text-(--color-foreground-secondary)">
						策略交接回放
					</span>
				</div>
				<p className="mt-1 text-xs leading-5 text-(--color-foreground-tertiary)">
					按信号日回放绑定策略版本的信号包，生成建议订单；建议不自动执行，逐笔确认后仍需在模拟订单面板按人工条件提交。
				</p>
			</header>
			<div className="grid gap-3 p-4">
				<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
					信号日
					<input
						aria-label="信号建议信号日"
						type="date"
						className={INPUT_CLASS}
						value={signalDate}
						onChange={(event) => setSignalDate(event.currentTarget.value)}
					/>
				</label>
				{suggestionsQuery.isError ? (
					<div
						role="alert"
						className="rounded-(--radius-sm) border border-(--color-risk-critical-fg) px-3 py-2 text-xs text-(--color-risk-critical-fg)"
					>
						<p>信号建议加载失败，不虚构建议。</p>
						<p className="mt-1 break-all">{errorMessage(suggestionsQuery.error)}</p>
						<Button
							className="mt-2"
							type="button"
							size="sm"
							variant="outline"
							onClick={() => void suggestionsQuery.refetch()}
						>
							重试
						</Button>
					</div>
				) : dateValid ? (
					suggestionsQuery.isLoading || !data ? (
						<LoadingSkeleton variant="panel" rows={3} />
					) : (
						<div className="grid min-w-0 gap-2">
							<p className="break-words text-xs text-(--color-foreground-secondary)">
								{data.strategy_id} v{data.version} · 信号日 {data.signal_date}
								{data.package_checksum ? (
									<>
										{" "}
										· 包 <IdentityText value={data.package_checksum} />
									</>
								) : (
									""
								)}
							</p>
							{data.package_artifact_id ? (
								<p className="break-all font-data text-xs leading-4 text-(--color-foreground-tertiary)">
									<IdentityText value={data.package_artifact_id} />
								</p>
							) : null}
							{data.reason === "ok" ? (
								<ul className="grid gap-2">
									{data.suggestions.map((row) => {
										// 确认门槛：方向可执行、sizing 已就绪且有正数量；blocked/缺失数量只呈现不确认。
										const confirmable =
											(row.direction === "buy" || row.direction === "sell") &&
											row.sizing_readiness !== "blocked" &&
											row.rounded_quantity !== null &&
											row.rounded_quantity > 0;
										return (
											<li
												key={row.intent_id}
												className="min-w-0 rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) p-3"
											>
												<div className="flex flex-wrap items-baseline justify-between gap-2">
													<span className="font-data text-sm text-(--color-foreground)">
														{row.direction === "buy" ? "买入" : row.direction === "sell" ? "卖出" : row.direction}{" "}
														{row.instrument_id}
													</span>
													{/* break-words：窄视口下数值串可换行，不做信息丢失式裁切（视觉门 P1）。 */}
													<span className="break-words font-data text-xs text-(--color-foreground-secondary)">
														建议 {row.rounded_quantity ?? "—"} 股
														{row.reference_price !== null ? ` · 参考价 ${row.reference_price}` : ""}
														{row.lot_size !== null ? ` · ${row.lot_size} 股/手` : ""}
													</span>
												</div>
												{/* break-words：capped_by_cash 等无空格长 token 在窄视口必须可断行。 */}
												<div className="mt-1 flex flex-wrap gap-x-3 text-[11px] text-(--color-foreground-tertiary)">
													<span>目标权重 {(row.target_weight * 100).toFixed(2)}%</span>
													<span>当前 {(row.current_weight * 100).toFixed(2)}%</span>
													<span>Δ {(row.delta_weight * 100).toFixed(2)}%</span>
													{row.cash_impact !== null ? <span>现金影响 {formatMoney(row.cash_impact + 0)}</span> : null}
													{row.sizing_readiness !== null ? (
														<span className="break-all">sizing {row.sizing_readiness}</span>
													) : null}
													{row.sizing_reason ? <span className="break-all">{row.sizing_reason}</span> : null}
												</div>
												<div className="mt-2 flex flex-wrap items-center justify-between gap-2">
													<span
														title={row.intent_id}
														className="min-w-0 max-w-full truncate font-data text-xs text-(--color-foreground-tertiary)"
													>
														<IdentityText value={row.intent_id} />
													</span>
													<Button
														type="button"
														size="sm"
														variant="outline"
														disabled={busy || !confirmable}
														title={
															confirmable
																? "确认该建议并填入模拟订单草稿"
																: (row.sizing_reason ?? "该建议不可确认（方向、sizing 或数量不满足）")
														}
														onClick={() => onConfirm(row)}
													>
														确认并填入草稿
													</Button>
												</div>
											</li>
										);
									})}
								</ul>
							) : (
								<p className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) px-3 py-2 text-xs leading-5 text-(--color-foreground-secondary)">
									{data.reason === "no_rebalance"
										? "信号已回放：目标组合与当前持仓一致，无调仓建议。"
										: data.reason === "package_integrity_invalid"
											? "信号包完整性校验失败，信号不可回放：不虚构建议。"
											: data.reason === "package_ambiguous"
												? "同一策略版本与信号日存在多个有效信号包，需人工复核：不虚构建议。"
												: "该信号日没有可回放的信号包：不虚构建议。"}
								</p>
							)}
						</div>
					)
				) : (
					// 日期被清空/不完整时查询不发起：诚实提示而非永久骨架屏（票 local-006 诚实空态）。
					<p className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) px-3 py-2 text-xs leading-5 text-(--color-foreground-secondary)">
						信号日不完整，未发起回放：不虚构建议。
					</p>
				)}
			</div>
		</section>
	);
}

function ExecutionList({
	executions,
	governedEtf,
	selectedId,
	onSelect,
}: {
	readonly executions: readonly PaperExecutionReceipt[];
	readonly governedEtf: boolean;
	readonly selectedId?: string | undefined;
	readonly onSelect: (id: string) => void;
}) {
	// 徽标标识会话创建车道（会话身份事实）；逐单来源声明按回执 market_source 汇总（票 local-005）。
	const operatorCount = executions.filter((execution) => isOperatorGivenSource(execution.market_source)).length;
	const summary =
		executions.length === 0
			? "尚无执行记录；逐单来源将按回执 market.source 标注。"
			: operatorCount === executions.length
				? "成交与账本事实为模拟撮合产物，未经行情核验。"
				: operatorCount === 0
					? "执行以受管行情快照写入；来源与口径见各执行证据哈希。"
					: "本会话存在人工给定与受管行情快照混合来源；逐单血统见各行标注。";
	return (
		<section className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-panel-base)">
			<header className="border-b border-(--color-border-subtle) px-4 py-3">
				<div className="flex items-center justify-between">
					<div className="flex items-center gap-2">
						<h2 className="text-sm font-semibold text-(--color-foreground)">订单与成交</h2>
						{governedEtf ? (
							<span className="rounded-full border border-(--color-border-subtle) px-2 py-0.5 text-xs text-(--color-foreground-secondary)">
								ETF 受管交接
							</span>
						) : (
							<span className="rounded-full border border-(--color-risk-warning-fg) px-2 py-0.5 text-xs text-(--color-risk-warning-fg)">
								人工条件模拟
							</span>
						)}
					</div>
					<span className="font-data text-xs text-(--color-foreground-tertiary)">{executions.length}</span>
				</div>
				<p className="mt-1 text-[11px] text-(--color-foreground-tertiary)">{summary}</p>
			</header>
			<div className="divide-y divide-(--color-border-subtle)">
				{executions.map((execution) => (
					<button
						type="button"
						key={execution.execution_id}
						onClick={() => onSelect(execution.execution_id)}
						className={`grid w-full grid-cols-[minmax(0,1fr)_auto] gap-3 px-4 py-3 text-left hover:bg-(--color-interaction-hover-subtle-bg) ${selectedId === execution.execution_id ? "bg-(--color-surface-strip)" : ""}`}
					>
						<div className="min-w-0">
							<p className="truncate font-data text-xs font-semibold text-(--color-foreground)">{execution.order_id}</p>
							<p className="mt-1 text-[11px] text-(--color-foreground-tertiary)">
								{execution.fill
									? `${execution.fill.direction.toUpperCase()} ${execution.fill.quantity} @ ${execution.fill.fill_price}`
									: (execution.reason ?? "无成交")}
							</p>
							<span
								className={`mt-1 inline-block max-w-full rounded-full border px-2 py-0.5 font-data text-xs break-all ${isOperatorGivenSource(execution.market_source) ? "border-(--color-risk-warning-fg) text-(--color-risk-warning-fg)" : "border-(--color-border-subtle) text-(--color-foreground-secondary)"}`}
							>
								{isOperatorGivenSource(execution.market_source)
									? "人工给定 operator-snapshot"
									: `行情源 ${execution.market_source}`}
							</span>
						</div>
						<span
							className={`self-start rounded-full border px-2 py-0.5 font-data text-xs ${execution.fill ? "border-(--color-status-healthy-fg) text-(--color-status-healthy-fg)" : "border-(--color-risk-warning-fg) text-(--color-risk-warning-fg)"}`}
						>
							{execution.reality_status}
						</span>
					</button>
				))}
				{executions.length === 0 && (
					<p className="p-6 text-center text-xs text-(--color-foreground-tertiary)">尚无模拟订单</p>
				)}
			</div>
		</section>
	);
}

function FillInspector({ execution }: { readonly execution?: PaperExecutionReceipt | undefined }) {
	if (!execution)
		return (
			<section className="rounded-(--radius-md) border border-(--color-border-subtle) p-5 text-xs text-(--color-foreground-tertiary)">
				选择一笔执行查看证据
			</section>
		);
	const fill = execution.fill;
	// 逐单血统以回执 market_source 为准（票 local-005）；不再按会话前缀推断。
	const operatorGiven = isOperatorGivenSource(execution.market_source);
	return (
		<section className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-panel-base)">
			<header className="border-b border-(--color-border-subtle) px-4 py-3">
				<h2 className="text-sm font-semibold text-(--color-foreground)">成交假设与快照血缘</h2>
				<p className="mt-1 break-all font-data text-xs text-(--color-foreground-tertiary)">
					<IdentityText value={execution.request_hash} />
				</p>
				<p className="mt-1 text-[11px] leading-5 text-(--color-foreground-tertiary)">
					{operatorGiven
						? "快照与规则为人工给定（operator-snapshot · 人工条件模拟）；以下哈希是模拟撮合证据，未经行情核验。"
						: `本执行快照与规则来自受管行情源 ${execution.market_source}（非人工给定）；以下哈希是撮合证据。`}
				</p>
			</header>
			{fill ? (
				<div className="grid gap-4 p-4">
					<div className="grid grid-cols-2 gap-2 text-xs">
						<Metric label="参考 / 成交" value={`${fill.reference_price} / ${fill.fill_price}`} />
						<Metric label="滑点" value={formatMoney(fill.slippage)} detail="成交价差总额" />
						<Metric
							label="佣金 / 过户费"
							value={`${formatMoney(fill.commission)} / ${formatMoney(fill.transfer_fee)}`}
						/>
						<Metric label="税费 / 总成本" value={`${formatMoney(fill.tax)} / ${formatMoney(fill.total_cost)}`} />
					</div>
					<dl className="grid gap-2 text-xs">
						{[
							["market source", execution.market_source],
							["assumption", fill.assumption_hash],
							["market snapshot", fill.market_snapshot_hash],
							["market lineage", fill.market_lineage_hash],
							["ledger event", execution.ledger_event_id ?? "未入账"],
						].map(([label, value]) => (
							<div key={label} className="grid gap-1 rounded-(--radius-sm) bg-(--color-surface-strip) px-3 py-2">
								<dt className="uppercase tracking-wide text-(--color-foreground-tertiary)">{label}</dt>
								<dd className="break-all font-data text-(--color-foreground-secondary)">
									{value ? <IdentityText value={value} /> : value}
								</dd>
							</div>
						))}
					</dl>
				</div>
			) : (
				<div className="p-4">
					<p className="text-sm font-medium text-(--color-risk-warning-fg)">未生成成交</p>
					<p className="mt-2 font-data text-xs text-(--color-foreground-secondary)">
						{execution.reason ?? "撮合未成交"}
					</p>
					<p className="mt-3 text-xs text-(--color-foreground-tertiary)">
						失败或推迟会保留执行记录，但不会伪造 Fill 或账本事件
						{operatorGiven ? "；结果未经行情核验。" : "。"}
					</p>
				</div>
			)}
		</section>
	);
}

function DriftAttribution({ executions }: { readonly executions: readonly PaperExecutionReceipt[] }) {
	const figures = useMemo(() => {
		const fills = executions.flatMap((execution) => (execution.fill ? [execution.fill] : []));
		return {
			notFilled: executions.length - fills.length,
			slippage: fills.reduce((sum, fill) => sum + fill.slippage, 0),
			cost: fills.reduce((sum, fill) => sum + fill.total_cost, 0),
			tax: fills.reduce((sum, fill) => sum + fill.tax, 0),
		};
	}, [executions]);
	return (
		<section
			data-slot="paper-drift"
			className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-panel-base) p-4"
		>
			<h2 className="text-sm font-semibold text-(--color-foreground)">执行偏差归因</h2>
			<p className="mt-1 text-xs text-(--color-foreground-tertiary)">
				先解释 Model 意图进入 Paper 后的执行损耗；正式持仓权重 drift 由统一比较视图提供。
			</p>
			<div className="mt-4 grid grid-cols-2 gap-2">
				<Metric label="未成交" value={`${figures.notFilled} 笔未成交 / 推迟`} />
				<Metric label="总滑点" value={formatMoney(figures.slippage)} />
				<Metric label="费用" value={formatMoney(figures.cost - figures.tax)} />
				<Metric label="税费" value={formatMoney(figures.tax)} />
			</div>
			<p className="mt-3 rounded-(--radius-sm) bg-(--color-surface-strip) px-3 py-2 text-[11px] text-(--color-foreground-secondary)">
				Model → Paper 权重差：等待 PortfolioComparisonView；当前不从 UI 推断。
			</p>
		</section>
	);
}

export function PaperAccountWorkspace({
	accountId,
	sessionId,
	asOf,
	onWorkspaceSelected,
}: {
	readonly accountId?: string | undefined;
	readonly sessionId?: string | undefined;
	readonly asOf?: string | undefined;
	readonly onWorkspaceSelected?: ((accountId: string, sessionId: string) => void) | undefined;
}) {
	const effectiveAsOf = asOf ?? localIsoDate();
	const queryClient = useQueryClient();
	const [selectedExecutionId, setSelectedExecutionId] = useState<string>();
	const [message, setMessage] = useState<{ kind: "info" | "error"; text: string } | null>(null);
	// 信号建议确认结果（票 local-006）：填入草稿即「确认」，提交仍由人工在模拟订单面板完成。
	const [draftPrefill, setDraftPrefill] = useState<OrderDraftPrefill | null>(null);
	// 会话切换即作废未提交的确认草稿：信号种子键携带旧会话的证据身份，
	// 跨会话提交会让订单冒用另一会话的策略版本+信号日血缘（local-006 对抗轴）。
	// biome-ignore lint/correctness/useExhaustiveDependencies: sessionId 是切换触发器而非 effect 输入
	useEffect(() => {
		setDraftPrefill(null);
	}, [sessionId]);
	// 最近一次提交被服务端拒绝的证据（HTTP 4xx，未写入执行记录）；会话分诊
	// 面板用它呈现「服务端拒绝」的原因与下一步（票 776）。成功提交即清除。
	const [refusal, setRefusal] = useState<PaperRefusalEvidence | null>(null);
	const info = (text: string) => setMessage({ kind: "info", text });
	const failure = (error: unknown) => setMessage({ kind: "error", text: errorMessage(error) });
	const failureMessage = (text: string) => setMessage({ kind: "error", text });
	const sessionQuery = useQuery({
		queryKey: tradingKeys.paperSession(sessionId ?? "unselected"),
		queryFn: () => fetchPaperSession(sessionId ?? ""),
		enabled: Boolean(sessionId),
	});
	const ledgerQuery = useQuery({
		queryKey: tradingKeys.paperLedger(accountId ?? "unselected", effectiveAsOf),
		queryFn: () => fetchPaperAccountLedger(accountId ?? "", effectiveAsOf),
		enabled: Boolean(accountId),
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

	if (!accountId || !sessionId)
		return <PaperOnboarding asOf={effectiveAsOf} onWorkspaceSelected={onWorkspaceSelected} />;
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
			// 服务端明确拒绝（4xx）且未写入执行记录时，消息条带中文事件标签、
			// 结构化证据留给分诊面板；网络层失败（响应丢失）不是拒绝，仍走同键
			// 重放路径（票 774 / 票 776）。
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
			// 失败信号传回订单草稿：保持原订单号与幂等键，重试按同键精确重放（票 774）。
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

	if (sessionQuery.isLoading || ledgerQuery.isLoading)
		return (
			<div className="p-6">
				<LoadingSkeleton variant="panel" rows={9} />
			</div>
		);
	if (sessionQuery.isError || ledgerQuery.isError || !sessionQuery.data || !ledgerQuery.data) {
		return (
			<div className="min-h-full bg-(--color-surface-canvas)">
				<AccountIdentityStrip kind="paper" accountId={accountId} />
				<div
					role="alert"
					className="m-6 rounded-(--radius-md) border border-(--color-risk-critical-fg) p-4 text-sm text-(--color-foreground)"
				>
					<p>PAPER 会话加载失败，未使用原型或旧账本替代。</p>
					<p className="mt-1 text-xs text-(--color-foreground-secondary)">
						{errorMessage(sessionQuery.error ?? ledgerQuery.error)}
					</p>
					<Button
						className="mt-3"
						type="button"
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
	// 与服务端守卫同一标记（operate_paper_session 按该前缀拒绝人工订单）：
	// 会话车道事实只用于会话级声明与订单面板可用性；逐单血统以回执 market_source 为准（票 local-005）。
	const governedEtf = session.session.strategy_id.startsWith("etf-allocation:");
	// 策略交接会话（strategy: 前缀）沿用普通会话的人工模拟路径；只补血统说明，
	// 不声称行情核验（票 775：人工价格模拟不计为行情核验成功）。
	const strategyHandoff = !governedEtf && session.session.strategy_id.startsWith("strategy:");
	const selectedExecution =
		session.executions.find((item) => item.execution_id === selectedExecutionId) ?? session.executions[0];

	return (
		<div className="min-h-full bg-(--color-surface-canvas)">
			<AccountIdentityStrip kind="paper" accountId={ledger.account.account_id} accountName={ledger.account.name} />
			<div className="grid gap-4 p-4">
				<SessionHealth data={session} governedEtf={governedEtf} strategyHandoff={strategyHandoff} />
				<section className="flex flex-wrap items-center justify-between gap-3 rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) px-3 py-2">
					<div>
						<h2 className="text-xs font-semibold text-(--color-foreground)">会话控制</h2>
						<p className="mt-0.5 text-xs text-(--color-foreground-tertiary)">
							暂停阻止新撮合；恢复只补齐已持久化执行的账本链接。
						</p>
					</div>
					<div className="flex flex-wrap gap-2">
						<Button type="button" size="sm" variant="outline" disabled={busy} onClick={() => void reconcile()}>
							日终对账
						</Button>
						<Button type="button" size="sm" variant="outline" disabled={busy} onClick={() => void recover()}>
							恢复账本缺口
						</Button>
						<Button
							type="button"
							size="sm"
							variant="outline"
							disabled={busy || session.session.status !== "running"}
							onClick={() => void pause()}
						>
							暂停会话
						</Button>
					</div>
				</section>
				{message && (
					<div
						role={message.kind === "error" ? "alert" : "status"}
						className={
							message.kind === "error"
								? "rounded-(--radius-sm) border border-(--color-risk-critical-fg) bg-(--color-risk-critical-bg) px-3 py-2 text-xs text-(--color-risk-critical-fg)"
								: "rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-panel-base) px-3 py-2 text-xs text-(--color-foreground-secondary)"
						}
					>
						{message.text}
					</div>
				)}
				<div className="grid gap-4 xl:grid-cols-[minmax(360px,0.86fr)_minmax(0,1.14fr)]">
					<div className="grid content-start gap-4">
						{strategyHandoff ? (
							<SignalSuggestionPanel
								// 会话切换即重挂载：信号日默认值跟随新会话 trade_date，不沿用旧会话状态。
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
										// 参考价仅作人工条件的预填默认；收盘/昨收仍由人工核改（票 774 人工知情语义）。
										close: price !== null ? String(price) : "",
										prevClose: price !== null ? String(price) : "",
										sourceSnapshotId: `paper-ui:${session.session.trade_date}:${row.instrument_id}`,
										draftKeySeed: `signal:${row.intent_id}`,
									});
								}}
							/>
						) : null}
						<OrderComposer
							// 会话切换重挂载：草稿（数量/快照/种子键）随会话作废，不跨会话携带。
							key={`composer-${selectedSessionId}`}
							tradeDate={session.session.trade_date}
							busy={busy || session.session.status !== "running"}
							governedEtf={governedEtf}
							prefill={draftPrefill}
							onSubmit={operate}
						/>
						<ExecutionList
							executions={session.executions}
							governedEtf={governedEtf}
							selectedId={selectedExecution?.execution_id}
							onSelect={setSelectedExecutionId}
						/>
					</div>
					<div className="grid content-start gap-4">
						<SessionTriagePanel
							executions={session.executions}
							reconciliation={session.latest_reconciliation}
							refusal={refusal !== null && refusal.sessionId === selectedSessionId ? refusal : null}
							sessionStatus={session.session.status}
							governedEtf={governedEtf}
						/>
						<FillInspector execution={selectedExecution} />
						<AccountHistoryPanel
							scopeLabel="模拟成交（Paper）"
							scopeNote={`只读重放：模拟账本修订 ${ledger.snapshot.event_count} 条事件；会话 ${selectedSessionId} 已绑定账户，不读取实盘账本${governedEtf ? "" : "；全部为模拟撮合产物，未经行情核验"}`}
							asOf={session.session.trade_date}
							ledgerRevision={{
								event_count: ledger.snapshot.event_count,
								ledger_hash: ledger.snapshot.ledger_hash,
							}}
							queryKeyFor={(identity) =>
								tradingKeys.paperHistory(ledger.account.account_id, selectedSessionId, identity)
							}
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
						<DriftAttribution executions={session.executions} />
						<section className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-panel-base) p-4">
							<div className="grid gap-2 sm:grid-cols-3">
								<Metric label="总资产" value={formatMoney(ledger.snapshot.total_value)} />
								<Metric label="可用现金" value={formatMoney(ledger.snapshot.cash.available)} />
								<Metric label="累计成本" value={formatMoney(ledger.snapshot.total_fees)} />
							</div>
							<p className="mt-3 break-all font-data text-[9px] text-(--color-foreground-tertiary)">
								<IdentityText value={ledger.snapshot.ledger_hash} />
							</p>
						</section>
					</div>
				</div>
			</div>
		</div>
	);
}
