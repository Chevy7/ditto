import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { LoadingSkeleton } from "@/components/data/skeleton/loading-skeleton";
import { WorkspaceSplitLayout } from "@/components/layout/workspace-split-layout";
import { Button } from "@/components/ui/button";
import { DittoDateInput } from "@/components/ui/ditto-date-input";
import { refreshManualAccount } from "@/entities/account";
import { describeApiError } from "@/lib/api-error-text";
import {
	CONSOLIDATED_MANUAL_ACCOUNT_ID,
	createManualAccount,
	isConsolidatedManualAccountId,
	recordManualAccountEvent,
} from "../../api/manual-accounts";
import { tradingKeys } from "../../api/query-keys";
import { manualAccountsQueryOptions } from "../queries/accounts-queries";
import { AccountIdentityStrip } from "./account-identity-strip";
import { ManualAccountOnboardingWizard } from "./manual-account-onboarding-wizard";

const INPUT_CLASS =
	"h-8 rounded-(--radius-xs) border border-(--border-subtle) bg-(--surface-panel-base) px-2.5 font-data text-xs text-(--text-primary) disabled:opacity-60";

function nextManualAccountId(): string {
	return `manual-${crypto.randomUUID()}`;
}

export function ManualAccountEntry({
	asOf,
	initialOnboarding = false,
	readOnly = false,
	onAccountSelected,
}: {
	readonly asOf: string;
	readonly readOnly?: boolean;
	readonly initialOnboarding?: boolean | undefined;
	readonly onAccountSelected?: ((accountId: string, openStatementImport?: boolean) => void) | undefined;
}) {
	const queryClient = useQueryClient();
	const accountsQuery = useQuery(manualAccountsQueryOptions());
	const realAccounts = useMemo(
		() => (accountsQuery.data ?? []).filter((account) => !isConsolidatedManualAccountId(account.account_id)),
		[accountsQuery.data],
	);
	const [wizardOpen, setWizardOpen] = useState(initialOnboarding);

	const [accountId] = useState(nextManualAccountId);
	const [name, setName] = useState("");
	const [openedAt, setOpenedAt] = useState(asOf);
	const [openingCash, setOpeningCash] = useState("");
	const [status, setStatus] = useState<string | null>(null);
	const [busy, setBusy] = useState(false);
	const [identityCommitted, setIdentityCommitted] = useState(false);

	async function create(): Promise<void> {
		if (readOnly || !name.trim() || !openedAt) return;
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
			void refreshManualAccount(queryClient, accountId);
			void queryClient.invalidateQueries({ queryKey: tradingKeys.manualAccounts() });
			setStatus(cash > 0 ? "账户已创建，期初现金已写入不可变账本" : "账户已创建");
			onAccountSelected?.(accountId);
		} catch (error) {
			setStatus(describeApiError(error));
		} finally {
			setBusy(false);
		}
	}

	return (
		<div className="flex h-full min-h-0 flex-col bg-(--surface-panel-base)">
			<AccountIdentityStrip kind="manual" />
			{!readOnly && wizardOpen && (
				<div className="border-b border-(--border-subtle)">
					<ManualAccountOnboardingWizard
						defaultCutoffDate={asOf}
						onCompleted={(createdId, openStatementImport) => {
							setWizardOpen(false);
							onAccountSelected?.(createdId, openStatementImport);
						}}
					/>
				</div>
			)}
			<WorkspaceSplitLayout
				className="min-h-0 flex-1"
				rightWidth="380px"
				left={
					<section aria-label="选择 MANUAL 账户" className="space-y-3 p-4">
						<div>
							<h2 className="text-sm font-semibold text-(--text-primary)">选择我的 MANUAL 账户</h2>
							<p className="mt-0.5 text-xs text-(--text-secondary)">
								从本地事件溯源账本打开已有实盘账户，或查看全部实盘只读合并总览。
							</p>
						</div>
						{accountsQuery.isLoading && <LoadingSkeleton variant="table" rows={3} />}
						{accountsQuery.isError && (
							<div
								role="alert"
								className="flex items-center justify-between border-l-2 border-(--status-danger-fg) pl-3 py-1.5 text-xs"
							>
								<span>MANUAL 账户列表加载失败：{describeApiError(accountsQuery.error)}</span>
								<Button type="button" variant="outline" size="xs" onClick={() => void accountsQuery.refetch()}>
									重试
								</Button>
							</div>
						)}
						{accountsQuery.data && realAccounts.length === 0 && (
							<div className="flex flex-wrap items-center justify-between gap-2 border-y border-(--border-subtle) py-4 text-xs text-(--text-secondary)">
								<p>{readOnly ? "还没有 MANUAL 账户。" : "还没有 MANUAL 账户；可在下方创建第一个。"}</p>
								{!readOnly && !wizardOpen && (
									<Button
										type="button"
										size="xs"
										data-testid="empty-open-day0-onboarding-wizard"
										onClick={() => setWizardOpen(true)}
									>
										打开三步存量建账向导
									</Button>
								)}
							</div>
						)}
						{accountsQuery.data && realAccounts.length > 0 && (
							<ul className="divide-y divide-(--border-subtle) border-y border-(--border-subtle)">
								<li className="flex items-center justify-between gap-3 bg-(--surface-canvas) px-3 py-2.5">
									<div className="min-w-0">
										<div className="flex flex-wrap items-center gap-2">
											<p className="truncate text-xs font-semibold text-(--text-primary)">全部实盘合并 (ALL_MANUAL)</p>
											<span className="font-data text-xs text-(--chart-combo-manual)">
												只读聚合 · {realAccounts.length} 个实盘账户
											</span>
										</div>
										<p className="mt-0.5 truncate text-xs text-(--text-tertiary)">
											汇总总净资产、现金占比、合并持仓与申万一级行业集中度
										</p>
									</div>
									<Button
										type="button"
										variant="secondary"
										size="xs"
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
											<p className="truncate text-sm font-medium text-(--text-primary)">{account.account_name}</p>
											<p className="mt-0.5 truncate font-data text-xs text-(--text-tertiary)">
												{account.account_id} · 开户 {account.opened_at.slice(0, 10)} · {account.currency}
											</p>
										</div>
										<Button
											type="button"
											variant="outline"
											size="xs"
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
				}
				right={
					readOnly ? (
						<p role="status" className="p-4 text-sm text-(--text-secondary)">
							历史账本只读 · 返回实时后可建账
						</p>
					) : (
						<section aria-label="新建实盘账户" className="space-y-4 bg-(--surface-canvas) p-4">
							<div>
								<p className="font-data text-xs font-semibold tracking-wider text-(--status-ok-fg)">实盘账本</p>
								<h2 className="mt-1 text-base font-semibold text-(--text-primary)">创建我的实际账户记录</h2>
								<p className="mt-1 text-xs leading-5 text-(--text-secondary)">
									仅保存你确认的实盘成交与资金事件，与模拟盘完全隔离。
								</p>
							</div>
							<div className="grid gap-3">
								<label className="flex flex-col gap-1 text-xs text-(--text-secondary)">
									账户名称
									<input
										aria-label="账户名称"
										placeholder="例如：华泰 A 股主账户"
										className={INPUT_CLASS}
										value={name}
										disabled={identityCommitted}
										onChange={(event) => setName(event.currentTarget.value)}
									/>
								</label>
								<div className="flex flex-col gap-1 text-xs text-(--text-secondary)">
									<span>开户日期{identityCommitted ? "（身份已落账，不可再改）" : ""}</span>
									<DittoDateInput
										ariaLabel="开户日期"
										value={openedAt}
										disabled={identityCommitted}
										onChange={setOpenedAt}
										className="w-full"
									/>
								</div>
								<label className="flex flex-col gap-1 text-xs text-(--text-secondary)">
									期初现金（CNY）
									<input
										aria-label="期初现金"
										inputMode="decimal"
										placeholder="例如：500000"
										className={INPUT_CLASS}
										value={openingCash}
										onChange={(event) => setOpeningCash(event.currentTarget.value)}
									/>
								</label>
							</div>
							<div className="flex flex-wrap items-center gap-3">
								<Button
									type="button"
									size="sm"
									disabled={busy || !name.trim() || !openedAt}
									onClick={() => void create()}
								>
									{busy ? "创建并入账中…" : "创建 MANUAL 账户并入账"}
								</Button>
								<Button
									type="button"
									variant="outline"
									size="xs"
									data-testid="toggle-day0-onboarding-wizard"
									onClick={() => setWizardOpen((v) => !v)}
								>
									{wizardOpen ? "收起三步建账向导" : "打开三步存量建账向导"}
								</Button>
								{status && (
									<span role="status" className="text-xs text-(--text-secondary)">
										{status}
									</span>
								)}
							</div>
						</section>
					)
				}
			/>
		</div>
	);
}
