import { useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { DittoTable, type DittoTableColumn } from "@/components/data";
import { Button } from "@/components/ui/button";
import { IdentityText } from "@/components/ui/identity-text";
import { describeApiError } from "@/lib/api-error-text";
import { fetchBacktestParticipation, fetchBacktestRequest, retryBacktestRun } from "../api/backtests";
import { backtestKeys } from "../hooks/use-backtest-resources";
import type { BacktestRequest, BacktestRun } from "../types";

const RECEIPTS_PER_PAGE = 100;

const purposes: Readonly<Record<string, string>> = {
	historical_reconstruction: "普通历史重建（历史可得性未认证）",
	limited_historical_research: "受限历史研究",
	strict_snapshot_replay: "严格快照重放请求（资格以原证据为准）",
	unclassified: "旧请求未记录用途",
};
const executionGaps: Record<string, string> = {
	missing_quote: "缺可验证报价",
	missing_valuation_factor: "停牌估值缺当日原生因子",
	invalid_quote: "供应商报价异常，已隔离",
	missing_quote_factor: "行情缺当日原生复权因子",
	unverified_corporate_action: "公司行为与原生复权不一致，持仓估值待核实",
	unverified_price_limit: "供应商限价与交易规则冲突，当日只估值",
};

const participationReasons: Readonly<Record<string, string>> = {
	eligible: "可参与选股",
	outside_universe: "当日不在证券池",
	not_listed: "尚未上市",
	delisted: "已退出上市",
	warmup: "有效行情预热不足",
	suspended: "已确认停牌；保留估值、不成交",
	zero_volume: "零成交；保留报价、不成交",
	listing_rule_unavailable: "上市初期规则未覆盖",
};
const statuses: Readonly<Record<string, string>> = {
	ready: "输入预检通过；运行结果以运行状态为准",
	restricted: "版本受限",
	blocked: "输入预检未通过",
	pending: "等待冻结与预检",
	unrecorded: "未记录冻结预检",
};

export function BacktestRequestPanel({ run }: { readonly run: BacktestRun }) {
	const recoverable = run.status === "failed" || run.status === "cancelled";
	const [open, setOpen] = useState(recoverable || run.reportState === "missing");
	const [storageError, setStorageError] = useState("");
	const [participationDate, setParticipationDate] = useState("");
	const [showParticipation, setShowParticipation] = useState(false);
	const [participationOffset, setParticipationOffset] = useState(0);
	const [showReceipts, setShowReceipts] = useState(false);
	const [receiptOffset, setReceiptOffset] = useState(0);
	const storageKey = `ditto:backtest-recovery:${run.runId}`;
	const [savedRun, setSavedRun] = useState(() => {
		try {
			return new URLSearchParams(sessionStorage.getItem(storageKey) ?? "").get("runId") ?? "";
		} catch {
			return "";
		}
	});
	const query = useQuery({
		queryKey: [...backtestKeys.run(run.runId), "request"],
		queryFn: () => fetchBacktestRequest(run.runId),
		enabled: open,
		refetchInterval: open && ["pending", "running"].includes(run.status) ? 2000 : false,
	});
	const retry = useMutation({
		mutationFn: retryBacktestRun,
		onSuccess: ({ runId }) => {
			setSavedRun(runId);
			try {
				const saved = new URLSearchParams(sessionStorage.getItem(storageKey) ?? "");
				saved.set("runId", runId);
				sessionStorage.setItem(storageKey, saved.toString());
			} catch {
				setStorageError("新运行已创建，但浏览器未保存入口；请保存下方链接。");
			}
		},
	});
	const request = query.data;
	const canRerun = request?.rerunAvailable === true;
	const summary = request?.participationSummary;
	const selectedDate = participationDate || summary?.start || "";
	const details = useQuery({
		queryKey: [...backtestKeys.run(run.runId), "participation", summary?.identity, selectedDate, participationOffset],
		queryFn: () => fetchBacktestParticipation(run.runId, summary?.identity ?? "", selectedDate, participationOffset),
		enabled: open && showParticipation && !!summary?.rows && !!selectedDate,
	});
	return (
		<details
			open={open}
			onToggle={(event) => setOpen(event.currentTarget.open)}
			className="shrink-0 border-b border-(--color-border-subtle) px-4 py-2 text-xs"
		>
			<summary className="cursor-pointer font-medium">请求与冻结来源</summary>
			{/* biome-ignore lint/a11y/noNoninteractiveTabindex: The bounded source ledger must be keyboard-scrollable even when a completed run has no action buttons. */}
			<section aria-label="请求与来源明细" tabIndex={0} className="mt-2 max-h-64 space-y-2 overflow-y-auto">
				{query.isLoading ? <p role="status">正在重开请求…</p> : null}
				{query.error ? (
					<div role="alert">
						{describeApiError(query.error)}{" "}
						<Button size="sm" variant="outline" onClick={() => void query.refetch()}>
							重试请求读取
						</Button>
					</div>
				) : null}
				{request ? (
					<>
						<p>
							{purposes[request.purpose] ?? request.purpose} · {statuses[request.inputStatus]}
						</p>
						<p>
							请求区间 {request.startDate ?? "未记录"} → {request.endDate ?? "未记录"} · 初始资金{" "}
							{request.initialCash?.toLocaleString("zh-CN") ?? "未记录"} 元（CNY）
						</p>
						<p>
							已核交易窗口{" "}
							{request.effectiveStartDate && request.effectiveEndDate
								? `${request.effectiveStartDate} → ${request.effectiveEndDate}`
								: "未记录"}
						</p>
						<p>证券池 {request.universe || "未记录"}</p>
						{request.discardedSessions?.length ? <p>确认舍弃开市日 {request.discardedSessions.join("、")}</p> : null}
						{request.members.length ? (
							<details>
								<summary className="cursor-pointer">
									冻结证券 {request.members.length.toLocaleString("zh-CN")} 只
								</summary>
								<p className="mt-1">{request.members.join("、")}</p>
							</details>
						) : (
							<p>冻结证券尚未解析。</p>
						)}
						{request.dataVersionId ? (
							<p>
								数据版本 <IdentityText value={request.dataVersionId} />
							</p>
						) : null}
						{request.frozenAt ? <p>本次冻结时刻 {request.frozenAt}（含时区）</p> : null}
						{request.reason || run.errorMessage ? <p role="alert">{request.reason || run.errorMessage}</p> : null}
						{summary?.rows ? (
							<div className="space-y-2">
								<p>
									逐日参与 {summary.rows.toLocaleString("zh-CN")} 条 · {summary.start} → {summary.end}
								</p>
								<p>
									{Object.entries(summary.statuses)
										.map(
											([status, count]) => `${participationReasons[status] ?? status} ${count.toLocaleString("zh-CN")}`,
										)
										.join(" · ")}
								</p>
								<Button size="sm" variant="outline" onClick={() => setShowParticipation(!showParticipation)}>
									{showParticipation ? "收起逐日明细" : "查看逐日明细"}
								</Button>
								{showParticipation ? (
									<>
										<label className="flex items-center gap-2">
											逐日参与日期
											<input
												type="date"
												min={summary.start ?? undefined}
												max={summary.end ?? undefined}
												value={selectedDate}
												onChange={(event) => {
													setParticipationDate(event.target.value);
													setParticipationOffset(0);
												}}
											/>
										</label>
										<p>
											可参与表示当日选股资格，不代表已买入；预热单位为交易日。退出后持仓估值与卖出行情以保存的执行规则为准。
										</p>
										{details.isFetching ? <p role="status">正在读取逐日明细…</p> : null}
										{details.error ? (
											<p role="alert">
												{describeApiError(details.error)}{" "}
												<Button size="sm" variant="outline" onClick={() => void details.refetch()}>
													重试明细读取
												</Button>
											</p>
										) : null}
										{details.data ? (
											<>
												{details.data.factorCandidates != null ? (
													<p>
														调仓候选 {details.data.factorCandidates} 只，因子可用 {details.data.factorAvailable} 只。
													</p>
												) : null}
												<DittoTable
													tableId="backtest-request-participation"
													caption="逐日参与与排除"
													tableAriaLabel="逐日参与与排除"
													rows={details.data?.items ?? []}
													columns={
														[
															{
																id: "symbol",
																header: "证券",
																sticky: true,
																alwaysVisible: true,
																sortKey: "symbol",
																render: (row) => <span className="font-data font-medium">{row.symbol}</span>,
															},
															{
																id: "reason",
																header: "参与原因",
																render: (row) =>
																	row.missingFactors
																		? `因子缺失，已排除（${row.missingFactors}）`
																		: (participationReasons[row.status] ?? "参与状态未确认"),
															},
															{
																id: "warmup",
																header: "预热（已有 / 所需）",
																numeric: true,
																render: (row) => `${row.warmupAvailable} / ${row.warmupRequired} 交易日`,
															},
															{
																id: "evidence",
																header: "执行证据",
																render: (row) =>
																	row.executionGap
																		? (executionGaps[row.executionGap] ?? row.executionGap)
																		: row.evaluated
																			? "当日已执行"
																			: "预检；尚无执行证据",
															},
															{
																id: "rule",
																header: "执行规则",
																render: (row) => row.executionRule ?? "尚无已保存规则",
															},
														] satisfies readonly DittoTableColumn<NonNullable<typeof details.data>["items"][number]>[]
													}
													getRowKey={(row) => String(row.instrumentId)}
													virtualizeThreshold={200}
													showPresetBar={false}
													emptyMessage="所选日期无参与记录。"
												/>
												{details.data.total === 0 ? (
													<p>所选日期无参与记录。</p>
												) : (
													<p>
														共 {details.data.total.toLocaleString("zh-CN")} 条 · 本页 {participationOffset + 1}–
														{participationOffset + details.data.items.length}
													</p>
												)}
												<Button
													size="sm"
													variant="outline"
													disabled={participationOffset === 0}
													onClick={() => setParticipationOffset(Math.max(0, participationOffset - 100))}
												>
													上一页
												</Button>
												<Button
													size="sm"
													variant="outline"
													disabled={participationOffset + 100 >= details.data.total}
													onClick={() => setParticipationOffset(participationOffset + 100)}
												>
													下一页
												</Button>
											</>
										) : null}
									</>
								) : null}
							</div>
						) : (
							<p>尚无已保存的逐日参与记录。</p>
						)}
						<FinancialCoverageDetails coverage={request.financialCoverage} />
						{request.limitations.map((text) => (
							<p key={text}>{text}</p>
						))}

						{request.issuerNotices.length ? (
							<ul className="space-y-2">
								{request.issuerNotices.map((notice) => (
									<li key={`${notice.dataset}:${notice.snapshotId}`} className="break-all">
										发行人公告 / {notice.dataset}
										{notice.ticker ? ` · ${notice.ticker}` : ""} · 公告可知日 {notice.knowledgeDate} ·{" "}
										{notice.verified ? "原件校验通过" : "原件未通过校验"}
										<p>{notice.url}</p>
										{notice.referenceCash != null &&
										notice.referenceShareRatio != null &&
										notice.ordinaryHolderCash != null &&
										notice.ordinaryHolderShareRatio != null ? (
											<p>
												每股分派 · 交易所参考 {notice.referenceCash} 元 / {notice.referenceShareRatio} 股 · 实际持有人{" "}
												{notice.ordinaryHolderCash} 元 / {notice.ordinaryHolderShareRatio} 股
											</p>
										) : null}
										<p>
											本地接收 {notice.receivedAt} · 最近观察 {notice.observedAt}（含时区）
										</p>
										<p>
											来源身份 {notice.snapshotId} · 校验值 {notice.checksum}
										</p>
									</li>
								))}
							</ul>
						) : null}
						{request.sources.length ? (
							<details
								onToggle={(event) => {
									setShowReceipts(event.currentTarget.open);
									if (!event.currentTarget.open) setReceiptOffset(0);
								}}
							>
								<summary className="cursor-pointer">
									供应商回执 {request.sources.length.toLocaleString("zh-CN")} 条
								</summary>
								{showReceipts ? (
									<>
										<ul className="mt-2 space-y-2">
											{request.sources.slice(receiptOffset, receiptOffset + RECEIPTS_PER_PAGE).map((source) => (
												<li key={source.snapshotId} className="break-all">
													{source.source} / {source.dataset}
													{source.ticker ? ` · ${source.ticker}` : ""} ·{" "}
													{source.dataset === "reconstructed_paid_rights" ? "留存事件日期范围" : "业务请求区间"}{" "}
													{source.startDate} → {source.endDate} · {source.rows.toLocaleString("zh-CN")} 行 ·{" "}
													{source.isVerifiedEmpty
														? "已核验的空回执"
														: source.verified
															? "载荷校验通过"
															: "载荷未通过校验"}
													<p>
														实际入库 {source.receivedAt} · 最近观察 {source.observedAt}（含时区）
													</p>
													<p>
														来源身份 {source.snapshotId} · 校验值 {source.checksum}
													</p>
												</li>
											))}
										</ul>
										{request.sources.length > RECEIPTS_PER_PAGE ? (
											<div className="mt-2 flex flex-wrap items-center gap-2">
												<span aria-live="polite">
													第 {receiptOffset + 1}–{Math.min(receiptOffset + RECEIPTS_PER_PAGE, request.sources.length)}{" "}
													条
												</span>
												<Button
													size="sm"
													variant="outline"
													disabled={receiptOffset === 0}
													onClick={() => setReceiptOffset(receiptOffset - RECEIPTS_PER_PAGE)}
												>
													上一页回执
												</Button>
												<Button
													size="sm"
													variant="outline"
													disabled={receiptOffset + RECEIPTS_PER_PAGE >= request.sources.length}
													onClick={() => setReceiptOffset(receiptOffset + RECEIPTS_PER_PAGE)}
												>
													下一页回执
												</Button>
											</div>
										) : null}
									</>
								) : null}
							</details>
						) : (
							request.issuerNotices.length === 0 && <p>尚无已保存的冻结来源。</p>
						)}
						{run.reportState === "missing" && !canRerun && <p>原运行缺少可用于原样重跑的固定输入。</p>}
						{recoverable || canRerun ? (
							<div className="space-y-2">
								<p>
									{canRerun
										? "使用原策略与固定数据版本创建一条新运行，原报告保留。"
										: "补齐上方证据后，沿原证券池、策略版本、日期和资金创建新运行；本次请求与报告保留。"}
								</p>
								{savedRun ? (
									<a className="underline" href={`/research/backtests/${encodeURIComponent(savedRun)}`}>
										打开补证后的新运行
									</a>
								) : (
									<Button
										size="sm"
										disabled={retry.isPending}
										onClick={() => {
											try {
												const saved = new URLSearchParams(sessionStorage.getItem(storageKey) ?? "");
												const key = saved.get("key") || crypto.randomUUID();
												saved.set("key", key);
												sessionStorage.setItem(storageKey, saved.toString());
												setStorageError("");
												retry.mutate({ runId: run.runId, idempotencyKey: key });
											} catch {
												setStorageError("无法保存恢复请求，请恢复浏览器存储后重试。");
											}
										}}
									>
										{retry.isPending ? "正在提交…" : canRerun ? "用原版本重跑" : "补证后沿原配置新建运行"}
									</Button>
								)}
								{retry.error ? <p role="alert">{describeApiError(retry.error)}；再次点击将核对同一次恢复。</p> : null}
								{storageError ? <p role="alert">{storageError}</p> : null}
							</div>
						) : null}
					</>
				) : null}
			</section>
		</details>
	);
}

function FinancialCoverageDetails({ coverage }: { readonly coverage: BacktestRequest["financialCoverage"] }) {
	const [decisionDate, setDecisionDate] = useState("");
	const selected = coverage.find((entry) => entry.decisionDate === decisionDate) ?? coverage.at(-1);
	if (!selected) return null;
	return (
		<details>
			<summary className="cursor-pointer">财务输入核对</summary>
			<label className="mt-1 flex items-center gap-2">
				决策日期
				<select value={selected.decisionDate} onChange={(event) => setDecisionDate(event.target.value)}>
					{coverage.map((entry) => (
						<option key={entry.decisionDate} value={entry.decisionDate}>
							{entry.decisionDate}
						</option>
					))}
				</select>
			</label>
			<p>
				信息截止 {selected.knowledgeCutoff} · 池内成员 {selected.members} 只
			</p>
			<p>
				可参与证券 {selected.eligibleCandidates ?? "未记录"} · 财务共同覆盖 {selected.usable} 只
			</p>
			{selected.statementQualification.map((reason) => (
				<p key={reason}>{reason}</p>
			))}
		</details>
	);
}
