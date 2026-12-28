import { useQuery } from "@tanstack/react-query";
import { Fragment, useState } from "react";
import { LoadingSkeleton } from "@/components/data/skeleton/loading-skeleton";
import { WorkspaceSplitLayout } from "@/components/layout/workspace-split-layout";
import { Button } from "@/components/ui/button";
import { DittoDateInput } from "@/components/ui/ditto-date-input";
import { describeApiError } from "@/lib/api-error-text";
import { createPaperAccount, createPaperSession } from "../../api/paper-accounts";
import { paperAccountsQueryOptions, paperSessionsQueryOptions } from "../queries/accounts-queries";
import { AccountDirectoryProblem } from "./account-directory-problem";
import { AccountIdentityStrip } from "./account-identity-strip";

export interface PaperStrategyOption {
	readonly strategyId: string;
	readonly name: string;
	readonly version?: number | undefined;
}

export interface PaperOnboardingProps {
	readonly asOf: string;
	readonly strategyOptions?: readonly PaperStrategyOption[] | undefined;
	readonly onWorkspaceSelected?: ((accountId: string, sessionId: string) => void) | undefined;
}

const INPUT_CLASS =
	"h-8 rounded-(--radius-xs) border border-(--border-subtle) bg-(--surface-panel-base) px-2.5 font-data text-xs text-(--text-primary) disabled:opacity-60";

const SESSION_STATUS_LABEL: Readonly<Record<string, string>> = {
	created: "已创建",
	running: "运行中",
	paused: "已暂停",
};

function mintSlugId(prefix: string): string {
	const raw = crypto.randomUUID().replaceAll("-", "").slice(0, 10);
	return `${prefix}-${raw}`;
}

function SessionResumeList({
	onWorkspaceSelected,
	accountsQuery,
}: {
	readonly accountsQuery: ReturnType<typeof usePaperAccounts>;
	readonly onWorkspaceSelected?: ((accountId: string, sessionId: string) => void) | undefined;
}) {
	const [expandedAccountId, setExpandedAccountId] = useState<string | null>(null);

	const sessionsQuery = useQuery(paperSessionsQueryOptions(expandedAccountId ?? ""));
	const accounts = accountsQuery.data ?? [];

	return (
		<section aria-label="找回已有 Paper 会话" className="space-y-3 p-4">
			<div>
				<p className="font-data text-xs font-semibold tracking-wider text-(--text-tertiary)">会话续跑</p>
				<h2 className="mt-0.5 text-sm font-semibold text-(--text-primary)">重启后找回已有会话</h2>
				<p className="mt-0.5 text-xs text-(--text-secondary)">
					从本地模拟账本目录找回既有会话并回到工作台；所有事实均由服务端账本重建。
				</p>
			</div>
			{accountsQuery.isLoading && <LoadingSkeleton variant="table" rows={3} />}
			{accountsQuery.isError && (
				<AccountDirectoryProblem
					name="模拟"
					error={accountsQuery.error}
					pending={accountsQuery.isFetching}
					retry={() => void accountsQuery.refetch()}
				/>
			)}
			{accountsQuery.isSuccess && accounts.length === 0 && (
				<p className="border-y border-(--border-subtle) py-4 text-xs text-(--text-secondary)">
					还没有 PAPER 账户；可在下方创建第一个，之后重启也能从这里找回。
				</p>
			)}
			{accounts.length > 0 && (
				<ul className="divide-y divide-(--border-subtle) border-y border-(--border-subtle)">
					{accounts.map((account) => {
						const expanded = expandedAccountId === account.account_id;
						return (
							<Fragment key={account.account_id}>
								<li className="flex items-center justify-between gap-3 py-2.5">
									<div className="min-w-0">
										<p className="truncate text-sm font-medium text-(--text-primary)">{account.account_name}</p>
										<p className="mt-0.5 truncate font-data text-xs text-(--text-tertiary)">
											{account.account_id} · 开户 {account.opened_at.slice(0, 10)} · {account.currency}
										</p>
									</div>
									<Button
										type="button"
										variant="outline"
										size="xs"
										aria-expanded={expanded}
										aria-label={`查看会话 ${account.account_id}`}
										onClick={() => setExpandedAccountId(expanded ? null : account.account_id)}
									>
										{expanded ? "收起" : "查看会话"}
									</Button>
								</li>
								{expanded && (
									<li className="bg-(--surface-canvas) px-3 py-2">
										{sessionsQuery.isLoading && <LoadingSkeleton variant="table" rows={2} />}
										{sessionsQuery.isError && (
											<AccountDirectoryProblem
												name="会话"
												error={sessionsQuery.error}
												pending={sessionsQuery.isFetching}
												retry={() => void sessionsQuery.refetch()}
											/>
										)}
										{sessionsQuery.isSuccess && sessionsQuery.data.length === 0 && (
											<p className="py-2 text-xs text-(--text-tertiary)">该账户暂无会话；可从右侧入口创建。</p>
										)}
										{sessionsQuery.data && sessionsQuery.data.length > 0 && (
											<ul className="divide-y divide-(--border-subtle)">
												{sessionsQuery.data.map((session) => (
													<li key={session.session_id} className="flex items-center justify-between gap-3 py-2">
														<div className="min-w-0">
															<p className="truncate font-data text-xs text-(--text-primary)">{session.session_id}</p>
															<p className="mt-0.5 truncate text-xs text-(--text-tertiary)">
																{session.trade_date} · {SESSION_STATUS_LABEL[session.status] ?? session.status} ·{" "}
																{session.strategy_id}
															</p>
														</div>
														<Button
															type="button"
															size="xs"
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

function usePaperAccounts() {
	return useQuery(paperAccountsQueryOptions());
}

export function PaperOnboarding({ asOf, strategyOptions = [], onWorkspaceSelected }: PaperOnboardingProps) {
	const accountsQuery = usePaperAccounts();
	const [accountName, setAccountName] = useState("");
	const [strategyId, setStrategyId] = useState(() => strategyOptions[0]?.strategyId ?? "");
	const [initialCash, setInitialCash] = useState("1000000");
	const [tradeDate, setTradeDate] = useState(asOf);
	const [message, setMessage] = useState<string | null>(null);
	const [busy, setBusy] = useState(false);

	const effectiveStrategyId = strategyId || strategyOptions[0]?.strategyId || "";
	const ready =
		accountsQuery.isSuccess &&
		accountName.trim() !== "" &&
		initialCash.trim() !== "" &&
		Number(initialCash) > 0 &&
		tradeDate.trim() !== "" &&
		(strategyOptions.length === 0 || effectiveStrategyId !== "");

	async function create(): Promise<void> {
		if (!ready) return;
		setBusy(true);
		setMessage(null);
		try {
			const generatedAccountId = mintSlugId("paper");
			const generatedSessionId = mintSlugId(`session-${tradeDate.replaceAll("-", "")}`);
			const resolvedStrategyId = effectiveStrategyId || "manual-paper-sandbox";
			await createPaperAccount({
				account_id: generatedAccountId,
				currency: "CNY",
				idempotency_key: `${generatedAccountId}:create:v1`,
				initial_cash: initialCash,
				name: accountName.trim(),
				opened_at: `${tradeDate}T09:00:00+08:00`,
				trade_date: tradeDate,
			});
			const sessionReceipt = await createPaperSession({
				account_id: generatedAccountId,
				idempotency_key: `${generatedSessionId}:create:v1`,
				session_id: generatedSessionId,
				start_immediately: true,
				strategy_id: resolvedStrategyId,
				trade_date: tradeDate,
			});
			setMessage("PAPER 账户已隔离创建，会话已启动");
			onWorkspaceSelected?.(generatedAccountId, sessionReceipt.session.session_id || generatedSessionId);
		} catch (error) {
			setMessage(describeApiError(error));
		} finally {
			setBusy(false);
		}
	}

	return (
		<div className="flex h-full min-h-0 flex-col bg-(--surface-panel-base)">
			<AccountIdentityStrip kind="paper" />
			<WorkspaceSplitLayout
				className="min-h-0 flex-1"
				rightWidth="380px"
				left={<SessionResumeList accountsQuery={accountsQuery} onWorkspaceSelected={onWorkspaceSelected} />}
				right={
					<section aria-label="创建模拟账户" className="space-y-4 bg-(--surface-canvas) p-4">
						<div>
							<p className="font-data text-xs font-semibold tracking-wider text-(--chart-combo-paper)">模拟账户会话</p>
							<h2 className="mt-1 text-base font-semibold text-(--text-primary)">创建隔离的模拟账户</h2>
							<p className="mt-1 text-xs leading-5 text-(--text-secondary)">
								账户与会话编号自动生成，按策略名称选择绑定关系，与实盘账本完全隔离。
							</p>
						</div>
						<div className="grid gap-3">
							<label className="flex flex-col gap-1 text-xs text-(--text-secondary)">
								Paper 账户名称
								<input
									aria-label="Paper 账户名称"
									placeholder="例如：动量轮动专属模拟盘"
									className={INPUT_CLASS}
									value={accountName}
									onChange={(event) => setAccountName(event.currentTarget.value)}
								/>
							</label>
							<label className="flex flex-col gap-1 text-xs text-(--text-secondary)">
								跟跑策略
								<select
									aria-label="选择跟跑策略"
									className={INPUT_CLASS}
									value={effectiveStrategyId}
									onChange={(event) => setStrategyId(event.currentTarget.value)}
								>
									{strategyOptions.length === 0 ? (
										<option value="">独立模拟盘（暂不绑定策略）</option>
									) : (
										strategyOptions.map((opt) => (
											<option key={opt.strategyId} value={opt.strategyId}>
												{opt.name}
												{opt.version !== undefined ? ` (v${opt.version})` : ""}
											</option>
										))
									)}
								</select>
							</label>
							<div className="flex flex-col gap-1 text-xs text-(--text-secondary)">
								<span>交易日</span>
								<DittoDateInput ariaLabel="交易日" value={tradeDate} onChange={setTradeDate} className="w-full" />
							</div>
							<label className="flex flex-col gap-1 text-xs text-(--text-secondary)">
								期初现金（CNY）
								<input
									aria-label="期初现金"
									inputMode="decimal"
									className={INPUT_CLASS}
									value={initialCash}
									onChange={(event) => setInitialCash(event.currentTarget.value)}
								/>
							</label>
						</div>
						<div className="flex flex-wrap items-center gap-3">
							<Button type="button" size="sm" disabled={busy || !ready} onClick={() => void create()}>
								{busy ? "创建并启动中…" : "创建 PAPER 账户并启动会话"}
							</Button>
							{message && (
								<span role="status" className="text-xs text-(--text-secondary)">
									{message}
								</span>
							)}
						</div>
					</section>
				}
			/>
		</div>
	);
}
