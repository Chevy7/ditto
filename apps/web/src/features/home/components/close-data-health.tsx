import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { IdentityText } from "@/components/ui/identity-text";
import { closeReadinessKey, closeReadinessReason, fetchCloseReadiness } from "../api/close-readiness";
import { currentDecisionKey } from "../hooks/use-home-live-projection";

const DATASET_LABELS: Record<string, string> = {
	stock_daily: "股票日线",
	adj_factor: "复权因子",
	stock_status: "股票状态",
	stock_limit: "涨跌停价格",
	index_daily: "指数日线",
};

const PUBLICATION_LABELS = {
	waiting: "等待",
	blocked: "受阻",
	published: "已发布",
	skipped: "休市",
};

const FACTOR_LABELS = {
	waiting: "等待",
	blocked: "缺少产物",
	complete: "已产出",
	not_configured: "未配置",
};

const MAIL_LABELS = {
	not_configured: "未配置",
	failed: "发送失败",
	smtp_accepted: "SMTP 已接受",
	pending_confirmation: "待确认",
};

const DEADLINE_LABELS: Record<string, string> = {
	closed: "休市",
	ready_by_deadline: "按时就绪",
	open_at_check: "核验时仍有缺口",
	published_after_deadline: "逾期就绪",
	unknown_at_deadline: "原截止状态未知",
};

const SCHEDULE_LABELS: Record<string, string> = {
	not_due: "未到期",
	scheduled: "已排队",
	pending: "已领取",
	running: "执行中",
	completed: "运行结束",
	requeued: "已补排",
	repair_window: "等待近窗修补",
	blocked: "接续受阻",
};

const MARGIN_LATEST_LABELS: Record<string, string> = {
	pending_publication: "等待来源发布",
	complete: "现已齐备",
	late_complete: "已逾期补齐",
	incomplete_market: "部分交易所待补",
	stored_unverified: "旧凭据待核验",
};

const releaseClock = new Intl.DateTimeFormat("en-CA", {
	timeZone: "Asia/Shanghai",
	year: "numeric",
	month: "2-digit",
	day: "2-digit",
	hour: "2-digit",
	minute: "2-digit",
	second: "2-digit",
	fractionalSecondDigits: 3,
	hourCycle: "h23",
});

function releaseLabel(id: string, coverage: string, publishedAt?: string | null) {
	const label = `${coverage} · ${id.slice(0, 8)}`;
	if (!publishedAt) return label;
	const time = new Date(publishedAt);
	if (!Number.isFinite(time.getTime())) return label;
	const { year, month, day, hour, minute, second, fractionalSecond } = Object.fromEntries(
		releaseClock.formatToParts(time).map(({ type, value }) => [type, value]),
	);
	return `${year}${month}${day}-${hour}${minute}${second}.${fractionalSecond} · ${label}`;
}

function formatTime(time: string) {
	return new Intl.DateTimeFormat("zh-CN", {
		dateStyle: "short",
		timeStyle: "medium",
		timeZone: "Asia/Shanghai",
	}).format(new Date(time));
}

function setDateInUrl(date: string) {
	const url = new URL(window.location.href);
	if (date) url.searchParams.set("data-health-date", date);
	else url.searchParams.delete("data-health-date");
	window.history.replaceState(window.history.state, "", url);
}

type Adjustment = NonNullable<Awaited<ReturnType<typeof fetchCloseReadiness>>["adjustment"]>;

function AdjustmentDetails({ receipt, first }: { receipt: Adjustment; first: Adjustment | null }) {
	return (
		<section aria-label="复权对账详情" className="space-y-1">
			<p>
				主源因子变化 {receipt.primaryChanges ?? "未知"} · Fuyao 事件 {receipt.secondaryEvents ?? "未知"}
				{" · "}配对 {receipt.paired ?? "未知"} · 可比 {receipt.comparable ?? "未知"}
				{" · "}容差内 {receipt.withinTolerance ?? "未知"} · 超差 {receipt.conflicts ?? "未知"}
			</p>
			{receipt.reason && <p>{receipt.reason}</p>}
			<p>完成于 {formatTime(receipt.completedAt)}</p>
			{first && (
				<p>
					首次 {formatTime(first.completedAt)} · {first.status}
				</p>
			)}
			<p>
				前收取自 Tushare · 回看起点 {receipt.windowStart} · 主源证据截至 {formatTime(receipt.cutoff)}
			</p>
			{receipt.targetFactorId && (
				<p>
					目标日因子快照 <IdentityText value={receipt.targetFactorId} />
				</p>
			)}
			{receipt.primaryIds.length > 0 && (
				<details>
					<summary className="cursor-pointer">主源快照（{receipt.primaryIds.length}）</summary>
					<ul>
						{receipt.primaryIds.map((id) => (
							<li key={id}>
								<code className="break-all">{id}</code>
							</li>
						))}
					</ul>
				</details>
			)}
			{receipt.fuyaoHash && (
				<p>
					Fuyao SHA-256 <IdentityText value={receipt.fuyaoHash} />
				</p>
			)}
			{receipt.fuyaoObservedAt && (
				<p>
					Fuyao 观察于 {formatTime(receipt.fuyaoObservedAt)} · 供应商发布时间{" "}
					{receipt.fuyaoPublishedAt ? formatTime(receipt.fuyaoPublishedAt) : "未知"}
				</p>
			)}
			{receipt.previousCloses.length > 0 && (
				<details>
					<summary className="cursor-pointer">对账使用的原始前收（{receipt.previousCloses.length}）</summary>
					<ul>
						{receipt.previousCloses.map(({ ticker, trade_date, close }) => (
							<li key={ticker}>
								{ticker} · {trade_date} · {close}
							</li>
						))}
					</ul>
				</details>
			)}
			{receipt.findings.length > 0 && (
				<ul aria-label="复权对账证券明细">
					{receipt.findings.map(({ ticker, reason, primaryRatio, secondaryRatio }) => (
						<li key={JSON.stringify([ticker, reason])}>
							{ticker} · {reason}
							{primaryRatio != null &&
								secondaryRatio != null &&
								` · Tushare ${primaryRatio.toPrecision(7)} / Fuyao ${secondaryRatio.toPrecision(7)}`}
						</li>
					))}
				</ul>
			)}
		</section>
	);
}

export function CloseDataHealth() {
	const [selectedDay, setSelectedDay] = useState(
		() => new URLSearchParams(window.location.search).get("data-health-date") ?? "",
	);
	const queries = useQueryClient();
	const { data, isPending, isFetching, isError, refetch } = useQuery({
		queryKey: closeReadinessKey(selectedDay),
		queryFn: () => fetchCloseReadiness(selectedDay),
	});
	function refresh(): void {
		void refetch();
		if (!selectedDay) {
			void queries.invalidateQueries({ queryKey: currentDecisionKey });
		}
	}
	const publication = data?.publication;
	const lastRelease = data?.lastRelease;
	const lastETFRelease = data?.lastETFRelease;
	const etfIssue = publication?.scope_issues?.["csi_etf_broad"];
	const recordedETF = publication?.etf_data_version_id;
	const hasCurrentETFRelease = lastETFRelease && lastETFRelease.through === data?.day;
	const etfVersion = etfIssue || !recordedETF || hasCurrentETFRelease ? lastETFRelease?.data_version_id : recordedETF;
	const etfThrough = etfVersion === lastETFRelease?.data_version_id ? lastETFRelease?.through : data?.day;
	const etfTime = etfVersion === recordedETF ? publication?.etf_published_at : lastETFRelease?.published_at;
	const etfVerifiedAt =
		(etfVersion && etfVersion === recordedETF && !etfIssue && data?.scopeVerifiedAt["csi_etf_broad"]) ||
		(etfVersion === lastETFRelease?.data_version_id ? lastETFRelease?.verified_at : undefined);
	const margin = data?.margin;
	const schedule = data?.schedule;
	const marginFirstStatus = margin?.first_fetch_error
		? closeReadinessReason(margin.first_fetch_error)
		: (MARGIN_LATEST_LABELS[margin?.first_fetch_status ?? ""] ?? "未留首抓回执");
	const adjustment = data?.adjustment;
	const hasCurrentRelease = lastRelease && lastRelease.through === data?.day;
	const supersededReceipt = hasCurrentRelease && lastRelease.data_version_id !== publication?.data_version_id;
	const displayReceipt = supersededReceipt ? null : publication;
	const publishedReceipt =
		displayReceipt?.data_version_id &&
		!displayReceipt.scope_issues?.["csi_a_share"] &&
		(displayReceipt.status === "published" || Boolean(displayReceipt.scope_issues))
			? displayReceipt
			: null;
	const releaseId = publishedReceipt?.data_version_id ?? lastRelease?.data_version_id;
	const releaseScope = lastRelease?.data_version_id === releaseId ? lastRelease : undefined;
	const releaseTime = publishedReceipt?.published_at ?? releaseScope?.published_at;
	const stockVerifiedAt =
		(publishedReceipt?.data_version_id && data?.scopeVerifiedAt["csi_a_share"]) || releaseScope?.verified_at;
	const otherReceiptId = publication?.data_version_id !== releaseId ? publication?.data_version_id : null;
	const scopes = [
		{
			key: "csi_a_share",
			label: "A 股",
			version: releaseId,
			through: releaseId ? (releaseScope?.through ?? data?.day) : null,
			publishedAt: releaseTime,
			verifiedAt: stockVerifiedAt,
			issue: publication?.scope_issue_details?.["csi_a_share"] ?? publication?.scope_issues?.["csi_a_share"],
		},
		{
			key: "csi_etf_broad",
			label: "ETF",
			version: etfVersion,
			through: etfVersion ? etfThrough : null,
			publishedAt: etfTime,
			verifiedAt: etfVerifiedAt,
			issue: publication?.scope_issue_details?.["csi_etf_broad"] ?? etfIssue,
		},
	];
	const verifiedScopes = scopes.filter(({ through, verifiedAt }) => through === data?.day && verifiedAt).length;
	const scheduleIssue = schedule?.status === "blocked" ? schedule.issues?.[0] : undefined;
	const publicationIssue =
		publication?.status === "blocked" && Object.keys(publication.scope_issues ?? {}).length === 0
			? publication.reason
			: undefined;
	const recoveredAt =
		publication?.invalidated_at &&
		publication.recovered_at &&
		Date.parse(publication.recovered_at) >= Date.parse(publication.invalidated_at)
			? publication.recovered_at
			: null;

	return (
		<div className="space-y-2 px-3 pb-2 text-xs">
			{isPending && <p role="status">正在读取收盘状态</p>}
			{isError && (
				<p role="alert">
					收盘数据核验失败{" "}
					<button type="button" onClick={refresh} className="underline">
						重试
					</button>
				</p>
			)}
			{data && !isError && (
				<>
					<p className="font-medium">
						{data.day} ·{" "}
						{data.calendarStatus === "closed"
							? "休市"
							: data.calendarStatus === "missing"
								? "交易日历缺证"
								: `核心数据 ${data.readyCount}/${data.datasets.length} 就绪`}
					</p>
					<p>
						规范发布{" "}
						{verifiedScopes === 1
							? "一侧就绪"
							: publication?.status === "published" && verifiedScopes === 0
								? "有回执，待核验"
								: publication
									? PUBLICATION_LABELS[publication.status]
									: "等待发布回执"}
						{" · "}
						因子 {displayReceipt ? FACTOR_LABELS[displayReceipt.factor_status] : "待核验"}
					</p>
					{data.workstationBaseline && (
						<p>
							工作台基线 <IdentityText value={data.workstationBaseline.baseline_id} />
							{" · "}A 股 {data.workstationBaseline.scope_through["csi_a_share"] ?? "待核验"}
							{" · "}ETF {data.workstationBaseline.scope_through["csi_etf_broad"] ?? "待核验"}
							{" · "}场内份额 {data.workstationBaseline.listed_share_through ?? "待核验"}
						</p>
					)}
					<ul aria-label="分范围可用日期" className="space-y-1">
						{scopes.map(({ key, label, version, through, verifiedAt, publishedAt, issue }) => {
							const usable = Boolean(through && verifiedAt);
							const original = data.deadlines[0];
							const originalStatus = original?.scope_status?.[key];
							const late =
								usable &&
								through === data.day &&
								(originalStatus === "open_at_check" || originalStatus === "published_after_deadline");
							const currentVerified = usable && through === data.day;
							const reason = issue ?? scheduleIssue ?? publicationIssue;
							const waiting = schedule?.status && SCHEDULE_LABELS[schedule.status];
							const recovered =
								currentVerified &&
								recoveredAt &&
								verifiedAt &&
								publication?.invalidated_at &&
								Date.parse(verifiedAt) >= Date.parse(publication.invalidated_at) &&
								data.publicationHistory.some(
									(receipt) =>
										receipt.scope_issues?.[key] &&
										(key === "csi_a_share" ? receipt.data_version_id : receipt.etf_data_version_id) === version,
								);
							let state = waiting ? `夜链${waiting}` : "等待今日核验";
							if (reason) state = `今日受阻 · ${closeReadinessReason(reason)}`;
							if (currentVerified) state = late || recovered ? "已恢复 · 价格与执行研究" : "已核验 · 价格与执行研究";
							if (data.calendarStatus === "missing") state = "日历缺证 · 核查交易日";
							if (data.calendarStatus === "closed") state = "休市";
							return (
								<li key={key}>
									<p className="font-medium">
										{label} · {usable ? `可用至 ${through}` : through ? `发布 ${through} 待核验` : "暂无已核验发布"}
									</p>
									<p>{state}</p>
									{recovered && <p>复核恢复于 {formatTime(recoveredAt)}</p>}
									{usable && through === data.day && publishedAt && <p>版本发布于 {formatTime(publishedAt)}</p>}
									{verifiedAt && <p>最近核验 {formatTime(verifiedAt)}</p>}
									{original && originalStatus && (
										<p>
											首次截止 {formatTime(original.scheduled_at)} · {DEADLINE_LABELS[originalStatus] ?? originalStatus}
										</p>
									)}
								</li>
							);
						})}
					</ul>
					<p className="flex flex-wrap gap-x-2">
						{scopes.some(({ verifiedAt }) => verifiedAt) && (
							<a className="underline" href="/research/backtests">
								查看回测资格
							</a>
						)}
						<button type="button" className="underline" disabled={isFetching} onClick={refresh}>
							刷新收盘状态
						</button>
					</p>
					<p>
						复权对账 {data.calendarStatus === "closed" ? "休市" : (adjustment?.status ?? "无留存证据")}
						{data.calendarStatus !== "closed" && adjustment?.comparable != null && ` · ${adjustment.comparable} 项可比`}
					</p>
				</>
			)}
			<details open={selectedDay ? true : undefined}>
				<summary className="cursor-pointer py-1">查看详情</summary>
				<div className="space-y-2 pt-2">
					<label className="flex flex-wrap items-center gap-2">
						目标交易日
						<input
							type="date"
							value={selectedDay || data?.day || ""}
							className="max-w-full rounded border border-current px-1"
							onChange={(event) => {
								setSelectedDay(event.currentTarget.value);
								setDateInUrl(event.currentTarget.value);
							}}
						/>
					</label>
					{data && !isError && (
						<>
							<p>价格与执行所需核心数据 · {data.checkedAt && formatTime(data.checkedAt)} 核验</p>
							<ul className="space-y-2">
								{data.datasets.map((dataset) => (
									<li key={dataset.dataset}>
										{DATASET_LABELS[dataset.dataset] ?? dataset.dataset} ·{" "}
										{dataset.ready ? "就绪" : dataset.reason && closeReadinessReason(dataset.reason)}
										{dataset.valid_rows != null && ` · ${dataset.valid_rows} 行`}
										{dataset.completed_at && <p>完成于 {formatTime(dataset.completed_at)}</p>}
										{dataset.snapshot_id && <code className="block break-all">{dataset.snapshot_id}</code>}
									</li>
								))}
							</ul>
							{displayReceipt?.reason && <p>{closeReadinessReason(displayReceipt.reason)}</p>}
							{publication?.invalidated_at && <p>发布失效于 {formatTime(publication.invalidated_at)}</p>}
							{publication?.recovered_at && <p>复核恢复于 {formatTime(publication.recovered_at)}</p>}
							{Object.entries(publication?.scope_issue_details ?? {}).map(([scope, detail]) => (
								<p className="break-words" key={scope}>
									{scope === "csi_a_share" ? "A 股" : "ETF"} · {closeReadinessReason(detail)}
								</p>
							))}
							{data.publicationHistory.length > 0 && (
								<details>
									<summary>发布与恢复历史</summary>
									<ul className="space-y-2">
										{data.publicationHistory.map((item) => (
											<li
												key={JSON.stringify([
													item.checked_at,
													item.status,
													item.data_version_id,
													item.etf_data_version_id,
												])}
											>
												{formatTime(item.checked_at)} · {PUBLICATION_LABELS[item.status]}
												{item.data_version_id && <p className="break-all">A 股 {item.data_version_id}</p>}
												{item.etf_data_version_id && <p className="break-all">ETF {item.etf_data_version_id}</p>}
												{item.reason && <p>{closeReadinessReason(item.reason)}</p>}
											</li>
										))}
									</ul>
								</details>
							)}
							{releaseId && (
								<div className="space-y-1">
									<p>
										{publishedReceipt?.data_version_id || hasCurrentRelease ? "发布版本" : "上次可用版本"}{" "}
										<IdentityText
											value={releaseId}
											label={releaseLabel(
												releaseId,
												releaseScope ? `数据截至 ${releaseScope.through}` : `业务日 ${data.day}`,
												releaseTime,
											)}
										/>
									</p>
									{stockVerifiedAt && <p>A 股归档最近核验于 {formatTime(stockVerifiedAt)}</p>}
								</div>
							)}
							{data.calendarStatus !== "closed" && (
								<div className="space-y-1">
									<p>
										ETF 价格与执行 ·{" "}
										{etfIssue ? closeReadinessReason(etfIssue) : etfVerifiedAt ? "有核验回执" : "待核验"}
									</p>
									{etfVersion && (
										<p>
											{etfVersion === recordedETF && !etfIssue ? "ETF 发布版本" : "当前可用 ETF 版本"}{" "}
											<IdentityText
												value={etfVersion}
												label={releaseLabel(etfVersion, `ETF 数据截至 ${etfThrough}`, etfTime)}
											/>
										</p>
									)}
									{etfVerifiedAt && <p>ETF 归档最近核验于 {formatTime(etfVerifiedAt)}</p>}
									{recordedETF && etfVersion !== recordedETF && (
										<p>
											ETF 业务日回执{" "}
											<IdentityText
												value={recordedETF}
												label={releaseLabel(recordedETF, `ETF 业务日 ${data.day}`, publication?.etf_published_at)}
											/>
										</p>
									)}
								</div>
							)}
							{otherReceiptId && (
								<p>
									该日运行记录{" "}
									<IdentityText
										value={otherReceiptId}
										label={releaseLabel(otherReceiptId, `业务日 ${data.day}`, publication?.published_at)}
									/>
									{supersededReceipt && publication?.reason && (
										<span> · {closeReadinessReason(publication.reason)}</span>
									)}
								</p>
							)}
							{displayReceipt?.expected_factors != null && (
								<p>
									因子 {displayReceipt.completed_factors ?? "未知"}/{displayReceipt.expected_factors}
								</p>
							)}
							{displayReceipt?.factor_outputs?.length ? (
								<ul aria-label="目标日因子产物">
									{displayReceipt.factor_outputs.map((output) => (
										<li key={`${output.derived_id}:${output.version}`}>
											{output.derived_id} · v{output.version} · 有限值 {output.valid_value_count}/
											{output.candidate_count ?? "未知"}
											{output.run_id && (
												<>
													{" "}
													· <IdentityText value={output.run_id} />
												</>
											)}
										</li>
									))}
								</ul>
							) : null}
							{adjustment && data.calendarStatus !== "closed" && (
								<AdjustmentDetails receipt={adjustment} first={data.firstAdjustment} />
							)}
							{schedule && (
								<div className="space-y-1">
									<p>
										夜链 {formatTime(schedule.scheduled_at)} · {SCHEDULE_LABELS[schedule.status] ?? schedule.status}
									</p>
									{schedule.missed_at && <p>中断起点 {formatTime(schedule.missed_at)}</p>}
									{schedule.issues?.map((issue) => (
										<p key={issue}>{closeReadinessReason(issue)}</p>
									))}
									{schedule.initial_issues
										?.filter((issue) => !schedule.issues?.includes(issue))
										.map((issue) => (
											<p key={issue}>首次异常 · {closeReadinessReason(issue)}</p>
										))}
									{schedule.deployment_version && (
										<p>
											部署 <IdentityText value={schedule.deployment_version} />
										</p>
									)}
									{schedule.execution_version && (
										<p>
											执行 <IdentityText value={schedule.execution_version} />
										</p>
									)}
								</div>
							)}
							{margin?.trade_date && (
								<p>
									两融 {margin.trade_date} ·{" "}
									{margin.first_fetch_at
										? `09:50 首抓 · ${margin.status === "not_due" ? "未到期" : marginFirstStatus}`
										: `09:15 ${margin.status === "complete" ? "达标" : margin.status === "pending_or_late" ? "未达标" : "待核验"}`}
									{" · "}
									{MARGIN_LATEST_LABELS[margin.latest_status ?? ""] ?? "最新数据待齐"}
									{margin.first_fetch_checked_at && (
										<span className="block">首抓核验 {formatTime(margin.first_fetch_checked_at)}</span>
									)}
								</p>
							)}
							{margin &&
								[margin.morning, margin.latest].map(
									(receipt, index) =>
										receipt && (
											<p key={index === 0 ? "morning" : "latest"}>
												{index === 0 ? "晨窗" : "最近完成"} · {receipt.rows} 行 · {receipt.exchanges.join("、")}
												<code className="block break-all">{receipt.snapshot_id}</code>
											</p>
										),
								)}
							{displayReceipt?.publication_seconds != null && (
								<p>
									发布耗时 {displayReceipt.publication_seconds.toFixed(1)} 秒
									{displayReceipt.factor_seconds != null && ` · 因子 ${displayReceipt.factor_seconds.toFixed(1)} 秒`}
								</p>
							)}
							{data.deadlines.map((deadline) => (
								<p key={deadline.scheduled_at}>
									{formatTime(deadline.scheduled_at)} · {DEADLINE_LABELS[deadline.status]}
									<span className="block">实际核验 {formatTime(deadline.checked_at)}</span>
									{deadline.publication?.status === "published" && !deadline.publication.etf_data_version_id && (
										<span className="block">原截止缺少 ETF 发布回执</span>
									)}
									{deadline.publication?.scope_issues?.["csi_etf_broad"] && (
										<span className="block">
											ETF · {closeReadinessReason(deadline.publication.scope_issues["csi_etf_broad"])}
										</span>
									)}
									{Object.entries(deadline.scope_status ?? {}).map(([scope, status]) => (
										<span className="block" key={scope}>
											{scope === "csi_a_share" ? "A 股" : "ETF"} · {DEADLINE_LABELS[status] ?? status}
										</span>
									))}
									{deadline.status !== "closed" && (
										<span className="block">截止时复权对账 {deadline.adjustment?.status ?? "无留存证据"}</span>
									)}
									{deadline.missing.length > 0 && (
										<span className="block">
											{deadline.missing.map((name) => DATASET_LABELS[name] ?? name).join("、")}
										</span>
									)}
								</p>
							))}
							{data.mail.map((mail) => (
								<p key={mail.event}>
									{mail.event === "overdue" ? "逾期邮件" : "恢复邮件"} · {MAIL_LABELS[mail.status]} ·{" "}
									{mail.gaps?.length ? (
										<span className="block">{mail.gaps.map((name) => DATASET_LABELS[name] ?? name).join("、")}</span>
									) : null}
									{mail.reason && <span className="block break-all">{closeReadinessReason(mail.reason)}</span>}
									{formatTime(mail.checked_at)}
								</p>
							))}
						</>
					)}
				</div>
			</details>
		</div>
	);
}
